"use strict";

/* Jumping Coach dashboard. Plain JavaScript, no build step.
   Live picture: /live.mjpg. Events: WebSocket /ws. Data: /api/... */

const $ = (selector, el = document) => el.querySelector(selector);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Chart colours follow the body side, as in the skeleton drawing: 1 = left, 2 = right.
const SERIES_COLORS = { 1: "#3caaff", 2: "#ffaa3c" };
const INK = { text: "#efefef", secondary: "#9c9c9c", grid: "#303030", axis: "#474747" };
const STREAM_NAMES = { color: "Colour", mono: "High-speed", video: "Video" };
const EVENT_NAMES = { start: "Start", lowest: "Lowest point", takeoff: "Takeoff", peak: "Peak", landing: "Landing" };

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
  chips.push(chip(s.person ? "good" : "warning", "Athlete", s.person ? "in picture" : "not in picture"));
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
}

function showCountdown(msg) {
  const el = $("#countdown");
  if (msg.n === null || msg.n === undefined) { el.hidden = true; return; }
  el.hidden = false;
  if (msg.text) { el.className = "countdown guide"; el.textContent = msg.text; return; }
  if (msg.n > 0) { el.className = "countdown"; el.textContent = msg.n; }
  else {
    el.className = "countdown rec";
    el.textContent = msg.trigger === "reach" ? "One hand up, as high as you can, and hold" : "Recording: jump now";
  }
}

/* ---------- athletes ---------- */

const athleteById = (id) => state.athletes.athletes.find((a) => a.id === id) || null;
const currentAthlete = () => athleteById(state.athletes.current);

const HEIGHT_KINDS = { reach: "at the hand", flight: "from flight time" };

// The athlete must be known before anything is recorded: the body height turns pixels into centimetres.
const athleteReady = () => { const a = currentAthlete(); return !!(a && a.body_height_m); };

function updateButtons() {
  const idle = !state.status || state.status.state === "idle";
  const ready = athleteReady();
  $("#btn-reach").disabled = !idle || !ready;
  $("#btn-record").disabled = !idle || !ready;
  for (const id of ["#btn-last", "#btn-last-long"]) $(id).disabled = !ready;
  // An uploaded video can always be analysed: without an athlete only the flight-time height and the angles.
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
  const complete = !!(a && a.body_height_m);
  if (!a) {
    stepState($("#athlete-state"), "critical", "choose first");
    facts.push(`<div class="hint">Press <b>New</b> and enter name and body height. Without the body height the standing
      reach cannot be measured in centimetres.</div>`);
  } else {
    stepState($("#athlete-state"), complete ? "good" : "warning", complete ? "chosen" : "incomplete");
    facts.push(`<div><span class="muted">Height</span> <b>${a.body_height_m ? Math.round(a.body_height_m * 100) + " cm" : "missing"}</b>
      ${a.reach_tape_cm ? `<span class="muted"> · Standing reach by tape</span> <b>${esc(a.reach_tape_cm)} cm</b>` : ""}</div>`);
    if (!complete) facts.push(`<div class="hint">Press <b>Edit</b> and enter the body height.</div>`);
    const own = state.jumps.filter((j) => j.status === "ok" && j.athlete && j.athlete.id === a.id && j.headline && j.headline.value !== null);
    const kind = ["reach", "flight"].find((k) => own.some((j) => j.headline.key === k));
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
    stepState($("#calibration-state"), "good", "done");
    const touch = reach.standing_touch_cm;
    $("#calibration-text").innerHTML = `Standing reach <b>${Math.round(touch || reach.standing_reach_cm)} cm</b>
      <span class="muted small">${touch ? "fingertips" : "knuckles"}</span>
      <span class="muted small">ruler: ${a.reach_tape_cm && touch ? "your tape measurement" : reach.ref_kind === "head" ? "top of the head" : "eye height"}</span>
      <span class="muted small">measured ${esc((reach.measured || "").replace("T", " ").slice(5, 16))}</span>`;
    button.textContent = "Measure again";
    button.classList.remove("primary");
  } else {
    stepState($("#calibration-state"), a ? "warning" : "", a ? "not done yet" : "");
    $("#calibration-text").innerHTML = `Stand where you will jump, side-on to the camera, <b>flat on both feet</b> (not on
      your toes). The live picture leads you: first <b>stand tall with your arms down</b> (3 s, the head model measures
      the top of your head), then stretch <b>one hand up as high as you can</b> and hold (3 s, the hand model finds the
      fingertips). Whole body and hand must be in the picture.`;
    button.textContent = "Measure standing reach";
    button.classList.toggle("primary", !!a);
  }
  $("#btn-record").classList.toggle("primary", !!reach || !a);

  // Step 2: jump
  if (!athleteReady()) {
    stepState($("#jump-state"), "", "");
    $("#jump-text").textContent = "Choose the athlete first.";
  } else if (reach) {
    stepState($("#jump-state"), "good", "two heights: hand and flight time");
    $("#jump-text").innerHTML = `Jump <b>across the picture</b>, at the distance of the calibration, and <b>reach up with
      one hand</b> at the top. The hand must stay in the picture.`;
  } else {
    stepState($("#jump-state"), "warning", "flight time only");
    $("#jump-text").innerHTML = `Without the calibration only the height from the flight time is measured.`;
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
  $("#athlete-tape").value = athlete && athlete.reach_tape_cm ? athlete.reach_tape_cm : "";
  $("#btn-athlete-delete").hidden = !athlete;
  $("#athlete-name").focus();
}

/* ---------- history ---------- */

function headlineText(h) {
  if (!h || h.value === undefined || h.value === null) return "";
  return `${h.value} ${h.unit || ""}`;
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
      : j.status === "ok" ? (j.headline && j.headline.key === "reach" ? "at the hand" : "from flight time")
      : j.status === "reach" ? "standing reach"
      : j.status === "recorded" ? "recorded"
      : j.status === "no_person" ? "no person found"
      : j.status === "no_jump" ? "no jump found" : j.status;
    const who = j.athlete && j.athlete.label ? j.athlete.label : "";
    return `<li data-id="${esc(j.id)}" class="${j.id === state.currentId ? "current" : ""}">
      <span class="num">${number3(j.number)}</span>
      <span>${esc(j.time)} <span class="muted small">${esc(who)}</span></span>
      <span class="val">${esc(headlineText(j.headline))}</span>
      <span class="sub">${esc(sub)}</span></li>`;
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
    <p>Keep your whole body in the picture, then press <b>Record jump</b>, or upload a video.</p></div>`;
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
  if (version !== state.version) return;
  state.detail = detail;
  state.series = series;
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

// One of the two jump heights as a big number; its explanation opens on hover.
function heightCardHtml(h) {
  const id = `height:${h.key}`;
  const missing = h.value === null || h.value === undefined;
  state.explains[id] = explainHtml(h.label, missing ? "" : `${h.value} ${h.unit}`, h.explain, missing ? h.reason : "", h.careful);
  const conf = h.confidence;
  const level = conf === "high" ? "good" : conf === "medium" ? "warning" : conf === "low" ? "critical" : "";
  return `<div class="hero-main height-card ${missing ? "missing" : ""}" tabindex="0" data-explain="${esc(id)}">
    <div class="label">${esc(h.label)} <span class="help">?</span></div>
    <div class="value">${missing ? "–" : esc(h.value)}<small>${missing ? "" : esc(h.unit)}</small></div>
    <div class="sub">${esc(missing ? (h.reason || "") : h.text)}</div>
    ${!missing && conf ? `<div class="note"><span class="dot ${level}"></span>confidence ${esc(conf)}${
      (h.careful || []).length ? ` · ${h.careful.length} remark${h.careful.length > 1 ? "s" : ""}: hover` : ""}</div>` : ""}
  </div>`;
}

// Further values next to the two heights: the highest point touched, the second camera.
function heightsHtml(r, skip) {
  const rows = (r.heights || []).filter((h) => !skip.includes(h.key));
  if (!rows.length) return "";
  return `<div class="heights">${rows.map((h) => {
    const id = `height:${h.key}`;
    state.explains[id] = explainHtml(h.label, h.value === null ? "" : `${h.value} ${h.unit}`, h.explain, h.reason);
    return `<div class="height-row" tabindex="0" data-explain="${esc(id)}">
      <span class="name">${esc(h.label)}</span>
      <span class="num">${h.value === null ? "–" : esc(h.value)}<small>${h.value === null ? "" : esc(h.unit)}</small></span>
      <span class="what">${esc(h.value === null ? (h.reason || "") : h.text)}</span></div>`;
  }).join("")}</div>`;
}

function flagsHtml(flags) {
  if (!flags.length) return "";
  return `<div class="flags">${flags.map((f) => `<div class="flag ${esc(f.level)}">
    <span class="icon">${f.level === "info" ? "i" : "!"}</span><span>${f.topic ? `<b>${esc(f.topic)}:</b> ` : ""}${esc(f.text)}</span></div>`).join("")}</div>`;
}

function jointsHtml(r) {
  const j = r.joints;
  if (!j) return "";
  const head = ["left", "right"].map((s) => `<th colspan="2">${s === "left" ? "Left" : "Right"}
    <span class="muted small">${esc((j.sides[s] || {}).state || "")}</span></th>`).join("");
  const sub = ["left", "right"].map(() => j.columns.map((c) => `<th>${esc(c)}</th>`).join("")).join("");
  const arm = j.arm || {};
  const armRows = [["Arm: backswing", "backswing"], ["Arm: at takeoff", "takeoff"], ["Arm: swing range", "range"]]
    .map(([label, key]) => `<tr><td>${esc(label)}</td><td colspan="2">${esc((arm.left || {})[key] || "–")}</td>
      <td colspan="2">${esc((arm.right || {})[key] || "–")}</td></tr>`).join("");
  return `<div class="card"><div class="card-head"><h2>Joint angles, left and right</h2>
    <span class="muted small">${esc(j.note)}</span></div>
    <table class="values"><thead><tr><th></th>${head}</tr><tr><th></th>${sub}</tr></thead>
    <tbody>${j.rows.map((row) => `<tr><td>${esc(row.label)}</td>${row.left.map((v) => `<td>${esc(v)}</td>`).join("")}
      ${row.right.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}${armRows}</tbody></table>
    <div class="muted small">${esc(j.arm_note || "")}</div></div>`;
}

function calibrationHtml(d, r) {
  const h = r.headline || {};
  const c = r.calibration || {};
  return `<div class="card tip"><div class="category">Step 1 · Calibration</div>
    <div class="title">${h.value ? `Stored for ${esc((d.athlete && d.athlete.label) || "this athlete")}` : "Body height missing"}</div>
    <div class="text">${h.value ? `Standing reach ${esc(h.value)} cm${c.touch_cm ? " at the fingertips (hand model)" : " at the knuckles"}.
      ${c.ruler === "tape"
        ? `Ruler: your standing reach measured with a tape (${esc(c.touch_cm)} cm). The camera alone would have said ${esc(c.camera_touch_cm)} cm.`
        : `Ruler: floor to ${c.ruler === "head" ? "the top of your head, found by the head model (your body height)" : "your eyes (93.6 % of your body height; the head model did not find the top of the head while you stood tall)"}.
           Not checked with a tape: about ±5 cm. Enter a tape-measured standing reach in the athlete's profile to make it exact.`}
      ${c.headroom_cm !== null && c.headroom_cm !== undefined
        ? `The picture has room for a jump of up to about ${esc(c.headroom_cm)} cm at this distance from the camera.` : ""}
      Next: step 2, jump at this distance and reach up with one hand.` : esc(r.message || "")}</div></div>`;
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

  const athleteOptions = state.athletes.athletes.map((a) =>
    `<option value="${esc(a.id)}" ${d.athlete && d.athlete.id === a.id ? "selected" : ""}>${esc(a.name)}</option>`).join("");
  const unknown = !d.athlete || !d.athlete.id || !athleteById(d.athlete.id);
  parts.push(`<div class="jump-head">
    <h1>${r.status === "reach" ? "Standing reach" : "Jump"} ${number3(d.number)}</h1>
    <span class="muted">${esc(d.date)} · ${esc(d.time)}${d.trigger === "upload" && d.meta && d.meta.device ? ` · uploaded: ${esc(d.meta.device)}` : ""}</span>
    ${progress && measured ? `<span class="badge"><span class="dot warning"></span><span id="progress-text">${esc(progress.stage)}</span>…</span>` : ""}
    <span class="spacer"></span>
    ${state.athletes.athletes.length ? `<label class="who">Athlete <select id="jump-athlete" title="Who jumped here? Changing it recalculates the numbers">
      ${unknown ? `<option value="" selected>${esc((d.athlete && d.athlete.label) || "not set")}</option>` : ""}${athleteOptions}</select></label>` : ""}
    <button class="ghost" id="btn-reprocess" title="Run the analysis again">Analyse again</button>
    <button class="ghost" id="btn-delete">Delete</button>
  </div>`);

  if (progress && !measured) {
    parts.push(`<div class="card"><b>Analysing…</b> <span class="muted" id="progress-text">${esc(progress.stage)}</span>
      <div class="progress"><div id="progress-bar" style="width:${Math.round(progress.fraction * 100)}%"></div></div></div>`);
  }

  if (r.status === "ok") {
    const heights = r.heights || [];
    const byKey = (key) => heights.find((h) => h.key === key);
    const two = ["reach", "flight"].map(byKey).filter(Boolean);
    parts.push(`<div class="card hero">
      <div class="two-heights">${two.map(heightCardHtml).join("")}</div>
      ${heightsHtml(r, ["reach", "flight"])}
      ${flagsHtml((r.quality && r.quality.flags) || [])}
    </div>`);
  } else if (r.status === "reach") {
    const h = r.headline || {};
    state.explains["headline"] = explainHtml(`${h.label}: ${h.sub || ""}`, `${h.value} ${h.unit || ""}`, h.explain, "",
      (r.quality && r.quality.reasons) || []);
    parts.push(`<div class="summary">
      <div class="card hero">
        <div class="hero-main" tabindex="0" data-explain="headline">
          <div class="label">${esc(h.label || "Standing reach")} <span class="help">?</span></div>
          <div class="value">${esc(h.value ?? "–")}<small>${esc(h.unit || "")}</small></div>
          <div class="sub">${esc(h.sub || "")}</div>
          <div class="note">${esc(h.note || "")}</div>
        </div>
        ${flagsHtml((r.quality && r.quality.flags) || [])}
      </div>
      ${calibrationHtml(d, r)}
    </div>`);
  } else if (r.status) {
    parts.push(`<div class="card"><b>${r.status === "no_person" ? "No person found in this clip"
      : r.status === "no_jump" ? "No jump found in this clip" : "Analysis problem"}</b>
      <p class="muted" style="margin-top:4px">${esc(r.message || "")}</p></div>`);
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
        <span class="muted small">skeleton, angles and measured heights drawn in · click a picture to move the video there</span></div>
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

  if (r.status === "ok") parts.push(jointsHtml(r));
  if (state.series && state.series.charts && state.series.charts.length) {
    parts.push(`<div class="card"><div class="card-head"><h2>Joint angles over time</h2>
      <span class="muted small">blue = left, orange = right (as in the skeleton) · dashed: the side away from the camera,
        partly hidden · click a curve to move the video there</span></div>
      <div id="charts"></div></div>`);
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
  for (const el of document.querySelectorAll(".keyframe")) {
    el.onclick = () => seekTo(parseFloat(el.dataset.t));
  }
  if (streams.length) setupPlayer();
  if ($("#charts")) buildCharts();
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
        const from = r.view ? r.view.t0 - streamOffset(p.stream) : 0;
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
    for (const chart of state.charts) { chart.plot.redraw(false); chart.readout(); }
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
    for (const key of ["lowest", "takeoff", "landing"]) {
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
    const curves = series.curves.filter((c) => c.chart === def.key);
    if (!curves.length) continue;
    const el = document.createElement("div");
    el.className = "chart";
    el.innerHTML = `<div class="chart-head"><h3>${esc(def.title)}</h3><div class="legend"></div></div>
      <div class="chart-body"></div>${def.note ? `<div class="chart-foot">${esc(def.note)}${curves.some((c) => c.far) ? " Dashed: the body side away from the camera, estimated by the model." : ""}</div>` : ""}`;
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

/* ---------- events from the server ---------- */

function onMessage(msg) {
  if (msg.type === "status") renderStatus(msg);
  else if (msg.type === "countdown") showCountdown(msg);
  else if (msg.type === "athletes") refreshAthletes();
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
  if (!athleteReady()) { alert("Choose the athlete first: name and body height."); return; }
  post("/api/record", { mode: "reach" }).catch((e) => alert(e.message));
};
$("#btn-rotate").onclick = () => post("/api/settings", { rotate: (((state.status && state.status.rotate) || 0) + 90) % 360 });
$("#auto-trigger").onchange = (event) => post("/api/settings", { auto_trigger: event.target.checked });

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
  const tape = parseFloat($("#athlete-tape").value);
  try {
    state.athletes = await post("/api/athletes", {
      id: form.dataset.id || null, name: $("#athlete-name").value,
      body_height_m: Number.isFinite(height) ? height / 100 : null,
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

window.addEventListener("resize", () => { drawSkeleton(); });
connect();
