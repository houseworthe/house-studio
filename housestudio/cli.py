"""House Studio agent CLI.

Drives a running House Studio instance over its WebSocket protocol so an
agent (or script) can use the studio exactly like a human at the UI:
query state, transport, channels, samples, notes, steps, sections, FX,
export — everything the buttons do.

Every mutating command waits for the server state that FOLLOWS it (via the
monotonic ``seq`` on state messages), so the JSON you get back is the
post-command truth, never a stale broadcast.

Usage:
    python -m housestudio.cli <command> [args...] [--url ws://127.0.0.1:8420/ws]

Commands:
    state                     full project state as JSON (channels, loops,
                              sections, notes, steps, engine params)
    play | stop               transport
    bpm <v>                   set tempo
    channels                  list channels (id, name, kind, mute/solo)
    channel-add <name> <audio|midi>
    channel-rename <id> <name>
    channel-del <id>
    channel-move <id> <to-index>
    mute <id> <on|off>        solo <id> <on|off>
    sample <channel-id> <path|synth:kick|synth:clap|synth:hatc|synth:hato|synth:perc>
    samples                   list the sample catalog (paths)
    notes <loop-id>           print a loop's MIDI notes
    note-add <loop-id> <step> <midi> <vel 0-1> <dur-steps>
    note-del <loop-id> <index>
    notes-clear <loop-id>
    step <loop-id> <idx> <vel 0-1>       set a drum step (0 erases)
    steps <loop-id>                      print a loop's steps compactly
    loop-bars <loop-id> <1|2|4|8>
    loop-fill <loop-id> <bar>            fill every bar from one bar
    loop-dup <loop-id>                   copy first half onto second
    section-add [clone-id]               section-del <id>
    pick <section-id> <channel-id> <loop-id|none>
    fx <channel-id> <key> <json>         e.g. fx 12 eq '{"hp":150}'
    export                               render the arrangement to WAV
    raw <json>                           send any command verbatim
"""

import asyncio
import json
import sys

import aiohttp

DEFAULT_URL = "ws://127.0.0.1:8420/ws"


class Studio:
    """WebSocket client with command/state correlation."""

    def __init__(self, url=DEFAULT_URL):
        self.url = url
        self._session = None
        self._ws = None
        self.seq = 0

    async def __aenter__(self):
        self._session = aiohttp.ClientSession()
        self._ws = await self._session.ws_connect(self.url)
        return self

    async def __aexit__(self, *exc):
        await self._ws.close()
        await self._session.close()

    async def _recv_state(self, timeout=10):
        while True:
            m = await asyncio.wait_for(self._ws.receive(), timeout)
            if m.type == aiohttp.WSMsgType.TEXT:
                j = m.json()
                if j.get("type") == "state":
                    self.seq = max(self.seq, j.get("seq", 0))
                    return j
            elif m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED):
                raise RuntimeError("connection closed")

    async def state(self):
        """Current state (forces a fresh one with refresh)."""
        await self._ws.send_json({"cmd": "refresh"})
        return await self._recv_state()

    async def cmd(self, payload, quiet=False):
        """Send a command, return the state that follows it."""
        pre = self.seq
        await self._ws.send_json(payload)
        if quiet:
            return None
        deadline = asyncio.get_event_loop().time() + 10
        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                raise RuntimeError(f"no state after command: {payload}")
            st = await self._recv_state(timeout=remaining)
            if st.get("seq", 0) > pre:
                return st


async def _main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]
    url = DEFAULT_URL
    if "--url" in args:
        i = args.index("--url")
        url = args[i + 1]
        args = args[:i] + args[i + 2:]

    async with Studio(url) as st:
        if cmd == "state":
            print(json.dumps(await st.state(), indent=None))
        elif cmd in ("play", "stop"):
            await st.cmd({"cmd": cmd})
            print(json.dumps({"ok": True}))
        elif cmd == "bpm":
            await st.cmd({"cmd": "bpm", "v": float(args[0])})
            print(json.dumps({"ok": True, "bpm": float(args[0])}))
        elif cmd == "channels":
            s = await st.state()
            for c in s["track"]["channels"]:
                m = "M" if c["id"] in s["engine"].get("muted", []) else "-"
                so = "S" if c["id"] in s["engine"].get("solo", []) else "-"
                print(f'{c["id"]}\t{c["name"]}\t{c["kind"]}\t{m}{so}')
        elif cmd == "channel-add":
            s = await st.cmd({"cmd": "add_channel", "name": args[0], "kind": args[1]})
            c = s["track"]["channels"][-1]
            print(json.dumps({"id": c["id"], "name": c["name"], "kind": c["kind"]}))
        elif cmd == "channel-rename":
            await st.cmd({"cmd": "rename_channel", "ch": int(args[0]), "name": args[1]})
            print(json.dumps({"ok": True}))
        elif cmd == "channel-del":
            await st.cmd({"cmd": "del_channel", "ch": int(args[0])})
            print(json.dumps({"ok": True}))
        elif cmd == "channel-move":
            await st.cmd({"cmd": "move_channel", "ch": int(args[0]), "to": int(args[1])})
            print(json.dumps({"ok": True}))
        elif cmd in ("mute", "solo"):
            await st.cmd({"cmd": cmd, "ch": int(args[0]), "v": args[1] == "on"})
            print(json.dumps({"ok": True}))
        elif cmd == "sample":
            cid = int(args[0])
            what = args[1]
            if what.startswith("synth:"):
                await st.cmd({"cmd": "set_synth", "ch": cid, "sound": what[6:]})
            else:
                await st.cmd({"cmd": "set_sample", "ch": cid, "path": what})
            print(json.dumps({"ok": True}))
        elif cmd == "samples":
            await st._ws.send_json({"cmd": "get_samples"})
            while True:
                m = await st._ws.receive()
                if m.type == aiohttp.WSMsgType.TEXT:
                    j = m.json()
                    if j.get("type") == "samples":
                        for it in j["items"]:
                            print(f'{it["path"]}\t{it["kb"]}KB')
                        break
        elif cmd == "notes":
            s = await st.state()
            lp = _find_loop(s, int(args[0]))
            print(json.dumps(lp["notes"]))
        elif cmd == "note-add":
            await st.cmd({"cmd": "add_note", "loop": int(args[0]), "s": int(args[1]),
                          "n": int(args[2]), "v": float(args[3]), "d": int(args[4])},
                         quiet=True)
            print(json.dumps({"ok": True}))
        elif cmd == "note-del":
            await st.cmd({"cmd": "del_note", "loop": int(args[0]), "i": int(args[1])})
            print(json.dumps({"ok": True}))
        elif cmd == "notes-clear":
            await st.cmd({"cmd": "clear_loop", "loop": int(args[0])})
            print(json.dumps({"ok": True}))
        elif cmd == "step":
            await st.cmd({"cmd": "set_step", "loop": int(args[0]), "idx": int(args[1]),
                          "vel": float(args[2])}, quiet=True)
            print(json.dumps({"ok": True}))
        elif cmd == "steps":
            s = await st.state()
            lp = _find_loop(s, int(args[0]))
            for b in range(lp.get("bars", 8)):
                row = "".join("X" if lp["steps"][b * 16 + i] > 0.5
                             else ("x" if lp["steps"][b * 16 + i] > 0 else ".")
                             for i in range(16))
                print(f"b{b + 1} {row}")
        elif cmd == "loop-bars":
            await st.cmd({"cmd": "set_bars", "loop": int(args[0]), "bars": int(args[1])})
            print(json.dumps({"ok": True}))
        elif cmd == "loop-fill":
            await st.cmd({"cmd": "fill_bars", "loop": int(args[0]), "bar": int(args[1])})
            print(json.dumps({"ok": True}))
        elif cmd == "loop-dup":
            await st.cmd({"cmd": "dup_half", "loop": int(args[0])})
            print(json.dumps({"ok": True}))
        elif cmd == "section-add":
            clone = int(args[0]) if args else None
            s = await st.cmd({"cmd": "add_section", **({"clone": clone} if clone else {})})
            print(json.dumps({"id": s["track"]["sections"][-1]["id"]}))
        elif cmd == "section-del":
            await st.cmd({"cmd": "del_section", "section": int(args[0])})
            print(json.dumps({"ok": True}))
        elif cmd == "pick":
            lid = None if args[2] == "none" else int(args[2])
            await st.cmd({"cmd": "set_pick", "section": int(args[0]),
                          "ch": int(args[1]), "loop": lid})
            print(json.dumps({"ok": True}))
        elif cmd == "fx":
            await st.cmd({"cmd": "set_fx", "ch": int(args[0]), "key": args[1],
                          "value": json.loads(args[2])})
            print(json.dumps({"ok": True}))
        elif cmd == "export":
            await st._ws.send_json({"cmd": "export"})
            while True:
                m = await st._ws.receive()
                if m.type == aiohttp.WSMsgType.TEXT:
                    j = m.json()
                    if j.get("type") == "exported":
                        print(json.dumps(j))
                        break
        elif cmd == "raw":
            await st.cmd(json.loads(args[0]))
        else:
            print(f"unknown command: {cmd}", file=sys.stderr)
            return 1
    return 0


def _find_loop(state, loop_id):
    for bank in state["track"]["banks"].values():
        for lp in bank:
            if lp["id"] == loop_id:
                return lp
    raise SystemExit(f"loop {loop_id} not found")


def main():
    try:
        sys.exit(asyncio.run(_main(sys.argv[1:])))
    except ConnectionRefusedError:
        print("House Studio is not running (start it: python -m housestudio)",
              file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
