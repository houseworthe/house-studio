# House Studio 🏠🎧

> **WIP — feel the AGI.** I'm building my own DAW for house music, and my own instruments to play it on.

![House Studio](screenshot.png)

House Studio is a browser-controlled groovebox built around how house tracks actually get made: **8-bar loops, layered into sections, arranged like a DJ set**. Plug in a MIDI controller, jam drums on the pads, play basslines on the keys, and sculpt the arrangement by turning tracks on and off across sections.

## What's in here

- **Loop-first sequencer** — every track is a bank of 8-bar loops; sections pick which loop plays; edits fork per-section automatically
- **8-bar arrangement** — duplicate sections, double-click tracks on/off, drag to reorder, build the classic house arc
- **Pads + keys** — MPK Mini (or any MIDI controller): pads fire drum tracks (drag any track onto any pad), keys play any sample chromatically or the built-in synth bass
- **Scale-locked piano roll** — pick root + scale (minor / dorian / pentatonic / blues / major), the roll only shows in-key notes, recorded notes snap to scale
- **Sample browser** — your whole one-shot library in the sidebar; click to assign (and audition)
- **Per-track FX** — low-cut EQ with draggable nodes over a live spectrum, tempo-synced delay, convolution reverb, and sidechain ducking straight off the kick
- **Mute/solo, volume knobs, loop length (1/2/4/8 bars), bar-fill and half-duplicate tools, undo/redo, autosave**

## Under the hood

Python + numpy doing all the audio: a sample-accurate sequencer clock with swing, ~48kHz / 128-sample buffers for low-latency pad response, RBJ biquad EQ, FFT-convolution reverb — no audio frameworks, just math. A local aiohttp server serves the UI and syncs state over WebSockets.

```bash
pip install -r requirements.txt
python -m housestudio
# → http://127.0.0.1:8420
```

Drop one-shots in `~/Documents/Music/HouseStudio/` and they show up in the browser.

## Roadmap

More plugins, more instruments.

- **MVAVE FM1** — a 27-key 6-operator FM synth lands here in a couple weeks; building a full FM engine and editor around it
- More plugins — compressor, filter, saturation, whatever the track needs
- More instruments — sampler tricks, synth voices, drum machines
- Deeper sound customization — per-sample envelopes, pitching, layering, macro controls
- Export to stems / Ableton
