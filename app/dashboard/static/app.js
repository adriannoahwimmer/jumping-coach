"use strict";

/* Jumping Coach dashboard. Plain JavaScript, no build step.
   Live picture: /live.mjpg. Events: WebSocket /ws. Data: /api/... */

const $ = (selector, el = document) => el.querySelector(selector);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Chart colours follow the body part, never the position in a list.
const SERIES_COLORS = { 1: "#338ced", 2: "#e76624", 3: "#00a888", 4: "#d28e05" };
const FOOT_COLORS = { left: "#3caaff", right: "#ffaa3c" };   // same as the skeleton drawing
const INK = { text: "#efefef", secondary: "#9c9c9c", grid: "#303030", axis: "#474747" };
const STREAM_NAMES = { color: "Colour", mono: "High-speed", video: "Video" };
const EVENT_NAMES = { start: "Start", plant: "Plant", lowest: "Lowest point", takeoff: "Takeoff", peak: "Peak", landing: "Landing" };
const TYPE_SHORT = { standing: "Standing", approach_two: "Approach · 2 feet", approach_one: "Approach · 1 foot" };

const state = {
  jumps: [],
  athletes: { current: null, athletes: [] },
  currentId: null,
  detail: null,
  series: null,
  charts: [],
  progress: {},
  status: null,
  videoT: null,
  player: { stream: null, skeleton: true, rate: 0.25 },
  showFar: false,
  said: {},
  explains: {},
  version: 0,
};

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (e) {
    // The browser only says "Failed to fetch": the program behind this page is not answering.
    setOffline(true);
    throw new Error("The Jumping Coach program is not running. Start it again with start.bat; this page reconnects by itself.");
  }
  if (!response.ok) {
    let text = await response.text();
    try { text = JSON.parse(text).detail || text; } catch (e) { /* plain text */ }
    throw new Error(text || response.statusText);
  }
  return response.json();
}
const post = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});
const number3 = (n) => `#${String(n).padStart(3, "0")}`;
const median = (values) => {
  const v = [...values].sort((a, b) => a - b);
  return v.length ? (v.length % 2 ? v[(v.length - 1) / 2] : (v[v.length / 2 - 1] + v[v.length / 2]) / 2) : null;
};

/* ---------- status ---------- */

function setOffline(offline) {
  $("#offline").hidden = !offline;
  document.body.classList.toggle("offline", offline);
}

function chip(level, label, value) {
  const dot = level ? `<span class="dot ${level}"></span>` : "";
  return `<span class="chip">${dot}${esc(label)} <b>${esc(value)}</b></span>`;
}

function renderStatus(s) {
  state.status = s;
  const chips = [];
  if (s.camera_error) {
    chips.push(chip("critical", "Camera", "not available"));
  } else {
    const usb = s.usb === "SUPER" ? " · USB 3" : s.usb === "HIGH" ? " · USB 2 (slow)" : "";
    chips.push(chip("good", "Camera", (s.device || s.source) + usb));
  }
  for (const [name, st] of Object.entries(s.streams || {})) {
    chips.push(chip(null, STREAM_NAMES[name] || name, `${st.width}×${st.height} · ${Math.round(st.fps)} fps`));
  }
  if (s.depth && s.depth.wanted && !s.camera_error && /oak/i.test(s.source || "")) {
    chips.push(s.depth.on ? chip(s.depth.fps >= 5 ? "good" : "warning", "Depth",
        `${s.depth.fps} per second` + (s.depth.athlete_m ? ` · athlete ${s.depth.athlete_m.toFixed(2)} m away (camera reads ${s.depth.athlete_read_m.toFixed(2)} m, corrected)` : ""))
      : chip("warning", "Depth", "not available"));
  }
  chips.push(chip(s.person ? "good" : "warning", "Athlete", s.person ? "in picture" : "not in picture"));
  if (insoleChip(s.insoles)) chips.push(insoleChip(s.insoles));
  if (s.processing) chips.push(chip("warning", "Analysing", "jump " + s.processing.slice(-3)));
  $("#chips").innerHTML = chips.join("");

  const liveState = s.camera_error ? "camera not available"
    : s.state === "ended" ? "end of video file"
    : s.pose_error ? "skeleton model not loaded" : "";
  $("#live-state").textContent = liveState;
  $("#live-state").title = s.camera_error || s.pose_error || "";
  updateButtons();
  const auto = $("#auto-trigger");
  if (document.activeElement !== auto) auto.checked = !!s.auto_trigger;
  const depthBox = $("#depth-on");
  if (s.depth && document.activeElement !== depthBox) depthBox.checked = !!s.depth.wanted;
  $("#depth-state").textContent = !s.depth || !s.depth.wanted ? "" : s.depth.on ? "follows the distance to the athlete"
    : s.depth.error ? "could not be started: scale from the body instead" : "only with the OAK camera";
  $("#depth-state").title = (s.depth && s.depth.error) || "";
  renderVoice(s.voice);
  renderInsoleStatus(s.insoles);
}

function renderVoice(v) {
  if (!v) return;
  state.voice = { ...(state.voice || {}), ...v };
  const voice = state.voice;
  const box = $("#voice-on");
  if (document.activeElement !== box) box.checked = !!voice.enabled;
  const how = !voice.player ? "no audio player found"
    : voice.source ? voice.source
    : voice.has_key ? "ElevenLabs" : "no ElevenLabs key: Windows voice";
  const words = voice.claude ? "tip worded by Claude" : "fixed tip sentences (no Claude key)";
  const note = $("#voice-state");
  note.textContent = voice.enabled ? `${how} · ${words}` : "";
  note.title = [voice.problem, voice.wording_problem].filter(Boolean).join(" · ");
  if (v.text && v.tag) {
    // What was just said for a jump, shown with its tip.
    state.said[v.tag] = { text: v.text, source: v.source, wording: v.wording, problem: v.wording_problem };
    if (v.tag === state.currentId && $("#said")) $("#said").innerHTML = saidHtml(v.tag);
  }
}

function saidHtml(id) {
  const live = state.said[id];
  const kept = state.detail && state.detail.id === id ? state.detail.spoken : null;
  if (live) {
    return `<b>Spoken:</b> ${esc(live.text)} <span class="muted small">voice: ${esc(live.source || "")} · tip worded by: ${esc(live.wording || "fixed sentence")}${
      live.problem ? ` (${esc(live.problem)})` : ""}</span>`;
  }
  if (kept && kept.text && String(kept.source || "").startsWith("Claude")) {
    return `<b>Spoken tip:</b> ${esc(kept.text)} <span class="muted small">worded by ${esc(kept.source)}</span>`;
  }
  return "";
}

function showCountdown(msg) {
  const el = $("#countdown");
  if (msg.n === null || msg.n === undefined) { el.hidden = true; return; }
  el.hidden = false;
  if (msg.text) { el.className = "countdown guide"; el.textContent = msg.text; return; }
  if (msg.n > 0) { el.className = "countdown"; el.textContent = msg.n; }
  else {
    el.className = "countdown rec";
    el.textContent = msg.trigger === "reach" ? "Stand tall for a moment, then one hand as high as you can — and hold" : "Recording: jump now";
  }
}

/* ---------- athletes ---------- */

const athleteById = (id) => state.athletes.athletes.find((a) => a.id === id) || null;
const currentAthlete = () => athleteById(state.athletes.current);

const HEIGHT_KINDS = { reach: "at the hand", hips: "at the hips", flight: "flight-time estimate" };
const EYE_HEIGHT = 0.936;                      // eye height / body height, as in the analysis

// The athlete must be known before anything is recorded: the body height turns pixels into centimetres.
const athleteReady = () => { const a = currentAthlete(); return !!(a && a.body_height_m); };

function updateButtons() {
  const idle = !state.status || state.status.state === "idle";
  const ready = athleteReady();
  $("#btn-reach").disabled = !idle || !ready;
  $("#btn-record").disabled = !idle || !ready;
  for (const id of ["#btn-last", "#btn-last-long", "#btn-upload"]) $(id).disabled = !ready;
}

function stepState(el, level, text) {
  el.innerHTML = `<span class="dot ${level}"></span>${esc(text)}`;
}

function renderAthletes() {
  const select = $("#athlete-select");
  const list = state.athletes.athletes;
  select.innerHTML = list.length
    ? list.map((a) => `<option value="${esc(a.id)}" ${a.id === state.athletes.current ? "selected" : ""}>${esc(a.name)}</option>`).join("")
    : `<option value="">no athlete yet</option>`;
  select.disabled = !list.length;
  $("#btn-athlete-edit").disabled = !list.length;
  const a = currentAthlete();
  const facts = [];
  const complete = !!(a && a.body_height_m && a.body_mass_kg);
  if (!a) {
    stepState($("#athlete-state"), "critical", "choose first");
    facts.push(`<div class="hint">Press <b>New</b> and enter name, height and weight. Without the body height nothing can be
      measured in centimetres.</div>`);
  } else {
    stepState($("#athlete-state"), complete ? "good" : "warning", complete ? "chosen" : "incomplete");
    facts.push(`<div><span class="muted">Height</span> <b>${a.body_height_m ? Math.round(a.body_height_m * 100) + " cm" : "missing"}</b>
      <span class="muted"> · Weight</span> <b>${a.body_mass_kg ? esc(a.body_mass_kg) + " kg" : "missing"}</b></div>`);
    if (!complete) facts.push(`<div class="hint">Press <b>Edit</b> and enter the missing value.</div>`);
    const own = state.jumps.filter((j) => j.status === "ok" && j.athlete && j.athlete.id === a.id && j.headline && j.headline.value !== null);
    const kind = ["reach", "hips", "flight"].find((k) => own.some((j) => j.headline.key === k));
    if (kind) {
      const values = own.filter((j) => j.headline.key === kind).map((j) => j.headline.value);
      facts.push(`<div><span class="muted">${values.length} jump${values.length > 1 ? "s" : ""} ${HEIGHT_KINDS[kind]} · best</span>
        <b>${Math.max(...values).toFixed(1)} cm</b> <span class="muted small">typical ${median(values).toFixed(1)} cm</span></div>`);
    }
  }
  $("#athlete-facts").innerHTML = facts.join("");

  // Step 1: calibration
  const reach = a && a.reach && a.reach.standing_reach_cm ? a.reach : null;
  const button = $("#btn-reach");
  if (reach) {
    const hips = reach.hip_ratio && a.body_height_m ? Math.round(100 * reach.hip_ratio * (reach.ref_frac || EYE_HEIGHT) * a.body_height_m) : null;
    stepState($("#calibration-state"), "good", "done");
    const touch = reach.standing_touch_cm;
    $("#calibration-text").innerHTML = `Standing reach <b>${Math.round(touch || reach.standing_reach_cm)} cm</b>
      <span class="muted small">${touch ? "fingertips" : "knuckles"}</span>${hips ? ` · hips <b>${hips} cm</b>` : ""}
      <span class="muted small">ruler: ${a.reach_tape_cm && touch ? "your tape measurement" : reach.ref_kind === "head" ? "top of the head" : "eye height"}${reach.depth_bias !== null && reach.depth_bias !== undefined ? " · depth camera adjusted" : ""}</span>
      <span class="muted small">measured ${esc((reach.measured || "").replace("T", " ").slice(5, 16))}</span>`;
    button.textContent = "Measure again";
    button.classList.remove("primary");
  } else {
    stepState($("#calibration-state"), a ? "warning" : "", a ? "not done yet" : "");
    $("#calibration-text").innerHTML = `Stand where you will jump, <b>flat on both feet</b> (not on your toes). The voice leads you:
      first <b>stand tall with your arms down</b>, then stretch <b>one hand up as high as you can</b> and hold.
      Whole body and hand must be in the picture.`;
    button.textContent = "Measure standing reach";
    button.classList.toggle("primary", !!a);
  }
  $("#btn-record").classList.toggle("primary", !!reach || !a);

  // Step 2: jump
  if (!athleteReady()) {
    stepState($("#jump-state"), "", "");
    $("#jump-text").textContent = "Choose the athlete first.";
  } else if (reach) {
    stepState($("#jump-state"), "good", "height measured at the hand");
    $("#jump-text").innerHTML = `Jump and <b>reach up with one hand</b> at the top. The hand must stay in the picture.`;
  } else {
    stepState($("#jump-state"), "warning", "height only estimated");
    $("#jump-text").innerHTML = `Without the calibration the jump height is only an estimate from the flight time
      (jumps from standing: measured at the hips).`;
  }
  updateButtons();
}

async function refreshAthletes() {
  try { state.athletes = await api("/api/athletes"); } catch (e) { return; }
  renderAthletes();
}

function openAthleteForm(athlete) {
  const form = $("#athlete-form");
  form.hidden = false;
  form.dataset.id = athlete ? athlete.id : "";
  $("#athlete-name").value = athlete ? athlete.name : "";
  $("#athlete-height").value = athlete && athlete.body_height_m ? Math.round(athlete.body_height_m * 100) : "";
  $("#athlete-mass").value = athlete && athlete.body_mass_kg ? athlete.body_mass_kg : "";
  $("#athlete-tape").value = athlete && athlete.reach_tape_cm ? athlete.reach_tape_cm : "";
  $("#btn-athlete-delete").hidden = !athlete;
  $("#athlete-name").focus();
}

/* ---------- history ---------- */

function headlineText(h) {
  if (!h || h.value === undefined || h.value === null) return "";
  return `${h.measured === false ? "≈ " : ""}${h.value} ${h.unit || ""}`;      // ≈ : estimated, not measured
}

function shownJumps() {
  if (!$("#history-filter").checked || !state.athletes.current) return state.jumps;
  return state.jumps.filter((j) => j.athlete && j.athlete.id === state.athletes.current);
}

function renderHistory() {
  const list = $("#history");
  const jumps = shownJumps();
  if (!jumps.length) {
    list.innerHTML = `<li class="muted" style="cursor:default">Recorded jumps appear here.</li>`;
    return;
  }
  list.innerHTML = jumps.map((j) => {
    const progress = state.progress[j.id];
    const sub = progress ? `analysing: ${progress.stage} ${Math.round(progress.fraction * 100)} %`
      : j.status === "ok" ? (j.tip_title || "")
      : j.status === "reach" ? "standing reach"
      : j.status === "recorded" ? "recorded"
      : j.status === "no_person" ? "no person found"
      : j.status === "no_jump" ? "no jump found" : j.status;
    const who = j.athlete && j.athlete.label ? j.athlete.label : "";
    const kind = j.jump_type ? TYPE_SHORT[j.jump_type] : "";
    return `<li data-id="${esc(j.id)}" class="${j.id === state.currentId ? "current" : ""}">
      <span class="num">${number3(j.number)}</span>
      <span>${esc(j.time)} <span class="muted small">${esc(who)}</span></span>
      <span class="val">${esc(headlineText(j.headline))}</span>
      <span class="sub">${kind ? `<span class="kind">${esc(kind)}</span> ` : ""}${esc(sub)}</span></li>`;
  }).join("");
}

async function refreshJumps(selectId) {
  state.jumps = await api("/api/jumps");
  const wanted = selectId || state.currentId || (state.jumps[0] && state.jumps[0].id);
  renderHistory();
  renderAthletes();
  if (wanted && state.jumps.some((j) => j.id === wanted)) {
    if (wanted !== state.currentId || selectId) await loadJump(wanted);
  } else if (!state.jumps.length) {
    state.currentId = null;
    renderEmpty();
  } else {
    await loadJump(state.jumps[0].id);
  }
}

/* ---------- explanations on hover ---------- */

function explainHtml(title, value, e, reason, careful) {
  e = e || {};
  const pictures = (e.pictures || []).map((key) => {
    const frame = ((state.detail.result || {}).keyframes || []).find((k) => k.key === key);
    const url = frame && fileUrl(frame.file);
    return url ? `<figure><img src="${esc(url)}" alt="${esc(frame.name)}"><figcaption>${esc(frame.name)}
      ${typeof frame.t === "number" ? `<span class="muted">${frame.t >= 0 ? "+" : ""}${frame.t.toFixed(2)} s</span>` : ""}</figcaption></figure>` : "";
  }).join("");
  const span = e.span && e.span[0] !== null && e.span[1] !== null && e.span[0] !== e.span[1]
    ? `<div class="row"><span class="k">Measured</span><span>from ${e.span[0] >= 0 ? "+" : ""}${e.span[0].toFixed(2)} s to
       ${e.span[1] >= 0 ? "+" : ""}${e.span[1].toFixed(2)} s (0 = takeoff)</span></div>` : "";
  return `<div class="pop-title">${esc(title)}${value ? ` <b>${esc(value)}</b>` : ""}</div>
    ${reason ? `<div class="row"><span class="k">Not shown</span><span>${esc(reason)}</span></div>` : ""}
    ${e.what ? `<div class="row"><span class="k">What</span><span>${esc(e.what)}</span></div>` : ""}
    ${e.how ? `<div class="row"><span class="k">How</span><span>${esc(e.how)}</span></div>` : ""}
    ${span}
    ${e.caveat ? `<div class="row"><span class="k">Note</span><span>${esc(e.caveat)}</span></div>` : ""}
    ${(careful || []).map((text) => `<div class="row careful"><span class="k">Careful</span><span>${esc(text)}</span></div>`).join("")}
    ${pictures ? `<div class="pop-pictures">${pictures}</div>` : ""}`;
}

// The explanation opens on hover and stays while the mouse is on the number or inside the
// explanation itself. A click on the number pins it open until it is closed.
const pop = { target: null, pinned: false, timer: null };

function placePopover(target) {
  const el = $("#popover");
  const box = target.getBoundingClientRect();
  const width = Math.min(560, window.innerWidth - 24);
  el.style.width = `${width}px`;
  el.style.left = `${Math.min(Math.max(12, box.left), window.innerWidth - width - 12)}px`;
  el.style.maxHeight = `${window.innerHeight - 16}px`;
  const height = el.offsetHeight;
  const below = window.innerHeight - box.bottom - 16, above = box.top - 16;
  let top = height <= below || below >= above ? box.bottom + 8 : box.top - height - 8;
  top = Math.min(Math.max(8, top), Math.max(8, window.innerHeight - height - 8));
  el.style.top = `${top}px`;
}

function showPopover(target, pin) {
  const html = state.explains[target.dataset.explain];
  const el = $("#popover");
  if (!html) return;
  clearTimeout(pop.timer);
  if (pop.pinned && pop.target !== target && !pin) return;      // a pinned explanation stays
  const changed = pop.target !== target || el.hidden;
  pop.target = target;
  if (pin) pop.pinned = true;
  if (changed || pin) {
    el.innerHTML = `${html}<div class="pop-foot">${pop.pinned
      ? `<span>Pinned.</span><button class="ghost" id="pop-close">Close</button>`
      : `<span>Click the number to keep this open.</span>`}</div>`;
    el.classList.toggle("pinned", pop.pinned);
    el.hidden = false;
    el.scrollTop = 0;
    placePopover(target);
    for (const img of el.querySelectorAll("img")) img.addEventListener("load", () => { if (pop.target === target) placePopover(target); });
    if ($("#pop-close")) $("#pop-close").onclick = () => hidePopover();
  }
}

function hidePopover() {
  clearTimeout(pop.timer);
  pop.target = null;
  pop.pinned = false;
  $("#popover").hidden = true;
}

function hidePopoverSoon() {
  clearTimeout(pop.timer);
  if (!pop.pinned) pop.timer = setTimeout(hidePopover, 350);
}

const explainTarget = (node) => (node && node.closest ? node.closest("[data-explain]") : null);
const inPopover = (node) => !!(node && node.closest && node.closest("#popover"));

document.addEventListener("mouseover", (event) => {
  if (inPopover(event.target)) { clearTimeout(pop.timer); return; }
  const target = explainTarget(event.target);
  if (target) showPopover(target, false);
});
document.addEventListener("mouseout", (event) => {
  const from = explainTarget(event.target) || (inPopover(event.target) ? $("#popover") : null);
  if (!from) return;
  const to = event.relatedTarget;
  if (to && (from.contains(to) || inPopover(to) || explainTarget(to) === pop.target)) return;
  hidePopoverSoon();
});
document.addEventListener("click", (event) => {
  if (inPopover(event.target)) return;
  const target = explainTarget(event.target);
  if (target) {
    if (pop.pinned && pop.target === target) hidePopover(); else showPopover(target, true);
  } else if (pop.pinned) {
    hidePopover();
  }
});
document.addEventListener("focusin", (event) => {
  const target = explainTarget(event.target);
  if (target) showPopover(target, false);
});
document.addEventListener("focusout", (event) => { if (!inPopover(event.relatedTarget)) hidePopoverSoon(); });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") hidePopover(); });
// Scrolling the page closes an explanation that is not pinned; scrolling inside it does not.
window.addEventListener("scroll", (event) => { if (!pop.pinned && !inPopover(event.target)) hidePopover(); }, true);

/* ---------- jump panel ---------- */

function renderEmpty() {
  destroyCharts();
  $("#jump").innerHTML = `<div class="empty"><h1>No jump yet</h1>
    <p>Keep your whole body in the picture, then press <b>Record jump</b>.</p></div>`;
}

async function loadJump(id) {
  state.currentId = id;
  state.version += 1;
  const version = state.version;
  history.replaceState(null, "", `#${id}`);
  renderHistory();
  let detail;
  try { detail = await api(`/api/jumps/${id}`); } catch (e) { return; }
  let series = null;
  const seriesFile = detail.result && detail.result.series_file;
  if (seriesFile && detail.files[seriesFile]) {
    try { series = await api(`${detail.files[seriesFile]}?v=${Date.now()}`); } catch (e) { series = null; }
  }
  let insSeries = null;
  const insFile = detail.result && detail.result.insoles && detail.result.insoles.series_file;
  if (insFile && detail.files[insFile]) {
    await loadInsoleLayout();
    try { insSeries = await api(`${detail.files[insFile]}?v=${Date.now()}`); } catch (e) { insSeries = null; }
  }
  if (version !== state.version) return;
  state.detail = detail;
  state.series = series;
  state.insSeries = insSeries;
  renderJump();
}

function fileUrl(name) {
  const url = state.detail.files[name];
  return url ? `${url}?v=${state.version}` : null;
}

function availableStreams() {
  return Object.keys(state.detail.files)
    .filter((n) => /^video_.+\.mp4$/.test(n)).map((n) => n.slice(6, -4));
}

function heightsHtml(r) {
  const rows = (r.heights || []).filter((h) => h.key !== (r.headline || {}).key);
  if (!rows.length) return "";
  return `<div class="heights"><div class="heights-head">Other ways to look at the height</div>${rows.map((h) => {
    const id = `height:${h.key}`;
    state.explains[id] = explainHtml(h.label, h.value === null ? "" : `${h.value} ${h.unit}`, h.explain, h.reason);
    return `<div class="height-row" tabindex="0" data-explain="${esc(id)}">
      <span class="name">${esc(h.label)}</span>
      <span class="num">${h.value === null ? "–" : esc(h.value)}<small>${h.value === null ? "" : esc(h.unit)}</small></span>
      <span class="what">${esc(h.value === null ? (h.reason || "") : h.text)}</span></div>`;
  }).join("")}</div>`;
}

function profileHtml(r) {
  const p = r.profile;
  if (!p) return "";
  const side = (score) => score < -0.33 ? "points to hip and strength" : score > 0.33 ? "points to ankle and elastic" : "in between";
  state.explains["profile"] = `<div class="pop-title">Jumper profile <b>${esc(p.label)}</b></div>
    <div class="row"><span class="k">What</span><span>Where this jump sits between a deep, slower, hip-driven jump and a short,
      stiff, bouncy one that lives off the Achilles tendon.</span></div>
    ${p.parts.map((part) => `<div class="row"><span class="k">${esc(part.label)}</span><span>${esc(part.text)}: ${side(part.score)}</span></div>`).join("")}
    <div class="row"><span class="k">Note</span><span>${esc(p.note)}</span></div>`;
  return `<div class="card profile" tabindex="0" data-explain="profile">
    <div class="category">Jumper profile <span class="help">?</span></div>
    <div class="title">${esc(p.label[0].toUpperCase() + p.label.slice(1))}</div>
    <div class="spectrum"><div class="track"></div><div class="marker" style="left:${Math.min(98, Math.max(2, p.position))}%"></div></div>
    <div class="ends"><span>hip and strength</span><span>ankle and elastic</span></div>
    <div class="muted small">${p.parts.map((part) => esc(part.text)).join(" · ")}${p.confidence === "low" ? " · based on one sign only" : ""}</div>
  </div>`;
}

function phasesHtml(r) {
  const ph = r.phases;
  if (!ph || ph.t1 <= ph.t0) return "";
  const x = (t) => `${(100 * (t - ph.t0) / (ph.t1 - ph.t0)).toFixed(2)}%`;
  const w = (a, b) => `${(100 * (b - a) / (ph.t1 - ph.t0)).toFixed(2)}%`;
  const ticks = [];
  for (let t = Math.ceil(ph.t0 * 4) / 4; t <= ph.t1 + 1e-9; t += 0.25) {
    ticks.push(`<span class="tick" style="left:${x(t)}">${Math.abs(t) < 1e-9 ? "takeoff" : (t > 0 ? "+" : "") + t.toFixed(2).replace(/0$/, "") + " s"}</span>`);
  }
  const feet = ["left", "right"].map((foot) => `<div class="lane"><span class="lane-name">${foot} foot</span>
    <div class="lane-track">${((ph.feet || {})[foot] || []).map(([a, b]) =>
      `<span class="contact" style="left:${x(a)};width:${w(a, b)};background:${FOOT_COLORS[foot]}"></span>`).join("")}</div></div>`).join("");
  const soles = ph.soles ? ["left", "right"].filter((foot) => ph.soles[foot]).map((foot) => `<div class="lane sole-lane"><span class="lane-name">${foot} insole</span>
    <div class="lane-track">${ph.soles[foot].map(([a, b]) =>
      `<span class="contact" style="left:${x(a)};width:${w(a, b)};background:${FOOT_COLORS[foot]}"></span>`).join("")}</div></div>`).join("") : "";
  return `<div class="card phases">
    <div class="card-head"><h2>Phases of the jump</h2>
      <span class="muted small">coloured bars: foot on the ground · click to move the video there · ±${esc(ph.resolution_ms)} ms</span></div>
    <div class="timeline" id="timeline" data-t0="${ph.t0}" data-t1="${ph.t1}">
      <div class="lane"><span class="lane-name">phase</span><div class="lane-track segs">${ph.segments.map((s) =>
        `<span class="seg ${esc(s.key)}" style="left:${x(s.from)};width:${w(s.from, s.to)}" title="${esc(s.label)}: ${((s.to - s.from) * 1000).toFixed(0)} ms">
          <span>${esc(s.label)}</span></span>`).join("")}</div></div>
      ${feet}${soles}
      <div class="lane axis"><span class="lane-name"></span><div class="lane-track">${ticks.join("")}</div></div>
      <div class="cursor" id="timeline-cursor" hidden></div>
    </div></div>`;
}

function jointsHtml(r) {
  const j = r.joints;
  if (!j) return "";
  const head = ["left", "right"].map((s) => `<th colspan="2">${s} <span class="muted small">${esc((j.sides[s] || {}).state || "")}</span></th>`).join("");
  const sub = ["left", "right"].map(() => j.columns.map((c) => `<th>${esc(c)}</th>`).join("")).join("");
  return `<div class="card"><div class="card-head"><h2>Every joint, left and right</h2>
    <span class="muted small">${esc(j.note)}</span></div>
    <table class="values"><thead><tr><th></th>${head}</tr><tr><th></th>${sub}</tr></thead>
    <tbody>${j.rows.map((row) => `<tr><td>${esc(row.label)}</td>${row.left.map((v) => `<td>${esc(v)}</td>`).join("")}
      ${row.right.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function comparisonHtml(d, r) {
  const h = r.headline || {};
  if (h.value === null || h.value === undefined) return "";
  const who = d.athlete && d.athlete.id;
  const kindText = HEIGHT_KINDS[h.key] || "";
  // Heights obtained in different ways are different quantities and are not mixed.
  const same = state.jumps.filter((j) => j.status === "ok" && j.headline && j.headline.key === h.key && j.headline.value !== null);
  const mine = same.filter((j) => j.jump_type === d.jump_type && who && j.athlete && j.athlete.id === who);
  if (mine.length < 2 && same.length < 3) return "";
  const parts = [];
  if (mine.length >= 2) {
    const heights = mine.map((j) => j.headline.value);
    const lo = Math.min(...heights), hi = Math.max(...heights);
    const pos = (v) => hi > lo ? 4 + 92 * (v - lo) / (hi - lo) : 50;
    const typical = median(heights);
    parts.push(`<div class="compare-line"><b>${esc(d.athlete.label || "This athlete")}</b>, ${mine.length} ${esc((TYPE_SHORT[d.jump_type] || "").toLowerCase())} jumps:
        typical <b>${typical.toFixed(1)} cm</b>, range ${lo.toFixed(1)}–${hi.toFixed(1)} cm (${esc(kindText)})</div>
      <div class="dots">${mine.map((j) => `<span class="dot-jump ${j.id === d.id ? "this" : ""}" style="left:${pos(j.headline.value)}%"
        title="${number3(j.number)}: ${j.headline.value.toFixed(1)} cm" data-id="${esc(j.id)}"></span>`).join("")}
        <span class="typical" style="left:${pos(typical)}%" title="typical (median)"></span></div>
      <div class="ends"><span>${lo.toFixed(0)} cm</span><span>${hi.toFixed(0)} cm</span></div>`);
  }
  if (same.length >= 3) {
    const below = same.filter((j) => j.headline.value < h.value).length;
    parts.push(`<div class="compare-line muted">Higher than ${Math.round(100 * below / Math.max(1, same.length - 1))} % of the
      ${same.length} jumps on this laptop whose height was obtained the same way (${esc(kindText)}; all athletes, all jump types).</div>`);
  }
  return `<div class="card compare"><div class="card-head"><h2>Compared with other jumps</h2>
    <span class="muted small">one jump says little: look at the typical value and the spread</span></div>${parts.join("")}</div>`;
}

function renderJump() {
  destroyCharts();
  hidePopover();
  state.explains = {};
  const d = state.detail;
  const oldVideo = $("#video");
  state.resume = oldVideo && oldVideo.dataset.jump === d.id && oldVideo.currentTime > 0
    ? { time: oldVideo.currentTime, paused: oldVideo.paused } : null;
  const r = d.result || {};
  const progress = state.progress[d.id];
  const parts = [];
  const measured = r.status === "ok" || r.status === "reach";

  const conf = r.quality && r.quality.confidence;
  const confLevel = conf === "high" ? "good" : conf === "medium" ? "warning" : conf === "low" ? "critical" : "";
  const athleteOptions = state.athletes.athletes.map((a) =>
    `<option value="${esc(a.id)}" ${d.athlete && d.athlete.id === a.id ? "selected" : ""}>${esc(a.name)}</option>`).join("");
  const unknown = !d.athlete || !d.athlete.id || !athleteById(d.athlete.id);
  parts.push(`<div class="jump-head">
    <h1>${r.status === "reach" ? "Standing reach" : "Jump"} ${number3(d.number)}</h1>
    <span class="muted">${esc(d.date)} · ${esc(d.time)}</span>
    ${r.jump ? `<span class="badge type" tabindex="0" data-explain="jumptype">${esc(r.jump.label)} · ${esc(r.jump.takeoff_feet_label)}</span>` : ""}
    ${conf ? `<span class="badge" tabindex="0" data-explain="confidence"><span class="dot ${confLevel}"></span>Confidence: ${esc(conf)} <span class="help">?</span></span>` : ""}
    ${progress && measured ? `<span class="badge"><span class="dot warning"></span><span id="progress-text">${esc(progress.stage)}</span>…</span>` : ""}
    <span class="spacer"></span>
    ${state.athletes.athletes.length ? `<label class="who">Athlete <select id="jump-athlete" title="Who jumped here? Changing it recalculates the numbers">
      ${unknown ? `<option value="" selected>${esc((d.athlete && d.athlete.label) || "not set")}</option>` : ""}${athleteOptions}</select></label>` : ""}
    <button class="ghost" id="btn-reprocess" title="Run the analysis again">Analyse again</button>
    <button class="ghost" id="btn-delete">Delete</button>
  </div>`);
  if (conf) {
    const q = r.quality;
    const others = (q.flags || []).filter((f) => !f.counts && f.level !== "info");
    state.explains["confidence"] = `<div class="pop-title">Confidence: ${esc(conf)}</div>
      <div class="row"><span class="k">What</span><span>How far to trust ${esc(q.of || "the jump height")}. Only remarks about that number
        count: none is high, one is medium, two or more is low.</span></div>
      ${(q.reasons || []).length ? q.reasons.map((text) => `<div class="row careful"><span class="k">Counts</span><span>${esc(text)}</span></div>`).join("")
        : `<div class="row"><span class="k">Counts</span><span>Nothing: no remark concerns this number.</span></div>`}
      ${others.length ? `<div class="row"><span class="k">Does not count</span><span>${others.map((f) => `${esc(f.topic)}: ${esc(f.text)}`).join("<br>")}
        <br><span class="muted">These are shown with the numbers they concern (marked “!”).</span></span></div>` : ""}`;
  }
  if (r.jump) {
    state.explains["jumptype"] = `<div class="pop-title">${esc(r.jump.label)}</div>
      <div class="row"><span class="k">Why</span><span>${esc(r.jump.why)}</span></div>
      <div class="row"><span class="k">Takeoff</span><span>${esc(r.jump.takeoff_feet_label)}. A foot that was lifted more than 0.1 s
        before takeoff did not push off.</span></div>
      <div class="row"><span class="k">Types</span><span>Standing jump · approach jump with two-foot takeoff · approach jump with one-foot takeoff.</span></div>`;
  }

  if (progress && !measured) {
    parts.push(`<div class="card"><b>Analysing…</b> <span class="muted" id="progress-text">${esc(progress.stage)}</span>
      <div class="progress"><div id="progress-bar" style="width:${Math.round(progress.fraction * 100)}%"></div></div></div>`);
  }

  if (measured) {
    const h = r.headline || {};
    const tip = r.tip;
    const flags = (r.quality && r.quality.flags) || [];
    const estimate = h.measured === false;
    state.explains["headline"] = explainHtml(`${h.label}: ${h.sub || ""}`, `${h.value} ${h.unit || ""}`, h.explain, "",
      (r.quality && r.quality.reasons) || []);
    parts.push(`<div class="summary ${r.profile ? "three" : ""}">
      <div class="card hero ${estimate ? "estimate" : ""}">
        <div class="hero-main" tabindex="0" data-explain="headline">
          <div class="label">${esc(h.label || "Jump height")} <span class="help">?</span></div>
          <div class="value">${estimate ? `<span class="approx">≈</span>` : ""}${esc(h.value ?? "–")}<small>${esc(h.unit || "")}</small></div>
          <div class="sub">${esc(h.sub || "")}</div>
          <div class="note">${esc(h.note || "")}</div>
        </div>
        ${heightsHtml(r)}
        ${flags.length ? `<div class="flags">${flags.map((f) => `<div class="flag ${esc(f.level)} ${f.counts ? "" : "other"}">
          <span class="icon">${f.level === "info" ? "i" : "!"}</span><span>${f.topic ? `<b>${esc(f.topic)}:</b> ` : ""}${esc(f.text)}</span></div>`).join("")}</div>` : ""}
      </div>
      ${r.status === "reach" ? `<div class="card tip"><div class="category">Step 1 · Calibration</div>
        <div class="title">${h.value ? `Stored for ${esc((d.athlete && d.athlete.label) || "this athlete")}` : "Body height missing"}</div>
        <div class="text">${h.value ? `Standing reach ${esc(h.value)} cm${r.calibration && r.calibration.touch_cm ? " at the fingertips" : " at the knuckles"}${r.calibration && r.calibration.hip_standing_cm ? `, hips ${esc(r.calibration.hip_standing_cm)} cm above the floor` : ""}.
          ${r.calibration ? (r.calibration.ruler === "tape"
            ? `Ruler: your standing reach measured with a tape (${esc(r.calibration.touch_cm)} cm). The camera alone would have said ${esc(r.calibration.camera_touch_cm)} cm.`
            : `Ruler: floor to ${r.calibration.ruler === "head" ? "the top of your head (your body height)" : "your eyes (93.6 % of your body height)"}.
               Not checked with a tape: about ±5 cm. Enter a tape-measured standing reach in the athlete's profile to make it exact.`) : ""}
          ${r.calibration && r.calibration.depth ? `Depth camera: it read ${esc(r.calibration.depth.distance_m)} m to you; your size in the picture says
            ${esc(r.calibration.depth.distance_by_body_m)} m (${r.calibration.depth.difference_percent >= 0 ? "+" : ""}${esc(r.calibration.depth.difference_percent)} %).
            ${r.calibration.depth.adjusted ? "That difference is stored and taken out of the depth readings of your jumps." : "Too far apart to adjust: the depth camera is not used for your jumps."}` : ""}
          ${r.calibration && r.calibration.headroom_cm !== null && r.calibration.headroom_cm !== undefined
            ? `The picture has room for a jump of up to about ${esc(r.calibration.headroom_cm)} cm at this distance from the camera.` : ""}
          Next: step 2, jump and reach up with one hand.` : esc(r.message || "")}</div></div>`
      : `<div class="card tip">${tip ? `
        <div class="category">${esc(tip.category_label || tip.category || "Tip")}</div>
        <div class="title">${esc(tip.title)}</div>
        <div class="text">${esc(tip.text)}</div>
        ${tip.why ? `<div class="why">Why: ${esc(tip.why)}</div>` : ""}
        ${r.training_tip ? `<div class="training"><div class="category">${esc(r.training_tip.category_label || "Next gym session")}</div>
          <div class="title small-title">${esc(r.training_tip.title)}</div><div class="text">${esc(r.training_tip.text)}</div>
          ${r.training_tip.why ? `<div class="why">Why: ${esc(r.training_tip.why)}</div>` : ""}</div>` : ""}
        ${r.insoles && r.insoles.remark ? `<div class="insole-remark"><b>Insoles:</b> ${esc(r.insoles.remark.say)}
          ${(r.insoles.remark.notes || []).length ? `<span class="muted small">${esc(r.insoles.remark.notes.join(" "))}</span>` : ""}</div>` : ""}
        <div class="said" id="said">${saidHtml(d.id)}</div>
        <div class="controls"><button class="ghost" id="btn-speak" title="Say the height and this tip through the speaker">Say it again</button></div>`
        : `<div class="category">Tip</div><div class="text muted">No tip for this jump yet.</div>`}
      </div>`}
      ${profileHtml(r)}
    </div>`);
    if (r.metrics && r.metrics.length) {
      parts.push(`<div class="tiles">${r.metrics.map((m) => {
        const id = `tile:${m.key || m.label}`;
        const missing = m.value === null || m.value === undefined;
        state.explains[id] = explainHtml(m.label, missing ? "" : `${m.value} ${m.unit || ""}`, m.explain, missing ? m.reason : "", m.careful);
        return `<div class="tile ${missing ? "missing" : ""} ${m.careful ? "careful" : ""}" tabindex="0" data-explain="${esc(id)}">
          <div class="label">${esc(m.label)} ${m.careful ? `<span class="warn" title="There is a remark about this number">!</span>` : ""}<span class="help">?</span></div>
          <div class="value">${missing ? "–" : esc(m.value)}<small>${missing ? "" : esc(m.unit || "")}</small></div>
          <div class="note">${esc(missing ? "not for this jump: hover for why" : (m.note || ""))}</div></div>`;
      }).join("")}</div>`);
    }
    parts.push(phasesHtml(r));
    parts.push(insolesHtml(r));
  } else if (r.status) {
    parts.push(`<div class="card"><b>${r.status === "no_person" ? "No person found in this clip"
      : r.status === "no_jump" ? "No jump found in this clip" : "Analysis problem"}</b>
      <p class="muted" style="margin-top:4px">${esc(r.message || "")}</p></div>`);
    parts.push(insolesHtml(r));
  }

  // Video + key frames
  const streams = availableStreams();
  if (streams.length) {
    if (!streams.includes(state.player.stream)) {
      const preferred = r.streams && r.streams.display;
      state.player.stream = streams.includes(preferred) ? preferred : streams.includes("color") ? "color" : streams[0];
    }
    const keyframes = r.keyframes || [];
    let right = "";
    if (keyframes.length) {
      right = `<div class="card keyframes"><div class="card-head"><h2>Key moments</h2>
        <span class="muted small">measured heights and distances are drawn in · click a picture to move the video there</span></div>
        <div class="strip">${keyframes.map((k) => `<figure class="keyframe" data-t="${k.t}">
          <img src="${esc(fileUrl(k.file) || "")}" alt="${esc(k.name)}">
          <figcaption><div class="name">${esc(k.name)}</div>
          <div class="lines">${(k.lines || []).map(esc).join("<br>")}</div></figcaption></figure>`).join("")}</div></div>`;
    }
    parts.push(`<div class="media">
      <div class="card player">
        <div class="player-shell" id="player-shell">
          <div class="video-wrap"><video id="video" controls controlslist="nofullscreen nodownload" disablepictureinpicture muted playsinline preload="auto"></video>
            <canvas id="skeleton"></canvas></div>
          <div class="controls" id="player-controls"></div>
        </div>
      </div>${right}</div>`);
  }

  if (state.series && state.series.charts && state.series.charts.length) {
    parts.push(`<div class="card"><div class="card-head"><h2>Curves</h2>
      <button class="ghost ${state.showFar ? "on" : ""}" id="btn-far" title="Also draw the body side away from the camera (dashed)">Both body sides</button></div>
      <div id="charts"></div></div>`);
  }
  if (r.status === "ok") {
    parts.push(jointsHtml(r));
    parts.push(comparisonHtml(d, r));
  }

  $("#jump").innerHTML = parts.join("");

  $("#btn-delete").onclick = async () => {
    if (!confirm(`Delete ${number3(d.number)} and its video?`)) return;
    try { await api(`/api/jumps/${d.id}`, { method: "DELETE" }); } catch (e) { alert(e.message); return; }
    state.currentId = null;
    await refreshJumps();
  };
  $("#btn-reprocess").onclick = () => post(`/api/jumps/${d.id}/reprocess`).catch((e) => alert(e.message));
  if ($("#jump-athlete")) {
    $("#jump-athlete").onchange = (event) => {
      if (event.target.value) post(`/api/jumps/${d.id}/athlete`, { athlete_id: event.target.value }).catch((e) => alert(e.message));
    };
  }
  if ($("#btn-speak")) $("#btn-speak").onclick = () => post(`/api/jumps/${d.id}/speak`).catch((e) => alert(e.message));
  if ($("#btn-far")) $("#btn-far").onclick = () => { state.showFar = !state.showFar; renderJump(); };
  for (const el of document.querySelectorAll(".keyframe")) {
    el.onclick = () => seekTo(parseFloat(el.dataset.t));
  }
  for (const el of document.querySelectorAll(".dot-jump")) el.onclick = () => loadJump(el.dataset.id);
  const timeline = $("#timeline");
  if (timeline) {
    timeline.onclick = (event) => {
      const track = $(".lane-track", timeline).getBoundingClientRect();
      const f = (event.clientX - track.left) / track.width;
      if (f < 0 || f > 1) return;
      const t0 = parseFloat(timeline.dataset.t0), t1 = parseFloat(timeline.dataset.t1);
      seekTo(t0 + f * (t1 - t0));
    };
  }
  if (streams.length) setupPlayer();
  if ($("#charts")) buildCharts();
  buildInsoleChart();
  updateJumpSoles();
  drawPushSoles();
}

function moveTimelineCursor() {
  const timeline = $("#timeline"), cursor = $("#timeline-cursor");
  if (!timeline || !cursor) return;
  const t0 = parseFloat(timeline.dataset.t0), t1 = parseFloat(timeline.dataset.t1);
  const t = state.videoT;
  if (t === null || t === undefined || t < t0 || t > t1) { cursor.hidden = true; return; }
  const track = $(".lane-track", timeline);
  cursor.hidden = false;
  cursor.style.left = `${track.offsetLeft + track.offsetWidth * (t - t0) / (t1 - t0)}px`;
}

/* ---------- video player ---------- */

function streamOffset(stream) {
  const r = state.detail.result || {};
  const offsets = (r.streams && r.streams.offsets) || {};
  return offsets[stream] || 0;
}

function toggleFullscreen() {
  const shell = $("#player-shell");
  if (!shell) return;
  if (document.fullscreenElement) document.exitFullscreen();
  else if (shell.requestFullscreen) shell.requestFullscreen().catch(() => {});
}
document.addEventListener("fullscreenchange", () => { renderPlayerControls(); setTimeout(drawSkeleton, 60); });

function renderPlayerControls() {
  const el = $("#player-controls");
  if (!el || !state.detail) return;
  const p = state.player;
  const streams = availableStreams();
  const btn = (label, on, action, title) =>
    `<button data-action="${action}" class="${on ? "on" : ""}" title="${esc(title || "")}">${esc(label)}</button>`;
  const html = [];
  if (streams.length > 1) {
    for (const s of streams) html.push(btn(STREAM_NAMES[s] || s, s === p.stream, `stream:${s}`,
      s === "mono" ? "Global-shutter camera, about 99 pictures per second" : "Colour camera, 30 pictures per second"));
    html.push(`<span class="sep"></span>`);
  }
  html.push(btn("Skeleton", p.skeleton, "skeleton", "Show or hide the skeleton"));
  html.push(`<span class="sep"></span>`);
  for (const [label, rate] of [["1×", 1], ["½×", 0.5], ["¼×", 0.25], ["⅒×", 0.1]]) {
    html.push(btn(label, p.rate === rate, `rate:${rate}`, "Playback speed"));
  }
  html.push(`<span class="sep"></span>`);
  html.push(btn("◀", false, "step:-1", "One picture back"));
  html.push(btn("▶", false, "step:1", "One picture forward"));
  html.push(`<span class="sep"></span>`);
  html.push(btn(document.fullscreenElement ? "Exit full screen" : "Full screen", !!document.fullscreenElement, "fullscreen",
    "Large view with the skeleton drawn in"));
  el.innerHTML = html.join("");
}

function setupPlayer() {
  const video = $("#video");
  const p = state.player;

  const load = (keepTime) => {
    const chartTime = keepTime && !Number.isNaN(video.currentTime) ? video.currentTime + streamOffset(p.loaded) : null;
    p.loaded = p.stream;
    video.src = fileUrl(`video_${p.stream}.mp4`);
    // Skeleton points for this stream; the browser draws them over the video.
    const wanted = `${state.detail.id}/${p.stream}/${state.version}`;
    state.pose = null;
    state.poseKey = wanted;
    api(`/api/jumps/${state.detail.id}/pose/${p.stream}`)
      .then((pose) => { if (state.poseKey === wanted) { state.pose = pose; drawSkeleton(); } })
      .catch(() => {});
    video.playbackRate = p.rate;
    video.dataset.jump = state.detail.id;
    video.onloadedmetadata = () => {
      video.playbackRate = p.rate;
      if (chartTime !== null) video.currentTime = Math.max(0, chartTime - streamOffset(p.stream));
      else if (state.resume) {
        video.currentTime = state.resume.time;
        if (!state.resume.paused) video.play().catch(() => {});
        state.resume = null;
      } else {
        // A long clip: start shortly before the jump, not at the walking-in.
        const r = state.detail.result || {};
        const from = r.phases ? r.phases.t0 - streamOffset(p.stream) : 0;
        if (from > 0.5) video.currentTime = from;
      }
    };
    renderPlayerControls();
  };

  $("#player-controls").onclick = (event) => {
    const action = event.target.dataset && event.target.dataset.action;
    if (!action) return;
    const [kind, value] = action.split(":");
    if (kind === "stream") { p.stream = value; load(true); }
    else if (kind === "skeleton") { p.skeleton = !p.skeleton; renderPlayerControls(); drawSkeleton(); }
    else if (kind === "rate") { p.rate = parseFloat(value); video.playbackRate = p.rate; renderPlayerControls(); }
    else if (kind === "fullscreen") toggleFullscreen();
    else if (kind === "step") {
      video.pause();
      const meta = (state.detail.meta.streams || {})[p.stream] || {};
      video.currentTime = Math.max(0, video.currentTime + parseInt(value, 10) / (meta.fps || 30));
    }
  };
  // The browser's own full screen would show the bare video without the skeleton.
  video.addEventListener("dblclick", (event) => { event.preventDefault(); toggleFullscreen(); });

  const onTime = () => {
    drawSkeleton();
    state.videoT = video.currentTime + streamOffset(p.loaded);
    moveTimelineCursor();
    for (const chart of state.charts) { chart.plot.redraw(false); chart.readout(); }
    updateJumpSoles();
  };
  video.ontimeupdate = onTime;
  video.onseeked = onTime;
  if (video.requestVideoFrameCallback) {
    const tick = () => { if (!video.isConnected) return; onTime(); video.requestVideoFrameCallback(tick); };
    video.requestVideoFrameCallback(tick);
  }
  load(false);
}

/* Skeleton drawn in the browser over the video, from the stored pose data. */
const BONES = [
  ["left_shoulder", "left_elbow", "#3caaff"], ["left_elbow", "left_wrist", "#3caaff"],
  ["left_hip", "left_knee", "#3caaff"], ["left_knee", "left_ankle", "#3caaff"],
  ["left_ankle", "left_heel", "#3caaff"], ["left_heel", "left_foot_index", "#3caaff"],
  ["left_ankle", "left_foot_index", "#3caaff"],
  ["right_shoulder", "right_elbow", "#ffaa3c"], ["right_elbow", "right_wrist", "#ffaa3c"],
  ["right_hip", "right_knee", "#ffaa3c"], ["right_knee", "right_ankle", "#ffaa3c"],
  ["right_ankle", "right_heel", "#ffaa3c"], ["right_heel", "right_foot_index", "#ffaa3c"],
  ["right_ankle", "right_foot_index", "#ffaa3c"],
  ["left_shoulder", "right_shoulder", "#ebebeb"], ["left_hip", "right_hip", "#ebebeb"],
  ["left_shoulder", "left_hip", "#ebebeb"], ["right_shoulder", "right_hip", "#ebebeb"],
];

function drawSkeleton() {
  const video = $("#video"), canvas = $("#skeleton");
  if (!video || !canvas) return;
  const cw = video.clientWidth, ch = video.clientHeight;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(cw * dpr) || canvas.height !== Math.round(ch * dpr)) {
    canvas.width = Math.round(cw * dpr);
    canvas.height = Math.round(ch * dpr);
  }
  const ctx = canvas.getContext("2d");
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  const pose = state.pose;
  if (!state.player.skeleton || !pose || !pose.t.length || !video.videoWidth) return;
  const i = nearestIndex(pose.t, video.currentTime);
  // Usual spacing of the skeleton pictures. Part of a long clip may have no skeleton at
  // all (only the jump is analysed), so the nearest one must also be close in time.
  const near = pose.t.length > 1 ? Math.abs(pose.t[Math.min(i + 1, pose.t.length - 1)] - pose.t[Math.max(i - 1, 0)]) / 2 : 0.033;
  const points = pose.points[i];
  if (!points || Math.abs(pose.t[i] - video.currentTime) > Math.max(0.05, Math.min(0.12, 1.5 * near))) return;
  // The picture is letterboxed inside the video element; find where it actually is.
  const k = Math.min(cw / video.videoWidth, ch / video.videoHeight) * dpr;
  const ox = (canvas.width - video.videoWidth * k) / 2, oy = (canvas.height - video.videoHeight * k) / 2;
  const at = (name) => {
    const pt = points[pose.joints.indexOf(name)];
    return pt ? [ox + pt[0] * k, oy + pt[1] * k] : null;
  };
  ctx.lineCap = "round";
  ctx.lineWidth = Math.max(2, 0.006 * Math.max(video.videoWidth, video.videoHeight) * k);
  for (const [a, b, colour] of BONES) {
    const pa = at(a), pb = at(b);
    if (!pa || !pb) continue;
    ctx.strokeStyle = colour;
    ctx.beginPath(); ctx.moveTo(pa[0], pa[1]); ctx.lineTo(pb[0], pb[1]); ctx.stroke();
  }
  const radius = 0.8 * ctx.lineWidth;
  for (const name of pose.joints) {
    const pt = at(name);
    if (!pt) continue;
    ctx.fillStyle = "#ffffff";
    ctx.beginPath(); ctx.arc(pt[0], pt[1], radius, 0, 2 * Math.PI); ctx.fill();
  }
}

function seekTo(chartTime) {
  const video = $("#video");
  if (!video || Number.isNaN(chartTime)) return;
  video.pause();
  video.currentTime = Math.max(0, chartTime - streamOffset(state.player.loaded));
}

/* ---------- charts ---------- */

function destroyCharts() {
  for (const chart of state.charts) chart.plot.destroy();
  state.charts = [];
  if (state.resizeObserver) { state.resizeObserver.disconnect(); state.resizeObserver = null; }
  if (state.insObserver) { state.insObserver.disconnect(); state.insObserver = null; }
}

function nearestIndex(t, value) {
  let lo = 0, hi = t.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (t[mid] < value) lo = mid; else hi = mid; }
  return Math.abs(t[lo] - value) <= Math.abs(t[hi] - value) ? lo : hi;
}

function buildCharts() {
  const root = $("#charts");
  const series = state.series;
  const events = (state.detail.result && state.detail.result.events) || {};
  const t = series.t;
  root.innerHTML = "";

  const drawEvents = (u) => {
    const ctx = u.ctx;
    const { left, top, width, height } = u.bbox;
    const x = (v) => u.valToPos(v, "x", true);
    const inside = (px) => px >= left && px <= left + width;
    const known = (v) => v !== undefined && v !== null;
    ctx.save();
    if (known(events.takeoff) && known(events.landing)) {
      const a = Math.max(left, x(events.takeoff)), b = Math.min(left + width, x(events.landing));
      if (b > a) { ctx.fillStyle = "rgba(255,255,255,0.06)"; ctx.fillRect(a, top, b - a, height); }
    }
    ctx.lineWidth = Math.max(1, devicePixelRatio);
    ctx.font = `${11 * devicePixelRatio}px system-ui, sans-serif`;
    ctx.textBaseline = "top";
    for (const key of ["plant", "lowest", "takeoff", "landing"]) {
      if (!known(events[key])) continue;
      const px = x(events[key]);
      if (!inside(px)) continue;
      ctx.strokeStyle = INK.axis;
      ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + height); ctx.stroke();
      if (u === state.charts[0]?.plot || !state.charts.length) {
        ctx.fillStyle = INK.secondary;
        ctx.textAlign = key === "landing" ? "left" : "right";
        ctx.fillText(EVENT_NAMES[key], px + (key === "landing" ? 4 : -4) * devicePixelRatio,
          top + (key === "lowest" ? 15 : 2) * devicePixelRatio);
      }
    }
    if (state.videoT !== null && state.videoT !== undefined) {
      const px = x(state.videoT);
      if (inside(px)) {
        ctx.strokeStyle = INK.text;
        ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + height); ctx.stroke();
      }
    }
    ctx.restore();
  };

  for (const def of series.charts) {
    const curves = series.curves.filter((c) => c.chart === def.key && (!c.far || state.showFar));
    if (!curves.length) continue;
    const el = document.createElement("div");
    el.className = "chart";
    el.innerHTML = `<div class="chart-head"><h3>${esc(def.title)}</h3><div class="legend"></div></div>
      <div class="chart-body"></div>${def.note ? `<div class="chart-foot">${esc(def.note)}${state.showFar && curves.some((c) => c.far) ? " Dashed: the body side away from the camera, estimated by the model." : ""}</div>` : ""}`;
    root.appendChild(el);
    const body = $(".chart-body", el);
    const legend = $(".legend", el);
    const unit = def.unit || "";
    const colors = curves.map((c) => SERIES_COLORS[c.color] || SERIES_COLORS[1]);
    const axis = { stroke: INK.secondary, grid: { stroke: INK.grid, width: 1 }, ticks: { stroke: INK.axis, width: 1 },
                   font: "11px system-ui, sans-serif" };

    const plot = new uPlot({
      width: Math.max(200, body.clientWidth),
      height: 170,
      legend: { show: false },
      cursor: { sync: { key: "jump" }, y: false, points: { size: 9, width: 2, stroke: "#191919", fill: (u, i) => colors[i - 1] } },
      scales: { x: { time: false } },
      axes: [
        { ...axis, values: (u, vals) => vals.map((v) => v.toFixed(1) + " s") },
        { ...axis, size: 56, values: (u, vals) => vals.map((v) => `${Math.round(v)}${unit === "°" ? "°" : " " + unit}`) },
      ],
      series: [{}, ...curves.map((c, i) => ({ label: c.label, stroke: colors[i], width: c.far ? 1.5 : 2,
        dash: c.far ? [5, 4] : undefined, points: { show: false }, spanGaps: false }))],
      hooks: { draw: [drawEvents], setCursor: [() => readout()] },
    }, [t, ...curves.map((c) => c.values)], body);

    const readout = () => {
      let idx = plot.cursor.idx;
      if (idx === null || idx === undefined) {
        if (state.videoT === null || state.videoT === undefined) idx = null;
        else idx = nearestIndex(t, state.videoT);
      }
      const fmt = (v) => (v === null || v === undefined || Number.isNaN(v)) ? "–" : `${v.toFixed(unit === "cm" ? 1 : 0)}${unit === "°" ? "°" : " " + unit}`;
      const keys = curves.map((c, i) => `<span class="key">${curves.length > 1 ? `<span class="swatch ${c.far ? "far" : ""}" style="background:${colors[i]}"></span>${esc(c.label)}` : ""}
        <b>${idx === null ? "–" : fmt(c.values[idx])}</b></span>`).join("");
      legend.innerHTML = keys + (idx === null ? "" : `<span class="key">at ${t[idx].toFixed(2)} s</span>`);
    };
    plot.over.addEventListener("click", () => {
      if (plot.cursor.left >= 0) seekTo(plot.posToVal(plot.cursor.left, "x"));
    });
    plot.over.style.cursor = "pointer";
    state.charts.push({ plot, readout, body });
    readout();
  }

  state.resizeObserver = new ResizeObserver(() => {
    for (const chart of state.charts) chart.plot.setSize({ width: Math.max(200, chart.body.clientWidth), height: 170 });
  });
  state.resizeObserver.observe(root);
}

/* ---------- pressure insoles ---------- */

// Sequential colour ramp for pressure: dark (no load) to bright yellow (most load).
const HEAT_STOPS = [[0, [48, 48, 56]], [0.2, [72, 30, 120]], [0.45, [178, 50, 120]], [0.7, [243, 112, 64]], [1, [252, 236, 150]]];
const FOOT_NAMES = { left: "Left", right: "Right" };

function heat(v) {
  const x = Math.max(0, Math.min(1, v));
  for (let i = 1; i < HEAT_STOPS.length; i++) {
    const [b, cb] = HEAT_STOPS[i];
    const [a, ca] = HEAT_STOPS[i - 1];
    if (x <= b) {
      const f = (x - a) / (b - a);
      return `rgb(${ca.map((c, k) => Math.round(c + f * (cb[k] - c))).join(",")})`;
    }
  }
  return "rgb(252,236,150)";
}

async function loadInsoleLayout() {
  if (!state.insoleLayout) {
    try { state.insoleLayout = await api("/api/insoles/layout"); } catch (e) { state.insoleLayout = null; }
  }
  return state.insoleLayout;
}

// One foot seen from above, toes up. `values` are 16 numbers (channels 0..15) or null; value / scale = 0..1.
function footSvg(foot, values, scale, caption) {
  const L = state.insoleLayout;
  if (!L) return "";
  const W = L.film.width_mm, H = L.film.length_mm;
  const X = (a) => (foot === "left" ? a : 1 - a) * W;
  const outline = L.outline.map(([a, b]) => `${X(a).toFixed(1)},${(b * H).toFixed(1)}`).join(" ");
  const [pw, ph] = L.pad_mm;
  const zones = Object.entries(L.zones).map(([k, z]) => {
    const raw = values ? values[k] : null;
    const fill = raw === null || raw === undefined ? "#2a2a2a" : heat(raw / scale);
    return `<rect x="${(X(z.across) - pw / 2).toFixed(1)}" y="${(z.along * H - ph / 2).toFixed(1)}" width="${pw}" height="${ph}"
      rx="4" fill="${fill}"><title>${esc(z.place)} (channel ${k}): ${raw === null || raw === undefined ? "–" : Math.round(raw)}</title></rect>`;
  }).join("");
  return `<figure class="sole"><svg viewBox="-3 -3 ${W + 6} ${H + 6}" role="img" aria-label="${foot} foot: pressure of the 16 zones">
    <polygon class="sole-outline" points="${outline}"/>${zones}</svg>
    <figcaption>${esc(caption || FOOT_NAMES[foot])}</figcaption></figure>`;
}

function solesPair(valuesByFoot, scale, captions) {
  return ["left", "right"].map((foot) => footSvg(foot, valuesByFoot ? valuesByFoot[foot] || null : null, scale,
    (captions || {})[foot])).join("");
}

function insoleWord(f) {
  if (!f) return "–";
  if (f.state === "connected") return f.rate_hz ? `${Math.round(f.rate_hz)}/s` : "starting";
  return f.state === "connecting" ? "connecting" : f.state === "off" ? "off" : "searching";
}

function renderInsoleStatus(ins) {
  const step = $("#step-insoles");
  state.insoleStatus = ins || null;
  if (!ins || !ins.enabled) { step.hidden = true; return; }
  step.hidden = false;
  const feet = ins.feet || {};
  const on = ["left", "right"].filter((f) => (feet[f] || {}).state === "connected");
  $("#insoles-state").innerHTML = `<span class="dot ${on.length === 2 ? "good" : on.length ? "warning" : ""}"></span>${
    on.length === 2 ? "both connected" : on.length ? `only ${on[0]} connected` : "searching"}`;
  const lines = ["left", "right"].map((foot) => {
    const f = feet[foot] || {};
    const lost = f.frames ? ` · ${f.missing} of ${f.frames + f.missing} pictures lost` : "";
    const why = f.state !== "connected" && f.error ? ` (last problem: ${f.error})` : "";
    return `<b>${FOOT_NAMES[foot]}</b>: ${esc(insoleWord(f))}${f.silent_s ? `, silent for ${f.silent_s} s` : ""}${esc(lost)}${esc(why)}`;
  });
  const help = !ins.available ? `Not usable: ${esc(ins.error || "")}`
    : ins.error ? esc(ins.error)
    : on.length < 2 ? "Move the insoles so they wake up; switch Bluetooth on and close other apps connected to them." : "";
  $("#insoles-text").innerHTML = lines.join("<br>") + (help ? `<br>${help}` : "");
  if (!on.length && !$("#live-soles").dataset.drawn) {
    loadInsoleLayout().then(() => { $("#live-soles").innerHTML = solesPair(null, 1); $("#live-soles").dataset.drawn = "empty"; });
  }
}

function insoleChip(ins) {
  if (!ins || !ins.enabled) return "";
  const feet = ins.feet || {};
  const on = ["left", "right"].filter((f) => (feet[f] || {}).state === "connected").length;
  return chip(on === 2 ? "good" : on ? "warning" : null, "Insoles",
    `L ${insoleWord(feet.left)} · R ${insoleWord(feet.right)}`);
}

function renderLiveSoles(feet) {
  if (!state.insoleLayout || $("#step-insoles").hidden) return;
  const values = Object.values(feet || {}).flat();
  const top = values.length ? Math.max(...values) : 0;
  // The colour scale follows the largest value of the last seconds, so standing and pushing both show.
  state.liveScale = Math.max(300, (state.liveScale || 300) * 0.985, top);
  $("#live-soles").innerHTML = solesPair(feet, state.liveScale,
    { left: `Left${feet.left ? ` · ${feet.left.reduce((a, b) => a + b, 0)}` : " · –"}`,
      right: `Right${feet.right ? ` · ${feet.right.reduce((a, b) => a + b, 0)}` : " · –"}` });
  $("#live-soles").dataset.drawn = "live";
}

const pct = (x) => (x === null || x === undefined ? null : Math.round(100 * x));

function insolesHtml(r) {
  const ins = r.insoles;
  if (!ins) return "";
  if (ins.error) {
    return `<div class="card"><div class="card-head"><h2>Pressure insoles</h2></div>
      <div class="muted">The insole data of this clip could not be analysed: ${esc(ins.error)}</div></div>`;
  }
  const fl = ins.flight;
  const tiles = [];
  const tile = (key, label, value, unit, note, explain, reason) => {
    const id = `ins:${key}`;
    const missing = value === null || value === undefined;
    state.explains[id] = explainHtml(label, missing ? "" : `${value} ${unit}`, explain, missing ? reason : "");
    tiles.push(`<div class="tile ${missing ? "missing" : ""}" tabindex="0" data-explain="${esc(id)}">
      <div class="label">${esc(label)} <span class="help">?</span></div>
      <div class="value">${missing ? "–" : esc(value)}<small>${missing ? "" : esc(unit)}</small></div>
      <div class="note">${esc(missing ? "hover for why" : note)}</div></div>`);
  };
  const rates = Object.entries(ins.feet).map(([foot, f]) => `${foot} ${f.rate_hz ?? "–"}/s, ${f.lost} lost`).join(" · ");
  const rawNote = "The values are raw counts of pressure-sensitive film: they rise with pressure but not in proportion to it "
    + "and are not newton. Shares compare zones with each other, not forces.";
  if (r.status === "reach") {
    const st = ins.standing;
    const lr = st && st.left_share !== undefined && st.left_share !== null ? `${pct(st.left_share)} / ${100 - pct(st.left_share)}` : null;
    tile("stand_lr", "Standing: left / right", lr, "%", "share of the load while standing still",
      { what: "How the load was shared between the feet while you stood still for the calibration.",
        how: "Sum of all 16 zones of each foot over the still part of the clip.", caveat: rawNote },
      "Both insoles are needed for this.");
    for (const foot of ["left", "right"]) {
      const f = st && st.feet && st.feet[foot];
      tile(`stand_front_${foot}`, `${FOOT_NAMES[foot]}: front / heel`, f ? `${pct(f.front)} / ${pct(f.heel)}` : null, "%",
        "toes and ball / heel, standing",
        { what: "Share of the load on the toes and the ball of the foot, and on the heel (the midfoot is the rest).",
          caveat: rawNote }, "No data from this insole.");
    }
  } else {
    tile("flight", "Flight time", fl ? fl.flight_ms : null, "ms", "no load on either insole",
      { what: "From the moment the last foot leaves the ground until the first foot touches down, measured by the pressure under the feet.",
        how: fl ? `Takeoff ${fl.takeoff >= 0 ? "+" : ""}${(1000 * fl.takeoff).toFixed(0)} ms, landing ${(1000 * fl.landing).toFixed(0)} ms (video takeoff = 0). `
          + `A foot counts as down above 8 % of the way from its unloaded to its loaded level in this clip; the moment is interpolated between two pressure pictures.` : "",
        caveat: fl ? `The pictures around the edges are at most ${fl.uncertainty_ms} ms apart. ${rates}.` : "",
        span: fl ? [fl.takeoff, fl.landing] : null },
      "No flight was found in the insole data: both feet were never unloaded for 0.12–1.3 s between two contacts.");
    tile("contact", "Ground contact", fl ? fl.contact_ms : null, "ms", "first foot down to takeoff",
      { what: "How long the feet that pushed off were on the ground before takeoff, from the pressure under the feet.",
        how: fl && fl.contact_ms !== null ? `${fl.pushing.join(" and ")} foot pushed off.` : "" },
      fl ? "The feet were loaded from the start of the clip (jump from standing): there is no contact to time." : "No flight found.");
    const lr = fl && fl.left_share !== null && fl.left_share !== undefined ? `${pct(fl.left_share)} / ${100 - pct(fl.left_share)}` : null;
    tile("lr", "Push left / right", lr, "%", "last 0.25 s before takeoff",
      { what: "How the push was shared between the feet in the last quarter second on the ground.",
        how: "Sum of all 16 zones of each foot over that time.", caveat: rawNote },
      fl ? "Only one foot pushed off (one-foot takeoff), or one insole is missing." : "No flight found.");
    const fronts = fl && fl.push ? Object.values(fl.push).filter(Boolean).map((x) => x.front) : [];
    tile("front", "Push on the forefoot", fronts.length ? pct(fronts.reduce((a, b) => a + b, 0) / fronts.length) : null, "%",
      "toes and ball, last 0.25 s",
      { what: "Share of the load on the toes and the ball of the foot in the last quarter second before takeoff. A jump "
          + "that ends on the toes shows a high value; a push that stays on the heels a low one.",
        how: fl && fl.push ? Object.entries(fl.push).filter(([, x]) => x).map(([foot, x]) =>
          `${foot}: front ${pct(x.front)} %, midfoot ${pct(x.mid)} %, heel ${pct(x.heel)} %`).join(" · ") : "",
        caveat: rawNote }, "No flight found.");
    const diff = fl ? fl.video_takeoff_diff_ms : null;
    tile("sync", "Takeoff: insoles vs video", diff === null || diff === undefined ? null : Math.abs(diff), "ms",
      diff === null || diff === undefined ? "" : diff > 0 ? "insoles earlier than the video" : diff < 0 ? "insoles later than the video" : "same moment",
      { what: "Insoles and video find the takeoff independently. Their difference checks both: the clock sync between "
          + "insoles and camera, and the video's estimate of when the feet leave the ground.",
        how: `Insole and camera clocks are put onto the laptop's clock (${ins.sync || "unknown"}).`,
        caveat: "A few tens of milliseconds are expected: one video picture is 33 ms, and the video sees the toes leave the "
          + "floor line while the insoles see the load fall below 8 %." },
      "Needs a takeoff in both the video and the insoles.");
    const landing = fl ? Object.values(fl.per_foot).map((x) => x.landing_shares).filter(Boolean) : [];
    const lf = landing.length ? landing.reduce((a, x) => a + x.front, 0) / landing.length : null;
    const lh = landing.length ? landing.reduce((a, x) => a + x.heel, 0) / landing.length : null;
    tile("landing", "Landing on", lf === null ? null : lf > 0.6 ? "forefoot" : lh > 0.5 ? "heel" : "whole foot", "",
      lf === null ? "" : `first 60 ms: front ${pct(lf)} %, heel ${pct(lh)} %`,
      { what: "Which part of the foot carried the load in the first 60 ms after touching down.", caveat: rawNote },
      "No landing found.");
  }
  const missing = (ins.missing_feet || []).length ? ` · no data from the ${ins.missing_feet.join(" and ")} insole` : "";
  return `<div class="card insoles"><div class="card-head"><h2>Pressure insoles</h2>
      <span class="muted small">${esc(rates)}${esc(missing)} · clocks: ${esc(ins.sync || "–")}</span></div>
    <div class="tiles">${tiles.join("")}</div>
    <div class="ins-body">
      <div class="ins-feet"><div class="soles" id="ins-now"></div><div class="muted small" id="ins-now-text"></div></div>
      ${fl ? `<div class="ins-feet"><div class="soles" id="ins-push"></div><div class="muted small">Push: average of the last 0.25 s before each foot left the ground</div></div>` : ""}
      <div class="ins-chart"><div class="chart-head"><h3>Load under each foot</h3><div class="legend" id="ins-legend"></div></div>
        <div class="chart-body" id="ins-chart"></div>
        <div class="chart-foot">${esc((state.insSeries || {}).note || "")} The shaded band is the flight seen by the insoles.</div></div>
    </div></div>`;
}

// Zones of one foot at a time (seconds relative to takeoff): the nearest pressure picture.
function zonesAt(foot, t) {
  const f = state.insSeries && state.insSeries.feet[foot];
  if (!f || !f.t.length || t < f.t[0] - 0.1 || t > f.t[f.t.length - 1] + 0.1) return null;
  return f.zones[nearestIndex(f.t, t)];
}

function updateJumpSoles() {
  const box = $("#ins-now");
  if (!box || !state.insSeries || !state.insoleLayout) return;
  const t = state.videoT ?? 0;
  box.innerHTML = solesPair({ left: zonesAt("left", t), right: zonesAt("right", t) }, 100);
  $("#ins-now-text").textContent = `At the video position: ${t >= 0 ? "+" : ""}${t.toFixed(2)} s (0 = takeoff)`;
}

function drawPushSoles() {
  const box = $("#ins-push");
  const fl = state.detail && state.detail.result && state.detail.result.insoles && state.detail.result.insoles.flight;
  if (!box || !fl || !state.insSeries) return;
  const avg = {};
  for (const foot of ["left", "right"]) {
    const f = state.insSeries.feet[foot], x = fl.per_foot[foot];
    if (!f || !x) continue;
    const rows = f.t.map((t, i) => [t, f.zones[i]]).filter(([t]) => t >= x.takeoff - 0.25 && t <= x.takeoff);
    if (!rows.length) continue;
    avg[foot] = rows[0][1].map((_, k) => rows.reduce((a, [, z]) => a + z[k], 0) / rows.length);
  }
  const top = Math.max(1, ...Object.values(avg).flat());
  box.innerHTML = solesPair(avg, top);
}

function buildInsoleChart() {
  const body = $("#ins-chart");
  const s = state.insSeries;
  if (!body || !s) return;
  const feet = ["left", "right"].filter((f) => s.feet[f]);
  // Both feet on one time axis: each foot has its own picture times, the other foot's value is a gap there.
  const times = [...new Set(feet.flatMap((f) => s.feet[f].t))].sort((a, b) => a - b);
  const columns = feet.map((foot) => {
    const at = new Map(s.feet[foot].t.map((t, i) => [t, s.feet[foot].load[i]]));
    return times.map((t) => (at.has(t) ? at.get(t) : null));
  });
  const fl = state.detail.result.insoles.flight;
  const video = state.series && state.series.t && state.series.t.length ? state.series.t : null;
  const axis = { stroke: INK.secondary, grid: { stroke: INK.grid, width: 1 }, ticks: { stroke: INK.axis, width: 1 },
                 font: "11px system-ui, sans-serif" };
  const draw = (u) => {
    const ctx = u.ctx;
    const { left, top, width, height } = u.bbox;
    const x = (v) => u.valToPos(v, "x", true);
    ctx.save();
    if (fl) {
      const a = Math.max(left, x(fl.takeoff)), b = Math.min(left + width, x(fl.landing));
      if (b > a) { ctx.fillStyle = "rgba(255,255,255,0.06)"; ctx.fillRect(a, top, b - a, height); }
    }
    if (state.videoT !== null && state.videoT !== undefined) {
      const px = x(state.videoT);
      if (px >= left && px <= left + width) {
        ctx.strokeStyle = INK.text; ctx.lineWidth = Math.max(1, devicePixelRatio);
        ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + height); ctx.stroke();
      }
    }
    ctx.restore();
  };
  const legend = $("#ins-legend");
  const plot = new uPlot({
    width: Math.max(200, body.clientWidth), height: 170, legend: { show: false },
    cursor: { sync: { key: "jump" }, y: false },
    scales: { x: { time: false, range: video ? [video[0], video[video.length - 1]] : undefined }, y: { range: [0, 105] } },
    axes: [{ ...axis, values: (u, vals) => vals.map((v) => v.toFixed(1) + " s") },
           { ...axis, size: 56, values: (u, vals) => vals.map((v) => `${Math.round(v)} %`) }],
    series: [{}, ...feet.map((foot) => ({ label: FOOT_NAMES[foot], stroke: FOOT_COLORS[foot], width: 2, spanGaps: true,
      points: { show: s.feet[foot].t.length < 120, size: 4 } }))],
    hooks: { draw: [draw], setCursor: [() => readout()] },
  }, [times, ...columns], body);
  const readout = () => {
    const idx = plot.cursor.idx;
    legend.innerHTML = feet.map((foot, i) => `<span class="key"><span class="swatch" style="background:${FOOT_COLORS[foot]}"></span>${FOOT_NAMES[foot]}
      <b>${idx === null || idx === undefined || columns[i][idx] === null ? "–" : columns[i][idx].toFixed(0) + " %"}</b></span>`).join("");
  };
  plot.over.addEventListener("click", () => { if (plot.cursor.left >= 0) seekTo(plot.posToVal(plot.cursor.left, "x")); });
  plot.over.style.cursor = "pointer";
  state.charts.push({ plot, readout, body });
  readout();
  state.insObserver = new ResizeObserver(() => plot.setSize({ width: Math.max(200, body.clientWidth), height: 170 }));
  state.insObserver.observe(body);
}

/* ---------- events from the server ---------- */

function onMessage(msg) {
  if (msg.type === "status") renderStatus(msg);
  else if (msg.type === "countdown") showCountdown(msg);
  else if (msg.type === "athletes") refreshAthletes();
  else if (msg.type === "voice") renderVoice(msg);
  else if (msg.type === "insoles") renderLiveSoles(msg.feet);
  else if (msg.type === "jump_saved") {
    state.progress[msg.id] = { stage: "saved", fraction: 0 };
    refreshJumps(msg.id);
  } else if (msg.type === "progress") {
    state.progress[msg.id] = { stage: msg.stage, fraction: msg.fraction };
    renderHistory();
    if (msg.id === state.currentId) {
      const bar = $("#progress-bar"), text = $("#progress-text");
      if (bar) bar.style.width = `${Math.round(msg.fraction * 100)}%`;
      if (text) text.textContent = msg.stage;
      else if (state.detail) renderJump();
    }
  } else if (msg.type === "jump_updated") {
    // A stage of the analysis finished: first result or refined result.
    if (msg.id === state.currentId) refreshJumps(msg.id); else refreshJumps();
  } else if (msg.type === "jump_ready") {
    delete state.progress[msg.id];
    if (msg.id === state.currentId) refreshJumps(msg.id); else refreshJumps();
  } else if (msg.type === "error") {
    if (msg.id) delete state.progress[msg.id];
    $("#upload-state").textContent = msg.message || "";
    console.error(msg.message);
    refreshJumps();
  }
}

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (event) => onMessage(JSON.parse(event.data));
  ws.onclose = () => {
    $("#chips").innerHTML = chip("critical", "Program", "not running, retrying");
    setOffline(true);
    setTimeout(connect, 1500);
  };
  ws.onopen = async () => {
    setOffline(false);
    loadInsoleLayout();
    // The live picture stops when the server restarts; reconnect it too.
    $("#live-img").src = `/live.mjpg?t=${Date.now()}`;
    await refreshAthletes();
    // A jump id after "#" in the address opens that jump (the address follows the selection).
    refreshJumps(/^#\d{8}-\d{6}_\d{3}$/.test(location.hash) && !state.currentId ? location.hash.slice(1) : undefined);
  };
}

/* ---------- controls ---------- */

$("#btn-record").onclick = () => post("/api/record", { mode: "countdown", delay: 3, seconds: 5 }).catch((e) => alert(e.message));
$("#btn-last").onclick = () => post("/api/record", { mode: "last", seconds: 8 }).catch((e) => alert(e.message));
$("#btn-last-long").onclick = () => post("/api/record", { mode: "last", seconds: 15 }).catch((e) => alert(e.message));
$("#btn-reach").onclick = () => {
  if (!athleteReady()) { alert("Choose the athlete first: name, height and weight."); return; }
  post("/api/record", { mode: "reach" }).catch((e) => alert(e.message));
};
$("#btn-rotate").onclick = () => post("/api/settings", { rotate: (((state.status && state.status.rotate) || 0) + 90) % 360 });
$("#auto-trigger").onchange = (event) => post("/api/settings", { auto_trigger: event.target.checked });
$("#voice-on").onchange = (event) => post("/api/settings", { voice: event.target.checked });
$("#depth-on").onchange = (event) => post("/api/settings", { depth: event.target.checked });

$("#btn-upload").onclick = () => $("#upload-file").click();
$("#upload-file").onchange = async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const note = $("#upload-state");
  note.textContent = `uploading ${file.name}…`;
  $("#btn-upload").disabled = true;
  try {
    await api("/api/upload", { method: "POST", headers: { "X-Filename": encodeURIComponent(file.name) }, body: file });
    note.textContent = "uploaded, analysing…";
    setTimeout(() => { if (note.textContent === "uploaded, analysing…") note.textContent = ""; }, 6000);
  } catch (e) {
    note.textContent = e.message;
  } finally {
    $("#btn-upload").disabled = false;
  }
};

$("#athlete-select").onchange = async (event) => {
  if (!event.target.value) return;
  try { state.athletes = await post("/api/athletes/current", { athlete_id: event.target.value }); } catch (e) { alert(e.message); }
  $("#athlete-form").hidden = true;
  renderAthletes();
  renderHistory();
};
$("#btn-athlete-new").onclick = () => openAthleteForm(null);
$("#btn-athlete-edit").onclick = () => openAthleteForm(currentAthlete());
$("#btn-athlete-cancel").onclick = () => { $("#athlete-form").hidden = true; };
$("#athlete-form").onsubmit = async (event) => {
  event.preventDefault();
  const form = event.target;
  const height = parseFloat($("#athlete-height").value);
  const mass = parseFloat($("#athlete-mass").value);
  const tape = parseFloat($("#athlete-tape").value);
  try {
    state.athletes = await post("/api/athletes", {
      id: form.dataset.id || null, name: $("#athlete-name").value,
      body_height_m: Number.isFinite(height) ? height / 100 : null, body_mass_kg: Number.isFinite(mass) ? mass : null,
      reach_tape_cm: Number.isFinite(tape) ? tape : null,
    });
  } catch (e) { alert(e.message); return; }
  form.hidden = true;
  renderAthletes();
  renderHistory();
  if (state.detail) renderJump();
};
$("#btn-athlete-delete").onclick = async () => {
  const id = $("#athlete-form").dataset.id;
  const a = athleteById(id);
  if (!a || !confirm(`Delete the profile of ${a.name}? The jumps stay.`)) return;
  try { state.athletes = await api(`/api/athletes/${id}`, { method: "DELETE" }); } catch (e) { alert(e.message); return; }
  $("#athlete-form").hidden = true;
  renderAthletes();
  renderHistory();
};
$("#history-filter").onchange = renderHistory;
$("#history").onclick = (event) => {
  const li = event.target.closest("li[data-id]");
  if (li) loadJump(li.dataset.id);
};

window.addEventListener("resize", () => { drawSkeleton(); moveTimelineCursor(); });
connect();
