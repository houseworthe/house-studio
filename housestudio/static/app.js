"use strict";

const NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
const PENTA = [0, 3, 5, 7, 10, 12, 15, 17];
const BANK_B_ROOT = 36;
const ROLL_SPAN = 24;                 // rows visible (2 octaves)
const ROLL_BASE = 36;                 // C2 by default; sel.oct shifts it
const SCALE_CLASSES = new Set([0, 3, 5, 7, 10]);
const SCALES = { minor: [0, 2, 3, 5, 7, 8, 10], dorian: [0, 2, 3, 5, 7, 9, 10],
                 pentatonic: [0, 3, 5, 7, 10], blues: [0, 3, 5, 6, 7, 10],
                 major: [0, 2, 4, 5, 7, 9, 11] };
const CCOL = {
  kick: "var(--kick)", clap: "var(--clap)", hatc: "var(--hatc)",
  hato: "var(--hato)", perc: "var(--perc)", bass: "var(--bass)",
  extra1: "#63e6be", extra2: "#ffd43b", extra3: "#ff922b", extra4: "#e599f7",
};
const $ = (id) => document.getElementById(id);

let S = null;                      // {track, engine} from server
let sel = { ch: null, loop: null, barB: 0, oct: 0, view: "one" };
let ph = { step: -1, section: 0, playing: false, params: {}, held: [], flash: [] };
let SAMPLES = [];
let samplesLoaded = false;
let lastRev = null;
let pendingFork = null;
let ws;

function send(o) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(o)); }

function connect() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.type === "state") {
      S = m;
      if (pendingFork) {
        const sec = S.track.sections.find((s) => s.id === pendingFork.section);
        const pick = sec && sec.picks[String(pendingFork.ch)];
        if (pick != null) sel.loop = pick;
        else keepSelectionValid();
        pendingFork = null;
      } else {
        keepSelectionValid();
      }
      render();
    } else if (m.type === "spec") {
      EqView.spec[m.ch] = m.bins;
      if (m.ch === sel.ch) EqView.redraw();
    } else if (m.type === "exported") {
      const b = $("banner");
      b.hidden = false;
      b.textContent = m.error ? `export failed: ${m.error}` : `\u2913 exported ${m.dur}s \u2192 ${m.path}`;
      setTimeout(() => { if (!S?.engine?.learn) b.hidden = true; }, 6000);
    } else if (m.type === "wave") {
      FxWave.set(m.ch, m.peaks, m.dur);
      if (m.ch === sel.ch) {
        const cv = document.getElementById("wfc");
        const c = chan(m.ch);
        if (cv && c) FxWave.draw(c, cv);
      }
    } else if (m.type === "samples") {
      SAMPLES = m.items;
      samplesLoaded = true;
      if (samplesLoaded) renderSampleBrowser();
  if (samplesLoaded) renderSampleBrowser();
      renderSampleBrowser();
    } else if (m.type === "playhead") {
      updatePlayhead(m);
    }
  };
  ws.onclose = () => setTimeout(connect, 800);
}

// ---- helpers -------------------------------------------------------------
function chan(cid) { return S.track.channels.find((c) => c.id === cid) || null; }
function col(c) { return CCOL[c?.color] || "var(--perc)"; }
function rollLow() { return ROLL_BASE + 12 * sel.oct; }
function rollHigh() { return rollLow() + ROLL_SPAN - 1; }
function noteName(n) { return NOTE_NAMES[n % 12] + (Math.floor(n / 12) - 1); }

function keepSelectionValid() {
  if (!S) return;
  if (!chan(sel.ch)) sel.ch = S.track.channels[0]?.id ?? null;
  const c = chan(sel.ch);
  if (!c) return;
  const bank = S.track.banks[String(c.id)] || [];
  if (!bank.some((l) => l.id === sel.loop)) sel.loop = bank[0] ? bank[0].id : null;
}

function curLoop() {
  if (!S || sel.ch == null) return null;
  return (S.track.banks[String(sel.ch)] || []).find((l) => l.id === sel.loop) || null;
}

// ---- render --------------------------------------------------------------
function render() {
  if (sel.ch != null && ws && ws.readyState === 1) {
    send({ cmd: "select", ch: sel.ch });
  }
  renderPads();
  renderKnobs();
  renderArrangement();
  renderEditor();
  if (samplesLoaded) renderSampleBrowser();
  renderFx();
  renderTransport();
  if (!samplesLoaded) send({ cmd: "get_samples", ch: sel.ch });
}


// ---- pads panel ------------------------------------------------------------
function renderPads() {
  const wrap = $("padpanel");
  wrap.replaceChildren();
  const pm = S.engine.pad_map || [];
  const grid = document.createElement("div");
  grid.className = "padgrid";
  for (let i = 0; i < 8; i++) {
    const c = chan(pm[i]);
    const t = document.createElement("button");
    t.className = "padtile";
    t.dataset.pad = i + 1;
    if (c) {
      t.style.background = col(c);
      t.textContent = c.name;
      t.dataset.cid = c.id;
      if (S.engine.pad_mute_mode) {
        t.classList.toggle("off", (S.engine.muted || []).includes(c.id));
        t.title = `${c.name} — press to toggle on/off · knob ${i + 1} rides volume`;
        t.onclick = () => send({ cmd: "toggle_mute", ch: c.id });
      } else {
        t.title = `${c.name} — click to audition · drag a track here to swap`;
        t.onclick = () => send({ cmd: "audition", ch: c.id });
      }
    } else {
      t.classList.add("dim");
      t.textContent = "\u2014";
      t.title = "click to assign the selected track — or drag one here";
      t.onclick = () => {
        const sc = chan(sel.ch);
        if (sc && sc.kind === "audio") send({ cmd: "set_pad", pad: i, ch: sc.id });
        render();
      };
    }
    t.ondragover = (e) => { e.preventDefault(); t.classList.add("dragover"); };
    t.ondragleave = () => t.classList.remove("dragover");
    t.ondrop = (e) => {
      e.preventDefault();
      t.classList.remove("dragover");
      try {
        const d = JSON.parse(e.dataTransfer.getData("text/plain"));
        if (d.ch != null) send({ cmd: "set_pad", pad: i, ch: d.ch });
      } catch { /* bad payload */ }
    };
    grid.append(t);
  }
  wrap.append(grid);

  const list = document.createElement("div");
  list.className = "chchips";
  for (const c of S.track.channels) {
    const chip = document.createElement("div");
    chip.className = "chchip";
    chip.textContent = c.name;
    chip.style.borderColor = col(c);
    chip.style.color = col(c);
    chip.draggable = true;
    chip.title = `${c.name} — drag onto a pad or a knob`;
    chip.ondragstart = (e) => {
      e.dataTransfer.setData("text/plain", JSON.stringify({ ch: c.id }));
      e.dataTransfer.effectAllowed = "move";
      document.body.classList.add("dragch");
    };
    chip.ondragend = () => document.body.classList.remove("dragch");
    chip.onclick = () => {
      sel.ch = c.id;
      const bank = S.track.banks[String(c.id)] || [];
      if (!bank.some((l) => l.id === sel.loop)) sel.loop = (bank[0] || {}).id ?? null;
      render();
    };
    list.append(chip);
  }
  wrap.append(list);

  const lr = document.createElement("div");
  lr.className = "learnrow";
  const b1 = document.createElement("button");
  b1.className = "tbtn";
  b1.textContent = "pads";
  b1.title = "re-map pads: hit pads 1\u21928 on bank A, then bank B";
  b1.onclick = () => send({ cmd: "learn_pads" });
  const b2 = document.createElement("button");
  b2.className = "tbtn";
  b2.textContent = "knobs";
  b2.title = "re-map knobs: turn K1\u2192K8 left to right";
  b2.onclick = () => send({ cmd: "learn_knobs" });
  const b3 = document.createElement("button");
  b3.className = "tbtn" + (S.engine.pad_mute_mode ? " on" : "");
  b3.textContent = "mutes";
  b3.title = "pads toggle tracks on/off (knobs keep riding volumes)";
  b3.onclick = () => send({ cmd: "pad_mode", v: !S.engine.pad_mute_mode });
  lr.append(b1, b2, b3);
  wrap.append(lr);
}

function renderKnobs() {
  const el = $("knobpanel");
  el.replaceChildren();
  (S.engine.knob_map || []).forEach((fn, i) => {
    const row = document.createElement("div");
    row.className = "knobrow";
    row.dataset.knob = i;
    const k = document.createElement("span");
    k.textContent = `K${i + 1}`;
    const nm = document.createElement("span");
    nm.className = "kname";
    nm.textContent = fn == null ? "drop track" : (chan(fn)?.name || "\u2014");
    const bar = document.createElement("div");
    bar.className = "kbar grabbable";
    bar.title = "drag to set volume";
    const fill = document.createElement("i");
    bar.append(fill);
    bar.onmousedown = (e) => {
      if (fn == null) return;
      e.stopPropagation();
      e.preventDefault();
      const setFrom = (ev) => {
        const r = bar.getBoundingClientRect();
        const frac = Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width));
        fill.style.inlineSize = Math.round(frac * 100) + "%";
        const now = performance.now();
        if (now - (bar._last || 0) > 80) {
          bar._last = now;
          send({ cmd: "set_gain", ch: fn, v: 0.05 + frac * 0.95 });
        }
      };
      setFrom(e);
      const mv = (ev) => setFrom(ev);
      const up = () => {
        window.removeEventListener("mousemove", mv);
        window.removeEventListener("mouseup", up);
      };
      window.addEventListener("mousemove", mv);
      window.addEventListener("mouseup", up);
    };
    row.append(k, nm, bar);
    row.title = fn == null ? "click to assign the selected track — or drag one here"
      : `${nm.textContent} volume — click to assign the selected track · right-click to clear`;
    row.onclick = () => {
      if (sel.ch != null) send({ cmd: "set_knob", knob: i, ch: sel.ch });
    };
    row.ondragenter = (e) => e.preventDefault();
    row.ondragover = (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      row.classList.add("dragover");
    };
    row.ondragleave = () => row.classList.remove("dragover");
    row.ondrop = (e) => {
      e.preventDefault();
      row.classList.remove("dragover");
      try {
        const d = JSON.parse(e.dataTransfer.getData("text/plain"));
        if (d.ch != null) send({ cmd: "set_knob", knob: i, ch: d.ch });
      } catch { /* bad payload */ }
    };
    row.oncontextmenu = (e) => {
      e.preventDefault();
      send({ cmd: "set_knob", knob: i, ch: null });
    };
    el.append(row);
  });
  updateKnobBars();
}

function knobValue(fn) {
  if (fn == null) return 0;
  return (((ph.params || {}).ch_gain || {})[String(fn)] - 0.05) / 0.95;
}

function updateKnobBars() {
  if (!S) return;
  const rows = document.querySelectorAll(".knobrow");
  (S.engine.knob_map || []).forEach((fn, i) => {
    const bar = rows[i]?.querySelector(".kbar i");
    if (bar) bar.style.inlineSize = Math.round(knobValue(fn) * 100) + "%";
  });
}

let sampleView = "folders";   // folders | all | fav
let sampleSearch = "";
const openFolders = new Set();

const FOLDER_ICON = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>';
const HEART_ICON = '<svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/></svg>';

function sampleRows(container, items) {
  const cur = (S.engine.sample_of || {})[String(sel.ch)] || "";
  for (const it of items) {
    const row = document.createElement("div");
    row.className = "samrow";
    const nm = document.createElement("span");
    nm.className = "samname" + (it.path === cur ? " cur" : "");
    nm.textContent = (it.loop ? "\u2913 " : "") + it.name;
    row.title = it.loop
      ? `${it.path} · loop${it.lbpm ? " @ " + it.lbpm + " BPM" : ""} — click to drop into the groove`
      : `${it.path} · ${it.kb}KB — click to load · double-click to rename`;
    row.onclick = () => send({ cmd: it.loop ? "set_loop" : "set_sample", ch: sel.ch, path: it.path });
    row.ondblclick = (e) => {
      if (e.target.closest(".heart")) return;
      const inp = document.createElement("input");
      inp.className = "srename";
      inp.value = it.name;
      nm.replaceChildren(inp);
      inp.focus();
      inp.select();
      const done = (commit) => {
        if (commit && inp.value.trim() && inp.value.trim() !== it.name) {
          send({ cmd: "sample_rename", path: it.path, name: inp.value.trim() });
        }
        refreshSamples();
      };
      inp.onblur = () => done(true);
      inp.onkeydown = (ev) => {
        if (ev.key === "Enter") done(true);
        if (ev.key === "Escape") done(false);
        ev.stopPropagation();
      };
    };
    row.draggable = true;
    row.ondragstart = (e) => {
      e.dataTransfer.setData("text/plain", JSON.stringify({ sample: it.path }));
      e.dataTransfer.effectAllowed = "move";
    };
    const heart = document.createElement("button");
    heart.className = "heart" + (it.fav ? " on" : "");
    heart.innerHTML = HEART_ICON;
    heart.title = it.fav ? "unfavorite" : "favorite";
    heart.onclick = (e) => {
      e.stopPropagation();
      send({ cmd: "sample_fav", path: it.path, v: !it.fav });
    };
    row.append(nm, heart);
    container.append(row);
  }
}

function refreshSamples() {
  send({ cmd: "get_samples", ch: sel.ch });
}

function renderSampleBrowser() {
  const panel = $("samplebrowser");
  if (!panel || !S) return;
  panel.replaceChildren();
  const c = chan(sel.ch);

  const ctrl = document.createElement("div");
  ctrl.className = "samctrl";
  const mk = (label, view, title) => {
    const b = document.createElement("button");
    b.className = "sambtn" + (sampleView === view ? " on" : "");
    b.textContent = label;
    b.title = title;
    b.onclick = () => { sampleView = view; renderSampleBrowser(); };
    return b;
  };
  ctrl.append(mk("All", "all", "every sample, flat"),
              mk("\u2665", "fav", "your favorites"));
  const search = document.createElement("input");
  search.className = "samsearch";
  search.type = "search";
  search.placeholder = "search";
  search.value = sampleSearch;
  search.oninput = () => {
    sampleSearch = search.value.toLowerCase();
    if (sampleSearch) sampleView = "all";
    renderSampleBrowser();
  };
  ctrl.append(search);
  panel.append(ctrl);

  const list = document.createElement("div");
  list.className = "samlist";
  const q = sampleSearch.trim();
  const match = (it) => !q || it.path.toLowerCase().includes(q);

  if (sampleView === "all" || sampleView === "fav" || q) {
    let items = SAMPLES.filter(match);
    if (sampleView === "fav" && !q) items = items.filter((i) => i.fav);
    if (c && c.kind === "midi") {
      const sb = document.createElement("div");
      sb.className = "samrow special";
      sb.textContent = "\u21aa synth bass";
      sb.title = "play the synthesized bass on the keys";
      sb.onclick = () => send({ cmd: "clear_instr", ch: sel.ch });
      list.append(sb);
    } else if (c) {
      const syn = document.createElement("div");
      syn.className = "samrow special";
      syn.textContent = "\u21aa synth one-shot";
      syn.title = "use a synthesized drum sound on this channel";
      syn.onclick = () => send({ cmd: "set_synth", ch: sel.ch, sound: "perc" });
      const keys = document.createElement("div");
      keys.className = "samrow special";
      keys.textContent = "\u266a keys / piano roll";
      keys.title = "make this a MIDI channel: play it with the keys";
      keys.onclick = () => send({ cmd: "set_kind", ch: sel.ch, kind: "midi" });
      list.append(syn, keys);
    }
    sampleRows(list, items);
  } else {
    const folders = new Map();
    for (const it of SAMPLES) {
      const f = it.path.includes("/") ? it.path.split("/")[0] : "(loose)";
      if (!folders.has(f)) folders.set(f, []);
      folders.get(f).push(it);
    }
    const entries = [...folders.entries()]
      .sort((a, b) => (a[0] === "(loose)") - (b[0] === "(loose)") || a[0].localeCompare(b[0]));
    for (const [f, items] of entries) {
      const fol = document.createElement("div");
      fol.className = "sfolder";
      const head = document.createElement("div");
      head.className = "sfhead";
      head.innerHTML = `${FOLDER_ICON}<span class="sfname">${f}</span><span class="sfcount">${items.length}</span>`;
      head.title = `${f} — ${items.length} samples · click to open/close · double-click to rename · drop samples here`;
      head.onclick = () => { openFolders.has(f) ? openFolders.delete(f) : openFolders.add(f); renderSampleBrowser(); };
      head.ondblclick = (e) => {
        if (e.target.tagName === "INPUT") return;
        const inp = document.createElement("input");
        inp.className = "srename";
        inp.value = f;
        head.replaceChildren(inp);
        inp.focus();
        inp.select();
        const done = (commit) => {
          if (commit && inp.value.trim() && inp.value.trim() !== f) {
            send({ cmd: "folder_rename", folder: f, name: inp.value.trim() });
            setTimeout(refreshSamples, 300);
          } else {
            renderSampleBrowser();
          }
        };
        inp.onblur = () => done(true);
        inp.onkeydown = (ev) => {
          if (ev.key === "Enter") done(true);
          if (ev.key === "Escape") done(false);
          ev.stopPropagation();
        };
      };
      head.ondragover = (e) => { e.preventDefault(); head.classList.add("dragover"); };
      head.ondragleave = () => head.classList.remove("dragover");
      head.ondrop = (e) => {
        e.preventDefault();
        head.classList.remove("dragover");
        try {
          const d = JSON.parse(e.dataTransfer.getData("text/plain"));
          if (d.sample && d.sample.split("/")[0] !== f) {
            send({ cmd: "sample_move", path: d.sample, folder: f });
            setTimeout(refreshSamples, 300);
          }
        } catch { /* bad payload */ }
      };
      fol.append(head);
      if (openFolders.has(f)) sampleRows(fol, items);
      list.append(fol);
    }
  }
  panel.append(list);
}


function renderArrangement() {
  const tools = $("arrtools");
  tools.replaceChildren();
  const mk = (text, title, fn) => {
    const b = document.createElement("button");
    b.className = "atool";
    b.textContent = text;
    b.title = title;
    b.onclick = fn;
    return b;
  };
  tools.append(mk("+S", "add a section duplicating the last one",
    () => send({ cmd: "add_section", clone: S.track.sections[S.track.sections.length - 1].id })));
  tools.append(mk("\u{1F3E0}", "reset to the classic house base groove",
    () => send({ cmd: "reset_house" })));
  const sp = document.createElement("div");
  sp.className = "spacer";
  tools.append(sp);
  tools.append(mk("+ audio", "new track that plays a sample on the grid",
    () => send({ cmd: "add_channel", name: "AUD", kind: "audio" })));
  tools.append(mk("+ MIDI", "new track: drop a sample on it, play the keys, record notes",
    () => send({ cmd: "add_channel", name: "MIDI", kind: "midi" })));

  const secs = S.track.sections;
  const head = $("arrhead");
  const grid = $("arrgrid");
  const cols = `112px repeat(${secs.length}, minmax(100px, 1fr))`;
  head.style.gridTemplateColumns = cols;
  grid.style.gridTemplateColumns = cols;
  head.replaceChildren();
  grid.replaceChildren();

  const corner = document.createElement("div");
  corner.className = "chlab";
  corner.textContent = "8 bars";
  head.append(corner);
  secs.forEach((sec) => {
    const h = document.createElement("div");
    h.className = "shead";
    h.dataset.sec = sec.id;
    h.textContent = `${sec.name}`;
    h.title = "double-click to remove this section";
    h.oncontextmenu = (e) => {
      e.preventDefault();
      send({ cmd: "del_section", section: sec.id });
    };
    h.ondblclick = (e) => {
      e.preventDefault();
      send({ cmd: "del_section", section: sec.id });
    };
    head.append(h);
  });

  for (const c of S.track.channels) {
    const lab = document.createElement("div");
    lab.className = "chlab";
    lab.style.color = col(c);
    const nm = document.createElement("span");
    nm.textContent = c.name;
    nm.title = "drag to reorder \u00b7 double-click to rename";
    nm.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      const startY = e.clientY;
      const cid = c.id;
      let moved = false;
      let marker = null;
      const rowsOf = () => [...document.querySelectorAll("#arrgrid .chlab")];
      const mv = (ev) => {
        if (!moved && Math.abs(ev.clientY - startY) < 5) return;
        if (!moved) {
          moved = true;
          nm.style.opacity = 0.4;
          marker = document.createElement("div");
          marker.id = "reordermark";
          document.getElementById("app").append(marker);
        }
        const rows = rowsOf();
        let idx = rows.length - 1;
        for (let i = 0; i < rows.length; i++) {
          const r = rows[i].getBoundingClientRect();
          if (ev.clientY < r.top + r.height / 2) { idx = i; break; }
        }
        const r = rows[idx].getBoundingClientRect();
        marker.style.cssText = `position:fixed;left:${Math.round(r.left)}px;` +
          `top:${Math.round(idx === 0 ? r.top - 2 : r.bottom - 2)}px;` +
          `width:${Math.round(r.width)}px;height:3px;background:#fff;` +
          "border-radius:2px;z-index:50;pointer-events:none;";
        marker.dataset.to = String(idx);
      };
      const up = () => {
        window.removeEventListener("mousemove", mv);
        window.removeEventListener("mouseup", up);
        if (moved) {
          nm.style.opacity = "";
          const to = +(marker?.dataset.to ?? -1);
          marker?.remove();
          if (to >= 0) send({ cmd: "move_channel", ch: cid, to });
        }
      };
      window.addEventListener("mousemove", mv);
      window.addEventListener("mouseup", up);
    });
    nm.ondblclick = (e) => {
      e.stopPropagation();
      const input = document.createElement("input");
      input.className = "tabedit";
      input.value = c.name;
      input.maxLength = 12;
      nm.replaceWith(input);
      input.focus();
      input.select();
      const commit = () => send({ cmd: "rename_channel", ch: c.id, name: input.value });
      input.onblur = commit;
      input.onkeydown = (ev) => {
        if (ev.key === "Enter") input.blur();
        if (ev.key === "Escape") { input.onblur = null; render(); }
        ev.stopPropagation();
      };
    };
    lab.append(nm);
    const mb = document.createElement("span");
    mb.className = "msbtn m" + (S.engine.muted?.includes(c.id) ? " on" : "");
    mb.textContent = "M";
    mb.title = `mute ${c.name}`;
    mb.onclick = (e) => {
      e.stopPropagation();
      send({ cmd: "mute", ch: c.id, v: !S.engine.muted?.includes(c.id) });
    };
    lab.append(mb);
    const sb = document.createElement("span");
    sb.className = "msbtn s" + (S.engine.solo?.includes(c.id) ? " on" : "");
    sb.textContent = "S";
    sb.title = `solo ${c.name}`;
    sb.onclick = (e) => {
      e.stopPropagation();
      send({ cmd: "solo", ch: c.id, v: !S.engine.solo?.includes(c.id) });
    };
    lab.append(sb);
    const dupd = document.createElement("span");
    dupd.className = "del";
    dupd.textContent = "\u2398";
    dupd.title = `duplicate the ${c.name} track`;
    dupd.onclick = (e) => {
      e.stopPropagation();
      send({ cmd: "dup_channel", ch: c.id });
    };
    lab.append(dupd);
    const del = document.createElement("span");
    del.className = "del";
    del.textContent = "\u2715";
    del.title = `delete the ${c.name} track`;
    del.onclick = (e) => {
      e.stopPropagation();
      send({ cmd: "del_channel", ch: c.id });
    };
    lab.append(del);
    grid.append(lab);

    for (const sec of secs) {
      const pick = sec.picks[String(c.id)] ?? sec.picks[c.id];
      const lp = (S.track.banks[String(c.id)] || []).find((l) => l.id === pick);
      const cell = document.createElement("div");
      cell.className = "cell" + (lp ? " has" : "");
      cell.dataset.sec = sec.id;
      if (lp) {
        cell.style.borderColor = col(c);
        const blk = document.createElement("span");
        blk.className = "block";
        blk.style.background = col(c);
        blk.textContent = lp.name;
        cell.append(blk);
      } else {
        cell.textContent = "\u2013";
      }
      cell.title = lp ? "click = edit \u00b7 double-click = on/off \u00b7 right-click = clear"
                      : "click or double-click = turn this track on here";
      cell.onclick = (e) => {
        if (e.altKey) {
          send({ cmd: "set_pick", section: sec.id, ch: c.id, loop: null });
          return;
        }
        if (lp) {
          if (c.id === sel.ch && sel.loop === lp.id) return;  // keep DOM for dblclick
          sel.ch = c.id;
          pendingFork = { section: sec.id, ch: c.id };
          send({ cmd: "fork_edit", section: sec.id, ch: c.id });
        } else {
          const bank = S.track.banks[String(c.id)] || [];
          const lid = c.id === sel.ch && sel.loop != null
            ? sel.loop
            : (bank[0] || {}).id ?? null;
          if (lid != null) send({ cmd: "set_pick", section: sec.id, ch: c.id, loop: lid });
        }
      };
      cell.ondblclick = (e) => {
        e.preventDefault();
        if (lp) {
          send({ cmd: "set_pick", section: sec.id, ch: c.id, loop: null });
        } else {
          const bank = S.track.banks[String(c.id)] || [];
          const lid = c.id === sel.ch && sel.loop != null
            ? sel.loop
            : (bank[0] || {}).id ?? null;
          if (lid != null) send({ cmd: "set_pick", section: sec.id, ch: c.id, loop: lid });
        }
      };
      cell.oncontextmenu = (e) => {
        e.preventDefault();
        send({ cmd: "set_pick", section: sec.id, ch: c.id, loop: null });
      };
      cell.ondragover = (e) => { e.preventDefault(); cell.classList.add("dragover"); };
      cell.ondragleave = () => cell.classList.remove("dragover");
      cell.ondrop = (e) => {
        e.preventDefault();
        cell.classList.remove("dragover");
        try {
          const d = JSON.parse(e.dataTransfer.getData("text/plain"));
          if (d.ch === c.id) send({ cmd: "set_pick", section: sec.id, ch: c.id, loop: d.loop });
        } catch { /* bad payload */ }
      };
      grid.append(cell);
    }
  }
}

// ---- editor -----------------------------------------------------------------
function renderEditor() {
  const lp = curLoop();
  const head = $("edhead");
  const grid = $("edgrid");
  const bassEl = $("edbass");
  head.replaceChildren();

  const c = chan(sel.ch);
  const isMidi = c?.kind === "midi";
  const overlay = sel.view === "all" && !isMidi;
  const title = document.createElement("span");
  title.className = "title";
  title.style.color = col(c);
  title.textContent = c ? c.name : "—";
  head.append(title);


  grid.hidden = isMidi;
  bassEl.hidden = !isMidi;
  if (!lp) return;

  const grp = document.createElement("div");
  grp.className = "edbtns";
  if (!isMidi) {
    const tog = document.createElement("button");
    tog.className = "tbtn" + (overlay ? " armed" : "");
    tog.textContent = overlay ? "\u25c9" : "\u25cb";
    tog.title = "overlay the other tracks' notes on this grid";
    tog.onclick = () => { sel.view = overlay ? "one" : "all"; render(); };
    grp.append(tog);
  }
  const bars = document.createElement("button");
  bars.className = "tbtn";
  bars.textContent = `${lp.bars || 8}b`;
  bars.title = "loop length — click to cycle 1/2/4/8 bars";
  bars.onclick = () => {
    const next = { 1: 2, 2: 4, 4: 8, 8: 1 }[lp.bars || 8] ?? 8;
    send({ cmd: "set_bars", loop: lp.id, bars: next });
  };
  grp.append(bars);
  const fill = document.createElement("button");
  fill.className = "tbtn";
  fill.textContent = "\u25a6";
  fill.title = "fill every bar of this loop with the current bar";
  fill.onclick = () => send({ cmd: "fill_bars", loop: lp.id, bar: sel.barB });
  grp.append(fill);
  const dup = document.createElement("button");
  dup.className = "tbtn";
  dup.textContent = "\u29c9";
  dup.title = "copy the first half of the loop onto the second half";
  dup.onclick = () => send({ cmd: "dup_half", loop: lp.id });
  grp.append(dup);
  const clear = document.createElement("button");
  clear.className = "tbtn";
  clear.textContent = "\u232b";
  clear.title = "erase everything in this loop";
  clear.onclick = () => send({ cmd: "clear_loop", loop: lp.id });
  grp.append(clear);
  head.append(grp);

  if (isMidi) {
    renderPianoRoll(bassEl, lp);
    return;
  }

  grid.replaceChildren();
  grid.style.color = col(c);
  const sec = S.track.sections[ph.section] || S.track.sections[0];
  const others = [];
  for (const c2 of S.track.channels) {
    if (c2.kind !== "audio" || c2.id === c.id) continue;
    const l2 = sec ? (S.track.banks[String(c2.id)] || []).find(
      (l) => l.id === (sec.picks[String(c2.id)] ?? sec.picks[c2.id])) : null;
    if (l2) others.push([c2, l2]);
  }
  const rows = lp.bars || 8;
  for (let bar = 0; bar < rows; bar++) {
    const lab = document.createElement("div");
    lab.className = "barlab";
    lab.dataset.barlab = bar;
    lab.textContent = `${bar + 1}`;
    grid.append(lab);
    for (let st = 0; st < 16; st++) {
      const idx = bar * 16 + st;
      const v = lp.steps[idx];
      const slot = document.createElement("div");
      slot.className = "slot" + (overlay ? " ov" : "");
      if (overlay) {
        const gs = document.createElement("div");
        gs.className = "ghosts";
        for (const [c2, l2] of others) {
          if (l2.steps[idx] > 0) {
            const g = document.createElement("div");
            g.className = "gmark";
            g.style.background = col(c2);
            g.title = c2.name;
            gs.append(g);
          }
        }
        slot.append(gs);
      }
      const cell = document.createElement("div");
      cell.className = "step" + (v > 0 ? " on" : "") + (v >= 0.95 ? " acc" : "");
      cell.dataset.step = idx;
      slot.append(cell);
      grid.append(slot);
    }
  }
}

// ---- piano roll (MIDI channels) -----------------------------------------------
let rollRowOf = null;  // set by renderPianoRoll: midi -> row
function rowOfFor(m) { return rollRowOf ? rollRowOf.get(m) : null; }

function renderPianoRoll(el, lp) {
  el.replaceChildren();
  const hint = document.createElement("p");
  hint.className = "hint";
  hint.textContent = lp.notes.length
    ? "drag to draw · click a note to remove"
    : "drag to draw · or ● REC and play the keys";
  el.append(hint);

  const controls = document.createElement("div");
  controls.className = "bartabs";
  const dn = document.createElement("button");
  dn.textContent = "\u25bc";
  dn.title = "roll down one octave";
  dn.onclick = () => { if (sel.oct > -2) { sel.oct--; render(); } };
  const up = document.createElement("button");
  up.textContent = "\u25b2";
  up.title = "roll up one octave";
  up.onclick = () => { if (sel.oct < 3) { sel.oct++; render(); } };
  const octlab = document.createElement("span");
  octlab.className = "octlab";
  octlab.textContent = noteName(rollLow()) + "\u2013" + noteName(rollHigh());
  controls.append(dn, up, octlab);
  const c = chan(sel.ch);
  const scalePcs = (c && SCALES[c.scale_name]) || null;
  const inScale = (m) => !scalePcs ||
    scalePcs.includes((((m - (c.scale_root || 0)) % 12) + 12) % 12);
  if (scalePcs) {
    const rootSel = document.createElement("select");
    rootSel.className = "scalesel";
    NOTE_NAMES.forEach((n, i) => {
      const o = document.createElement("option");
      o.value = i; o.textContent = n;
      if (i === (c.scale_root || 0)) o.selected = true;
      rootSel.append(o);
    });
    rootSel.title = "scale root";
    rootSel.onchange = () => send({ cmd: "set_scale", ch: sel.ch, root: +rootSel.value });
    const scSel = document.createElement("select");
    scSel.className = "scalesel";
    for (const k of Object.keys(SCALES)) {
      const o = document.createElement("option");
      o.value = k; o.textContent = k;
      if (k === c.scale_name) o.selected = true;
      scSel.append(o);
    }
    scSel.title = "scale — the roll only shows these notes";
    scSel.onchange = () => send({ cmd: "set_scale", ch: sel.ch, name: scSel.value });
    controls.append(rootSel, scSel);
  }

  const nb = lp.bars || 8;
  if (sel.barB >= nb) sel.barB = 0;
  const nav = document.createElement("div");
  nav.className = "barnav";
  const prev = document.createElement("button");
  prev.textContent = "\u2039";
  prev.title = "previous bar";
  prev.onclick = () => { sel.barB = (sel.barB + nb - 1) % nb; render(); };
  const lab2 = document.createElement("span");
  lab2.className = "blab";
  lab2.id = "barnavlab";
  lab2.textContent = `bar ${sel.barB + 1}/${nb}`;
  const next = document.createElement("button");
  next.textContent = "\u203a";
  next.title = "next bar";
  next.onclick = () => { sel.barB = (sel.barB + 1) % nb; render(); };
  nav.append(prev, lab2, next);
  controls.append(nav);
  el.append(controls);

  const roll = document.createElement("div");
  roll.id = "roll";
  const rowOf = new Map();
  let r = 0;
  for (let midi = rollHigh(); midi >= rollLow(); midi--) {
    if (!inScale(midi)) continue;
    r += 1;
    rowOf.set(midi, r);
    const lab = document.createElement("div");
    lab.className = "rlab" + (scalePcs ? "" : (SCALE_CLASSES.has(midi % 12) ? " scale" : ""));
    lab.style.gridRow = r;
    lab.dataset.midi = midi;
    lab.textContent = noteName(midi);
    roll.append(lab);
    for (let col = 0; col < 16; col++) {
      const cell = document.createElement("div");
      cell.className = "rcell" + (col % 4 === 0 ? " beat" : "");
      cell.style.gridRow = r;
      cell.style.gridColumn = col + 2;
      cell.dataset.midi = midi;
      cell.dataset.col = col;
      roll.append(cell);
    }
  }
  roll.style.gridTemplateRows = `repeat(${r}, minmax(20px, 1fr))`;
  rollRowOf = rowOf;
  lp.notes.forEach((ev, i) => {
    const bar = ev.s >> 4;
    if (bar !== sel.barB || ev.n < rollLow() || ev.n > rollHigh()) return;
    const col = ev.s % 16;
    const n = document.createElement("div");
    n.className = "pnote";
    const rn = rowOf.get(ev.n);
    if (rn == null) return;  // off-scale note: hidden
    n.style.gridRow = rn;
    n.style.gridColumn = `${col + 2} / span ${Math.min(ev.d, 16 - col)}`;
    n.dataset.i = i;
    n.dataset.d = ev.d;
    n.title = `${noteName(ev.n)} · ${ev.d} step${ev.d > 1 ? "s" : ""} — click removes · drag right edge to resize`;
    n.oncontextmenu = (e) => e.preventDefault();
    roll.append(n);
  });
  el.append(roll);
}

// ---- fx panel (right sidebar) ------------------------------------------------
function renderFx() {
  const el = $("fxpanel");
  el.replaceChildren();
  const c = chan(sel.ch);
  if (!c) return;
  const fx = c.fx || {};

  const name = document.createElement("h2");
  name.textContent = c.name;
  name.style.color = col(c);
  el.append(name);

  // sample viewer (audio channels / midi instruments with a sample)
  if (!FxWave.buf(c.id)) send({ cmd: "get_wave", ch: c.id });
  if (FxWave.buf(c.id)) {
    const h = document.createElement("h2");
    h.textContent = "Sample";
    el.append(h);
    const cv = document.createElement("canvas");
    cv.id = "wfc";
    el.append(cv);
    FxWave.draw(c, cv);
    const setStart = (e) => {
      const r = cv.getBoundingClientRect();
      const frac = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
      send({ cmd: "set_fx", ch: c.id, key: "start", value: frac });
    };
    let drag = false;
    cv.ondblclick = (e) => {
      const [x, y, w, h] = pos(e);
      const eq = { ...this._eq };
      for (const k of ["b1", "b2", "b3"]) {
        if (!eq[k]) {
          eq[k] = { freq: Math.round(this.xToF(x, w)),
                    gain: Math.round(this.yToG(y, h) * 10) / 10 };
          this._eq = eq;
          this.redraw();
          send({ cmd: "set_fx", ch: c.id, key: "eq", value: eq });
          return;
        }
      }
    };
    cv.onmousedown = (e) => { drag = true; setStart(e); };
    cv.onmousemove = (e) => { if (drag) setStart(e); };
    window.addEventListener("mouseup", () => { drag = false; }, { once: true });
    FxWave.slider(el, c, "atk", "attack", 0, 0.2, (v) => `${Math.round(v * 1000)}ms`,
                  (v) => send({ cmd: "set_fx", ch: c.id, key: "attack", value: v }));
  }

  // EQ: spectrum canvas with draggable nodes + sidechain
  const eh = document.createElement("h2");
  eh.textContent = "EQ";
  el.append(eh);
  const eq = fx.eq || {};
  EqView.mount(el, c, eq);
  EqView.controls(el, c, eq);
  const sc = fx.sc;
  FxWave.toggle(el, "sidechain \u2192 kick", !!sc, (on) => send({
    cmd: "set_fx", ch: c.id, key: "sc",
    value: on ? { depth: sc?.depth ?? 0.7 } : null }));
  if (sc) {
    FxWave.slider(el, c, "sc", "depth", 0, 1, (v) => `${Math.round(v * 100)}%`,
                  (v) => send({ cmd: "set_fx", ch: c.id, key: "sc",
                                value: { depth: v } }));
  }

  // delay
  const dh = document.createElement("h2");
  dh.textContent = "Delay";
  el.append(dh);
  const dly = fx.delay;
  FxWave.toggle(el, "on", !!dly, (on) => send({
    cmd: "set_fx", ch: c.id, key: "delay",
    value: on ? (dly || { div: "1/8", fb: 0.35, mix: 0.3 }) : null }));
  if (dly) {
    const row = document.createElement("div");
    row.className = "fxrow";
    const lab = document.createElement("label");
    lab.textContent = "div";
    const sel2 = document.createElement("select");
    sel2.className = "fxsel";
    for (const d of ["1/16", "1/8", "1/8.", "1/4"]) {
      const o = document.createElement("option");
      o.value = d; o.textContent = d;
      if (d === (dly.div || "1/8")) o.selected = true;
      sel2.append(o);
    }
    sel2.onchange = () => send({ cmd: "set_fx", ch: c.id, key: "delay",
                                 value: { ...dly, div: sel2.value } });
    row.append(lab, sel2);
    el.append(row);
    FxWave.slider(el, c, "dfb", "fdbk", 0, 0.9, (v) => `${Math.round(v * 100)}%`,
                  (v) => send({ cmd: "set_fx", ch: c.id, key: "delay",
                                value: { ...dly, fb: v } }));
    FxWave.slider(el, c, "dmx", "mix", 0, 1, (v) => `${Math.round(v * 100)}%`,
                  (v) => send({ cmd: "set_fx", ch: c.id, key: "delay",
                                value: { ...dly, mix: v } }));
  }

  // reverb
  const rh = document.createElement("h2");
  rh.textContent = "Reverb";
  el.append(rh);
  const rev = fx.reverb;
  FxWave.toggle(el, "on", !!rev, (on) => send({
    cmd: "set_fx", ch: c.id, key: "reverb",
    value: on ? (rev || { size: 1.5, mix: 0.25 }) : null }));
  if (rev) {
    FxWave.slider(el, c, "rsz", "size", 0.2, 4, (v) => `${v.toFixed(1)}s`,
                  (v) => send({ cmd: "set_fx", ch: c.id, key: "reverb",
                                value: { ...rev, size: v } }));
    FxWave.slider(el, c, "rmx", "mix", 0, 1, (v) => `${Math.round(v * 100)}%`,
                  (v) => send({ cmd: "set_fx", ch: c.id, key: "reverb",
                                value: { ...rev, mix: v } }));
  }
}

const FxWave = {
  _bufs: {},
  buf(cid) { return this._bufs[cid] || null; },
  set(cid, peaks, dur) { this._bufs[cid] = { peaks, dur }; },
  draw(c, cv) {
    const wav = this.buf(c.id);
    if (!wav || !wav.peaks) return;
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth || 200, h = 64;
    cv.width = w * dpr; cv.height = h * dpr;
    const g = cv.getContext("2d");
    g.scale(dpr, dpr);
    g.fillStyle = "#0e0f13";
    g.fillRect(0, 0, w, h);
    const cols = wav.peaks.length;
    const css = getComputedStyle(document.documentElement);
    const varName = c.color.replace("var(--", "").replace(")", "");
    g.strokeStyle = css.getPropertyValue("--" + varName).trim() || "#4dabf7";
    g.beginPath();
    for (let x = 0; x < w; x++) {
      const [mn, mx] = wav.peaks[Math.floor((x / w) * cols)] || [0, 0];
      g.moveTo(x + 0.5, h / 2 - mx * h / 2);
      g.lineTo(x + 0.5, h / 2 - mn * h / 2);
    }
    g.stroke();
    const fx = c.fx || {};
    if (fx.start) {
      g.strokeStyle = "#fff";
      g.beginPath();
      g.moveTo(fx.start * w, 0);
      g.lineTo(fx.start * w, h);
      g.stroke();
    }
  },
  slider(el, c, id, label, min, max, fmt, oninput) {
    const row = document.createElement("div");
    row.className = "fxrow";
    const lab = document.createElement("label");
    lab.textContent = label;
    const cur = parseFloat(this._vals?.[`${c.id}:${id}`] ?? (min + max) / 2);
    const r = document.createElement("input");
    r.type = "range"; r.min = min; r.max = max; r.step = (max - min) / 200;
    r.value = cur;
    const val = document.createElement("span");
    val.className = "val";
    val.textContent = fmt(cur);
    r.oninput = () => {
      this._vals = this._vals || {};
      this._vals[`${c.id}:${id}`] = r.value;
      val.textContent = fmt(parseFloat(r.value));
      oninput(parseFloat(r.value));
    };
    row.append(lab, r, val);
    el.append(row);
  },
  toggle(el, label, on, onclick) {
    const row = document.createElement("div");
    row.className = "fxrow";
    const b = document.createElement("button");
    b.className = "fxtoggle" + (on ? " on" : "");
    b.textContent = (on ? "\u25cf " : "\u25cb ") + label;
    b.onclick = () => {
      const next = !b.classList.contains("on");
      b.classList.toggle("on", next);
      b.textContent = (next ? "\u25cf " : "\u25cb ") + label;
      onclick(next);
    };
    row.append(b);
    el.append(row);
  },
};

const EqView = {
  spec: {}, _cv: null, _c: null, _eq: null, _drag: null, _lastSend: 0,
  FMIN: 30, FMAX: 16000, GMAX: 15,
  sel: "hp",
  bands(eq) {
    const bs = [];
    if (eq.hp) bs.push({ type: "hp", freq: eq.hp, gain: 0, q: 0.7071, key: "hp" });
    for (const k of ["b1", "b2", "b3"]) {
      if (eq[k]) bs.push({ ...eq[k], type: "bell", q: eq[k].q || 1.0, key: k });
    }
    return bs;
  },
  controls(el, c, eq) {
    const row = document.createElement("div");
    row.className = "fxrow";
    for (const k of ["hp", "b1", "b2", "b3"]) {
      const b = document.createElement("button");
      b.className = "fxtoggle" + (this.sel === k ? " on" : "");
      b.textContent = k === "hp" ? "\u25c7" : k.slice(1);
      b.title = k === "hp" ? "low cut band" : `bell ${k.slice(1)}`;
      b.onclick = () => { this.sel = k; renderFx(); };
      row.append(b);
      if (k === "hp") continue;
      const mk = document.createElement("button");
      mk.className = "fxtoggle" + (eq[k] ? " on" : "");
      mk.textContent = eq[k] ? "\u25cf" : "\u25cb";
      mk.title = `toggle bell ${k.slice(1)} (or double-click the graph)`;
      mk.onclick = () => {
        const next = !eq[k];
        const eq2 = { ...eq };
        if (next) eq2[k] = { freq: 800, gain: 0, q: 1.0 };
        else eq2[k] = 0;
        send({ cmd: "set_fx", ch: c.id, key: "eq", value: eq2 });
      };
      row.append(mk);
    }
    el.append(row);
    const k = this.sel;
    const bnd = k === "hp"
      ? { freq: eq.hp || 150, gain: 0, q: 0.7071, type: "hp" }
      : (eq[k] || { freq: 800, gain: 0, q: 1.0 });
    const sendEq = (patch) => {
      const eq2 = { ...eq };
      if (k === "hp") Object.assign(eq2, patch.hp ? patch : {});
      if (k === "hp") { eq2.hp = patch.freq ?? eq.hp; }
      else { eq2[k] = { ...(eq[k] || { freq: 800, gain: 0, q: 1.0 }), ...patch }; }
      send({ cmd: "set_fx", ch: c.id, key: "eq", value: eq2 });
    };
    FxWave.slider(el, c, "qf", "freq", 30, 16000, (v) => `${Math.round(v)}Hz`,
                  (v) => sendEq({ freq: Math.round(v) }));
    if (k !== "hp") {
      FxWave.slider(el, c, "qg", "gain", -15, 15, (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)}`,
                    (v) => sendEq({ gain: v }));
      FxWave.slider(el, c, "qq", "Q", 0.3, 6, (v) => v.toFixed(1),
                    (v) => sendEq({ q: v }));
    }
  },
  coeffs(b, sr) {
    const w0 = 2 * Math.PI * b.freq / sr, cw = Math.cos(w0), sw = Math.sin(w0);
    if (b.type === "hp") {
      const q = b.q, al = sw / (2 * q);
      return [(1 + cw) / 2, -(1 + cw), (1 + cw) / 2, 1 + al, -2 * cw, 1 - al];
    }
    const A = Math.pow(10, b.gain / 40), al = sw / (2 * (b.q || 1));
    return [1 + al * A, -2 * cw, 1 - al * A, 1 + al / A, -2 * cw, 1 - al / A];
  },
  responseMag(b, f, sr) {
    const [b0, b1, b2, a0, a1, a2] = this.coeffs(b, sr);
    const w = 2 * Math.PI * f / sr, c = Math.cos(w), s = Math.sin(w);
    const c2 = Math.cos(2 * w), s2 = Math.sin(2 * w);
    const nRe = (b0 + b1 * c + b2 * c2) / a0;
    const nIm = -(b1 * s + b2 * s2) / a0;
    const dRe = (1 + a1 * c + a2 * c2) / a0;
    const dIm = -(a1 * s + a2 * s2) / a0;
    const dm = dRe * dRe + dIm * dIm || 1e-12;
    const re = (nRe * dRe + nIm * dIm) / dm;
    const im = (nIm * dRe - nRe * dIm) / dm;
    return Math.sqrt(re * re + im * im);
  },
  fToX(f, w) { return Math.log(f / this.FMIN) / Math.log(this.FMAX / this.FMIN) * w; },
  xToF(x, w) { return this.FMIN * Math.pow(this.FMAX / this.FMIN, Math.max(0, Math.min(1, x / w))); },
  gToY(g, h) { return h / 2 - (g / this.GMAX) * h / 2; },
  yToG(y, h) { return Math.max(-this.GMAX, Math.min(this.GMAX, (h / 2 - y) / (h / 2) * this.GMAX)); },
  mount(el, c, eq) {
    this._c = c; this._eq = eq;
    const cv = document.createElement("canvas");
    cv.id = "eqcv";
    el.append(cv);
    this._cv = cv;
    const hint = document.createElement("div");
    hint.className = "eqhint";
    hint.textContent = "\u25c7 cut \u00b7 \u25cf drag bells: \u2194 freq \u00b5 gain";
    el.append(hint);
    this.bind(cv, c);
    if (this.spec[c.id] === undefined) send({ cmd: "get_spec", ch: c.id });
    this.redraw();
  },
  bind(cv, c) {
    const pos = (e) => {
      const r = cv.getBoundingClientRect();
      return [e.clientX - r.left, e.clientY - r.top,
              r.width, r.height];
    };
    cv.ondblclick = (e) => {
      const [x, y, w, h] = pos(e);
      const eq = { ...this._eq };
      for (const k of ["b1", "b2", "b3"]) {
        if (!eq[k]) {
          eq[k] = { freq: Math.round(this.xToF(x, w)),
                    gain: Math.round(this.yToG(y, h) * 10) / 10 };
          this._eq = eq;
          this.redraw();
          send({ cmd: "set_fx", ch: c.id, key: "eq", value: eq });
          return;
        }
      }
    };
    cv.onmousedown = (e) => {
      const [x, y, w, h] = pos(e);
      let best = null, bd = 14;
      for (const b of this.bands(this._eq)) {
        const nx = this.fToX(b.freq, w);
        const ny = b.type === "hp" ? h - 8 : this.gToY(b.gain, h);
        const d = Math.hypot(nx - x, ny - y);
        if (d < bd) { bd = d; best = b; }
      }
      if (best) this._drag = best;
    };
    cv.onmousemove = (e) => {
      const [x, y, w, h] = pos(e);
      if (!this._drag) return;
      const f = Math.round(this.xToF(x, w));
      const g = Math.round(this.yToG(y, h) * 10) / 10;
      const eq = { ...this._eq };
      if (this._drag.type === "hp") {
        eq.hp = Math.max(20, Math.min(500, f));
      } else {
        eq[this._drag.key] = { freq: f, gain: g };
      }
      this._eq = eq;
      this.redraw();
      const now = performance.now();
      if (now - this._lastSend > 90) {
        this._lastSend = now;
        send({ cmd: "set_fx", ch: c.id, key: "eq", value: eq });
      }
    };
    window.addEventListener("mouseup", () => {
      if (this._drag && this._c) {
        send({ cmd: "set_fx", ch: this._c.id, key: "eq", value: this._eq });
      }
      this._drag = null;
    }, { once: false });
  },
  redraw() {
    const cv = this._cv, c = this._c;
    if (!cv || !c) return;
    const dpr = window.devicePixelRatio || 1;
    const w = cv.clientWidth || 200, h = 130;
    cv.width = w * dpr; cv.height = h * dpr;
    const g = cv.getContext("2d");
    g.scale(dpr, dpr);
    g.fillStyle = "#0b0d12";
    g.fillRect(0, 0, w, h);
    // grid
    g.strokeStyle = "#1c2029";
    g.lineWidth = 1;
    for (const f of [50, 100, 200, 500, 1000, 2000, 5000, 10000]) {
      const x = this.fToX(f, w);
      g.beginPath(); g.moveTo(x, 0); g.lineTo(x, h); g.stroke();
    }
    g.beginPath(); g.moveTo(0, h / 2); g.lineTo(w, h / 2); g.stroke();
    // spectrum
    const spec = this.spec[c.id];
    if (spec) {
      g.fillStyle = "#2a2f3d";
      g.beginPath();
      g.moveTo(0, h);
      const n = spec.length;
      for (let x = 0; x < w; x++) {
        const v = spec[Math.floor((x / w) * n)] ?? -80;
        const y = (1 - Math.max(0, Math.min(1, (v + 80) / 80))) * h;
        g.lineTo(x, y);
      }
      g.lineTo(w, h);
      g.closePath();
      g.fill();
    }
    const css = getComputedStyle(document.documentElement);
    const varName = c.color.replace("var(--", "").replace(")", "");
    const accent = css.getPropertyValue("--" + varName).trim() || "#ffe066";
    // response curve
    const bs = this.bands(this._eq);
    g.strokeStyle = "#ffe066";
    g.lineWidth = 1.5;
    g.beginPath();
    for (let x = 0; x < w; x++) {
      const f = this.xToF(x, w);
      let m = 1;
      for (const b of bs) m *= this.responseMag(b, f, 48000);
      const db = 20 * Math.log10(Math.max(m, 1e-4));
      const y = this.gToY(Math.max(-this.GMAX, Math.min(this.GMAX, db)), h);
      if (x === 0) g.moveTo(x, y); else g.lineTo(x, y);
    }
    g.stroke();
    // nodes
    for (const b of bs) {
      const nx = this.fToX(b.freq, w);
      const ny = b.type === "hp" ? h - 8 : this.gToY(b.gain, h);
      g.beginPath();
      if (b.type === "hp") {
        g.moveTo(nx, ny - 5); g.lineTo(nx + 5, ny); g.lineTo(nx, ny + 5); g.lineTo(nx - 5, ny);
        g.closePath();
        g.fillStyle = accent; g.fill();
      } else {
        g.arc(nx, ny, 5, 0, 2 * Math.PI);
        g.fillStyle = "#ffe066"; g.fill();
      }
      g.strokeStyle = "#fff"; g.lineWidth = 1; g.stroke();
    }
  },
};

function renderTransport() {
  if (document.activeElement !== $("bpm")) $("bpm").value = S.engine.bpm;
}

// ---- playhead ------------------------------------------------------------
let lastHighlights = [];
let lastHeld = [];
function updatePlayhead(d) {
  ph = d;
  $("pos").textContent = `S${d.section + 1}·b${Math.max(d.bar, 0) + 1}`;
  $("meter").firstElementChild.style.inlineSize =
    Math.min(100, Math.round(d.peak * 100)) + "%";
  $("play").textContent = d.playing ? "\u25a0" : "\u25b6";
  $("rec").classList.toggle("armed", !!d.rec || !!d.live_rec);
  updateKnobBars();
  if (lastRev === null) lastRev = d.rev;
  else if (d.rev !== lastRev) { lastRev = d.rev; send({ cmd: "refresh" }); }

  const banner = $("banner");
  if (d.learn === "pads") {
    banner.hidden = false;
    banner.textContent = `\u{1F39B} PAD LEARN bank A — hit pads 1\u21928 on the MPK — ${d.learn_n}/8`;
  } else if (d.learn === "padsB") {
    banner.hidden = false;
    banner.textContent = `\u{1F39B} PAD LEARN bank B — press the MPK's pad-bank button, then hit pads 1\u21928 — ${d.learn_n}/8`;
  } else if (d.learn === "knobs") {
    banner.hidden = false;
    banner.textContent = `\u{1F39B} KNOB LEARN — turn knobs K1\u2192K8 left-to-right — ${d.learn_n}/8`;
  } else {
    banner.hidden = true;
  }

  for (const el of lastHighlights) el.classList.remove("playing", "now");
  lastHighlights = [];
  if (d.step >= 0 && S) {
    for (const el of document.querySelectorAll(`[data-sec="${S.track.sections[d.section]?.id}"]`)) {
      el.classList.add("playing");
      lastHighlights.push(el);
    }
    const bar = d.step >> 4;
    const c = chan(sel.ch);
    if (c?.kind === "midi") {
      const lbl2 = document.getElementById("barnavlab");
      if (lbl2) {
        const nb2 = curLoop() ? (curLoop().bars || 8) : 8;
        lbl2.classList.toggle("now", bar === sel.barB);
        lbl2.textContent = bar === sel.barB
          ? `bar ${sel.barB + 1}`
          : `bar ${sel.barB + 1}/${nb2} \u25b8${bar + 1}`;
        lastHighlights.push(lbl2);
      }
      if (bar === sel.barB) {
        for (const el of document.querySelectorAll(`.rcell[data-col="${d.step % 16}"]`)) {
          el.classList.add("now");
          lastHighlights.push(el);
        }
      }
    } else {
      const bl = document.querySelector(`[data-barlab="${bar}"]`);
      if (bl) { bl.classList.add("now"); lastHighlights.push(bl); }
      const st = document.querySelector(`.step[data-step="${d.step}"]`);
      if (st) { st.classList.add("now"); lastHighlights.push(st); }
    }
  }

  // live input: keys light their roll rows, pads flash their tiles
  for (const el of lastHeld) el.classList.remove("held");
  lastHeld = [];
  const c = chan(sel.ch);
  if (c?.kind === "midi") {
    for (const n of d.held || []) {
      if (n < rollLow() || n > rollHigh()) continue;
      for (const el of document.querySelectorAll(`[data-midi="${n}"]`)) {
        el.classList.add("held");
        lastHeld.push(el);
      }
    }
  }
  for (const cid of d.flash || []) {
    const tile = document.querySelector(`.padtile[data-cid="${cid}"]`);
    if (tile) { tile.classList.add("hit"); lastHeld.push(tile); }
  }
}

// ---- step painting ---------------------------------------------------------
let painting = null;
function paintCell(c, vel) {
  c.classList.toggle("on", vel > 0);
  c.classList.toggle("acc", vel >= 0.95);
  send({ cmd: "set_step", loop: sel.loop, idx: +c.dataset.step, vel });
}

function initPainting() {
  const grid = $("edgrid");
  grid.addEventListener("mousedown", (e) => {
    const c = e.target.closest(".step");
    if (!c || !curLoop()) return;
    e.preventDefault();
    if (e.button === 2 || e.altKey) painting = 0;
    else if (e.shiftKey) painting = 1.0;
    else painting = c.classList.contains("on") ? 0 : 0.85;
    paintCell(c, painting);
  });
  grid.addEventListener("mouseover", (e) => {
    if (painting === null || e.buttons === 0) { painting = null; return; }
    const c = e.target.closest(".step");
    if (c) paintCell(c, painting);
  });
  window.addEventListener("mouseup", () => { painting = null; });
  grid.addEventListener("contextmenu", (e) => e.preventDefault());
}

// ---- piano roll drawing ------------------------------------------------------
let drawing = null;   // {n, s, d}
function initRollDrawing() {
  const el = $("edbass");

  el.addEventListener("mousedown", (e) => {
    const note = e.target.closest(".pnote");
    if (note) {
      const r = note.getBoundingClientRect();
      if (e.button === 0 && r.right - e.clientX < 7) {  // right edge = resize
        e.preventDefault();
        const i = +note.dataset.i;
        const left = r.left;
        const colW = r.width / (+note.dataset.d || 1);
        const elNote = note;
        const mv = (ev) => {
          const steps = Math.max(1, Math.min(16,
            Math.round((ev.clientX - left) / Math.max(colW, 4))));
          const lp = curLoop();
          if (lp && lp.notes[i]) {
            lp.notes[i].d = steps;
            elNote.style.gridColumn =
              `${elNote.style.gridColumn.split(" ")[0]} / span ${steps}`;
            const now = performance.now();
            if (now - (mv._t || 0) > 80) {
              mv._t = now;
              send({ cmd: "set_note_len", loop: sel.loop, i, d: steps });
            }
          }
        };
        const up = () => {
          const lp = curLoop();
          if (lp && lp.notes[i]) {
            send({ cmd: "set_note_len", loop: sel.loop, i, d: lp.notes[i].d });
          }
          window.removeEventListener("mousemove", mv);
          window.removeEventListener("mouseup", up);
        };
        window.addEventListener("mousemove", mv);
        window.addEventListener("mouseup", up);
        return;
      }
      if (e.button === 0 || e.button === 2) {  // body click = remove
        send({ cmd: "del_note", loop: sel.loop, i: +note.dataset.i });
      }
      return;
    }
    const c = e.target.closest(".rcell");
    if (!c || e.button !== 0 || e.altKey) return;
    e.preventDefault();
    const lp = curLoop();
    if (!lp) return;
    const n = +c.dataset.midi;
    const col = +c.dataset.col;
    drawing = { n, s: sel.barB * 16 + col, d: 1 };
    const ghost = document.createElement("div");
    ghost.className = "pnote ghost";
    ghost.id = "ghostnote";
    const gn = rowOfFor(n);
    if (gn == null) { drawing = null; return; }
    ghost.style.gridRow = gn;
    ghost.style.gridColumn = `${col + 2} / span 1`;
    $("roll").append(ghost);
  });

  el.addEventListener("mousemove", (e) => {
    const note = e.target.closest(".pnote");
    if (note) {
      const r = note.getBoundingClientRect();
      el.style.cursor = (r.right - e.clientX < 7) ? "ew-resize" : "pointer";
    } else {
      el.style.cursor = "";
    }
  });

  el.addEventListener("mouseover", (e) => {
    if (!drawing || e.buttons !== 1) return;
    const c = e.target.closest(".rcell");
    if (!c || +c.dataset.midi !== drawing.n) return;
    const col = +c.dataset.col;
    if (col < drawing.s % 16) return;
    drawing.d = Math.min(col - (drawing.s % 16) + 1, 16 - (drawing.s % 16));
    const ghost = $("ghostnote");
    if (ghost) ghost.style.gridColumn = `${(drawing.s % 16) + 2} / span ${drawing.d}`;
  });

  window.addEventListener("mouseup", () => {
    if (!drawing) return;
    const { n, s, d } = drawing;
    drawing = null;
    const g = $("ghostnote");
    if (g) g.remove();
    send({ cmd: "add_note", loop: sel.loop, s, n, v: 0.9, d });
  });

  el.addEventListener("contextmenu", (e) => e.preventDefault());
}

// ---- transport wiring -------------------------------------------------------
function initTransport() {
  $("play").onclick = () => send({ cmd: ph.playing ? "stop" : "play" });
  $("rec").onclick = () => {
    if (S.engine.pad_mute_mode) send({ cmd: "live_rec", v: !S.engine.live_rec });
    else send({ cmd: "rec", v: !S.engine.rec });
  };
  const flash = (btn, mark) => {
    const old = btn.textContent;
    btn.textContent = mark;
    btn.classList.add("ok");
    setTimeout(() => { btn.textContent = old; btn.classList.remove("ok"); }, 900);
  };
  $("save").onclick = () => { send({ cmd: "save" }); flash($("save"), "\u2713"); };
  $("loadbtn").onclick = () => { send({ cmd: "load" }); flash($("loadbtn"), "\u21bb"); };
  $("export").onclick = () => { send({ cmd: "export" }); flash($("export"), "\u23f3"); };
  $("bpm").onchange = (e) => send({ cmd: "bpm", v: +e.target.value });
  window.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      send({ cmd: e.shiftKey ? "redo" : "undo" });
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "y") {
      e.preventDefault();
      send({ cmd: "redo" });
      return;
    }
    if (e.code === "Space" && !/INPUT|BUTTON/.test(document.activeElement.tagName)) {
      e.preventDefault();
      send({ cmd: ph.playing ? "stop" : "play" });
    }
  });
}

connect();
initTransport();
initPainting();
initRollDrawing();
