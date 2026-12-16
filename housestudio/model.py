"""Track model: user-defined channels (audio | midi), loop banks, sections."""
import itertools

STEPS = 128  # 8 bars x 16 sixteenths
SCALES = {"minor": (0, 2, 3, 5, 7, 8, 10),
          "dorian": (0, 2, 3, 5, 7, 9, 10),
          "pentatonic": (0, 3, 5, 7, 10),
          "blues": (0, 3, 5, 6, 7, 10),
          "major": (0, 2, 4, 5, 7, 9, 11)}
PALETTE = ["kick", "clap", "hatc", "hato", "perc", "bass",
           "extra1", "extra2", "extra3", "extra4"]


class Channel:
    def __init__(self, cid, name, kind, color):
        self.id = cid
        self.name = name
        self.kind = kind      # "audio" (plays a sample) | "midi" (keys/synth)
        self.color = color    # palette key -> CSS var
        self.scale_root = 0   # 0=C .. 11=B (midi channels)
        self.scale_name = "minor"
        self.fx = {}          # {"start":s,"attack":s,"eq":[...],"delay":{...},
                              #  "reverb":{...},"sc":{"depth":0..1}}

    def to_json(self):
        return {"id": self.id, "name": self.name, "kind": self.kind,
                "color": self.color, "scale_root": self.scale_root,
                "scale_name": self.scale_name, "fx": dict(self.fx)}


class Loop:
    def __init__(self, lid, ch, name):
        self.id = lid
        self.ch = ch          # channel id
        self.name = name
        self.steps = [0.0] * STEPS
        self.notes = []  # midi: {"s": step, "n": midi, "v": vel, "d": dur steps}
        self.bars = 8    # active loop length (1/2/4/8); steps beyond wrap ignored

    def to_json(self):
        return {"id": self.id, "ch": self.ch, "name": self.name, "bars": self.bars,
                "steps": [round(v, 2) for v in self.steps], "notes": self.notes}


class Section:
    def __init__(self, sid, name, picks):
        self.id = sid
        self.name = name
        self.picks = picks  # {channel_id: loop_id | None}

    def to_json(self):
        return {"id": self.id, "name": self.name, "picks": self.picks}


class Track:
    def __init__(self):
        self._id = itertools.count(1)
        self.channels = []
        self.banks = {}      # {channel_id: [Loop]}
        self.sections = []

    # ---- channels ---------------------------------------------------------
    def ch(self, cid):
        return next((c for c in self.channels if c.id == cid), None)

    def ch_by_name(self, name):
        return next((c for c in self.channels if c.name == name), None)

    def audio_chs(self):
        return [c for c in self.channels if c.kind == "audio"]

    def midi_chs(self):
        return [c for c in self.channels if c.kind == "midi"]

    def add_channel(self, name="NEW", kind="audio"):
        cid = next(self._id)
        color = PALETTE[len(self.channels) % len(PALETTE)]
        ch = Channel(cid, name[:12] or "NEW", kind, color)
        self.channels.append(ch)
        self.banks[cid] = []
        self.new_loop(cid)
        return ch

    def rename_channel(self, cid, name):
        ch = self.ch(cid)
        if ch:
            ch.name = str(name).strip()[:12] or ch.name

    def set_kind(self, cid, kind):
        ch = self.ch(cid)
        if ch and kind in ("audio", "midi"):
            ch.kind = kind

    def del_channel(self, cid):
        if len(self.channels) <= 1:
            return
        self.channels = [c for c in self.channels if c.id != cid]
        self.banks.pop(cid, None)
        for sec in self.sections:
            sec.picks.pop(cid, None)

    # ---- loops ------------------------------------------------------------
    def new_loop(self, cid, name=None):
        bank = self.banks.setdefault(cid, [])
        name = name or chr(ord("A") + len(bank))
        lp = Loop(next(self._id), cid, name)
        bank.append(lp)
        return lp

    def loop(self, lid):
        if lid is None:
            return None
        for bank in self.banks.values():
            for lp in bank:
                if lp.id == lid:
                    return lp
        return None

    # ---- sections ----------------------------------------------------------
    def add_section(self, clone=None):
        if clone is not None:
            src = next((s for s in self.sections if s.id == clone), None)
        else:
            src = self.sections[-1] if self.sections else None
        picks = dict(src.picks) if src else {c.id: None for c in self.channels}
        sec = Section(next(self._id), f"S{len(self.sections) + 1}", picks)
        self.sections.append(sec)
        return sec

    def to_json(self):
        return {
            "channels": [c.to_json() for c in self.channels],
            "sections": [s.to_json() for s in self.sections],
            "banks": {str(cid): [lp.to_json() for lp in self.banks[cid]]
                      for cid in self.banks},
        }


def default_track():
    """Bare start: one four-on-the-floor kick loop, everything else empty."""
    tr = Track()
    for name in ("KICK", "CLAP", "HATC", "HATO", "PERC"):
        tr.add_channel(name, "audio")
    tr.add_channel("BASS", "midi")
    kick = tr.banks[tr.ch_by_name("KICK").id][0]
    kick.steps = [1.0 if (i % 16) % 4 == 0 else 0.0 for i in range(STEPS)]
    sec = tr.add_section()
    sec.picks[tr.ch_by_name("KICK").id] = kick.id
    return tr


def apply_house(tr):
    """Classic house base groove, rebuilt in place."""
    tr.channels = []
    tr.banks = {}
    tr.sections = []
    for name in ("KICK", "CLAP", "HATC", "HATO", "PERC"):
        tr.add_channel(name, "audio")
    tr.add_channel("BASS", "midi")

    def groove(name, pred, vel):
        ch = tr.ch_by_name(name)
        lp = tr.banks[ch.id][0]
        lp.steps = [vel if pred(i % 16) else 0.0 for i in range(STEPS)]
        return lp

    kick = groove("KICK", lambda b: b % 4 == 0, 1.0)
    clap = groove("CLAP", lambda b: b in (4, 12), 0.95)
    hatc = groove("HATC", lambda b: b % 4 == 2, 0.7)
    groove("PERC", lambda b: b in (3, 11), 0.5)
    sec = tr.add_section()
    sec.picks[tr.ch_by_name("KICK").id] = kick.id
    sec.picks[tr.ch_by_name("CLAP").id] = clap.id
    sec.picks[tr.ch_by_name("HATC").id] = hatc.id
