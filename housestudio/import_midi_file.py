"""Import a Standard MIDI File into a running House Studio.

Slices the file into 8-bar sections, maps GM drum notes onto the studio's
drum channels, auto-detects a scale for melodic tracks, and loads everything
through the bulk ``import_midi`` command (one message, one undo point).

Usage:
    python -m housestudio.import_midi_file <file.mid> [--bpm 127]
        [--reset] [--url ws://127.0.0.1:8420/ws]

Drum channel map (GM): 35/36 KICK · 38/39/40 CLAP · 22/42/44 HATC ·
46 HATO · 49/57 CRASH · everything else PERC.
"""

import argparse
import asyncio
import json

import aiohttp

GM = {35: "KICK", 36: "KICK", 38: "CLAP", 39: "CLAP", 40: "CLAP",
      22: "HATC", 42: "HATC", 44: "HATC", 46: "HATO",
      49: "CRASH", 57: "CRASH"}

SCALES = {"minor": (0, 2, 3, 5, 7, 8, 10), "dorian": (0, 2, 3, 5, 7, 9, 10),
          "pentatonic": (0, 3, 5, 7, 10), "blues": (0, 3, 5, 6, 7, 10),
          "major": (0, 2, 4, 5, 7, 9, 11)}


def parse(mid):
    """-> melodic {track_name: [notes]}, drums {channel: [step vels]}, n_steps."""
    quant = mid.ticks_per_beat // 4  # 16th note
    mel, drums = {}, {}
    n_steps = 0
    for tr in mid.tracks:
        name = next((m.name for m in tr if m.type == "track_name"), "").strip()
        abs_t, open_n = 0, {}
        is_drum = any(getattr(m, "channel", None) == 9 for m in tr
                      if m.type in ("note_on", "note_off"))
        notes, steps = [], {}
        for m in tr:
            abs_t += m.time
            if m.type == "note_on" and m.velocity > 0:
                open_n.setdefault(m.note, []).append((abs_t, m.velocity))
            elif m.type == "note_off" or (m.type == "note_on" and m.velocity == 0):
                if not open_n.get(m.note):
                    continue
                t0, v = open_n[m.note].pop(0)
                s = round(t0 / quant)
                n_steps = max(n_steps, s + 1)
                if is_drum:
                    ch = GM.get(m.note, "PERC")
                    hits = steps.setdefault(ch, {})
                    hits[s] = max(hits.get(s, 0.0), round(v / 127, 2))
                else:
                    dur = max(1, round((abs_t - t0) / quant))
                    notes.append({"s": s, "n": m.note,
                                  "v": round(v / 127, 2), "d": min(dur, 16)})
        if is_drum:
            for ch, hits in steps.items():
                cur = drums.setdefault(ch, {})
                for st, vel in hits.items():
                    cur[st] = max(cur.get(st, 0.0), vel)
        elif notes:
            mel[name or f"TRACK{len(mel) + 1}"] = notes
    return mel, drums, n_steps


def best_scale(notes):
    pcs = {n["n"] % 12 for n in notes}
    best, score = (0, "minor"), -1
    for root in range(12):
        for nm, ivs in SCALES.items():
            hits = len(pcs & {(root + i) % 12 for i in ivs})
            if hits > score:
                best, score = (root, nm), hits
    return best, score, len(pcs)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--bpm", type=float, default=None)
    ap.add_argument("--reset", action="store_true",
                    help="reset to the house template first")
    ap.add_argument("--url", default="ws://127.0.0.1:8420/ws")
    a = ap.parse_args()

    import mido
    mid = mido.MidiFile(a.file)
    mel, drums, n_steps = parse(mid)
    nsec = max(1, -(-n_steps // 128))
    print(f"{a.file}: {n_steps} steps -> {nsec} sections")
    for nm, notes in mel.items():
        (root, scale), hits, tot = best_scale(notes)
        print(f"  {nm}: {len(notes)} notes, fit "
              f"{['C','C#','D','D#','E','F','F#','G','G#','A','A#','B'][root]} "
              f"{scale} ({hits}/{tot})")
    for ch, hits in sorted(drums.items()):
        print(f"  {ch}: {len(hits)} hits")

    async with aiohttp.ClientSession() as s:
        async with s.ws_connect(a.url, max_msg_size=16 * 2 ** 20) as ws:
            async def settled():
                m = await ws.receive()
                while m.type != aiohttp.WSMsgType.TEXT or \
                        m.json().get("type") != "state":
                    m = await ws.receive()
                return m.json()

            if a.reset:
                await ws.send_json({"cmd": "reset_house"})
                await settled()

            specs = []
            for nm, notes in mel.items():
                (root, scale), hits, tot = best_scale(notes)
                specs.append({"name": nm, "kind": "midi",
                              "scale_root": root, "scale_name": scale,
                              "notes": notes})
            for ch, hits in drums.items():
                arr = [0.0] * (nsec * 128)
                for st, v in hits.items():
                    if st < len(arr):
                        arr[st] = v
                specs.append({"name": ch, "kind": "audio", "steps": arr})

            await ws.send_json({"cmd": "import_midi", "bpm": a.bpm or 127,
                                "sections": nsec, "channels": specs})
            st = await settled()
            print("imported: sections =", len(st["track"]["sections"]),
                  "| channels =", [c["name"] for c in st["track"]["channels"]])


if __name__ == "__main__":
    asyncio.run(main())
