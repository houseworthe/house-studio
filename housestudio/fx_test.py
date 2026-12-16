"""Offline tests for housestudio.fx.

Run with:  .venv/bin/python -m housestudio.fx_test
numpy + stdlib only. Prints one PASS line per test and exits 0 on success.
"""

import numpy as np

from housestudio import fx

SR = 48000


def _stereo(mono):
    x = np.asarray(mono, dtype=np.float32)
    return np.stack([x, x], axis=1)


def _tone_energy(x, sr, freq):
    """Energy of a sinusoid at ``freq`` in a 1-D signal (DFT bin).

    Callers pass segments holding an integer number of cycles so the bin is
    leakage-free.
    """
    n = x.shape[0]
    t = np.arange(n, dtype=np.float64) / sr
    z = np.dot(x.astype(np.float64), np.exp(-2j * np.pi * freq * t))
    return 2.0 * (np.abs(z) ** 2) / n


def _sine(freq, seconds=1.0, amp=0.3):
    n = int(round(seconds * SR))
    t = np.arange(n, dtype=np.float64) / SR
    return _stereo(amp * np.sin(2.0 * np.pi * freq * t))


def _steady(x):
    """Skip the first 0.1 s so biquad transients die out; keeps integer bins."""
    skip = SR // 10
    n = x.shape[0] - skip
    # round down to a whole number of 100 Hz cycles (=> also whole at 1 kHz+)
    n -= n % (SR // 100)
    return x[skip:skip + n]


def _db(ratio):
    return 10.0 * np.log10(max(ratio, 1e-30))


# ---------------------------------------------------------------------------
# shape
# ---------------------------------------------------------------------------

def test_shape_trim_and_fade():
    n = SR // 2
    t = np.arange(n, dtype=np.float64) / SR
    src = _stereo(0.5 * np.sin(2 * np.pi * 220.0 * t))
    start_n = int(round(0.1 * SR))
    out = fx.shape(src, SR, start=0.1, attack=0.05)
    assert out.dtype == np.float32 and out.shape == (n - start_n, 2)
    assert np.all(np.isfinite(out))
    assert abs(out[0, 0]) < 1e-6, "fade must begin at silence"
    attack_n = int(round(0.05 * SR))
    assert abs(out[attack_n, 0] - src[start_n + attack_n, 0]) < 1e-6
    np.testing.assert_allclose(out[attack_n:], src[start_n + attack_n:],
                               atol=1e-6)
    # fade is linear: halfway through the attack, gain ~ 0.5
    mid = attack_n // 2
    assert abs(out[mid, 0] - 0.5 * src[start_n + mid, 0]) < 0.02


def test_shape_edges():
    src = _stereo(np.ones(100, dtype=np.float32))
    out = fx.shape(src, SR, start=1.0)
    assert out.shape == (0, 2) and out.dtype == np.float32
    out = fx.shape(src, SR, attack=10.0)  # fade longer than the buffer
    assert out.shape == (100, 2)
    assert abs(out[-1, 0] - 0.99) < 1e-6  # last ramp step, never reaches 1.0
    assert abs(out[50, 0] - 0.5) < 1e-6
    out = fx.shape(src, SR)  # defaults: no-op copy
    np.testing.assert_array_equal(out, src)


# ---------------------------------------------------------------------------
# eq
# ---------------------------------------------------------------------------
def test_eq_zero_gain_is_identity():
    rng = np.random.default_rng(7)
    src = (0.25 * rng.standard_normal((SR, 2))).astype(np.float32)
    bands = [
        {"type": "bell", "freq": 1000.0, "gain": 0.0, "q": 1.2},
        {"type": "lshelf", "freq": 200.0, "gain": 0.0, "q": 0.7},
        {"type": "hshelf", "freq": 4000.0, "gain": 0.0, "q": 0.9},
    ]
    out = fx.eq(src, SR, bands)
    assert out.shape == src.shape and out.dtype == np.float32
    assert np.all(np.isfinite(out))
    max_diff = float(np.max(np.abs(out - src)))
    assert max_diff < 1e-3, f"0 dB EQ must be near-identity, got {max_diff}"


def test_eq_hp_low_cut():
    """Priority case: hp @150 Hz -- 1 kHz untouched, 50 Hz cut ~12 dB/oct."""
    bands = [{"type": "hp", "freq": 150.0, "q": 0.7071}]
    for freq in (1000.0, 50.0):
        src = _sine(freq)
        out = fx.eq(src, SR, bands)
        assert np.all(np.isfinite(out))
        ratio = (_tone_energy(_steady(out[:, 0]), SR, freq)
                 / _tone_energy(_steady(src[:, 0]), SR, freq))
        db = _db(ratio)
        if freq == 1000.0:
            assert abs(db) < 0.5, f"1 kHz must pass untouched, got {db:+.2f} dB"
        else:
            # Butterworth 2nd order: 50 Hz is log2(150/50)=1.585 octaves below
            # fc -> ~-19 dB. "Roughly 12 dB/oct": accept -14..-24 dB.
            assert -24.0 < db < -14.0, f"50 Hz cut out of range: {db:+.2f} dB"


def test_eq_lp():
    bands = [{"type": "lp", "freq": 200.0, "q": 0.7071}]
    for freq, lo, hi in ((100.0, -3.0, 0.5), (1000.0, -30.0, -12.0)):
        src = _sine(freq)
        out = fx.eq(src, SR, bands)
        db = _db(_tone_energy(_steady(out[:, 0]), SR, freq)
                 / _tone_energy(_steady(src[:, 0]), SR, freq))
        assert lo < db < hi, f"lp @200 Hz, {freq} Hz in: {db:+.2f} dB"


def test_eq_bell_boost():
    n = SR
    t = np.arange(n, dtype=np.float64) / SR
    src = _stereo(0.3 * np.sin(2 * np.pi * 1000.0 * t)
                  + 0.3 * np.sin(2 * np.pi * 100.0 * t))
    out = fx.eq(src, SR, [{"type": "bell", "freq": 1000.0, "gain": 12.0,
                           "q": 1.0}])
    seg_in = _steady(src[:, 0])
    seg_out = _steady(out[:, 0])
    r_in = (_tone_energy(seg_in, SR, 1000.0)
            / _tone_energy(seg_in, SR, 100.0))
    r_out = (_tone_energy(seg_out, SR, 1000.0)
             / _tone_energy(seg_out, SR, 100.0))
    boost = _db(r_out / r_in)
    assert 6.0 < boost < 26.0, f"+12 dB bell boost measured {boost:+.2f} dB"


def test_eq_hp_ignores_gain_and_cascade():
    t = np.arange(SR, dtype=np.float64) / SR
    src = _stereo(0.3 * np.sin(2 * np.pi * 100.0 * t))
    a = fx.eq(src, SR, [{"type": "hp", "freq": 150.0, "q": 0.7071,
                         "gain": 24.0}])
    b = fx.eq(src, SR, [{"type": "hp", "freq": 150.0, "q": 0.7071,
                         "gain": -24.0}])
    np.testing.assert_allclose(a, b, atol=1e-6)
    # cascade hp+lshelf behaves like both at once (still finite, stereo)
    out = fx.eq(src, SR, [{"type": "hp", "freq": 150.0, "q": 0.7},
                          {"type": "lshelf", "freq": 500.0, "gain": 6.0,
                           "q": 0.7}])
    assert out.shape == src.shape and np.all(np.isfinite(out))
    assert float(np.max(np.abs(out[:, 1] - out[:, 0]))) < 1e-6  # stereo kept


# ---------------------------------------------------------------------------
# delay
# ---------------------------------------------------------------------------

def test_delay_taps():
    bpm = 120.0
    d = int(round(60.0 / bpm * 0.75 * SR))  # "1/8." -> 0.375 s -> 18000
    i0 = 1000
    src = np.zeros((SR, 2), dtype=np.float32)
    src[i0] = 0.9
    out = fx.delay(src, SR, bpm, "1/8.", feedback=0.5, mix=0.5)
    assert out.dtype == np.float32 and out.ndim == 2 and out.shape[1] == 2
    assert out.shape[0] > SR  # buffer extended with taps
    assert np.all(np.isfinite(out))

    def peak_near(idx):
        return float(np.max(np.abs(out[idx - 100:idx + 101])))

    assert abs(peak_near(i0) - 0.9) < 0.05, "dry impulse at unity"
    assert abs(peak_near(i0 + d) - 0.45) < 0.05, "tap 1 = mix * 0.9"
    assert abs(peak_near(i0 + 2 * d) - 0.225) < 0.05, "tap 2 = mix*fb*0.9"
    assert abs(peak_near(i0 + 3 * d) - 0.1125) < 0.02, "tap 3"
    # between taps: silence
    assert float(np.max(np.abs(out[i0 + d // 2 - 2000:i0 + d // 2 + 2000]))) < 1e-5


def test_delay_divisions():
    for division, beats in (("1/4", 1.0), ("1/8", 0.5), ("1/8.", 0.75),
                            ("1/16", 0.25)):
        bpm = 96.0
        d = int(round(60.0 / bpm * beats * SR))
        src = np.zeros((1000, 2), dtype=np.float32)
        src[100] = 0.8
        out = fx.delay(src, SR, bpm, division, feedback=0.0, mix=1.0)
        assert abs(float(out[100, 0]) - 0.8) < 0.02  # dry survives
        tap = float(np.max(np.abs(out[100 + d - 5:100 + d + 6])))
        assert tap > 0.7, f"{division}: no tap after {d} samples"
        second = out[100 + 2 * d - 5:100 + 2 * d + 6]
        assert second.size == 0 or float(np.max(np.abs(second))) < 1e-5


def test_delay_mix_zero_is_dry():
    rng = np.random.default_rng(3)
    src = (0.2 * rng.standard_normal((SR, 2))).astype(np.float32)
    out = fx.delay(src, SR, 120.0, "1/4", feedback=0.5, mix=0.0)
    assert out.shape == src.shape
    np.testing.assert_allclose(out, src, atol=1e-7)


# ---------------------------------------------------------------------------
# reverb
# ---------------------------------------------------------------------------

def _reverb_input():
    rng = np.random.default_rng(11)
    src = np.zeros((SR, 2), dtype=np.float32)  # 1 s: 0.1 s burst + silence
    src[:SR // 10] = (0.3 * rng.standard_normal((SR // 10, 2))).astype(np.float32)
    return src


def test_reverb_tail_longer_than_input():
    src = _reverb_input()
    out = fx.reverb(src, SR, size=4.0, mix=1.0)
    assert out.dtype == np.float32 and out.ndim == 2 and out.shape[1] == 2
    assert np.all(np.isfinite(out))
    assert out.shape[0] >= SR + 4 * SR - 1 - 10, "convolution extends buffer"

    def rms(x):
        return float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))

    tail_rms = rms(out[-out.shape[0] // 4:])   # last quarter of output
    in_tail_rms = rms(src[-src.shape[0] // 4:])  # last quarter of input (~0)
    assert tail_rms > 100.0 * in_tail_rms and tail_rms > 1e-4, (
        f"tail RMS {tail_rms:.6g} vs input tail {in_tail_rms:.6g}")

    peak_in = float(np.max(np.abs(src)))
    peak_out = float(np.max(np.abs(out)))
    assert 0.5 * peak_in < peak_out < 1.5 * peak_in, (
        f"output peak {peak_out:.3f} not near input peak {peak_in:.3f}")


def test_reverb_stereo_decorrelated():
    src = _reverb_input()  # identical channels in
    out = fx.reverb(src, SR, size=2.0, mix=1.0)
    corr = float(np.corrcoef(out[:, 0], out[:, 1])[0, 1])
    assert corr < 0.97, f"channels too correlated: {corr:.3f}"


def test_reverb_mix_zero_is_dry():
    src = _reverb_input()
    out = fx.reverb(src, SR, size=1.0, mix=0.0)
    n = src.shape[0]
    assert out.shape[0] == n + 1 * SR - 1
    np.testing.assert_allclose(out[:n], src, atol=1e-6)
    assert float(np.max(np.abs(out[n:]))) < 1e-6


# ---------------------------------------------------------------------------
# cross-cutting sanity
# ---------------------------------------------------------------------------

def test_empty_buffers():
    empty = np.zeros((0, 2), dtype=np.float32)
    assert fx.shape(empty, SR).shape == (0, 2)
    assert fx.eq(empty, SR, [{"type": "hp", "freq": 150.0, "q": 0.7}]).shape == (0, 2)
    assert fx.delay(empty, SR, 120.0, "1/8", 0.5, 0.5).shape == (0, 2)
    assert fx.reverb(empty, SR, 2.0, 0.5).shape == (0, 2)


def test_peak_guard():
    loud = _sine(1000.0, amp=0.9)
    out = fx.eq(loud, SR, [{"type": "bell", "freq": 1000.0, "gain": 30.0,
                            "q": 1.0}])
    assert np.all(np.isfinite(out))
    assert float(np.max(np.abs(out))) <= 2.0 + 1e-6
    assert float(np.max(np.abs(out))) > 0.5  # not squashed to silence

    rng = np.random.default_rng(5)
    src = rng.standard_normal((SR, 2)).astype(np.float32)
    out = fx.delay(src, SR, 120.0, "1/16", feedback=0.9, mix=1.0)
    assert np.all(np.isfinite(out))
    assert float(np.max(np.abs(out))) <= 2.0 + 1e-6


TESTS = [
    test_shape_trim_and_fade,
    test_shape_edges,
    test_eq_zero_gain_is_identity,
    test_eq_hp_low_cut,
    test_eq_lp,
    test_eq_bell_boost,
    test_eq_hp_ignores_gain_and_cascade,
    test_delay_taps,
    test_delay_divisions,
    test_delay_mix_zero_is_dry,
    test_reverb_tail_longer_than_input,
    test_reverb_stereo_decorrelated,
    test_reverb_mix_zero_is_dry,
    test_empty_buffers,
    test_peak_guard,
]


def main():
    for test in TESTS:
        test()
        print(f"PASS {test.__name__}")
    print(f"ALL {len(TESTS)} TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
