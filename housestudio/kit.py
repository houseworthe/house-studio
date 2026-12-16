"""Sample kit: scan user folder (afconvert decodes anything) else synthesize."""
import os
import re
import subprocess
import tempfile
import wave

import numpy as np

from . import synth

SR = 48000
DRUM_CHS = ("KICK", "CLAP", "HATC", "HATO", "PERC")
AUDIO_EXT = (".wav", ".aiff", ".aif", ".mp3", ".m4a", ".flac")


def _decode(path):
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        out = tf.name
    try:
        subprocess.run(
            ["afconvert", "-f", "WAVE", "-d", "LEI16@48000", "-c", "2", path, out],
            check=True, capture_output=True, timeout=30)
        with wave.open(out, "rb") as w:
            raw = w.readframes(w.getnframes())
            ch = w.getnchannels()
        arr = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        return arr.reshape(-1, ch)
    finally:
        os.unlink(out)


def _condition(st, max_len=3.0):
    n = min(len(st), int(max_len * SR))
    x = np.array(st[:n], dtype=np.float32)
    x /= max(1e-6, float(np.max(np.abs(x)))) / 0.95
    env = np.max(np.abs(x), axis=1)
    idx = int(np.argmax(env > 0.02))
    if idx > 0:
        x = x[idx:]
    fade = min(256, len(x))
    x[-fade:] *= np.linspace(1, 0, fade)[:, None]
    return np.ascontiguousarray(x, dtype=np.float32)


def decode_one(path):
    """Decode + condition a single file -> stereo float32."""
    return _condition(_decode(path))


def _tokens(*parts):
    toks = set()
    for p in parts:
        toks.update(t for t in re.split(r"[^a-z0-9]+", p.lower()) if t)
    return toks


TOKEN_MAP = [
    ("KICK", {"kick"}),
    ("HATO", {"ohat", "openhat", "open", "ride"}),
    ("HATC", {"hat", "hats", "chat", "hihat"}),
    ("CLAP", {"clap", "clps", "snare"}),
    ("PERC", {"perc", "percussion", "rim", "shaker", "shkr", "snap",
              "tom", "conga", "bongo", "tambourine", "ridecymbal"}),
]


def load_kit(folder):
    """-> (samples, bass_base, [files used], sample_of {ch: rel|'synth'})"""
    samples = {ch: None for ch in DRUM_CHS}
    bass_base = None
    used = []
    sample_of = {}
    if folder and os.path.isdir(folder):
        paths = []
        for root, _dirs, names in os.walk(folder):
            rel = os.path.relpath(root, folder)
            if "loop" in rel.lower():
                continue
            for fn in names:
                base, ext = os.path.splitext(fn)
                if ext.lower() in AUDIO_EXT:
                    paths.append((os.path.join(root, fn), base, rel))
        for path, base, rel in sorted(paths):
            toks = _tokens(base, rel)
            if any(t in ("loop", "loops") for t in toks):
                continue
            ch = next((c for c, pats in TOKEN_MAP if toks & pats), None)
            if ch is None:
                continue
            if samples[ch] is not None:
                continue
            try:
                samples[ch] = _condition(_decode(path))
                rel = os.path.relpath(path, folder)
                used.append(rel)
                sample_of[ch] = rel
            except Exception as e:  # noqa: BLE001 - skip unconvertible files
                print(f"[kit] skip {base}: {e}")
            if all(v is not None for v in samples.values()):
                break
    if bass_base is None:
        bass_base = synth.bass()  # synthesized: reliable pitch tracking
    funcs = {"KICK": synth.kick, "CLAP": synth.clap, "HATC": synth.hatc,
             "HATO": synth.hato, "PERC": synth.perc}
    for ch, fn in funcs.items():
        if samples[ch] is None:
            samples[ch] = synth.stereo(fn())
            sample_of.setdefault(ch, "synth")
    return samples, bass_base, used, sample_of
