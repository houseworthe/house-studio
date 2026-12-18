"""Audio engine: voices, swing clock, 8-bar sections, synth, live input."""
import threading
import time

import numpy as np

from .model import STEPS

SR = 48000
FADE = int(0.025 * SR)
MAX_VOICES = 48
BASS_F0 = 65.41  # C2


class Voice:
    __slots__ = ("buf", "pos", "gain", "delay", "rel_from", "cid", "rate")

    def __init__(self, buf, gain, delay=0, rel_from=None, cid=None, rate=1.0):
        self.buf = buf
        self.pos = 0.0
        self.rate = float(rate)
        self.gain = gain
        self.delay = delay
        self.rel_from = rel_from
        self.cid = cid


class Engine:
    def __init__(self, kit, bass_base, track):
        self.kit = kit                  # {channel_id: stereo float32 (n,2)}
        self.bass_base = bass_base      # mono float32 at BASS_F0
        self.track = track
        self.lock = threading.RLock()
        self.voices = []
        self.bass_voices = {}           # midi -> Voice
        self.ch_gain = {c.id: 0.9 for c in track.channels}
        self.knob_ccs = []              # filled by midi_io / learn
        self.pad_map = []               # [channel_id|None] * 8
        self.knob_map = ["swing", "master", "bass", None, None, None, None, None]
        self.knob_funcs = self.knob_map
        self.keys_target = None          # selected midi channel (keys play this)
        self.muted = set()               # muted channel ids
        self.solo = set()                # soloed channel ids (empty = all audible)
        self.kit_raw = {}                # unprocessed base buffers {cid: (n,2)}
        self.loop_bpm = {}                # {channel_id: source BPM of its loop sample}
        self._sc_src = None              # kick channel id (duck source)
        self._sc_set = {}                # {cid: depth} sidechained channels
        self._sc_hit = -1e9              # clock position (samples) of last kick hit
        self.refresh_knobs()
        self.playing = False
        self.clock = 0.0
        self.step_abs = 0
        self.next_step_sample = 0.0
        self.bpm = 127.0
        self.swing = 58.0
        self.master = 0.85
        self.bass_level = 0.9
        self.peak = 0.0
        self.ui_step = -1
        self.ui_section = 0
        self.active = {}                # {channel_id: Loop} refreshed at bar lines
        self.rec_on = False
        self.pad_mute_mode = False      # pads toggle track on/off instead of one-shots
        self.live_rec = False           # arrangement capture: mutes write sections
        self._live_shadow = {}          # (section_id, cid) -> loop id cleared by live mute
        self._last_pick = {}            # cid -> most recently used loop id
        self._rec_open = {}
        self.learn = None               # None | "pads" | "padsB" | "knobs"
        self.learn_notes = []
        self.pad_notes = []
        self.pad_notes_b = []
        self.rev = 0
        self.sample_of = {}             # {channel_id: rel path | "synth · x" | ""}
        self.held = set()               # midi notes currently down (keys)
        self.pad_flash = {}             # {channel_id: monotonic ts}
        self._last_midi_ch = None        # cache
        self._mono_cache = {}            # {cid: (buf_identity, mono float32)}

    # ---- channels ---------------------------------------------------------
    def refresh_knobs(self):
        with self.lock:
            auds = [c.id for c in self.track.audio_chs()]
            if len(self.pad_map) != 8:
                self.pad_map = (self.pad_map + [None] * 8)[:8]
            self.pad_map = [cid if cid in auds else None for cid in self.pad_map]
            used = {cid for cid in self.pad_map if cid is not None}
            pool = [cid for cid in auds if cid not in used]
            for i in range(8):
                if self.pad_map[i] is None and pool:
                    self.pad_map[i] = pool.pop(0)
            self.knob_map = [fn if (fn is not None and self.track.ch(fn))
                             else None for fn in self.knob_map]
            usedk = {fn for fn in self.knob_map if fn is not None}
            poolk = [c.id for c in self.track.channels if c.id not in usedk]
            for i in range(8):
                if self.knob_map[i] is None and poolk:
                    self.knob_map[i] = poolk.pop(0)
            self.knob_funcs = self.knob_map
            self._sc_src = next(
                (c.id for c in self.track.audio_chs()
                 if "kick" in c.name.lower()),
                (self.track.audio_chs()[0].id if self.track.audio_chs() else None))
            self._sc_set = {c.id: float(c.fx.get("sc", {}).get("depth", 0.7))
                            for c in self.track.channels if c.fx.get("sc")}
            self.muted = {c for c in self.muted if self.track.ch(c)}
            self.solo = {c for c in self.solo if self.track.ch(c)}
            kt = self.track.ch(self.keys_target)
            if kt is None or kt.kind != "midi":
                self.keys_target = None
            self._last_midi_ch = None
            for c in self.track.channels:
                self.ch_gain.setdefault(c.id, 0.9)
            dead = [cid for cid in self.ch_gain if not self.track.ch(cid)]
            for cid in dead:
                del self.ch_gain[cid]

    def midi_ch(self):
        kt = self.track.ch(self.keys_target)
        if kt is not None and kt.kind == "midi":
            return kt.id
        if self._last_midi_ch is None or not self.track.ch(self._last_midi_ch):
            m = self.track.midi_chs()
            self._last_midi_ch = m[0].id if m else None
        ch = self.track.ch(self._last_midi_ch)
        return self._last_midi_ch if (ch is not None and ch.kind == "midi") else None

    # ---- transport ---------------------------------------------------------
    def play(self, on=True):
        with self.lock:
            self.playing = on
            if on:
                self.clock = 0.0
                self.step_abs = 0
                self.next_step_sample = 0.0
                self.active = {}

    def stop(self):
        self.play(False)

    def step_len(self):
        return 60.0 / self.bpm / 4.0 * SR

    def _step_time(self, g):
        d = self.step_len()
        pair = 2.0 * d
        return (g // 2) * pair + (pair * self.swing / 100.0 if g % 2 else 0.0)

    def set_bpm(self, v):
        with self.lock:
            self.bpm = min(200.0, max(60.0, float(v)))

    def set_swing(self, v):
        with self.lock:
            self.swing = min(75.0, max(50.0, float(v)))

    def set_master(self, v):
        with self.lock:
            self.master = min(1.0, max(0.0, float(v)))

    def set_bass_level(self, v):
        with self.lock:
            self.bass_level = min(1.0, max(0.0, float(v)))

    def set_gain(self, cid, v):
        with self.lock:
            if cid in self.ch_gain:
                self.ch_gain[cid] = min(1.0, max(0.0, float(v)))

    # ---- fx ---------------------------------------------------------------
    def assign_sample(self, cid, buf):
        """Set a channel's base sample and apply its fx chain."""
        with self.lock:
            self.kit_raw[cid] = buf
            self.render_fx(cid)

    def render_fx(self, cid):
        """Rebuild a channel's playback buffer from its raw sample + fx params."""
        ch = self.track.ch(cid)
        base = self.kit_raw.get(cid)
        if ch is None or base is None:
            return
        buf = base
        fx = ch.fx
        try:
            from . import fx as fxmod
            if "start" in fx or "attack" in fx:
                buf = fxmod.shape(buf, SR, fx.get("start", 0.0),
                                  fx.get("attack", 0.0))
            if fx.get("eq"):
                eqp = fx["eq"]
                if isinstance(eqp, dict):
                    bands = []
                    if eqp.get("hp"):
                        bands.append({"type": "hp", "freq": float(eqp["hp"]),
                                      "gain": 0.0, "q": 0.7071})
                    for k in ("bell", "b1", "b2", "b3"):
                        b = eqp.get(k)
                        if b:
                            bands.append({"type": "bell",
                                          "freq": float(b.get("freq", 800)),
                                          "gain": float(b.get("gain", 0)),
                                          "q": float(b.get("q", 1.0))})
                    if bands:
                        buf = fxmod.eq(buf, SR, bands)
                else:
                    buf = fxmod.eq(buf, SR, eqp)
            if fx.get("delay"):
                d = fx["delay"]
                buf = fxmod.delay(buf, SR, self.bpm, d.get("div", "1/8"),
                                  d.get("fb", 0.35), d.get("mix", 0.3))
            if fx.get("reverb"):
                r = fx["reverb"]
                buf = fxmod.reverb(buf, SR, r.get("size", 1.5), r.get("mix", 0.25))
        except ImportError:
            pass  # fx module not present yet: play raw
        with self.lock:  # atomic swap: live voices keep the old buffer
            self.kit[cid] = buf

    # ---- triggering ------------------------------------------------------
    def _audible(self, cid):
        if cid in self.muted:
            return False
        if self.solo and cid not in self.solo:
            return False
        return True

    def trigger(self, cid, vel, delay=0):
        buf = self.kit.get(cid)
        if buf is None or len(self.voices) >= MAX_VOICES or not self._audible(cid):
            return
        rate = 1.0
        lb = self.loop_bpm.get(cid)
        if lb and lb > 20:
            rate = self.bpm / float(lb)
        self.voices.append(
            Voice(buf, min(1.0, float(vel)) * self.ch_gain.get(cid, 0.9), delay,
                  cid=cid, rate=rate))
        if cid == self._sc_src:
            self._sc_hit = self.clock

    def flash_pad(self, cid):
        self.pad_flash[cid] = time.monotonic()

    def _instr_mono(self, cid):
        """Instrument waveform for a midi channel: its assigned sample, else bass."""
        ch = self.track.ch(cid)
        buf = self.kit.get(cid) if (ch is not None and ch.kind == "midi") else None
        if buf is None:
            return self.bass_base, 36  # synth bass rooted at C2
        ident, mono = self._mono_cache.get(cid, (None, None))
        if ident != id(buf):
            mono = np.ascontiguousarray(buf.mean(axis=1), dtype=np.float32)
            self._mono_cache[cid] = (id(buf), mono)
        return mono, 60  # samples rooted at middle C

    def _instr_buf(self, cid, midi, dur_samples=None):
        base, root = self._instr_mono(cid)
        f = 440.0 * 2.0 ** ((midi - 69) / 12.0)
        f0 = 440.0 * 2.0 ** ((root - 69) / 12.0)
        rate = f / f0
        n = int(len(base) / rate)
        idx = np.arange(n) * rate
        mono = np.interp(idx, np.arange(len(base)), base)
        if dur_samples is not None:
            mono = mono[:int(dur_samples)]
        return np.ascontiguousarray(
            np.stack([mono, mono], axis=1).astype(np.float32))

    def bass_note_on(self, midi, vel):
        with self.lock:
            self.held.add(midi)
            old = self.bass_voices.pop(midi, None)
            if old is not None:
                old.rel_from = old.pos
            mc = self.midi_ch()
            if mc is None or self._audible(mc):
                v = Voice(self._instr_buf(mc, midi),
                          min(1.0, float(vel)) * self.bass_level
                          * self.ch_gain.get(mc, 0.9), cid=mc)
                self.bass_voices[midi] = v
                self.voices.append(v)
            if self.rec_on and self.playing:
                self._capture_on(midi, vel)

    def bass_note_off(self, midi):
        with self.lock:
            self.held.discard(midi)
            v = self.bass_voices.pop(midi, None)
            if v is not None:
                v.rel_from = v.pos
            if self.rec_on and self.playing:
                self._capture_off(midi)

    def bass_one_shot(self, midi, vel, dur_steps=2):
        if len(self.voices) >= MAX_VOICES:
            return
        dur = int(dur_steps * self.step_len())
        buf = self._instr_buf(self.midi_ch(), midi, dur)
        self.voices.append(Voice(
            buf, min(1.0, float(vel)) * self.bass_level
            * self.ch_gain.get(self.midi_ch(), 0.9),
            rel_from=max(FADE, dur - FADE)))

    def _capture_on(self, midi, vel):
        lp = self.active.get(self.midi_ch())
        if lp is None:
            return
        lp0 = self.active.get(self.midi_ch())
        span = max(16, getattr(lp0, "bars", 8) * 16) if lp0 else STEPS
        s = int(round(self.clock / self.step_len())) % span
        from .model import SCALES
        ch0 = self.track.ch(self.midi_ch())
        pcs = ({(p + ch0.scale_root) % 12 for p in SCALES[ch0.scale_name]}
               if ch0 is not None and ch0.scale_name in SCALES else None)
        snapped = None if pcs is None else midi
        if pcs is not None:
            for dd in range(7):
                for cand in ((midi,) if dd == 0 else (midi + dd, midi - dd)):
                    if 12 <= cand <= 108 and cand % 12 in pcs:
                        snapped = cand
                        break
                if snapped is not None:
                    break
            midi = snapped
        ev = {"s": s, "n": midi, "v": round(min(1.0, float(vel)), 2), "d": 1}
        lp.notes.append(ev)
        self.rev += 1
        self._rec_open[midi] = ev

    def capture_drum(self, cid, vel):
        """Record a live pad hit into the channel's playing loop (quantized)."""
        if not (self.rec_on and self.playing):
            return
        ch = self.track.ch(cid)
        if ch is None or ch.kind != "audio":
            return
        s0 = int(round(self.clock / self.step_len()))
        lp = self.active.get(cid)
        if lp is None:
            lp = self.track.banks.get(cid) or []
            lp = lp[0] if lp else None
            if lp is None:
                return
            secs = self.track.sections
            if secs:
                secs[(self.step_abs // STEPS) % len(secs)].picks[cid] = lp.id
            self.active[cid] = lp
        span = max(16, getattr(lp, "bars", 8) * 16)
        lp.steps[s0 % span] = round(min(1.0, float(vel)), 2)
        self.rev += 1

    def _capture_off(self, midi):
        ev = self._rec_open.pop(midi, None)
        if ev is None:
            return
        now = int(round(self.clock / self.step_len())) % STEPS
        span = now - ev["s"]
        if span <= 0:
            span += STEPS
        ev["d"] = max(1, min(span, 16))
        self.rev += 1

    def toggle_mute(self, cid):
        """Pad-style mute flip. In live_rec, writes into the playing section."""
        if cid in self.muted:
            self.muted.discard(cid)
            if self.live_rec and self.track.ch(cid) is not None:
                sec = self.track.sections[min(self.ui_section,
                                              len(self.track.sections) - 1)]
                lid = self._live_shadow.pop((sec.id, cid),
                                            self._last_pick.get(cid))
                sec.picks[cid] = lid
        else:
            self.muted.add(cid)
            if self.live_rec and self.track.ch(cid) is not None:
                sec = self.track.sections[min(self.ui_section,
                                              len(self.track.sections) - 1)]
                if sec.picks.get(cid) is not None:
                    self._live_shadow[(sec.id, cid)] = sec.picks[cid]
                sec.picks[cid] = None
        self.flash_pad(cid)

    # ---- sequencer -------------------------------------------------------
    def _fire_step(self, g, offset):
        sis = g % STEPS
        if sis % 16 == 0:  # bar line: refresh picks (quantized swaps land here)
            secs = self.track.sections
            si = (g // STEPS) % len(secs)
            if self.live_rec and g > 0 and si == 0:
                # arrangement capture: past the end, grow instead of cycling,
                # carrying the current mute state into the new section
                sec = self.track.add_section()
                for c in self.track.channels:
                    if not self._audible(c.id):
                        sec.picks[c.id] = None
                secs = self.track.sections
                si = len(secs) - 1
            else:
                sec = secs[si]
            self.ui_section = si
            self.active = {c.id: self.track.loop(sec.picks.get(c.id))
                           for c in self.track.channels}
            for cid, lid in sec.picks.items():
                if lid is not None:
                    self._last_pick[cid] = lid
        d = self.step_len()
        for ch in self.track.channels:
            lp = self.active.get(ch.id)
            if lp is None:
                continue
            if not self._audible(ch.id):
                continue
            sis_l = sis % max(16, getattr(lp, "bars", 8) * 16)
            if ch.kind == "audio":
                v = lp.steps[sis_l]
                if v > 0:
                    self.trigger(ch.id, v, offset)
            else:
                for ev in lp.notes:
                    if ev["s"] == sis_l:
                        dur = int(ev["d"] * d)
                        buf = self._instr_buf(ch.id, ev["n"], dur)
                        self.voices.append(Voice(
                            buf, min(1.0, ev["v"]) * self.bass_level
                            * self.ch_gain.get(ch.id, 0.9), offset,
                            rel_from=max(FADE, dur - FADE), cid=ch.id))
        self.ui_step = sis

    # ---- audio -----------------------------------------------------------
    def mix(self, frames):
        out = np.zeros((frames, 2), dtype=np.float32)
        with self.lock:
            if self.playing:
                end = self.clock + frames
                while self.next_step_sample < end:
                    off = int(round(self.next_step_sample - self.clock))
                    self._fire_step(self.step_abs, min(max(off, 0), frames - 1))
                    self.step_abs += 1
                    self.next_step_sample = self._step_time(self.step_abs)
                self.clock = end
            keep = []
            for v in self.voices:
                if v.delay >= frames:
                    v.delay -= frames
                    keep.append(v)
                    continue
                start = v.delay
                v.delay = 0
                n = frames - start
                g = v.gain
                if v.cid is not None and v.cid in self._sc_set:
                    t = (self.clock - self._sc_hit) / SR
                    if 0.0 <= t < 0.3:  # fast attack, ~90ms exponential release
                        env = min(t / 0.003, 1.0) * float(np.exp(-t / 0.09))
                        g *= 1.0 - self._sc_set[v.cid] * env
                if v.rate == 1.0:
                    chunk = v.buf[int(v.pos):int(v.pos) + n]
                    if len(chunk):
                        if v.rel_from is not None:
                            idx = np.arange(int(v.pos), int(v.pos) + len(chunk))
                            amp = np.clip((v.rel_from + FADE - idx) / FADE,
                                          0.0, 1.0)
                            out[start:start + len(chunk)] += chunk * (g * amp)[:, None]
                        else:
                            out[start:start + len(chunk)] += chunk * g
                        v.pos += len(chunk)
                else:
                    # tempo-matched loop playback: linear-interpolated resample
                    idx = v.pos + v.rate * np.arange(n, dtype=np.float64)
                    i0 = idx.astype(np.int64)
                    live = i0 < (len(v.buf) - 1)
                    if live.any():
                        i0l = i0[live]
                        frac = (idx[live] - i0l)[:, None]
                        seg = (v.buf[i0l] * (1.0 - frac)
                               + v.buf[i0l + 1] * frac).astype(np.float32)
                        if v.rel_from is not None:
                            amp = np.clip((v.rel_from + FADE - i0l) / FADE,
                                          0.0, 1.0)
                            out[start:start + n][live] = (
                                out[start:start + n][live]
                                + seg * (g * amp)[:, None])
                        else:
                            out[start:start + n][live] = (
                                out[start:start + n][live] + seg * g)
                    v.pos = float(idx[-1]) + v.rate
                if v.pos < len(v.buf):
                    keep.append(v)
            self.voices = keep
        out = np.tanh(out * (1.2 * self.master))
        self.peak = max(self.peak * 0.82, float(np.max(np.abs(out), initial=0.0)))
        return out

    def playhead(self):
        now = time.monotonic()
        return {
            "playing": self.playing,
            "rev": self.rev,
            "step": self.ui_step,
            "section": self.ui_section,
            "bar": (self.ui_step // 16) if self.ui_step >= 0 else -1,
            "peak": round(self.peak, 3),
            "rec": self.rec_on,
            "learn": self.learn,
            "learn_n": len(self.learn_notes),
            "held": sorted(self.held),
            "flash": [cid for cid, ts in self.pad_flash.items() if now - ts < 0.15],
            "params": {"bpm": self.bpm, "swing": self.swing,
                       "master": self.master, "bass_level": self.bass_level,
                       "ch_gain": dict(self.ch_gain)},
        }
