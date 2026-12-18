"""MIDI: MPK pads bank A -> audio channels, bank B -> bass stabs, keys -> synth."""
import json
import os

import rtmidi

CFG_PATH = os.path.expanduser("~/.housestudio.json")
DEFAULT_KNOB_CCS = [74, 71, 91, 73, 72, 5, 84, 7]  # MPK mini 3 factory K1..K8
PENTA = [0, 3, 5, 7, 10, 12, 15, 17]               # C minor pentatonic from C2
BANK_B_ROOT = 36                                   # C2


def load_cfg():
    try:
        with open(CFG_PATH) as f:
            return json.load(f)
    except Exception:  # noqa: BLE001 - fresh config
        return {}


def save_cfg(cfg):
    with open(CFG_PATH, "w") as f:
        json.dump(cfg, f)


class Midi:
    def __init__(self, engine, log=print):
        self.engine = engine
        self.log = log
        self.cfg = load_cfg()
        e = engine
        e.pad_notes = self.cfg.get("pad_notes", [])
        e.pad_notes_b = self.cfg.get("pad_notes_b", [])
        e.knob_ccs = self.cfg.get("knob_ccs", DEFAULT_KNOB_CCS)
        e.bpm = self.cfg.get("bpm", 127.0)
        e.swing = self.cfg.get("swing", 58.0)
        if not e.pad_notes:
            e.learn = "pads"
            e.learn_notes = []
        self.midiin = None
        try:
            mi = rtmidi.MidiIn()
            port = next((i for i, n in enumerate(mi.get_ports())
                         if "mpk" in n.lower()), None)
            if port is None and mi.get_ports():
                port = 0
            if port is None:
                self.log("[midi] no MIDI input ports found")
                return
            mi.open_port(port)
            mi.set_callback(self._cb)
            self.midiin = mi
            self.log(f"[midi] listening on: {mi.get_ports()[port]}")
        except Exception as e:  # noqa: BLE001 - run without MIDI if it fails
            self.log(f"[midi] init failed: {e}")
            self.midiin = None

    def _save(self):
        self.cfg.update({"pad_notes": self.engine.pad_notes,
                         "pad_notes_b": self.engine.pad_notes_b,
                         "knob_ccs": self.engine.knob_ccs})
        save_cfg(self.cfg)

    def _cb(self, event, _data):
        msg = event[0]
        if len(msg) < 3:
            return
        status, d1, d2 = msg[0], msg[1], msg[2]
        kind = status & 0xF0
        e = self.engine
        if kind == 0x90 and d2 > 0:
            vel = d2 / 127.0
            if e.learn in ("pads", "padsB"):
                if d1 not in e.learn_notes:
                    e.learn_notes.append(d1)
                    if len(e.learn_notes) >= 8:
                        if e.learn == "pads":
                            e.pad_notes = e.learn_notes[:]
                            e.learn = "padsB"
                        else:
                            e.pad_notes_b = e.learn_notes[:]
                            e.learn = None
                        e.learn_notes = []
                        self._save()
                        self.log(f"[midi] pads: A={e.pad_notes} B={e.pad_notes_b}")
                return
            if d1 in e.pad_notes:
                idx = e.pad_notes.index(d1)
                cid = e.pad_map[idx] if idx < len(e.pad_map) else None
                if cid is not None:
                    if e.pad_mute_mode:
                        e.toggle_mute(cid)
                    else:
                        e.trigger(cid, vel)
                        e.flash_pad(cid)
                        e.capture_drum(cid, vel)
                return
            if d1 in e.pad_notes_b:
                idx = e.pad_notes_b.index(d1)
                e.bass_one_shot(BANK_B_ROOT + PENTA[idx], vel)
                return
            e.bass_note_on(d1, vel)
        elif kind == 0x80 or (kind == 0x90 and d2 == 0):
            e.bass_note_off(d1)
        elif kind == 0xB0:
            if e.learn == "knobs":
                if d1 not in e.learn_notes:
                    e.learn_notes.append(d1)
                    if len(e.learn_notes) >= 8:
                        e.knob_ccs = e.learn_notes[:]
                        e.learn = None
                        e.learn_notes = []
                        self._save()
                        self.log(f"[midi] knobs: {e.knob_ccs}")
                return
            if d1 in e.knob_ccs:
                i = e.knob_ccs.index(d1)
                fn = e.knob_funcs[i] if i < len(e.knob_funcs) else None
                if fn is not None:
                    self._apply(fn, d2 / 127.0)

    def _apply(self, fn, val):
        self.engine.set_gain(fn, 0.05 + val * 0.95)  # fn is a channel id

    def close(self):
        if self.midiin:
            self.midiin.close_port()
