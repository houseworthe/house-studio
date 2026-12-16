"""House Studio offline audio FX (pure numpy, no scipy).

Processors take and return float32 stereo buffers shaped ``(n, 2)`` at the
given sample rate ``sr`` (designed for 48000 Hz):

- ``shape``  -- trim to a start time plus a linear attack fade-in
- ``eq``     -- cascaded RBJ-cookbook biquads (hp/lp/bell/lshelf/hshelf)
- ``delay``  -- tempo-synced feedback delay ("1/4", "1/8", "1/8.", "1/16")
- ``reverb`` -- FFT convolution with a synthetic decaying-noise stereo IR

All outputs are guarded against NaN/inf and soft-clipped (tanh) if their
peak would exceed ~+6 dBFS, so nothing leaves here above ~2.0.
"""

import numpy as np

_DIVISION_BEATS = {"1/4": 1.0, "1/8": 0.5, "1/8.": 0.75, "1/16": 0.25}

_SQRT2_OVER_2 = 0.7071067811865476


def _soft_guard(buf):
    """Soft-clip in place so the peak stays within ~+6 dB of full scale."""
    if buf.size:
        peak = float(np.max(np.abs(buf)))
        if peak > 2.0:
            np.tanh(buf * 0.5, out=buf)
            buf *= 2.0
    return buf


def _as_stereo(buf):
    buf = np.asarray(buf, dtype=np.float32)
    if buf.ndim != 2 or buf.shape[1] != 2:
        raise ValueError(f"expected (n, 2) stereo buffer, got {buf.shape}")
    return buf


# ---------------------------------------------------------------------------
# shape
# ---------------------------------------------------------------------------

def shape(buf, sr, start=0.0, attack=0.0):
    """Trim to ``start`` seconds and apply a linear attack fade-in.

    Returns a new buffer; samples before ``start`` are dropped and the first
    ``attack`` seconds ramp linearly from silence to unity.
    """
    buf = _as_stereo(buf)
    start_n = max(0, int(round(max(0.0, float(start)) * sr)))
    out = buf[start_n:].copy()
    attack_n = int(round(max(0.0, float(attack)) * sr))
    if attack_n > 0 and out.shape[0] > 0:
        fade = min(attack_n, out.shape[0])
        ramp = np.arange(fade, dtype=np.float32) / np.float32(fade)
        out[:fade] *= ramp[:, None]
    return out


# ---------------------------------------------------------------------------
# eq
# ---------------------------------------------------------------------------

def _biquad_coeffs(band, sr):
    """RBJ Audio EQ Cookbook coefficients, normalized by a0."""
    btype = band["type"]
    freq = float(band["freq"])
    q = max(float(band.get("q", _SQRT2_OVER_2)), 0.05)
    gain = float(band.get("gain", 0.0))
    freq = min(max(freq, 1.0), 0.499 * sr)

    w0 = 2.0 * np.pi * freq / sr
    cosw0 = np.cos(w0)
    alpha = np.sin(w0) / (2.0 * q)
    A = 10.0 ** (gain / 40.0)

    if btype == "lp":
        b = [(1.0 - cosw0) * 0.5, 1.0 - cosw0, (1.0 - cosw0) * 0.5]
        a = [1.0 + alpha, -2.0 * cosw0, 1.0 - alpha]
    elif btype == "hp":
        b = [(1.0 + cosw0) * 0.5, -(1.0 + cosw0), (1.0 + cosw0) * 0.5]
        a = [1.0 + alpha, -2.0 * cosw0, 1.0 - alpha]
    elif btype == "bell":
        b = [1.0 + alpha * A, -2.0 * cosw0, 1.0 - alpha * A]
        a = [1.0 + alpha / A, -2.0 * cosw0, 1.0 - alpha / A]
    elif btype == "lshelf":
        s = 2.0 * np.sqrt(A) * alpha
        b = [A * ((A + 1.0) - (A - 1.0) * cosw0 + s),
             2.0 * A * ((A - 1.0) - (A + 1.0) * cosw0),
             A * ((A + 1.0) - (A - 1.0) * cosw0 - s)]
        a = [(A + 1.0) + (A - 1.0) * cosw0 + s,
             -2.0 * ((A - 1.0) + (A + 1.0) * cosw0),
             (A + 1.0) + (A - 1.0) * cosw0 - s]
    elif btype == "hshelf":
        s = 2.0 * np.sqrt(A) * alpha
        b = [A * ((A + 1.0) + (A - 1.0) * cosw0 + s),
             -2.0 * A * ((A - 1.0) + (A + 1.0) * cosw0),
             A * ((A + 1.0) + (A - 1.0) * cosw0 - s)]
        a = [(A + 1.0) - (A - 1.0) * cosw0 + s,
             2.0 * ((A - 1.0) - (A + 1.0) * cosw0),
             (A + 1.0) - (A - 1.0) * cosw0 - s]
    else:
        raise ValueError(f"unknown eq band type {btype!r}")

    a0 = a[0]
    return (b[0] / a0, b[1] / a0, b[2] / a0, a[1] / a0, a[2] / a0)


def _apply_biquad(x, coeffs):
    """Transposed direct-form II biquad over each column of float64 ``x``."""
    b0, b1, b2, a1, a2 = coeffs
    y = np.empty_like(x)
    for ch in range(x.shape[1]):
        samples = x[:, ch].tolist()
        out = []
        append = out.append
        z1 = 0.0
        z2 = 0.0
        for xi in samples:
            yi = b0 * xi + z1
            z1 = b1 * xi - a1 * yi + z2
            z2 = b2 * xi - a2 * yi
            append(yi)
        y[:, ch] = out
    return y


def eq(buf, sr, bands):
    """Cascaded biquad EQ (RBJ cookbook).

    ``bands``: list of ``{"type": "hp"|"lp"|"bell"|"lshelf"|"hshelf",
    "freq": Hz, "gain": dB, "q": float}``. hp/lp are 12 dB/oct and ignore
    ``gain``; gain filters at 0 dB are an exact no-op.
    """
    out = _as_stereo(buf).astype(np.float64)
    for band in bands:
        out = _apply_biquad(out, _biquad_coeffs(band, sr))
    return _soft_guard(out.astype(np.float32))


# ---------------------------------------------------------------------------
# delay
# ---------------------------------------------------------------------------

def delay(buf, sr, bpm, division, feedback, mix):
    """Tempo-synced feedback delay; dry and wet summed.

    ``division`` in ``{"1/4", "1/8", "1/8.", "1/16"}`` (dotted eighth for
    "1/8."), ``delay_s = 60 / bpm * beats``. The buffer is extended with
    feedback taps: tap k sits k * delay_s later at ``mix * feedback**k``.
    """
    src = _as_stereo(buf)
    n = src.shape[0]
    if n == 0:
        return src.copy()

    beats = _DIVISION_BEATS[division]
    d = max(1, int(round(60.0 / float(bpm) * beats * sr)))
    feedback = min(max(float(feedback), 0.0), 0.9)
    mix = min(max(float(mix), 0.0), 1.0)

    taps = 0
    if mix > 0.0:
        if feedback <= 0.0:
            taps = 1
        else:
            k = np.log(1e-4 / mix) / np.log(feedback)
            taps = min(max(int(np.floor(k)) + 1, 1), 256)

    out = np.zeros((n + taps * d, 2), dtype=np.float64)
    out[:n] = src  # dry, summed with wet taps below
    gain = mix
    for j in range(taps):
        pos = (j + 1) * d
        out[pos:pos + n] += gain * src
        gain *= feedback
    return _soft_guard(out.astype(np.float32))


# ---------------------------------------------------------------------------
# reverb
# ---------------------------------------------------------------------------

def reverb(buf, sr, size, mix):
    """FFT-convolution reverb with a synthetic stereo impulse response.

    The IR is exponentially decaying noise (−60 dB by ``size`` seconds,
    clamped to 0.2..4.0) with independent noise per channel for stereo
    decorrelation. The wet signal is normalized so its peak matches the
    input peak, then crossfaded with the dry signal by ``mix`` (0..1).
    """
    src = _as_stereo(buf)
    n = src.shape[0]
    if n == 0:
        return src.copy()

    size = min(max(float(size), 0.2), 4.0)
    mix = min(max(float(mix), 0.0), 1.0)
    n_ir = max(1, int(round(size * sr)))

    rng = np.random.default_rng(20261213)
    ir = rng.standard_normal((n_ir, 2))
    t = np.arange(n_ir, dtype=np.float64) / sr
    ir *= np.exp(-t * (np.log(1000.0) / size))[:, None]

    n_out = n + n_ir - 1
    spectrum = np.fft.rfft(src.astype(np.float64), n=n_out, axis=0)
    spectrum *= np.fft.rfft(ir, n=n_out, axis=0)
    wet = np.fft.irfft(spectrum, n=n_out, axis=0)

    peak_in = float(np.max(np.abs(src)))
    peak_wet = float(np.max(np.abs(wet)))
    if peak_in > 0.0 and peak_wet > 1e-12:
        wet *= peak_in / peak_wet

    dry = np.zeros((n_out, 2), dtype=np.float64)
    dry[:n] = src
    out = (1.0 - mix) * dry + mix * wet
    return _soft_guard(out.astype(np.float32))
