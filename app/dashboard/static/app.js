"use strict";

/* Jumping Coach dashboard. Plain JavaScript, no build step.
   Live picture: /live.mjpg. Events: WebSocket /ws. Data: /api/... */

const $ = (selector, el = document) => el.querySelector(selector);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Chart colours follow the body part, never the position in a list.
const SERIES_COLORS = { 1: "#338ced", 2: "#e76624", 3: "#00a888", 4: "#d28e05" };
const INK = { text: "#efefef", secondary: "#9c9c9c", grid: "#303030", axis: "#474747" };
const STREAM_NAMES = { color: "Colour", mono: "High-speed", video: "Video" };
const EVENT_NAMES = { start: "Start", lowest: "Lowest point", takeoff: "Takeoff", peak: "Peak", landing: "Landing" };

const state = {
  jumps: [],
  currentId: null,
  detail: null,
  series: null,
  charts: [],
  progress: {},
  status: null,
  videoT: null,
  player: { stream: null, skeleton: true, rate: 0.25 },
  version: 0,
};

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error((await response.text()) || response.statusText);
  return response.json();
}
const post = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});

/* ---------- status ---------- */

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
  $("#btn-record").disabled = s.state !== "idle";
  const auto = $("#auto-trigger");
  if (document.activeElement !== auto) auto.checked = !!s.auto_trigger;
}

function showCountdown(msg) {
  const el = $("#countdown");
  if (msg.n === null || msg.n === undefined) { el.hidden = true; return; }
  el.hidden = false;
  if (msg.n > 0) { el.className = "countdown"; el.textContent = msg.n; }
  else { el.className = "countdown rec"; el.textContent = "Recording: jump now"; }
}

/* ---------- history ---------- */

function headlineText(h) {
  return h && h.value !== undefined && h.value !== null ? `${h.value} ${h.unit || ""}` : "";
}

function renderHistory() {
  const list = $("#history");
  $("#history-count").textContent = state.jumps.length ? `${state.jumps.length}` : "";
  if (!state.jumps.length) {
    list.innerHTML = `<li class="muted" style="cursor:default">Recorded jumps appear here.</li>`;
    return;
  }
  list.innerHTML = state.jumps.map((j) => {
    const progress = state.progress[j.id];
    const sub = progress ? `analysing: ${progress.stage} ${Math.round(progress.fraction * 100)} %`
      : j.status === "ok" ? (j.tip_title || "")
      : j.status === "recorded" ? "recorded"
      : j.status === "no_person" ? "no person found"
      : j.status === "no_jump" ? "no jump found" : j.status;
    return `<li data-id="${esc(j.id)}" class="${j.id === state.currentId ? "current" : ""}">
      <span class="num">#${String(j.number).padStart(3, "0")}</span>
      <span>${esc(j.time)}</span>
      <span class="val">${esc(headlineText(j.headline))}</span>
      <span class="sub">${esc(sub)}</span></li>`;
  }).join("");
}

async function refreshJumps(selectId) {
  state.jumps = await api("/api/jumps");
  const wanted = selectId || state.currentId || (state.jumps[0] && state.jumps[0].id);
  renderHistory();
  if (wanted && state.jumps.some((j) => j.id === wanted)) {
    if (wanted !== state.currentId || selectId) await loadJump(wanted);
  } else if (!state.jumps.length) {
    state.currentId = null;
    renderEmpty();
  } else {
    await loadJump(state.jumps[0].id);
  }
}

/* ---------- jump panel ---------- */

function renderEmpty() {
  destroyCharts();
  $("#jump").innerHTML = `<div class="empty"><h1>No jump yet</h1>
    <p>Stand side-on to the camera with your whole body in the picture, then press <b>Record jump</b>.</p></div>`;
}

async function loadJump(id) {
  state.currentId = id;
  state.version += 1;
  const version = state.version;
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

function renderJump() {
  destroyCharts();
  const d = state.detail;
  const oldVideo = $("#video");
  state.resume = oldVideo && oldVideo.dataset.jump === d.id && oldVideo.currentTime > 0
    ? { time: oldVideo.currentTime, paused: oldVideo.paused } : null;
  const r = d.result || {};
  const progress = state.progress[d.id];
  const parts = [];

  const conf = r.quality && r.quality.confidence;
  const confLevel = conf === "high" ? "good" : conf === "medium" ? "warning" : conf === "low" ? "critical" : "";
  parts.push(`<div class="jump-head">
    <h1>Jump #${String(d.number).padStart(3, "0")}</h1>
    <span class="muted">${esc(d.date)} · ${esc(d.time)}</span>
    ${conf ? `<span class="badge"><span class="dot ${confLevel}"></span>Confidence: ${esc(conf)}</span>` : ""}
    ${progress && r.status === "ok" ? `<span class="badge"><span class="dot warning"></span><span id="progress-text">${esc(progress.stage)}</span>…</span>` : ""}
    <span class="spacer"></span>
    <button class="ghost" id="btn-reprocess" title="Run the analysis again">Analyse again</button>
    <button class="ghost" id="btn-delete">Delete</button>
  </div>`);

  if (progress && r.status !== "ok") {
    parts.push(`<div class="card"><b>Analysing…</b> <span class="muted" id="progress-text">${esc(progress.stage)}</span>
      <div class="progress"><div id="progress-bar" style="width:${Math.round(progress.fraction * 100)}%"></div></div></div>`);
  }

  if (r.status === "ok") {
    const h = r.headline || {};
    const tip = r.tip;
    const flags = (r.quality && r.quality.flags) || [];
    parts.push(`<div class="summary">
      <div class="card hero">
        <div class="label">${esc(h.label || "Jump height")}</div>
        <div class="value">${esc(h.value)}<small>${esc(h.unit || "")}</small></div>
        <div class="note">${esc(h.note || "")}</div>
        ${flags.length ? `<div class="flags">${flags.map((f) => `<div class="flag ${esc(f.level)}">
          <span class="icon">${f.level === "info" ? "i" : "!"}</span><span>${esc(f.text)}</span></div>`).join("")}</div>` : ""}
      </div>
      <div class="card tip">${tip ? `
        <div class="category">${esc(tip.category_label || tip.category || "Tip")}</div>
        <div class="title">${esc(tip.title)}</div>
        <div class="text">${esc(tip.text)}</div>
        ${tip.why ? `<div class="why">Why: ${esc(tip.why)}</div>` : ""}`
        : `<div class="category">Tip</div><div class="text muted">No tip for this jump yet.</div>`}
      </div>
    </div>`);
    if (r.metrics && r.metrics.length) {
      parts.push(`<div class="tiles">${r.metrics.map((m) => `<div class="tile" title="${esc(m.help || "")}">
        <div class="label">${esc(m.label)}</div>
        <div class="value">${esc(m.value)}<small>${esc(m.unit || "")}</small></div>
        ${m.note ? `<div class="note">${esc(m.note)}</div>` : ""}</div>`).join("")}</div>`);
    }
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
        <span class="muted">click a picture to jump there in the video</span></div>
        <div class="strip">${keyframes.map((k) => `<figure class="keyframe" data-t="${k.t}">
          <img src="${esc(fileUrl(k.file) || "")}" alt="${esc(k.name)}">
          <figcaption><div class="name">${esc(k.name)}</div>
          <div class="lines">${(k.lines || []).map(esc).join("<br>")}</div></figcaption></figure>`).join("")}</div></div>`;
    } else {
      const sheet = fileUrl(`contact_${state.player.stream}.jpg`);
      if (sheet) right = `<div class="card contact"><div class="card-head"><h2>Frames with skeleton</h2></div>
        <img src="${esc(sheet)}" alt="Frames of the clip with the skeleton drawn in"></div>`;
    }
    parts.push(`<div class="media">
      <div class="card player">
        <div class="video-wrap"><video id="video" controls muted playsinline preload="auto"></video>
          <canvas id="skeleton"></canvas></div>
        <div class="controls" id="player-controls"></div>
      </div>${right}</div>`);
  }

  if (state.series && state.series.charts && state.series.charts.length) {
    parts.push(`<div class="card" id="charts"></div>`);
  }
  if (r.table && r.table.rows && r.table.rows.length) {
    parts.push(`<details class="card"><summary>Values as a table</summary>
      <table class="values"><thead><tr><th></th>${r.table.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead>
      <tbody>${r.table.rows.map((row) => `<tr><td>${esc(row.label)}</td>${row.values.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}
      </tbody></table></details>`);
  }

  $("#jump").innerHTML = parts.join("");

  $("#btn-delete").onclick = async () => {
    if (!confirm(`Delete jump #${String(d.number).padStart(3, "0")} and its video?`)) return;
    try { await api(`/api/jumps/${d.id}`, { method: "DELETE" }); } catch (e) { alert(e.message); return; }
    state.currentId = null;
    await refreshJumps();
  };
  $("#btn-reprocess").onclick = () => post(`/api/jumps/${d.id}/reprocess`).catch((e) => alert(e.message));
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

function setupPlayer() {
  const video = $("#video");
  const p = state.player;
  const streams = availableStreams();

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
      }
    };
    renderControls();
  };

  const renderControls = () => {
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
    $("#player-controls").innerHTML = html.join("");
  };

  $("#player-controls").onclick = (event) => {
    const action = event.target.dataset && event.target.dataset.action;
    if (!action) return;
    const [kind, value] = action.split(":");
    if (kind === "stream") { p.stream = value; load(true); }
    else if (kind === "skeleton") { p.skeleton = !p.skeleton; renderControls(); drawSkeleton(); }
    else if (kind === "rate") { p.rate = parseFloat(value); video.playbackRate = p.rate; renderControls(); }
    else if (kind === "step") {
      video.pause();
      const meta = (state.detail.meta.streams || {})[p.stream] || {};
      video.currentTime = Math.max(0, video.currentTime + parseInt(value, 10) / (meta.fps || 30));
    }
  };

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
  const spacing = pose.t.length > 1 ? (pose.t[pose.t.length - 1] - pose.t[0]) / (pose.t.length - 1) : 0.033;
  const points = pose.points[i];
  if (!points || Math.abs(pose.t[i] - video.currentTime) > Math.max(0.05, 1.5 * spacing)) return;
  // The picture is letterboxed inside the video element; find where it actually is.
  const k = Math.min(cw / video.videoWidth, ch / video.videoHeight) * dpr;
  const ox = (canvas.width - video.videoWidth * k) / 2, oy = (canvas.height - video.videoHeight * k) / 2;
  const at = (name) => {
    const pt = points[pose.joints.indexOf(name)];
    return pt ? [ox + pt[0] * k, oy + pt[1] * k] : null;
  };
  ctx.lineCap = "round";
  ctx.lineWidth = Math.max(2, 0.006 * Math.max(canvas.width, canvas.height));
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
    ctx.save();
    if (events.takeoff !== undefined && events.landing !== undefined) {
      const a = Math.max(left, x(events.takeoff)), b = Math.min(left + width, x(events.landing));
      if (b > a) { ctx.fillStyle = "rgba(255,255,255,0.06)"; ctx.fillRect(a, top, b - a, height); }
    }
    ctx.lineWidth = Math.max(1, devicePixelRatio);
    ctx.font = `${11 * devicePixelRatio}px system-ui, sans-serif`;
    ctx.textBaseline = "top";
    for (const key of ["lowest", "takeoff", "landing"]) {
      if (events[key] === undefined) continue;
      const px = x(events[key]);
      if (!inside(px)) continue;
      ctx.strokeStyle = INK.axis;
      ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + height); ctx.stroke();
      if (u === state.charts[0]?.plot || !state.charts.length) {
        ctx.fillStyle = INK.secondary;
        ctx.textAlign = key === "landing" ? "left" : "right";
        ctx.fillText(EVENT_NAMES[key], px + (key === "landing" ? 4 : -4) * devicePixelRatio, top + 2 * devicePixelRatio);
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
      <div class="chart-body"></div>${def.note ? `<div class="chart-foot">${esc(def.note)}</div>` : ""}`;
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
      series: [{}, ...curves.map((c, i) => ({ label: c.label, stroke: colors[i], width: 2, points: { show: false }, spanGaps: false }))],
      hooks: { draw: [drawEvents], setCursor: [() => readout()] },
    }, [t, ...curves.map((c) => c.values)], body);

    const readout = () => {
      let idx = plot.cursor.idx;
      let when = "pointer";
      if (idx === null || idx === undefined) {
        if (state.videoT === null || state.videoT === undefined) idx = null;
        else { idx = nearestIndex(t, state.videoT); when = "video"; }
      }
      const fmt = (v) => (v === null || v === undefined || Number.isNaN(v)) ? "–" : `${v.toFixed(unit === "cm" ? 1 : 0)}${unit === "°" ? "°" : " " + unit}`;
      const keys = curves.map((c, i) => `<span class="key">${curves.length > 1 ? `<span class="swatch" style="background:${colors[i]}"></span>${esc(c.label)}` : ""}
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
    // A stage of the analysis finished: first result, refined result or the preview video.
    if (msg.id === state.currentId) refreshJumps(msg.id); else refreshJumps();
  } else if (msg.type === "jump_ready") {
    delete state.progress[msg.id];
    if (msg.id === state.currentId) refreshJumps(msg.id); else refreshJumps();
  } else if (msg.type === "error") {
    if (msg.id) delete state.progress[msg.id];
    console.error(msg.message);
    refreshJumps();
  }
}

function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (event) => onMessage(JSON.parse(event.data));
  ws.onclose = () => {
    $("#chips").innerHTML = chip("critical", "Dashboard", "disconnected, retrying");
    setTimeout(connect, 1500);
  };
  ws.onopen = () => {
    // The live picture stops when the server restarts; reconnect it too.
    $("#live-img").src = `/live.mjpg?t=${Date.now()}`;
    refreshJumps();
  };
}

$("#btn-record").onclick = () => post("/api/record", { mode: "countdown", delay: 3, seconds: 5 }).catch((e) => alert(e.message));
$("#btn-last").onclick = () => post("/api/record", { mode: "last", seconds: 8 }).catch((e) => alert(e.message));
$("#btn-rotate").onclick = () => post("/api/settings", { rotate: (((state.status && state.status.rotate) || 0) + 90) % 360 });
$("#auto-trigger").onchange = (event) => post("/api/settings", { auto_trigger: event.target.checked });
// Athlete details: used for the picture scale (height) and later for forces (mass).
api("/api/settings").then((s) => {
  if (s.body_height_m) $("#athlete-height").value = Math.round(s.body_height_m * 100);
  if (s.body_mass_kg) $("#athlete-mass").value = s.body_mass_kg;
}).catch(() => {});
$("#athlete-height").onchange = (event) => post("/api/settings", { body_height_m: (parseFloat(event.target.value) || 0) / 100 });
$("#athlete-mass").onchange = (event) => post("/api/settings", { body_mass_kg: parseFloat(event.target.value) || 0 });
$("#history").onclick = (event) => {
  const li = event.target.closest("li[data-id]");
  if (li) loadJump(li.dataset.id);
};

window.addEventListener("resize", drawSkeleton);
connect();
