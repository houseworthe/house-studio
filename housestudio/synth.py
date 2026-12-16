"""Fallback 909-style drum synthesis + bass base sample. All mono float32 @48k."""
import numpy as np

SR = 48000


def _t(dur):
    return np.arange(int(dur * SR)) / SR


def _norm(x, peak=0.95):
    m = np.max(np.abs(x)) or 1.0
    return (x / m * peak).astype(np.float32)


def _bp(x, lo, hi):
    """FFT bandpass with soft edges."""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    mask = (1 / (1 + np.exp(-(f - lo) / max(lo * 0.1, 20)))
            * 1 / (1 + np.exp((f - hi) / max(hi * 0.1, 50))))
    return np.fft.irfft(X * mask, n=len(x))


def stereo(mono):
    st = np.stack([mono, mono], axis=1)
    return np.ascontiguousarray(st, dtype=np.float32)


def kick():
    t = _t(0.6)
    f = 150 * np.exp(-t / 0.048) + 44
    ph = 2 * np.pi * np.cumsum(f) / SR
    x = np.sin(ph) * np.exp(-t / 0.16)
    click = _bp(np.random.default_rng(7).standard_normal(len(t)), 1500, 9000)
    click *= np.exp(-t / 0.0015) * 0.6
    return _norm(np.tanh(x * 1.6 + click))


def clap():
    t = _t(0.45)
    x = np.random.default_rng(3).standard_normal(len(t))
    env = np.zeros_like(t)
    for b in (0.0, 0.011, 0.023):
        env += np.exp(-np.maximum(t - b, 0) / 0.009) * (t >= b)
    env += np.exp(-np.maximum(t - 0.032, 0) / 0.09) * (t >= 0.032) * 0.8
    return _norm(_bp(x, 700, 3400) * env)


def _hat(open_):
    t = _t(0.9 if open_ else 0.14)
    rng = np.random.default_rng(11)
    x = sum(np.sign(np.sin(2 * np.pi * fq * t + rng.uniform(0, 6)))
            for fq in (263, 400, 421, 474, 587, 845))
    x = x + rng.standard_normal(len(t)) * 0.35
    env = np.exp(-t / (0.42 if open_ else 0.038)) * (1 - np.exp(-t / 0.0006))
    return _norm(_bp(x, 6500, 19000) * env)


def hatc():
    return _hat(False)


def hato():
    return _hat(True)


def perc():
    t = _t(0.30)
    f = 340 * np.exp(-t / 0.09) + 300
    ph = 2 * np.pi * np.cumsum(f) / SR
    x = np.sin(ph) * np.exp(-t / 0.09)
    sw = _bp(np.random.default_rng(9).standard_normal(len(t)), 3500, 11000)
    sw *= np.minimum(t / 0.006, 1) * np.exp(-t / 0.06) * 0.8
    return _norm(x * 0.9 + sw)


def _hat(open_):
    t = _t(1.1 if open_ else 0.14)
    rng = np.random.default_rng(11)
    x = sum(np.sign(np.sin(2 * np.pi * fq * t + rng.uniform(0, 6)))
            for fq in (263, 400, 421, 474, 587, 845))
    x = x + rng.standard_normal(len(t)) * 0.35
    env = np.exp(-t / (0.9 if open_ else 0.038)) * (1 - np.exp(-t / 0.0006))
    return _norm(_bp(x, 6500, 19000) * env)


def bass(f0=65.41, dur=4.0):
    """Sustained bass note at C2; engine pitch-shifts by resampling."""
    t = _t(dur)
    sub = np.sin(2 * np.pi * f0 * t)
    saw = 2 * ((f0 * t) % 1.0) - 1.0
    saw = _bp(saw, 40, 1200)
    x = np.tanh((sub * 0.95 + saw * 0.55) * 1.7)
    env = np.minimum(t / 0.004, 1) * np.exp(-np.maximum(t - 1.6, 0) / 1.2)
    return _norm(x * env)
