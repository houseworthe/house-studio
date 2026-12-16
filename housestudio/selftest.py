"""Offline engine verification: no audio device or MIDI needed.

Run: python -m housestudio.selftest
"""
import wave

import numpy as np

from . import synth
from .engine import Engine, SR
from .model import default_track, STEPS


def run():
    tr = default_track()
    kit = {c.id: synth.stereo(getattr(synth, c.name.lower())())
           for c in tr.audio_chs()}
    eng = Engine(kit, synth.bass(), tr)

    # -- render one section + 1s ------------------------------------------
    eng.play(True)
    n = int(STEPS * eng.step_len()) + SR
    blocks = [eng.mix(512) for _ in range(n // 512 + 2)]
    audio = np.concatenate(blocks)
    peak = float(np.abs(audio).max())
    assert np.isfinite(audio).all(), "NaN in output"
    assert 0.2 < peak <= 1.0, f"peak out of range: {peak}"
    assert 0 <= eng.ui_step < STEPS
    fired = eng.step_abs
    assert fired >= STEPS, f"clock did not advance: {fired}"

    # -- quantized swap: pick change must land on the next bar line --------
    perc = tr.ch_by_name("PERC")
    perc_lp = tr.banks[perc.id][0]
    with eng.lock:
        tr.sections[0].picks[perc.id] = perc_lp.id
        assert eng.active.get(perc.id) is None, "swap applied instantly?"
        while eng.step_abs % 16 != 15:
            eng.mix(512)
        assert eng.active.get(perc.id) is None, "swap applied before bar line"
        while eng.step_abs % 16 != 1:  # bar-line step has just fired
            eng.mix(512)
        assert eng.active.get(perc.id) is perc_lp, "swap not applied at bar line"

    # -- bass live + release ------------------------------------------------
    eng.bass_note_on(36, 0.9)
    assert 36 in eng.held
    loud = np.concatenate([eng.mix(1024) for _ in range(40)])
    assert float(np.abs(loud).max()) > 0.2, "bass silent"
    eng.bass_note_off(36)
    assert 36 not in eng.held
    tail = np.concatenate([eng.mix(1024) for _ in range(16)])
    assert float(np.abs(tail).max()) < float(np.abs(loud).max()), "no release"

    # -- bass capture --------------------------------------------------------
    eng.rec_on = True
    blp = tr.banks[eng.midi_ch()][0]
    blp.notes.clear()
    eng.active[eng.midi_ch()] = blp
    eng.bass_note_on(48, 0.8)
    eng.bass_note_off(48)
    assert len(blp.notes) == 1 and blp.notes[0]["n"] == 48 and blp.notes[0]["d"] >= 1, \
        f"capture failed: {blp.notes}"

    # -- drum capture --------------------------------------------------------
    hatc = tr.ch_by_name("HATC")
    hlp = tr.banks[hatc.id][0]
    before = sum(1 for v in hlp.steps if v > 0)
    eng.capture_drum(hatc.id, 0.7)
    assert sum(1 for v in hlp.steps if v > 0) == before + 1, "pad hit not captured"
    eng.rec_on = False

    # -- dynamic channels ----------------------------------------------------
    ch = tr.add_channel("RIDE", "audio")
    eng.refresh_knobs()
    eng.kit[ch.id] = synth.stereo(synth.hato())
    lp = tr.banks[ch.id][0]
    lp.steps[0] = 1.0
    tr.sections[0].picks[ch.id] = lp.id
    with eng.lock:
        while eng.step_abs % 16 != 1:
            eng.mix(512)
        assert eng.active.get(ch.id) is lp, "new channel not playing"
    tr.rename_channel(ch.id, "RD 2")
    assert tr.ch_by_name("RD 2") is ch
    tr.del_channel(ch.id)
    assert tr.ch(ch.id) is None and ch.id not in tr.banks
    assert ch.id not in tr.sections[0].picks

    with wave.open("/tmp/housestudio_selftest.wav", "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())

    print(f"SELFTEST PASS  peak={peak:.2f}  steps_fired={fired}  "
          f"bass_note={blp.notes[0]}  wav=/tmp/housestudio_selftest.wav")


if __name__ == "__main__":
    run()
