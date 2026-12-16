"""Local web server: static UI + WebSocket command/state sync."""
import asyncio
import json
import os

from aiohttp import web, WSMsgType

from .model import STEPS


class Server:
    def __init__(self, engine, track, static_dir, samples_dir=None):
        self.engine = engine
        self.track = track
        self.clients = set()
        self.dirty = False
        self.undo_stack = []
        self.redo_stack = []
        self._last_snap = 0.0
        self.samples_dir = samples_dir
        self.catalog = []
        if samples_dir and os.path.isdir(samples_dir):
            from .kit import AUDIO_EXT
            for root, _dirs, names in os.walk(samples_dir):
                for fn in names:
                    base, ext = os.path.splitext(fn)
                    if ext.lower() not in AUDIO_EXT:
                        continue
                    full = os.path.join(root, fn)
                    rel = os.path.relpath(full, samples_dir)
                    if "loop" in rel.lower():
                        continue
                    self.catalog.append({"path": rel, "name": base,
                                         "kb": int(os.path.getsize(full) / 1024)})
            self.catalog.sort(key=lambda x: x["path"])
        self.app = web.Application()
        self.app.router.add_get("/", self._index)
        self.app.router.add_get("/ws", self._ws)
        self._static_dir = static_dir
        self.app.router.add_get("/static/{path:.+}", self._asset)

    async def _asset(self, request):
        rel = request.match_info["path"]
        full = os.path.normpath(os.path.join(self._static_dir, rel))
        if not full.startswith(os.path.normpath(self._static_dir)) \
                or not os.path.isfile(full):
            raise web.HTTPNotFound()
        return web.FileResponse(full, headers={
            "Cache-Control": "no-cache, must-revalidate"})

    # ---- state -----------------------------------------------------------
    def state(self):
        e = self.engine
        return {"track": self.track.to_json(),
                "engine": {"bpm": e.bpm, "swing": e.swing, "master": e.master,
                           "bass_level": e.bass_level, "playing": e.playing,
                           "rec": e.rec_on, "learn": e.learn,
                           "learn_n": len(e.learn_notes),
                           "pads": {"a": e.pad_notes, "b": e.pad_notes_b},
                           "keys_target": e.keys_target,
                           "muted": sorted(e.muted), "solo": sorted(e.solo),
                           "pad_map": list(e.pad_map),
                           "knob_ccs": e.knob_ccs, "knob_funcs": e.knob_funcs,
                           "knob_map": list(e.knob_map),
                           "ch_gain": {str(k): v for k, v in e.ch_gain.items()},
                           "sample_of": {str(k): v for k, v in e.sample_of.items()}}}

    # ---- http ------------------------------------------------------------
    async def _index(self, _request):
        return web.FileResponse(os.path.join(
            os.path.dirname(__file__), "static", "index.html"),
            headers={"Cache-Control": "no-cache, must-revalidate"})

    async def _ws(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.clients.add(ws)
        try:
            await ws.send_json({"type": "state", **self.state()})
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    m = json.loads(msg.data)
                    if m.get("cmd") == "get_samples":
                        await ws.send_json({"type": "samples",
                                            "ch": m.get("ch"),
                                            "items": self.catalog})
                        continue
                    if m.get("cmd") == "get_spec":
                        e = self.engine
                        buf = e.kit_raw.get(m.get("ch"))
                        if buf is None:
                            await ws.send_json({"type": "spec", "ch": m.get("ch"),
                                                "bins": None})
                        else:
                            import numpy as _np
                            x = buf.mean(axis=1)
                            X = _np.abs(_np.fft.rfft(x))[:len(x) // 2]
                            f = _np.fft.rfftfreq(len(x), 1 / 48000)[:len(X)]
                            nb = 200
                            edges = _np.logspace(_np.log10(20), _np.log10(20000), nb + 1)
                            vals = []
                            mx = float(X.max()) or 1.0
                            for i in range(nb):
                                seg = X[(f >= edges[i]) & (f < edges[i + 1])]
                                v = float(seg.mean()) if len(seg) else 0.0
                                vals.append(round(20 * _np.log10(max(v / mx, 1e-4)), 1))
                            await ws.send_json({"type": "spec", "ch": m.get("ch"),
                                                "bins": vals})
                        continue
                    if m.get("cmd") == "get_wave":
                        e = self.engine
                        buf = e.kit_raw.get(m.get("ch"))
                        if buf is None:
                            await ws.send_json({"type": "wave", "ch": m.get("ch"),
                                                "peaks": None})
                        else:
                            import numpy as _np
                            n = len(buf)
                            cols = 300
                            peaks = []
                            for x in range(cols):
                                seg = buf[int(x * n / cols):max(int((x + 1) * n / cols),
                                                                int(x * n / cols) + 1)]
                                peaks.append([round(float(seg.min()), 3),
                                              round(float(seg.max()), 3)])
                            await ws.send_json({"type": "wave", "ch": m.get("ch"),
                                                "peaks": peaks,
                                                "dur": round(n / 48000, 3)})
                        continue
                    if self.handle(m):
                        await self.broadcast()
        finally:
            self.clients.discard(ws)
        return ws

    # ---- commands. Returns True when a state broadcast is warranted. ------
    def handle(self, m):
        e, tr = self.engine, self.track
        cmd = m.get("cmd")
        import time as _t
        if cmd not in ("get_samples", "get_wave", "get_spec", "refresh", "save", "load", "playhead",
                       "select", "undo", "redo"):
            now = _t.monotonic()
            if now - self._last_snap > 0.5:
                self.undo_stack.append(self._snapshot())
                del self.undo_stack[:-40]
                self.redo_stack.clear()
                self._last_snap = now
        try:
            return self._handle(m, cmd, e, tr)
        finally:
            if cmd not in ("get_samples", "refresh", "save", "load", "playhead",
                           "select", "undo", "redo"):
                self.dirty = True

    def _handle(self, m, cmd, e, tr):
        if cmd == "set_sample":  # decode outside the lock: keep audio glitch-free
            path = m.get("path")
            if path is not None and any(i["path"] == path for i in self.catalog):
                from .kit import decode_one
                buf = decode_one(os.path.join(self.samples_dir, path))
                with e.lock:
                    cid = m.get("ch")
                    if tr.ch(cid) is not None:
                        if tr.ch(cid).kind != "midi":
                            tr.set_kind(cid, "audio")
                        e.assign_sample(cid, buf)
                        e.sample_of[cid] = path
                        e.refresh_knobs()
                        e.trigger(cid, 0.9)  # audition: hear it when you click
            return True
        with e.lock:
            if cmd == "play":
                e.play(True)
            elif cmd == "stop":
                e.play(False)
            elif cmd == "bpm":
                e.set_bpm(m["v"])
                self._remember("bpm", e.bpm)
            elif cmd == "swing":
                e.set_swing(m["v"])
                self._remember("swing", e.swing)
            elif cmd == "master":
                e.set_master(m["v"])
            elif cmd == "rec":
                e.rec_on = bool(m["v"])
            elif cmd == "set_step":
                lp = tr.loop(m.get("loop"))
                if lp and isinstance(m.get("idx"), int) and 0 <= m["idx"] < STEPS:
                    lp.steps[m["idx"]] = min(1.0, max(0.0, float(m.get("vel", 0))))
                return False  # quiet: painting is optimistic on the client
            elif cmd == "set_pick":
                sec = next((s for s in tr.sections if s.id == m.get("section")), None)
                lid = m.get("loop")
                ok = lid is None or (tr.loop(lid) is not None
                                     and tr.loop(lid).ch == m.get("ch"))
                if sec is not None and tr.ch(m.get("ch")) is not None and ok:
                    sec.picks[m.get("ch")] = lid
            elif cmd == "del_section":
                if len(tr.sections) > 1:
                    tr.sections = [s for s in tr.sections if s.id != m.get("section")]
            elif cmd == "add_section":
                tr.add_section(m.get("clone"))
            elif cmd == "save_loop":
                lp = tr.loop(m.get("loop"))
                if lp is not None:
                    nl = tr.new_loop(lp.ch)
                    nl.steps = list(lp.steps)
                    nl.notes = [dict(n) for n in lp.notes]
            elif cmd == "set_note_len":
                lp = tr.loop(m.get("loop"))
                if (lp and isinstance(m.get("i"), int) and 0 <= m["i"] < len(lp.notes)
                        and isinstance(m.get("d"), int) and 1 <= m["d"] <= 16):
                    lp.notes[m["i"]]["d"] = m["d"]
            elif cmd == "del_note":
                lp = tr.loop(m.get("loop"))
                if lp and isinstance(m.get("i"), int) and 0 <= m["i"] < len(lp.notes):
                    lp.notes.pop(m["i"])
            elif cmd == "set_fx":
                c = tr.ch(m.get("ch"))
                if c is not None:
                    key, val = m.get("key"), m.get("value")
                    if key in ("start", "attack") and isinstance(val, (int, float)):
                        c.fx[key] = max(0.0, float(val))
                    elif key == "sc":
                        if val is None:
                            c.fx.pop("sc", None)
                        elif isinstance(val, dict):
                            c.fx["sc"] = {"depth": min(1.0, max(0.0,
                                             float(val.get("depth", 0.7))))}
                    elif key in ("eq", "delay", "reverb"):
                        if val is None:
                            c.fx.pop(key, None)
                        elif isinstance(val, dict):
                            c.fx[key] = val
                        elif isinstance(val, list) and key == "eq":
                            c.fx[key] = val
                    if key != "sc":
                        e.render_fx(c.id)
                    e.refresh_knobs()  # updates sc_set
            elif cmd == "fork_edit":
                sec = next((s for s in tr.sections if s.id == m.get("section")), None)
                c = tr.ch(m.get("ch"))
                if sec is not None and c is not None:
                    pick = sec.picks.get(c.id)
                    lp = tr.loop(pick)
                    if lp is None:
                        bank = tr.banks.get(c.id) or []
                        if bank:
                            sec.picks[c.id] = bank[0].id
                    else:
                        refs = sum(1 for s in tr.sections
                                   if s.picks.get(c.id) == lp.id)
                        if refs > 1:  # shared: give this section its own copy
                            nl = tr.new_loop(c.id)
                            nl.steps = list(lp.steps)
                            nl.notes = [dict(n) for n in lp.notes]
                            nl.bars = lp.bars
                            sec.picks[c.id] = nl.id
            elif cmd == "undo":
                if self.undo_stack:
                    self.redo_stack.append(self._snapshot())
                    self.apply_project(self.undo_stack.pop())
            elif cmd == "redo":
                if self.redo_stack:
                    self.undo_stack.append(self._snapshot())
                    self.apply_project(self.redo_stack.pop())
            elif cmd == "fill_bars":
                lp = tr.loop(m.get("loop"))
                bar = m.get("bar", 0)
                if lp and isinstance(bar, int) and 0 <= bar < (lp.bars or 8):
                    nb = lp.bars or 8
                    src = lp.steps[bar * 16:(bar + 1) * 16]
                    for b in range(nb):
                        lp.steps[b * 16:(b + 1) * 16] = list(src)
                    srcnotes = [ev for ev in lp.notes if (ev["s"] >> 4) == bar]
                    lp.notes = sorted(
                        [{**ev, "s": b * 16 + (ev["s"] % 16)}
                         for b in range(nb) for ev in srcnotes],
                        key=lambda x: x["s"])
            elif cmd == "dup_channel":
                c = tr.ch(m.get("ch"))
                if c is not None:
                    nc = tr.add_channel(c.name[:10] + " 2", c.kind)
                    nc.scale_root, nc.scale_name = c.scale_root, c.scale_name
                    tr.banks[nc.id] = []  # drop the auto-created empty loop
                    oldbank = tr.banks.get(c.id, [])
                    for lp0 in oldbank:
                        nl = tr.new_loop(nc.id, lp0.name)
                        nl.steps = list(lp0.steps)
                        nl.notes = [dict(n) for n in lp0.notes]
                        nl.bars = lp0.bars
                    e.kit_raw[nc.id] = e.kit_raw.get(c.id)
                    e.kit[nc.id] = e.kit.get(c.id)
                    e.sample_of[nc.id] = e.sample_of.get(c.id, "")
                    for sec in tr.sections:
                        pick = sec.picks.get(c.id)
                        if pick is not None:
                            idx = next((i for i, l in enumerate(oldbank)
                                        if l.id == pick), 0)
                            nbank = tr.banks.get(nc.id, [])
                            if nbank:
                                sec.picks[nc.id] = nbank[min(idx, len(nbank) - 1)].id
                    e.refresh_knobs()
            elif cmd == "dup_half":
                lp = tr.loop(m.get("loop"))
                if lp and lp.bars >= 2:
                    half = (lp.bars // 2) * 16
                    lp.steps[half:half * 2] = lp.steps[:half]
                    for ev in list(lp.notes):
                        if ev["s"] < half and ev["s"] + half < half * 2:
                            lp.notes.append({**ev, "s": ev["s"] + half})
                    lp.notes.sort(key=lambda x: x["s"])
            elif cmd == "set_scale":
                c = tr.ch(m.get("ch"))
                if c is not None and c.kind == "midi":
                    from .model import SCALES
                    if m.get("name") in SCALES:
                        c.scale_name = m["name"]
                    if isinstance(m.get("root"), int) and 0 <= m["root"] < 12:
                        c.scale_root = m["root"]
            elif cmd == "mute":
                c = m.get("ch")
                if tr.ch(c) is not None:
                    if m.get("v"):
                        e.muted.add(c)
                    else:
                        e.muted.discard(c)
            elif cmd == "solo":
                c = m.get("ch")
                if tr.ch(c) is not None:
                    if m.get("v"):
                        e.solo.add(c)
                    else:
                        e.solo.discard(c)
            elif cmd == "select":
                c = tr.ch(m.get("ch"))
                if c is not None and c.kind == "midi":
                    e.keys_target = c.id
                return False  # quiet: no broadcast, no dirty
            elif cmd == "set_pad":
                pad = m.get("pad")
                ch = m.get("ch")
                if isinstance(pad, int) and 0 <= pad < 8:
                    if ch is None:
                        e.pad_map[pad] = None
                    elif tr.ch(ch) is not None and tr.ch(ch).kind == "audio":
                        e.pad_map[pad] = ch
            elif cmd == "set_knob":
                kn = m.get("knob")
                val = m.get("ch")
                ok = val is None or (isinstance(val, int) and tr.ch(val) is not None)
                if isinstance(kn, int) and 0 <= kn < 8 and ok:
                    e.knob_map[kn] = val
                    e.knob_funcs = e.knob_map
            elif cmd == "set_bars":
                lp = tr.loop(m.get("loop"))
                if lp and m.get("bars") in (1, 2, 4, 8):
                    lp.bars = m["bars"]
            elif cmd == "clear_loop":
                lp = tr.loop(m.get("loop"))
                if lp:
                    lp.steps = [0.0] * STEPS
                    lp.notes = []
            elif cmd == "rename_loop":
                lp = tr.loop(m.get("loop"))
                if lp:
                    lp.name = str(m.get("name", ""))[:12] or lp.name
            elif cmd == "add_channel":
                ch = tr.add_channel(m.get("name", "NEW"), m.get("kind", "audio"))
                e.refresh_knobs()
            elif cmd == "move_channel":
                c = tr.ch(m.get("ch"))
                to = m.get("to")
                if c is not None and isinstance(to, int):
                    ids = [x.id for x in tr.channels]
                    frm = ids.index(c.id)
                    to = max(0, min(len(ids) - 1, to))
                    ids.insert(to, ids.pop(frm))
                    tr.channels = [tr.ch(i) for i in ids]
                    e.refresh_knobs()
            elif cmd == "rename_channel":
                tr.rename_channel(m.get("ch"), m.get("name"))
                e.refresh_knobs()
            elif cmd == "del_channel":
                tr.del_channel(m.get("ch"))
                e.active.pop(m.get("ch"), None)
                e.kit.pop(m.get("ch"), None)
                e.sample_of.pop(m.get("ch"), None)
                e.refresh_knobs()
            elif cmd == "set_kind":
                tr.set_kind(m.get("ch"), m.get("kind"))
                e.refresh_knobs()
            elif cmd == "set_synth":
                from . import synth as sy
                fn = {"kick": sy.kick, "clap": sy.clap, "hatc": sy.hatc,
                      "hato": sy.hato, "perc": sy.perc}.get(m.get("sound"))
                cid = m.get("ch")
                if fn and tr.ch(cid) is not None:
                    if tr.ch(cid).kind != "midi":
                        tr.set_kind(cid, "audio")
                    e.kit[cid] = sy.stereo(fn())
                    e.sample_of[cid] = f"synth · {m.get('sound')}"
                    e.trigger(cid, 0.9)
            elif cmd == "learn_pads":
                e.learn = "pads"
                e.learn_notes = []
            elif cmd == "learn_knobs":
                e.learn = "knobs"
                e.learn_notes = []
            elif cmd == "add_note":
                lp = tr.loop(m.get("loop"))
                if (lp is not None and tr.ch(lp.ch) is not None
                        and tr.ch(lp.ch).kind == "midi"
                        and isinstance(m.get("s"), int) and 0 <= m["s"] < STEPS
                        and isinstance(m.get("n"), int) and 12 <= m["n"] <= 96
                        and isinstance(m.get("d"), int) and 1 <= m["d"] <= 16):
                    lp.notes.append({"s": m["s"], "n": m["n"],
                                     "v": min(1.0, max(0.1, float(m.get("v", 0.9)))),
                                     "d": m["d"]})
                    lp.notes.sort(key=lambda ev: ev["s"])
            elif cmd == "set_gain":
                e.set_gain(m.get("ch"), m.get("v"))
            elif cmd == "clear_instr":
                cid = m.get("ch")
                if tr.ch(cid) is not None and tr.ch(cid).kind == "midi":
                    e.kit.pop(cid, None)
                    e.sample_of.pop(cid, None)
                    e._mono_cache.pop(cid, None)
            elif cmd == "save":
                self.save_project_file()
            elif cmd == "load":
                self.load_project_file()
            elif cmd == "refresh":
                pass
            elif cmd == "reset_house":
                from .model import apply_house
                apply_house(tr)
                e.active = {}
                e.refresh_knobs()
            elif cmd == "audition":
                cid = m.get("ch")
                if tr.ch(cid) is not None and tr.ch(cid).kind == "audio":
                    e.trigger(cid, 0.9)
            else:
                return False
        return True

    def _remember(self, key, val):
        from .midi_io import load_cfg, save_cfg
        cfg = load_cfg()
        cfg[key] = val
        save_cfg(cfg)

    # ---- project ----------------------------------------------------------
    def project_path(self):
        return os.path.join(self.samples_dir or ".", "project.json")

    def _snapshot(self):
        e = self.engine
        with e.lock:
            return {"track": self.track.to_json(),
                    "engine": {"bpm": e.bpm, "swing": e.swing, "master": e.master,
                               "bass_level": e.bass_level,
                               "ch_gain": {str(k): v for k, v in e.ch_gain.items()},
                               "sample_of": dict(e.sample_of),
                               "keys_target": e.keys_target,
                               "pad_map": list(e.pad_map),
                               "knob_map": list(e.knob_map),
                               "muted": sorted(e.muted),
                               "solo": sorted(e.solo)}}

    def save_project_file(self):
        with open(self.project_path(), "w") as f:
            json.dump(self._snapshot(), f)

    def load_project_file(self):
        path = self.project_path()
        if not os.path.isfile(path):
            return False
        with open(path) as f:
            data = json.load(f)
        return self.apply_project(data)

    def apply_project(self, data):
        from . import synth as sy
        from .kit import decode_one
        from .model import Channel, Loop, Section
        import itertools
        tr, e = self.track, self.engine
        with e.lock:
            td = data.get("track", {})
            tr.channels = []
            for c in td.get("channels", []):
                ch = Channel(c["id"], c["name"], c.get("kind", "audio"),
                             c.get("color", "perc"))
                ch.scale_root = int(c.get("scale_root", 0))
                ch.scale_name = c.get("scale_name", "minor")
                if isinstance(c.get("fx"), dict):
                    ch.fx = dict(c["fx"])
                tr.channels.append(ch)
            tr.banks = {}
            for cid, loops in td.get("banks", {}).items():
                cid = int(cid)
                tr.banks[cid] = []
                for l in loops:
                    lp = Loop(l["id"], cid, l["name"])
                    lp.bars = int(l.get("bars", 8))
                    lp.steps = [float(v) for v in l["steps"]]
                    lp.notes = [dict(n) for n in l.get("notes", [])]
                    tr.banks[cid].append(lp)
            tr.sections = [Section(s["id"], s["name"],
                                   {int(k): v for k, v in s["picks"].items()})
                           for s in td.get("sections", [])]
            ids = [c.id for c in tr.channels]
            ids += [lp.id for bank in tr.banks.values() for lp in bank]
            ids += [s.id for s in tr.sections]
            tr._id = itertools.count((max(ids) if ids else 0) + 1)
            ed = data.get("engine", {})
            e.set_bpm(ed.get("bpm", 127.0))
            e.set_swing(ed.get("swing", 58.0))
            e.set_master(ed.get("master", 0.85))
            e.set_bass_level(ed.get("bass_level", 0.9))
            e.ch_gain = {int(k): v for k, v in ed.get("ch_gain", {}).items()}
            e.sample_of = {}
            synth_fns = {"kick": sy.kick, "clap": sy.clap, "hatc": sy.hatc,
                         "hato": sy.hato, "perc": sy.perc}
            for c in tr.channels:
                if c.kind != "audio":
                    e.kit.pop(c.id, None)
                    continue
                so = ed.get("sample_of", {}).get(str(c.id), "")
                if so.startswith("synth · "):
                    fn = synth_fns.get(so.split("· ")[-1]) or sy.perc
                    e.kit[c.id] = sy.stereo(fn())
                    e.sample_of[c.id] = so
                elif so and any(i["path"] == so for i in self.catalog):
                    e.assign_sample(c.id, decode_one(os.path.join(self.samples_dir, so)))
                    e.sample_of[c.id] = so
                else:
                    e.assign_sample(c.id, sy.stereo(sy.perc()))
            e.active = {}
            pm = ed.get("pad_map") or []
            if any(c is not None for c in pm):  # else keep current/default map
                e.pad_map = [c if isinstance(c, int) else None
                             for c in (pm + [None] * 8)[:8]]
            km = ed.get("knob_map") or []
            if any(c is not None for c in km):
                e.knob_map = [(c if isinstance(c, int) else None)
                              for c in (km + [None] * 8)[:8]]
            e.muted = {c for c in ed.get("muted", []) if isinstance(c, int)}
            e.solo = {c for c in ed.get("solo", []) if isinstance(c, int)}
            e.refresh_knobs()
        return True

    # ---- broadcast -------------------------------------------------------
    async def broadcast(self):
        if not self.clients:
            return
        msg = json.dumps({"type": "state", **self.state()})
        for ws in list(self.clients):
            try:
                await ws.send_str(msg)
            except Exception:  # noqa: BLE001 - dead client
                self.clients.discard(ws)

    async def ticker(self):
        import time
        last_save = 0.0
        while True:
            await asyncio.sleep(0.066)
            now = time.monotonic()
            if self.dirty and now - last_save > 2.0:
                self.dirty = False
                last_save = now
                try:
                    self.save_project_file()
                except Exception as ex:  # noqa: BLE001
                    print(f"[project] auto-save failed: {ex}")
            if self.clients:
                msg = json.dumps({"type": "playhead", **self.engine.playhead()})
                for ws in list(self.clients):
                    try:
                        await ws.send_str(msg)
                    except Exception:  # noqa: BLE001
                        self.clients.discard(ws)

    async def run(self, port):
        runner = web.AppRunner(self.app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", port)
        await site.start()
        await asyncio.Event().wait()
