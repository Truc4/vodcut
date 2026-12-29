"use strict";
const $ = (q) => document.querySelector(q);
const MIN = 0.05; // shortest section, seconds
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), hi);

let info, peaks, project;
let sel = null; // the selected section or effect, one of the objects in project
let words = null, cues = []; // transcript, and subtitles in source time
let picked = null; // selected words, as [first, last] numbers
let whole = false; // the whole video is selected
let undoStack = [], redoStack = [];

// ---------- talking to the server ----------

async function api(path, body) {
  const options = body === undefined ? {} :
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  let response;
  try { response = await fetch("/api/" + path, options); }
  catch { throw new Error("vodcut isn't running any more. Start it again, then reload this page."); }
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

let statusTimer;
function say(text, { error = false, cancel = false, stay = false } = {}) {
  clearTimeout(statusTimer);
  $("#status").hidden = !text;
  $("#status").classList.toggle("error", error);
  $("#status span").textContent = text;
  $("#status button").hidden = !cancel;
  if (!stay && !error) statusTimer = setTimeout(() => say(""), 5000);
}
const guard = (promise) => promise.catch((e) => say(e.message, { error: true }));

// Saves run one after another, so an older one can never land last.
let saveTimer, saving = Promise.resolve();
function saveSoon() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => guard(saveNow()), 300);
}
function saveNow() {
  clearTimeout(saveTimer);
  saveTimer = null;
  return saving = saving.catch(() => {}).then(() => api("save", project)).then((r) => { cues = r.cues; showSubtitle(); });
}
addEventListener("beforeunload", (e) => { if (saveTimer) { saveNow(); e.preventDefault(); } });

// ---------- sections ----------

const kept = () => project.sections.filter((s) => s.keep);
const isEffect = (s) => !!s && "preset" in s;
const snapshot = () => JSON.stringify({ project, section: project.sections.indexOf(sel), effect: project.effects.indexOf(sel) });

function restore(text) {
  const saved = JSON.parse(text);
  project = saved.project;
  sel = project.sections[saved.section] ?? project.effects[saved.effect] ?? null;
  pick(null);
}

/** Run an edit as one undo step. Return false from the edit to say nothing changed. */
function edit(change) {
  const before = snapshot();
  if (change() === false) return false;
  tidy();
  undoStack.push(before);
  if (undoStack.length > 200) undoStack.shift();
  redoStack = [];
  changed();
  return true;
}

function timeTravel(from, to) {
  if (!from.length) return;
  to.push(snapshot());
  restore(from.pop());
  changed();
}

/** Sort, and trim cut sections where a kept one has grown over them. */
function tidy() {
  const keep = kept(), out = [...keep];
  for (const s of project.sections) {
    if (s.keep) continue;
    let pieces = [s];
    for (const k of keep) {
      if (k.end <= s.start || k.start >= s.end) continue;
      pieces = pieces.flatMap((p) => k.end <= p.start || k.start >= p.end ? [p] :
        [{ ...p, end: k.start }, { ...p, start: k.end }].filter((q) => q.end - q.start >= MIN));
    }
    if (sel === s && !pieces.includes(s)) sel = pieces[0] ?? null;
    out.push(...pieces);
  }
  project.sections = out.sort((a, b) => a.start - b.start);
  project.effects.sort((a, b) => a.start - b.start);
}

function moveEdge(s, edge, to) {
  if (isEffect(s)) {
    s[edge] = edge === "start" ? clamp(to, 0, s.end - MIN) : clamp(to, s.start + MIN, info.duration);
    return;
  }
  const old = s[edge];
  // Kept sections stop at each other; cut ones give way.
  const others = s.keep ? kept().filter((o) => o !== s) : project.sections.filter((o) => o !== s);
  if (edge === "start") {
    const floor = Math.max(0, ...others.filter((o) => o.start < s.start).map((o) => o.end));
    s.start = clamp(to, Math.min(floor, s.start), s.end - MIN);
  } else {
    const ceiling = others.reduce((m, o) => o.start > s.start ? Math.min(m, o.start) : m, info.duration);
    s.end = clamp(to, s.start + MIN, Math.max(ceiling, s.end));
  }
  // An effect that covers the section up to this edge keeps doing so.
  for (const e of project.effects) {
    const other = edge === "start" ? s.end - e.start : e.end - s.start;
    if (!isWhole(e) && Math.abs(e[edge] - old) < 0.001 && other > MIN &&
        (edge === "start" ? e.end - s.start : s.end - e.start) >= MIN) e[edge] = s[edge];
  }
}

function setEdge(edge, to) {
  if (!sel) return;
  const old = sel[edge];
  if (edit(() => { moveEdge(sel, edge, to); return sel[edge] !== old; }) && $("#audition").checked) audition(edge);
}

const actions = {
  setStart() { if (sel && now() < sel.end) setEdge("start", now()); },
  setEnd() { if (sel && now() > sel.start) setEdge("end", now()); },
  split() {
    const t = now(), s = project.sections.find((x) => x.start + MIN < t && t < x.end - MIN);
    if (!s) return say("Put the playhead inside a section to split it.");
    edit(() => {
      const right = { ...s, start: t };
      s.end = t;
      project.sections.push(right);
      sel = right;
    });
  },
  merge() {
    if (!sel?.keep) return say("Select a kept section to merge it with the next.");
    const next = kept().find((s) => s.start > sel.start);
    if (next) edit(() => {
      sel.end = next.end;
      project.sections = project.sections.filter((s) => s !== next);
    });
  },
  toggle() {
    if (picked) return cutWords();
    if (!sel) return;
    edit(() => {
      if (isEffect(sel)) { project.effects = project.effects.filter((e) => e !== sel); sel = null; }
      else sel.keep = !sel.keep;
    });
  },
  add() {
    const t = now();
    if (kept().some((s) => s.start <= t && t < s.end)) return say("The playhead is already in a kept section.");
    const before = Math.max(0, ...kept().filter((s) => s.end <= t).map((s) => s.end));
    const after = Math.min(info.duration, ...kept().filter((s) => s.start > t).map((s) => s.start));
    const start = Math.max(before, t - 1), end = Math.min(after, t + 1);
    if (end - start < MIN) return say("There's no room for a section here.");
    edit(() => {
      sel = { start, end, keep: true };
      project.sections.push(sel);
    });
  },
  preview() { guard(preview()); },
};

/** Where a preset button would put its effect. */
function target() {
  if (picked) return [words[picked[0]].start, words[picked[1]].end];
  if (whole) return [0, info.duration];
  return sel ? [sel.start, sel.end] : null;
}
const isWhole = (e) => e.start < 0.01 && e.end > info.duration - 0.01;
function effectAt(id) {
  if (isEffect(sel)) return sel.preset === id ? sel : undefined;
  const range = target();
  return range && project.effects.find((e) => e.preset === id && Math.abs(e.start - range[0]) < 0.01 && Math.abs(e.end - range[1]) < 0.01);
}

/** Add a preset to the picked words or section, take it off again, or change the selected effect to it. */
function toggleEffect(preset) {
  const range = target(), existing = effectAt(preset.id), chosen = sel, fromWords = !!picked;
  if (!range) return;
  const box = isEffect(chosen) ? chosen.box ?? aim : preset.box === "required" ? aim : null;
  const apply = () => {
    if (existing) {
      project.effects = project.effects.filter((e) => e !== existing);
      if (sel === existing) sel = null;
    } else if (isEffect(chosen)) {
      chosen.preset = preset.id;
      chosen.box = preset.box ? chosen.box ?? (preset.box === "required" ? aim : null) : null;
    } else {
      const added = { preset: preset.id, start: range[0], end: range[1], box };
      project.effects.push(added);
      if (fromWords) { pick(null); sel = added; } // ready to have its start and end adjusted
    }
  };
  const layout = layoutAt(range[0]);
  if (preset.box === "required" && !existing && !project.layouts[layout][box]) return drawBox(layout, box, apply);
  edit(apply);
}

// ---------- layouts ----------
// A layout says what is where in one of the stream's scenes. project.scenes says
// which layout applies from when on; the first scene always starts at 0.

let aim = "webcam"; // the box new effects are aimed at
const sceneAt = (t) => project.scenes.findLast((s) => s.start <= t + 0.001) ?? project.scenes[0];
const layoutAt = (t) => sceneAt(t).layout;
const boxNames = () => [...new Set(["webcam", "gameplay", "chat", ...Object.values(project.layouts).flatMap(Object.keys)])];

/** Drop scene changes that change nothing. */
function tidyScenes() {
  project.scenes.sort((a, b) => a.start - b.start);
  project.scenes = project.scenes.filter((s, i, all) => !i || s.layout !== all[i - 1].layout);
}

/** Use a layout from t until the next scene change. */
function setLayout(t, name) {
  const scene = sceneAt(t);
  if (t - scene.start < 0.1) scene.layout = name;
  else project.scenes.push({ start: t, layout: name });
  tidyScenes();
}

function askName(question, suggestion, taken) {
  const name = prompt(question, suggestion)?.trim();
  if (!name) return null;
  if (taken.includes(name)) { say(`There already is one called ${name}.`, { error: true }); return null; }
  return name;
}

function newLayout() {
  const name = askName("Name of this scene, for example Just Chatting. It will apply from the playhead on.", "", Object.keys(project.layouts));
  if (name) edit(() => { project.layouts[name] = {}; setLayout(now(), name); });
}
function renameLayout() {
  const old = layoutAt(now()), name = askName("New name", old, Object.keys(project.layouts).filter((n) => n !== old));
  if (!name || name === old) return;
  edit(() => {
    project.layouts = Object.fromEntries(Object.entries(project.layouts).map(([k, v]) => [k === old ? name : k, v]));
    for (const s of project.scenes) if (s.layout === old) s.layout = name;
  });
}
function deleteLayout() {
  const old = layoutAt(now());
  edit(() => {
    delete project.layouts[old];
    // What used it falls back to the scene before it.
    project.scenes = project.scenes.filter((s) => s.layout !== old);
    if (project.scenes[0]?.start !== 0) project.scenes.unshift({ start: 0, layout: project.scenes[0]?.layout ?? Object.keys(project.layouts)[0] });
    tidyScenes();
  });
}

let shownLayout = null;
function renderLayout() {
  const name = shownLayout = layoutAt(now()), boxes = project.layouts[name];
  $("#layout").replaceChildren(...Object.keys(project.layouts).map((n) => new Option(n, n)));
  $("#layout").value = name;
  $("#layout-delete").disabled = Object.keys(project.layouts).length < 2;
  $("#boxes").replaceChildren(...boxNames().map((box) => {
    const button = document.createElement("button");
    button.textContent = box;
    button.classList.toggle("on", box in boxes);
    button.title = box in boxes ? "Draw again or remove" : "Draw";
    button.onclick = () => drawBox(name, box);
    return button;
  }));
  const more = document.createElement("button");
  more.textContent = "Other…";
  more.onclick = () => { const box = askName("What will you draw a box around? For example: minimap", "", boxNames()); if (box) drawBox(name, box); };
  $("#boxes").append(more);

  // What effects aim at
  const preset = isEffect(sel) && info.effects.find((e) => e.id === sel.preset);
  $("#aim").replaceChildren(...boxNames().map((n) => new Option(n, n)));
  if (preset?.box === "optional") $("#aim").prepend(new Option("the centre", ""));
  $("#aim").value = preset?.box ? sel.box ?? "" : aim;
  $("#aim").disabled = !!preset && !preset.box;
  showBoxes();
}

/** Outline the boxes of the scene at the playhead: all of them if asked, else what the selected effect aims at. */
function showBoxes() {
  if (stopDrawing) return;
  const boxes = Object.entries(project.layouts[layoutAt(now())]);
  $("#outlines").replaceChildren(...boxes
    .filter(([name]) => $("#show-boxes").checked || (isEffect(sel) && sel.box === name))
    .map(([name, rect]) => outline(rect, name)));
}
function outline([x, y, w, h], name) {
  const div = document.createElement("div");
  Object.assign(div.style, { left: x * 100 + "%", top: y * 100 + "%", width: w * 100 + "%", height: h * 100 + "%" });
  div.dataset.name = name;
  return div;
}

let stopDrawing = null;
/** Let the user drag a box on the picture. `also` becomes part of the same undo step. */
function drawBox(layout, name, also) {
  stopDrawing?.();
  setPlaying(false);
  const stage = $("#stage"), old = project.layouts[layout][name];
  $("#hint span").textContent = `Drag a box around: ${name} (in layout ${layout})`;
  $("#hint").hidden = false;
  $("#hint-remove").hidden = !old;
  stage.classList.add("drawing");
  $("#outlines").replaceChildren(...(old ? [outline(old, name)] : []));
  let from = null, rect = null;
  const at = (e) => {
    const r = stage.getBoundingClientRect();
    return [clamp((e.clientX - r.left) / r.width, 0, 1), clamp((e.clientY - r.top) / r.height, 0, 1)];
  };
  const finish = (result) => {
    stopDrawing();
    edit(() => {
      if (result) project.layouts[layout][name] = result; else delete project.layouts[layout][name];
      also?.();
    });
  };
  stage.onpointerdown = (e) => {
    if (e.target.closest("#hint")) return;
    from = at(e);
    rect = null;
    stage.setPointerCapture(e.pointerId);
    e.preventDefault();
  };
  stage.onpointermove = (e) => {
    if (!from) return;
    const [x, y] = at(e);
    rect = [Math.min(x, from[0]), Math.min(y, from[1]), Math.abs(x - from[0]), Math.abs(y - from[1])];
    $("#outlines").replaceChildren(outline(rect, name));
  };
  stage.onpointerup = () => {
    from = null;
    if (rect && rect[2] > 0.02 && rect[3] > 0.02) finish(rect);
  };
  $("#hint-all").onclick = () => finish([0, 0, 1, 1]);
  $("#hint-remove").onclick = () => finish(null);
  $("#hint-cancel").onclick = () => stopDrawing();
  stopDrawing = () => {
    stage.onpointerdown = stage.onpointermove = stage.onpointerup = null;
    stage.classList.remove("drawing");
    $("#hint").hidden = true;
    stopDrawing = null;
    showBoxes();
  };
}

// ---------- words ----------

const wordText = (i) => project.corrections[i] ?? words[i].text;
const middle = (w) => (w.start + w.end) / 2;
/** Number of the first word whose middle is at or after t. */
function firstWord(t) {
  let lo = 0, hi = words.length;
  while (lo < hi) {
    const m = (lo + hi) >> 1;
    if (middle(words[m]) < t) lo = m + 1; else hi = m;
  }
  return lo;
}

let wordSpans = []; // by word number; only words inside a section have one
function pick(range) {
  if (picked) for (let i = picked[0]; i <= picked[1]; i++) wordSpans[i]?.classList.remove("picked");
  picked = range;
  if (picked) for (let i = picked[0]; i <= picked[1]; i++) wordSpans[i]?.classList.add("picked");
}
function pickWords(a, b) {
  $("#list .sel")?.classList.remove("sel");
  sel = null;
  whole = false;
  pick([Math.min(a, b), Math.max(a, b)]);
  renderEditor();
  paint();
}

/** Take the picked words out of the sections they are in. They stay in the list as a cut section. */
function cutWords() {
  const [from, to] = target();
  edit(() => {
    project.sections = project.sections.flatMap((s) => {
      const a = Math.max(from, s.start), b = Math.min(to, s.end);
      if (!s.keep || b <= a) return [s];
      return [{ ...s, end: a }, { ...s, start: a, end: b, keep: false }, { ...s, start: b }]
        .filter((p) => p.end - p.start >= MIN);
    });
    pick(null);
  });
}

function editWord(i) {
  const span = wordSpans[i], input = document.createElement("input");
  input.value = wordText(i);
  input.size = Math.max(4, input.value.length + 2);
  input.title = "Empty hides the word from subtitles";
  span.replaceChildren(input);
  input.focus();
  input.select();
  let closed = false;
  const close = (keep) => {
    if (closed) return;
    closed = true;
    const text = input.value.trim(), old = wordText(i);
    showWord(span, i);
    if (keep && text !== old) edit(() => {
      if (text === words[i].text) delete project.corrections[i]; else project.corrections[i] = text;
    });
  };
  input.onkeydown = (e) => { if (e.key === "Enter") close(true); if (e.key === "Escape") close(false); e.stopPropagation(); };
  input.onblur = () => close(true);
}
function showWord(span, i) {
  const text = wordText(i);
  span.textContent = text || words[i].text;
  span.classList.toggle("hidden-word", !text);
}

const wordAt = (e) => { const i = e.target.closest?.(".w")?.dataset.i; return i === undefined ? null : +i; };
let anchor = null, pressedWord = false;
$("#list").addEventListener("pointerdown", (e) => {
  const i = wordAt(e);
  pressedWord = i !== null;
  if (i === null || e.button || e.target.tagName === "INPUT") return;
  e.preventDefault(); // no text selection
  document.activeElement?.blur();
  setPlaying(false);
  anchor = e.shiftKey && picked ? (i < picked[0] ? picked[1] : picked[0]) : i;
  pickWords(anchor, i);
});
$("#list").addEventListener("pointerover", (e) => {
  const i = wordAt(e);
  if (anchor !== null && i !== null) pickWords(anchor, i);
});
addEventListener("pointerup", () => {
  if (anchor !== null && picked) seek(words[picked[0]].start);
  anchor = null;
});
$("#list").addEventListener("dblclick", (e) => { const i = wordAt(e); if (i !== null) editWord(i); });
$("#list").addEventListener("click", (e) => {
  if (pressedWord) return; // dragging over words ends in a click on what surrounds them
  const section = e.target.closest("li")?.section;
  if (!section) return;
  const chip = e.target.closest(".fx");
  const chosen = chip ? project.effects[+chip.dataset.e] : section;
  select(chosen);
  reveal(chosen);
  seek(chosen.start);
});

async function transcribe() {
  await saveNow();
  await api("transcribe", {});
  if (!await followJob()) return;
  project.corrections = {};
  undoStack = []; redoStack = []; // corrections in there belong to the old words
  ({ words, cues } = await api("words"));
  pick(null);
  rows.clear();
  render();
  say(words.length ? `Found ${words.length} words.` : "No words found.");
}

function showSubtitle(t = now()) {
  const cue = project.subtitles && cues.find((c) => c.start <= t && t < c.end);
  $("#subtitle").textContent = cue ? cue.text : "";
}

// ---------- playback ----------
// Two players take turns: while one plays a section the other waits, already
// loaded, at the start of the next one. That keeps jumps over cuts smooth.

const players = [...document.querySelectorAll("#stage > video")];
let front = 0, playing = false, waitingAt = null, stopTimer = null;
const player = () => players[front];
const now = () => player().currentTime;

function setPlaying(on) {
  clearTimeout(stopTimer);
  stopTimer = null;
  playing = on;
  $("#play").textContent = on ? "Pause" : "Play";
  if (on) player().play().catch((e) => { if (e.name !== "AbortError") { setPlaying(false); say(e.message, { error: true }); } });
  else player().pause();
}

function seek(t) {
  player().currentTime = clamp(t, 0, info.duration - 0.01);
  show(t);
  paint();
}

function play() {
  if (!playing && now() >= info.duration - 0.1) seek(0);
  setPlaying(!playing);
}

/** Play just around an edge that was moved, so you can hear whether it's right. */
function audition(edge) {
  const lead = isEffect(sel) ? 1 : 0; // hear what comes before an effect starts
  seek(edge === "start" ? sel.start - lead : Math.max(sel.start, sel.end - 1));
  setPlaying(true);
  stopTimer = setTimeout(() => setPlaying(false), edge === "start" ? 1500 : 2200);
}

function tick() {
  if (!playing || !project) return;
  const t = now(), skip = $("#skip").checked;
  // Sections are sorted. While a seek is still going, t is already the target.
  const list = kept();
  const here = list.find((s) => t >= s.start - 0.03 && t < s.end - 0.01);
  if (here && !stopTimer && !picked && !whole && !isEffect(sel) && here !== sel) select(here);
  if (skip) {
    const next = list.find((s) => s.start > (here ? here.start : t));
    if (here) {
      const back = players[1 - front];
      if (next && waitingAt !== next.start && here.end - t < 20) {
        waitingAt = next.start;
        back.currentTime = next.start;
      }
    } else if (!next) {
      setPlaying(false);
    } else if (!player().seeking) {
      jump(next.start);
    }
  }
  if (player().ended) setPlaying(false);
  show(t);
}

function jump(to) {
  const back = players[1 - front];
  if (waitingAt === to && !back.seeking && back.readyState >= 3) {
    player().pause();
    player().classList.remove("front");
    front = 1 - front;
    player().classList.add("front");
    player().play().catch(() => {});
  } else {
    player().currentTime = to;
  }
  waitingAt = null;
}

function loop() {
  tick();
  if (playing || dirty) draw();
  requestAnimationFrame(loop);
}
// Browsers pause animation frames in background tabs; this keeps skipping cuts there.
for (const p of players) {
  p.addEventListener("timeupdate", () => { if (document.hidden) tick(); });
  p.addEventListener("seeked", paint);
  p.addEventListener("error", () => say("The browser can't play this video. Restart vodcut with --proxy.", { error: true }));
}

// ---------- panels ----------

const clock = (t, digits = 2) => {
  const step = 10 ** digits, n = Math.round(t * step), s = Math.floor(n / step);
  const two = (v) => String(v).padStart(2, "0");
  return `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}` +
    (digits ? "." + String(n % step).padStart(digits, "0") : "");
};

let keptTotal = 0;
function show(t = now()) {
  $("#time").textContent = `${clock(t)} / ${clock(info.duration, 0)}, result ${clock(keptTotal, 0)}`;
  showSubtitle(t);
  if (layoutAt(t) !== shownLayout) renderLayout();
}

function changed() {
  waitingAt = null;
  saveSoon();
  render();
}

const presetName = (id) => info.effects.find((e) => e.id === id)?.name ?? id + " (missing)";
let rows = new Map(); // list rows that can be used again, by what they show

function row(s) {
  const inside = project.effects.map((e, i) => [e, i]).filter(([e]) => !isWhole(e) && e.start < s.end && e.end > s.start);
  const a = words ? firstWord(s.start) : 0, b = words ? firstWord(s.end) : 0;
  const fixed = [];
  for (let i = a; i < b; i++) if (i in project.corrections) fixed.push(i, project.corrections[i]);
  const id = JSON.stringify([s, inside, a, b, fixed]);
  const old = rows.get(id);
  if (old) return [id, old];

  const li = document.createElement("li"), head = document.createElement("div");
  li.className = s.keep ? "" : "cut";
  const add = (parent, tag, cls, text) => {
    const el = document.createElement(tag);
    el.className = cls;
    el.textContent = text;
    parent.append(el);
    return el;
  };
  add(head, "span", "n", "");
  add(head, "span", "", clock(s.start, 1));
  add(head, "span", "len", (s.end - s.start).toFixed(1) + " s");
  for (const [e, i] of inside) add(head, "button", "fx", presetName(e.preset)).dataset.e = i;
  li.append(head);
  if (b > a) {
    const text = add(li, "p", "", "");
    for (let i = a; i < b; i++) {
      const span = add(text, "span", "w", "");
      span.dataset.i = i;
      showWord(span, i);
      if (inside.some(([e]) => e.start < middle(words[i]) && middle(words[i]) < e.end)) span.classList.add("with-fx");
      text.append(" ");
    }
  }
  return [id, li];
}

function render() {
  keptTotal = kept().reduce((sum, s) => sum + s.end - s.start, 0);
  const scroll = $("#list").scrollTop, fresh = new Map();
  wordSpans = [];
  const items = project.sections.map((s, i) => {
    const [id, li] = row(s);
    fresh.set(id, li);
    li.section = s;
    li.querySelector(".n").textContent = i + 1;
    for (const span of li.querySelectorAll(".w")) wordSpans[span.dataset.i] = span;
    return li;
  });
  rows = fresh;
  $("#list").replaceChildren(...items);
  $("#list").scrollTop = scroll;
  if (picked) pick(picked);
  $("#undo").disabled = !undoStack.length;
  $("#redo").disabled = !redoStack.length;
  $("#subtitles").checked = project.subtitles;
  $("#subtitles").disabled = !words;
  $("#transcribe").hidden = !!words;
  for (const [k, v] of Object.entries(project.settings)) $("#settings").elements[k].value = v;
  renderSelection();
  show();
}

/** Bring a section or effect into the timeline's view. */
function reveal(s) {
  relay();
  const start = placeOf(s.start), end = placeOf(s.end);
  if (start < view.from || end > view.from + view.span) {
    view.span = Math.max(view.span, Math.min((end - start) * 1.2, 120));
    view.from = Math.min((start + end - view.span) / 2, start - view.span * 0.05);
  }
}

function select(s) {
  pick(null);
  whole = false;
  sel = s;
  renderSelection();
}

function renderSelection() {
  const index = isEffect(sel) ? project.sections.findIndex((s) => s.end > sel.start && s.start < sel.end) : project.sections.indexOf(sel);
  $("#list .sel")?.classList.remove("sel");
  if (index >= 0) {
    const row = $("#list").children[index];
    row.classList.add("sel");
    row.scrollIntoView({ block: "nearest" });
  }
  renderEditor();
  paint();
}

function renderEditor() {
  const count = picked ? picked[1] - picked[0] + 1 : 0;
  $("#sel-title").textContent =
    picked ? `${count} word${count > 1 ? "s" : ""} selected` :
    isEffect(sel) ? `Effect: ${presetName(sel.preset)}, ${(sel.end - sel.start).toFixed(2)} s` :
    sel ? `Section ${project.sections.indexOf(sel) + 1} of ${project.sections.length}, ${(sel.end - sel.start).toFixed(2)} s${sel.keep ? "" : " (cut)"}` :
    whole ? "Whole video" : "Nothing selected";
  $("#whole").classList.toggle("on", whole);
  for (const b of document.querySelectorAll("[data-nudge], [data-do=setStart], [data-do=setEnd]")) b.disabled = !sel;
  $("#sel-start").textContent = sel ? clock(sel.start) : "";
  $("#sel-end").textContent = sel ? clock(sel.end) : "";
  $("#toggle").textContent = picked ? "Cut words" : isEffect(sel) ? "Remove effect" : sel && !sel.keep ? "Restore" : "Cut";
  $("#toggle").disabled = !sel && !picked;
  $("#effects").replaceChildren(...info.effects.map((effect) => {
    const button = document.createElement("button");
    button.textContent = effect.name;
    button.disabled = !target();
    button.classList.toggle("on", !!effectAt(effect.id));
    button.onclick = () => toggleEffect(effect);
    return button;
  }));
  renderLayout();
}

// ---------- timeline ----------

const LANE = 18; // height of the strips on the timeline: scenes at the top, effects at the bottom
const SCENE_COLORS = ["#7fb2d9", "#d9a27f", "#9bc77a", "#cf8fb8", "#c9c06b", "#8fcfc7"];
const zoomed = $("#zoomed"), overview = $("#overview");
let view = { from: 0, span: 30 }, dirty = true; // in places, see below
let backdrop = null, backdropFor = ""; // the overview's waveform, and what it was drawn for

// A place is where a time sits on the timeline. Normally the two are equal. With cuts
// hidden, only kept sections take up room, so a place is a time in the finished video.
let compact = false, line = []; // line: { s, at } for each kept section, at being its place
let total = 0; // length of the timeline
function relay() {
  const list = compact ? kept() : [];
  total = 0;
  line = list.map((s) => { const at = total; total += s.end - s.start; return { s, at }; });
  if (!line.length) total = info.duration;
}
function lastWhere(test) { // number of the last entry of line that passes; the ones before it all do
  let lo = 0, hi = line.length - 1;
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (test(line[m])) lo = m; else hi = m - 1; }
  return line[lo];
}
function placeOf(t) {
  if (!line.length) return t;
  const { s, at } = lastWhere((l) => l.s.start <= t);
  return at + (clamp(t, s.start, s.end) - s.start); // in this order, or rounding can cross a joint
}
function timeOf(place) {
  if (!line.length) return clamp(place, 0, info.duration);
  const { s, at } = lastWhere((l) => l.at <= place);
  return clamp(s.start + (place - at), s.start, s.end);
}

function setCompact(on) {
  const across = (placeOf(now()) - view.from) / view.span;
  compact = on;
  localStorage.setItem("hideCuts", on ? "1" : "");
  $("#hide-cuts").checked = on;
  $("#list").classList.toggle("hide-cuts", on);
  relay();
  view.from = placeOf(now()) - clamp(across, 0.05, 0.95) * view.span;
  paint();
}
function paint() { dirty = true; }

function fit(canvas) {
  const ratio = devicePixelRatio, w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
    canvas.width = Math.round(w * ratio);
    canvas.height = Math.round(h * ratio);
  }
  const g = canvas.getContext("2d");
  g.setTransform(ratio, 0, 0, ratio, 0, 0);
  g.clearRect(0, 0, w, h);
  return [g, w, h];
}

/** The waveform of what the timeline shows in w pixels. */
function wave(g, w, h, from, span) {
  g.beginPath();
  if (!line.length) wavePart(g, w, h, from, span / w, 0, w, info.duration);
  for (const { s, at } of line) {
    const left = (at - from) / span * w, right = left + (s.end - s.start) / span * w;
    if (right > 0 && left < w) wavePart(g, w, h, s.start - left * span / w, span / w, Math.max(0, Math.floor(left)), Math.min(w, right), s.end);
  }
  g.fill();
}
function wavePart(g, w, h, from, perPixel, left, right, end) {
  const step = info.peakStep;
  for (let x = left; x < right; x++) {
    const a = Math.floor((from + perPixel * x) / step), b = Math.max(a + 1, Math.floor(Math.min(end, from + perPixel * (x + 1)) / step));
    let top = 0;
    for (let i = Math.max(0, a); i < b && i < peaks.length; i++) if (peaks[i] > top) top = peaks[i];
    const y = Math.max(1, top / 255 * h * 0.9);
    g.rect(x, (h - y) / 2, 1, y);
  }
}

function draw() {
  dirty = false;
  relay();
  const t = now(), head = placeOf(t);
  if (!dragging && playing && (head > view.from + view.span * 0.95 || head < view.from)) view.from = head - view.span * 0.1;
  view.span = clamp(view.span, 2, total);
  view.from = clamp(view.from, 0, total - view.span);

  let [g, w, h] = fit(zoomed);
  const px = (time) => (placeOf(time) - view.from) / view.span * w;
  const visible = project.sections.filter((s) => (s.keep || !line.length) && px(s.end) > 0 && px(s.start) < w);
  for (const s of visible) {
    g.fillStyle = s.keep ? "#58b68c55" : "#ffffff10";
    g.fillRect(px(s.start), 0, Math.max(1, px(s.end) - px(s.start)), h);
  }
  g.fillStyle = "#aeb6bf";
  wave(g, w, h, view.from, view.span);
  for (const s of visible) {
    g.fillStyle = s === sel ? "#f0b44c" : s.keep ? "#58b68c" : "#666";
    const a = px(s.start), b = px(s.end);
    g.fillRect(a, 0, s === sel ? 3 : 1, h);
    g.fillRect(b - (s === sel ? 3 : 1), 0, s === sel ? 3 : 1, h);
    if (s === sel) { g.fillRect(a, 0, b - a, 3); g.fillRect(a, h - 3, b - a, 3); }
  }
  g.font = "11px system-ui";
  for (const e of project.effects) {
    if (isWhole(e) || px(e.end) < 0 || px(e.start) > w || (line.length && px(e.end) === px(e.start))) continue;
    const a = px(e.start), b = Math.max(a + 3, px(e.end));
    g.fillStyle = e === sel ? "#f0b44c" : "#8c7bd6";
    g.fillRect(a, h - LANE, b - a, LANE);
    g.save();
    g.beginPath();
    g.rect(a, h - LANE, b - a, LANE);
    g.clip();
    g.fillStyle = "#111";
    g.fillText(presetName(e.preset), Math.max(a, 0) + 5, h - 5);
    g.restore();
  }
  if (project.scenes.length > 1) for (const [i, s] of project.scenes.entries()) {
    const a = px(s.start), b = px(project.scenes[i + 1]?.start ?? info.duration);
    if (b < 0 || a > w) continue;
    g.fillStyle = SCENE_COLORS[Object.keys(project.layouts).indexOf(s.layout) % SCENE_COLORS.length];
    g.fillRect(a, 0, b - a - 1, LANE);
    g.save();
    g.beginPath();
    g.rect(a, 0, b - a, LANE);
    g.clip();
    g.fillStyle = "#111";
    g.fillText(s.layout, Math.max(a, 0) + 5, 13);
    g.restore();
  }
  if (picked) {
    const [from, to] = target();
    g.fillStyle = "#f0b44c44";
    g.fillRect(px(from), 0, px(to) - px(from), h);
  }
  g.fillStyle = "#fff";
  g.fillRect(px(t) - 1, 0, 2, h);

  [g, w, h] = fit(overview);
  const wanted = overview.width + JSON.stringify(line.map((l) => [l.s.start, l.s.end]));
  if (backdropFor !== wanted) {
    backdropFor = wanted;
    backdrop = document.createElement("canvas");
    backdrop.width = overview.width;
    backdrop.height = overview.height;
    const b = backdrop.getContext("2d");
    b.fillStyle = "#78818b";
    wave(b, backdrop.width, backdrop.height, 0, total);
  }
  g.fillStyle = "#58b68c66";
  for (const s of project.sections) if (s.keep) g.fillRect(placeOf(s.start) / total * w, 0, Math.max(0.5, (s.end - s.start) / total * w), h);
  g.drawImage(backdrop, 0, 0, w, h);
  g.strokeStyle = "#f0b44c";
  g.strokeRect(view.from / total * w + 0.5, 0.5, Math.max(3, view.span / total * w - 1), h - 1);
  g.fillStyle = "#fff";
  g.fillRect(head / total * w - 0.5, 0, 1.5, h);
}

const placeAt = (e, canvas, from, span) => {
  const r = canvas.getBoundingClientRect();
  return clamp(from + (e.clientX - r.left) / r.width * span, 0, total);
};
const zoomedPlace = (e) => placeAt(e, zoomed, view.from, view.span);
const zoomedTime = (e) => timeOf(zoomedPlace(e));

const inLane = (e) => e.clientY > zoomed.getBoundingClientRect().bottom - LANE;

/** The scene change under the pointer, if any. */
function sceneNear(e) {
  if (e.clientY > zoomed.getBoundingClientRect().top + LANE) return null;
  const place = zoomedPlace(e), reach = 7 * view.span / zoomed.clientWidth;
  return project.scenes.find((s, i) => i && Math.abs(placeOf(s.start) - place) < reach) ?? null;
}

function edgeNear(e) {
  const place = zoomedPlace(e), reach = 7 * view.span / zoomed.clientWidth;
  let best = null;
  for (const s of inLane(e) ? project.effects.filter((x) => !isWhole(x)) : line.length ? kept() : project.sections) for (const edge of ["start", "end"]) {
    const off = placeOf(s[edge]) - place;
    let d = Math.abs(off);
    if (d > reach) continue;
    if (edge === "start" ? off > 0 : off < 0) d += reach / 2; // where two sections touch, take the one pointed at
    if (s === sel) d -= reach; // when two edges touch, prefer the selected section's
    if (!best || d < best.d) best = { s, edge, d };
  }
  return best;
}

let dragging = null;
zoomed.onpointerdown = (e) => {
  if (e.button) return;
  zoomed.setPointerCapture(e.pointerId);
  const scene = sceneNear(e), hit = edgeNear(e);
  if (scene) {
    setPlaying(false);
    dragging = { scene, before: snapshot(), old: scene.start };
  } else if (hit) {
    setPlaying(false);
    select(hit.s);
    dragging = { edge: hit.edge, before: snapshot(), old: hit.s[hit.edge], from: zoomedPlace(e) };
  } else {
    dragging = { scrub: true };
    const t = zoomedTime(e), s = (inLane(e) ? project.effects.filter((x) => !isWhole(x)) : project.sections).find((x) => x.start <= t && t < x.end);
    if (s) select(s);
    seek(t);
  }
};
zoomed.onpointermove = (e) => {
  if (!dragging) { zoomed.style.cursor = sceneNear(e) || edgeNear(e) ? "ew-resize" : "default"; return; }
  if (dragging.scrub) return seek(zoomedTime(e));
  if (dragging.scene) {
    const i = project.scenes.indexOf(dragging.scene);
    dragging.scene.start = clamp(zoomedTime(e), project.scenes[i - 1].start + MIN, (project.scenes[i + 1]?.start ?? info.duration) - MIN);
    return seek(dragging.scene.start);
  }
  // Moving a section's edge moves everything after it when cuts are hidden, so go by distance dragged.
  moveEdge(sel, dragging.edge, isEffect(sel) ? zoomedTime(e) : dragging.old + zoomedPlace(e) - dragging.from);
  seek(sel[dragging.edge]);
  renderEditor();
};
zoomed.onpointerup = zoomed.onpointercancel = () => {
  const d = dragging;
  dragging = null;
  if (!d || d.scrub || (d.scene ? d.scene.start : sel[d.edge]) === d.old) return;
  tidy();
  undoStack.push(d.before);
  redoStack = [];
  changed();
  if (!d.scene && $("#audition").checked) audition(d.edge);
};
zoomed.addEventListener("wheel", (e) => {
  e.preventDefault();
  if (e.shiftKey || Math.abs(e.deltaX) > Math.abs(e.deltaY)) {
    view.from += (e.deltaX || e.deltaY) / 1000 * view.span;
  } else {
    const place = zoomedPlace(e), k = Math.exp(clamp(e.deltaY, -200, 200) * 0.002);
    const span = clamp(view.span * k, 2, total);
    view.from = place - (place - view.from) * span / view.span;
    view.span = span;
  }
  paint();
}, { passive: false });

overview.onpointerdown = overview.onpointermove = (e) => {
  if (!(e.buttons & 1)) return;
  overview.setPointerCapture(e.pointerId);
  const place = placeAt(e, overview, 0, total);
  view.from = place - view.span / 2;
  seek(timeOf(place));
};

// ---------- rendering ----------

async function followJob() {
  for (;;) {
    const job = await api("job");
    if (job.state === "failed") throw new Error(job.error);
    if (job.state === "cancelled") { say("Cancelled."); return null; }
    if (job.state === "done") return job;
    say(`${{ export: "Exporting", preview: "Rendering preview", transcribe: "Transcribing" }[job.kind]} ${Math.floor(job.progress * 100)}%`, { cancel: true, stay: true });
    await new Promise((r) => setTimeout(r, 300));
  }
}

async function preview() {
  const range = whole ? [now(), Math.min(now() + 20, info.duration)] : target();
  if (!range) return;
  setPlaying(false);
  const around = picked || isEffect(sel) ? 1 : 0; // show an effect with a second on each side
  await api("preview", { project, start: Math.max(0, range[0] - around), end: Math.min(info.duration, range[1] + around) });
  if (!await followJob()) return;
  say("");
  $("#preview").hidden = false;
  const video = $("#preview video");
  video.src = "/preview?" + Date.now();
  video.play().catch(() => {});
}
function closePreview() {
  $("#preview").hidden = true;
  $("#preview video").removeAttribute("src");
  $("#preview video").load();
}

async function exportVideo() {
  await saveNow();
  await api("export", project);
  const job = await followJob();
  if (job) say("Saved " + job.path, { stay: true });
}

// ---------- controls ----------

$("#play").onclick = play;
$("#undo").onclick = () => timeTravel(undoStack, redoStack);
$("#redo").onclick = () => timeTravel(redoStack, undoStack);
$("#subtitles").onchange = (e) => edit(() => { project.subtitles = e.target.checked; });
$("#transcribe").onclick = $("#transcribe-again").onclick = () => guard(transcribe());
$("#export").onclick = () => guard(exportVideo());
$("#status button").onclick = () => guard(api("cancel", {}));
$("#status").onclick = (e) => { if ($("#status button").hidden) say(""); };
$("#preview-close").onclick = closePreview;
$("#layout").onchange = (e) => edit(() => setLayout(now(), e.target.value));
$("#layout-new").onclick = newLayout;
$("#layout-rename").onclick = renameLayout;
$("#layout-delete").onclick = deleteLayout;
$("#show-boxes").onchange = showBoxes;
$("#aim").onchange = (e) => {
  const box = e.target.value || null;
  if (box) aim = box;
  if (!isEffect(sel)) return;
  const effect = sel, apply = () => { effect.box = box; }, layout = layoutAt(effect.start);
  if (box && !project.layouts[layout][box]) { renderLayout(); drawBox(layout, box, apply); }
  else edit(apply);
};
$("#hide-cuts").onchange = (e) => setCompact(e.target.checked);
$("#whole").onclick = () => { const on = !whole; select(null); whole = on; renderEditor(); };
for (const b of document.querySelectorAll("[data-do]")) b.onclick = () => actions[b.dataset.do]();
const nudge = (edge, direction, big) => { if (sel) setEdge(edge, sel[edge] + direction * (big ? 1 : 0.1)); };
for (const b of document.querySelectorAll("[data-nudge]")) {
  const [edge, direction] = b.dataset.nudge.split(",");
  b.onclick = (e) => nudge(edge, +direction, e.shiftKey);
}
$("#settings").onsubmit = (e) => {
  e.preventDefault();
  const wanted = Object.fromEntries([...new FormData(e.target)].map(([k, v]) => [k, +v]));
  guard(api("detect", wanted).then(({ settings, sections }) => {
    edit(() => { project.settings = settings; project.sections = sections; sel = null; pick(null); });
    say(`Found ${sections.length} sections.`);
  }));
};

function step(direction) {
  const t = sel ? sel.start : now();
  const shown = compact ? kept() : project.sections;
  const list = direction > 0 ? shown : [...shown].reverse();
  const next = list.find((s) => (s.start - t) * direction > 0);
  if (next) { select(next); reveal(next); seek(next.start); }
}

const keys = {
  Space: play,
  ArrowLeft: (e) => seek(now() - (e.shiftKey ? 5 : 1)),
  ArrowRight: (e) => seek(now() + (e.shiftKey ? 5 : 1)),
  Comma: () => { setPlaying(false); seek(now() - 1 / info.fps); },
  Period: () => { setPlaying(false); seek(now() + 1 / info.fps); },
  ArrowUp: () => step(-1),
  ArrowDown: () => step(1),
  Digit1: (e) => nudge("start", -1, e.shiftKey),
  Digit2: (e) => nudge("start", 1, e.shiftKey),
  Digit3: (e) => nudge("end", -1, e.shiftKey),
  Digit4: (e) => nudge("end", 1, e.shiftKey),
};
const letters = { i: "setStart", o: "setEnd", s: "split", m: "merge", x: "toggle", n: "add", p: "preview" };

addEventListener("keydown", (e) => {
  if (!project || dragging) return;
  if (e.key === "Escape") { stopDrawing?.(); if (!$("#preview").hidden) closePreview(); else if (picked) { pick(null); renderEditor(); paint(); } return; }
  if (!$("#preview").hidden || e.altKey) return;
  if (e.target.matches("input:not([type=checkbox]), select, summary")) return;
  if (e.ctrlKey || e.metaKey) {
    const key = e.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    e.preventDefault();
    return key === "y" || e.shiftKey ? timeTravel(redoStack, undoStack) : timeTravel(undoStack, redoStack);
  }
  const key = e.key.toLowerCase();
  const run = keys[e.code] ?? (key === "g" ? () => $("#skip").click() : key === "h" ? () => setCompact(!compact) : actions[letters[key]]);
  if (!run) return;
  e.preventDefault();
  run(e);
});
// A clicked button would otherwise also react to the space bar.
addEventListener("click", (e) => { if (e.detail) e.target.closest("button, input[type=checkbox]")?.blur(); });

function layout() {
  const { clientWidth: w, clientHeight: h } = $("#frame");
  const scale = Math.min(w / info.width, h / info.height);
  $("#stage").style.width = info.width * scale + "px";
  $("#stage").style.height = info.height * scale + "px";
  $("#subtitle").style.fontSize = info.height * scale * 0.05 + "px";
  paint();
}

guard((async () => {
  [info, peaks] = await Promise.all([api("state"),
    fetch("/api/peaks").then((r) => r.arrayBuffer()).then((b) => new Uint8Array(b))]);
  ({ project, words, cues } = info);
  document.title = info.name + " - vodcut";
  for (const p of players) p.src = "/video";
  players[0].classList.add("front");
  players[1].preload = "auto";
  sel = kept()[0] ?? null;
  layout();
  render();
  if (sel) seek(sel.start);
  setCompact(!!localStorage.getItem("hideCuts"));
  new ResizeObserver(layout).observe($("#frame"));
  if (info.problems.length) say("Some effects didn't load:\n" + info.problems.join("\n"), { error: true });
  loop();
})());
