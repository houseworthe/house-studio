import argparse
import asyncio
import gc
import os
import sys
import threading
import time

import sounddevice as sd

from . import kit as kitmod
from .engine import Engine, SR
from .model import default_track
from .server import Server


def main():
    ap = argparse.ArgumentParser(prog="housestudio")
    ap.add_argument("--samples", default=os.path.expanduser("~/Documents/Music/HouseStudio"))
    ap.add_argument("--bpm", type=float, default=None)
    ap.add_argument("--port", type=int, default=8420)
    ap.add_argument("--blocksize", type=int, default=128)
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--no-midi", action="store_true")
    a = ap.parse_args()

    samples, bass_base, used, sample_of = kitmod.load_kit(a.samples)
    print(f"[kit] user samples: {', '.join(used) if used else 'none — synthesized kit'}")
    track = default_track()
    engine = Engine({c.id: samples.get(c.name) for c in track.audio_chs()},
                    bass_base, track)
    for c in track.audio_chs():
        engine.kit_raw[c.id] = engine.kit[c.id]
    engine.sample_of = {c.id: sample_of.get(c.name, "") for c in track.audio_chs()}
    if a.bpm:
        engine.set_bpm(a.bpm)
    midi = None
    if not a.no_midi:
        from .midi_io import Midi
        midi = Midi(engine)

    server = Server(engine, track, os.path.join(os.path.dirname(__file__), "static"),
                    samples_dir=a.samples)
    if server.load_project_file():
        print("[project] loaded saved session")
    stream = None

    def open_stream():
        def cb(out, frames, _t, status):
            if status:
                print(f"[audio] {status}", file=sys.stderr)
            out[:] = engine.mix(frames)
        s = sd.OutputStream(samplerate=SR, blocksize=a.blocksize, channels=2,
                            dtype="float32", latency="low", callback=cb)
        s.start()
        print(f"[audio] {sd.query_devices(s.device)['name']} @ {SR}Hz "
              f"block={a.blocksize} (~{a.blocksize / SR * 1000:.1f}ms)")
        return s

    def rescan_audio():
        """Reopen the output stream on the current default device."""
        nonlocal stream
        try:
            if stream:
                stream.close()
        except Exception:
            pass
        try:
            stream = open_stream()
            return True
        except Exception as e:  # noqa: BLE001
            print(f"[audio] reopen failed: {e}", file=sys.stderr)
            return False

    if not a.no_audio:
        stream = open_stream()

        def device_watcher():
            import hashlib
            last = None
            while True:
                time.sleep(2.0)
                try:
                    devs = sd.query_devices()
                    h = hashlib.md5(",".join(
                        f"{d['name']}:{d['max_output_channels']}"
                        for d in devs).encode()).hexdigest()
                    if last is not None and h != last:
                        print("[audio] device list changed — switching output")
                        rescan_audio()
                    last = h
                except Exception:
                    pass

        threading.Thread(target=device_watcher, daemon=True).start()

    server.rescan_audio = rescan_audio if not a.no_audio else None

    gc.collect()
    gc.freeze()
    print(f"\n  House Studio → http://127.0.0.1:{a.port}\n")
    try:
        asyncio.run(_serve(server, a.port))
    except KeyboardInterrupt:
        pass
    finally:
        if stream:
            stream.close()
        if midi:
            midi.close()


async def _serve(server, port):
    ticker = asyncio.create_task(server.ticker())
    try:
        await server.run(port)
    finally:
        ticker.cancel()


if __name__ == "__main__":
    main()
