// Batchmaster dashboard: polls /api/state once a second and redraws; every feature has a control here.
"use strict";
const TOKEN = document.querySelector('meta[name="bm-token"]').content;
const $ = (s) => document.querySelector(s);
const PALETTE = ["#2f6fdf", "#e0772c", "#2a9d6f", "#c43c5a", "#7b5ad6", "#b8901a", "#1f9bb4", "#8a5a3b",
                 "#d64fa8", "#5d7d2a", "#4a62a8", "#a8432a"];
const color = (id) => PALETTE[(id * 7) % PALETTE.length];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (ch) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[ch]));
const dur = (s) => s == null ? "–" : s < 60 ? s.toFixed(1) + "s" : `${Math.floor(s / 60)}m${String(Math.floor(s % 60)).padStart(2, "0")}s`;
const res = (d) => Object.entries(d || {}).map(([r, n]) => `${n} ${r}`).join(", ");
const FINISHED = ["done", "failed", "killed", "cancelled"];
const OPT_HINT = {rr: "quantum=1", mlfq: "quanta=1/2", priority: "preemptive=1,aging=5", sjf: "preemptive=1", fcfs: "", srtf: ""};
const params = new URLSearchParams(location.search);

let S = null, lastSeq = 0, events = [], firstRender = true, openJob = null, logOffset = -65536, benchPoll = false;
let policyDirty = false;      // the user has chosen / typed a policy that is not applied yet

// ?only=id1,id2 shows just those panels (used for the screenshots in the instruction guide); add "header" to keep the top bar
(function applyOnly() {
  const only = params.get("only");
  if (!only) return;
  const ids = only.split(",");
  const keep = ids.map((id) => document.getElementById(id)).filter(Boolean);
  const walk = (parent) => {
    for (const el of parent.children) {
      if (keep.includes(el)) continue;
      if (keep.some((k) => el.contains(k))) {
        if (![...el.children].every((ch) => keep.some((k) => ch.contains(k)))) el.classList.add("only-wrap");
        walk(el);
      } else el.classList.add("only-hide");
    }
  };
  walk(document.querySelector("main"));
  if (!ids.includes("header")) document.querySelector("header").classList.add("only-hide");
})();

// ------------------------------------------------------------------------------------------ theme
function applyTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  $("#theme").textContent = {light: "☀ Light", dark: "☾ Dark"}[t] || "◐ Auto";
}
let theme = params.get("theme") || (() => { try { return localStorage.getItem("bm-theme") || "auto"; } catch (e) { return "auto"; } })();
applyTheme(theme);
$("#theme").addEventListener("click", () => {
  theme = {auto: "light", light: "dark", dark: "auto"}[theme] || "auto";
  applyTheme(theme);
  try { localStorage.setItem("bm-theme", theme); } catch (e) { /* private window: ignore */ }
});

// ------------------------------------------------------------------------------------------ plumbing
async function api(method, path, body) {
  const r = await fetch(path, {method, headers: {"X-Token": TOKEN, "Content-Type": "application/json"},
                               body: body === undefined ? undefined : JSON.stringify(body)});
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function showMsg(html, kind = "ok") {
  $("#msg-text").innerHTML = html;
  $("#msg").classList.remove("ok", "err");
  $("#msg").classList.add(kind);
  $("#msg").hidden = false;
}
$("#msg-close").addEventListener("click", () => { $("#msg").hidden = true; });

async function act(fn, okText) {
  try {
    const r = await fn();
    if (okText) showMsg(typeof okText === "function" ? okText(r) : okText, "ok");
    return r;
  } catch (e) {
    showMsg("⚠ " + esc(e.message), "err");
  } finally { tick(); }
}

async function tick() {
  try {
    S = await api("GET", "/api/state?since=" + lastSeq);
    if (S.events.length) {
      events = events.concat(S.events).slice(-150);
      lastSeq = S.events[S.events.length - 1].seq;
    }
    $("#conn").textContent = "live"; $("#conn").className = "conn ok";
    render();
  } catch (e) {
    $("#conn").textContent = "disconnected"; $("#conn").className = "conn bad";
  }
  if (benchPoll) pollBench();
}

function render() {
  const jobs = Object.fromEntries(S.jobs.map((j) => [j.id, j]));
  renderHeader(); renderBanner(); renderSlots(jobs); renderResources(jobs); renderQueue(jobs);
  renderTimeline(); renderMetrics(); renderJobs(); renderEvents(); renderSettings();
  if (openJob != null) refreshJob();
  if (firstRender) {
    firstRender = false;
    if (location.hash) { const el = document.querySelector(location.hash); if (el) el.scrollIntoView({block: "start"}); }
    if (params.get("job")) showJob(+params.get("job"));
    if (params.get("preset")) loadPresets().then(() => loadPreset(params.get("preset")));   // ?preset=name loads it into the form
  }
}

// ------------------------------------------------------------------------------------------ header & banner
let policiesLoaded = false;
function renderHeader() {
  if (!policiesLoaded) {
    $("#policy-name").innerHTML = Object.entries(S.policies)
      .map(([n, doc]) => `<option value="${esc(n)}" title="${esc(doc)}">${esc(n)}</option>`).join("");
    policiesLoaded = true;
  }
  const [name, opts] = S.policy.split(/:(.*)/s);
  // never overwrite what the user is choosing or typing: only sync from the server when nothing is pending
  if (!policyDirty && document.activeElement !== $("#policy-name") && document.activeElement !== $("#policy-opts")) {
    $("#policy-name").value = name;
    $("#policy-opts").value = opts || "";
    $("#policy-opts").placeholder = OPT_HINT[name] ? "e.g. " + OPT_HINT[name] : "no options";
  }
  if (document.activeElement !== $("#dl-mode")) $("#dl-mode").value = S.mode;
  $("#uptime").textContent = "up " + dur(S.now - S.started_at);
  $("#policy-doc").innerHTML = `Policy <b>${esc(S.policy)}</b>: ${esc(S.policies[name] || "")}`;
}

function renderBanner() {
  const b = $("#banner"), d = S.deadlock;
  if (d.deadlocked && d.deadlocked.length) {
    const cyc = (d.cycle || d.deadlocked).map((j) => "#" + j).join(" → ");
    b.classList.add("dead"); b.hidden = false;
    b.innerHTML = `DEADLOCK: ${esc(cyc)} <span class="muted">— each job holds a resource the next one needs. ` +
      (S.mode === "none" ? "Deadlock mode is <b>none</b>, so nothing will resolve it: choose <b>detect + recover</b> at the top, or kill one of the jobs." :
       "Recovering…") + "</span>";
  } else { b.hidden = true; }
}

// ------------------------------------------------------------------------------------------ slots & resources
function actionButtons(j) {
  const b = [];
  if (["running", "ready", "blocked", "waiting"].includes(j.state)) b.push(`<button class="ghost" data-act="pause" data-id="${j.id}" title="pause">⏸</button>`);
  if (j.state === "paused") b.push(`<button class="ghost" data-act="resume" data-id="${j.id}" title="resume">▶</button>`);
  if (!FINISHED.includes(j.state)) b.push(`<button class="ghost" data-act="kill" data-id="${j.id}" title="kill">✕</button>`);
  return b.join("");
}

function renderSlots(jobs) {
  const open = S.slots.filter((s) => !s.closing).length;
  $("#slots-sub").textContent = `${S.slots.filter((s) => s.job != null).length}/${open} busy`;
  $("#slots").innerHTML = S.slots.map((s) => {
    const j = jobs[s.job], tag = s.closing ? " (closing)" : "";
    if (!j) return `<div class="slot idle"><span class="no">slot ${s.slot}</span><span class="what">idle${tag}</span><span></span></div>`;
    const pct = j.progress == null ? null : Math.round(j.progress * 100);
    const lvl = j.level != null ? ` · level ${j.level}` : "";
    return `<div class="slot"><span class="no">slot ${s.slot}${tag}</span><div class="what">
      <div class="title"><span style="color:${color(j.id)}">■</span> <a href="#" data-job="${j.id}">#${j.id} ${esc(j.name)}</a></div>
      <div class="progress"><i style="width:${pct ?? 0}%"></i></div>
      <div class="meta">run ${dur(j.run)}${j.expected ? " of ~" + dur(j.expected) : ""}${pct != null ? ` (${pct}%)` : ""}
        · stage ${j.stage}/${j.stages} · priority ${j.priority}${lvl}${Object.keys(j.held).length ? " · holds " + esc(res(j.held)) : ""}</div>
      </div><div class="actions">${actionButtons(j)}</div></div>`;
  }).join("");
}

function renderResources(jobs) {
  const r = S.resources;
  $("#res-sub").textContent = {none: "granted whenever free", avoid: "granted only if the state stays safe (Banker's)",
                               detect: "granted whenever free; deadlocks are detected and rolled back"}[r.mode];
  $("#resources").innerHTML = Object.keys(r.total).sort().map((name) => {
    const tot = r.total[name], free = r.available[name], used = tot - free;
    const holders = Object.entries(r.allocation).filter(([, a]) => a[name])
      .map(([j, a]) => `<span class="chip"><span class="dot" style="background:${color(+j)}"></span>#${j} ${esc(jobs[j]?.name || "")} · ${a[name]}</span>`);
    const waiters = Object.entries(r.waiting).filter(([, w]) => w[name])
      .map(([j, w]) => `<span class="chip wait">#${j} waits · ${w[name]}</span>`);
    return `<div class="res"><span class="name">${esc(name)}</span><div class="meter"><i class="${free === 0 && tot ? "full" : ""}" style="width:${tot ? used / tot * 100 : 0}%"></i></div>
      <span class="muted">${used}/${tot}</span><div class="holders">${holders.concat(waiters).join("") || "free"}</div></div>`;
  }).join("");
  renderGraph();
}

function renderGraph() {
  const g = S.deadlock.graph || {}, dead = new Set(S.deadlock.deadlocked || []);
  const ids = [...new Set(Object.keys(g).map(Number).concat(Object.values(g).flat()))];
  $("#graph-wrap").hidden = !ids.length;
  if (!ids.length) return;
  const cx = 180, cy = 110, R = ids.length === 1 ? 0 : 75;
  const pos = Object.fromEntries(ids.map((id, i) => [id, [cx + R * Math.cos(2 * Math.PI * i / ids.length - Math.PI / 2),
                                                          cy + R * Math.sin(2 * Math.PI * i / ids.length - Math.PI / 2)]]));
  const cyc = S.deadlock.cycle || [];
  const onCycle = (a, b) => cyc.some((x, i) => i < cyc.length - 1 && x === a && cyc[i + 1] === b);
  let out = `<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
    <path d="M0,0 L10,5 L0,10 z" fill="currentColor"/></marker></defs>`;
  for (const [a, outs] of Object.entries(g)) for (const b of outs) {
    const [x1, y1] = pos[+a], [x2, y2] = pos[b], dx = x2 - x1, dy = y2 - y1, L = Math.hypot(dx, dy) || 1;
    const sx = x1 + dx / L * 22, sy = y1 + dy / L * 22, ex = x2 - dx / L * 24, ey = y2 - dy / L * 24;
    const mx = (sx + ex) / 2 - dy / L * 18, my = (sy + ey) / 2 + dx / L * 18;
    const d = onCycle(+a, b);
    out += `<path class="edge ${d ? "dead" : ""}" style="color:${d ? "var(--red)" : "var(--muted)"}" marker-end="url(#arr)" d="M${sx},${sy} Q${mx},${my} ${ex},${ey}"/>`;
  }
  for (const id of ids) {
    const [x, y] = pos[id];
    out += `<g class="node ${dead.has(id) ? "dead" : ""}"><circle cx="${x}" cy="${y}" r="20"/><text x="${x}" y="${y + 4}">#${id}</text></g>`;
  }
  $("#graph").innerHTML = out + `<text x="6" y="214" font-size="10" fill="currentColor" opacity=".6">arrow = waits for a resource held by</text>`;
}

// ------------------------------------------------------------------------------------------ queue, timeline, measures
function renderQueue(jobs) {
  const q = S.ready_order.map((id) => jobs[id]).filter(Boolean);
  $("#queue").innerHTML = q.length ? q.map((j, i) => `<div class="qitem ${j.suspended ? "paused" : ""}" title="${esc(j.reason)}">
      <span class="pos">${i + 1}</span><span style="color:${color(j.id)}">■</span><a href="#" data-job="${j.id}">#${j.id} ${esc(j.name)}</a>
      <span class="muted small">p${j.priority}${j.level != null ? " · L" + j.level : ""}${j.expected ? " · ~" + dur(j.expected) : ""}${j.suspended ? " · preempted" : ""}</span></div>`).join("")
    : `<span class="empty">empty</span>`;
  const groups = [["blocked", "Blocked — waiting for resources"], ["waiting", "Waiting — dependencies / back-off"], ["paused", "Paused"]];
  $("#groups").innerHTML = groups.map(([st, title]) => {
    const g = S.jobs.filter((j) => j.state === st);
    if (!g.length) return "";
    return `<div class="group"><h3>${title} (${g.length})</h3><ul>${g.slice(0, 8).map((j) =>
      `<li><span class="badge s-${st}">#${j.id}</span> ${esc(j.name)} <span class="muted">— ${esc(j.reason)}</span></li>`).join("")}</ul></div>`;
  }).join("");
}

function renderTimeline() {
  const svg = $("#timeline"), W = Math.max(320, $("#timeline-wrap").clientWidth), left = 56, rowH = 28;
  const first = Math.min(S.now, ...S.timeline.map((s) => s.start));
  const span = Math.min(120, Math.max(30, Math.ceil((S.now - first + 2) / 10) * 10));
  const n = Math.max(S.slots.length, ...S.timeline.map((s) => s.slot + 1)), t1 = S.now, t0 = t1 - span, H = n * rowH + 26;
  const x = (t) => left + (Math.max(t, t0) - t0) / span * (W - left - 8);
  let out = "";
  for (let s = 0; s < n; s++) {
    out += `<text class="lbl" x="${left - 8}" y="${s * rowH + 19}" text-anchor="end">slot ${s}</text>`;
    out += `<rect class="lane" x="${left}" y="${s * rowH + 2}" width="${W - left - 8}" height="${rowH - 6}" rx="4"/>`;
  }
  for (const seg of S.timeline) {
    const end = seg.end ?? t1;
    if (end < t0) continue;
    const x1 = x(seg.start), w = Math.max(1.5, x(end) - x1), y = seg.slot * rowH + 2;
    out += `<rect x="${x1}" y="${y}" width="${w}" height="${rowH - 6}" rx="3" fill="${color(seg.job)}"><title>#${seg.job} ${esc(seg.name)}: ${dur(end - seg.start)}</title></rect>`;
    if (w > 40) out += `<text class="seg-lbl" x="${x1 + 4}" y="${y + 15}">#${seg.job} ${esc(seg.name.slice(0, Math.floor(w / 7) - 3))}</text>`;
  }
  const step = span <= 30 ? 5 : span <= 60 ? 10 : 20;
  for (let s = 0; s <= span; s += step) {
    out += `<text class="lbl" x="${x(t0 + s)}" y="${n * rowH + 18}" text-anchor="middle">${s === span ? "now" : "-" + (span - s) + "s"}</text>`;
  }
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("height", H);
  svg.innerHTML = out;
}

function renderMetrics() {
  const m = S.metrics, k = S.counters;
  const pct = (v) => v == null ? "–" : Math.round(v * 100) + "%";
  const tiles = m ? [["Jobs done", `${m.done}/${m.jobs}`], ["Avg waiting", dur(m.avg_wait)], ["Avg turnaround", dur(m.avg_tat)],
    ["Avg response", dur(m.avg_rt)], ["Slot utilisation", pct(m.utilization)],
    ["Throughput", m.throughput_per_min == null ? "–" : m.throughput_per_min.toFixed(1) + "/min"],
    ["Preemptions", m.preemptions], ["Deadlocks found", k.deadlocks_detected], ["Rollbacks", k.rollbacks],
    ["Banker's delays", k.unsafe_delays], ["Memory kills", k.memory_kills], ["Timeouts", k.timeouts],
    ["Leftovers killed", k.orphans_killed]] : [["Jobs", "0"], ["Tip", "load a demo above"]];
  $("#metrics").innerHTML = tiles.map(([kk, v]) => `<div class="tile"><div class="k">${kk}</div><div class="v">${v}</div></div>`).join("");
}

function renderJobs() {
  const showDone = $("#show-finished").checked;
  const order = Object.fromEntries(S.ready_order.map((id, i) => [id, i]));
  const rank = {running: 0, ready: 1, blocked: 2, paused: 3, waiting: 4};
  const list = S.jobs.filter((j) => showDone || rank[j.state] != null)
    .sort((a, b) => (rank[a.state] ?? 9) - (rank[b.state] ?? 9) || (order[a.id] ?? 0) - (order[b.id] ?? 0) || b.id - a.id);
  $("#jobs tbody").innerHTML = list.length ? list.map((j) => `<tr>
    <td>${j.id}</td><td><span style="color:${color(j.id)}">■</span> <a href="#" data-job="${j.id}">${esc(j.name)}</a></td>
    <td><span class="badge s-${j.state}">${j.state}</span></td><td>${j.priority}</td><td>${j.stage}/${j.stages}</td>
    <td>${dur(j.run)}</td><td>${dur(j.wait)}</td><td>${dur(j.rt)}</td><td>${dur(j.tat)}</td><td class="holds">${esc(res(j.held)) || "–"}</td>
    <td class="note">${esc(j.reason)}</td><td class="actions">${actionButtons(j)}</td></tr>`).join("")
    : `<tr><td colspan="12" class="empty">No jobs yet: load a demo above or submit a job.</td></tr>`;
}

function renderEvents() {
  $("#events").innerHTML = events.slice().reverse().slice(0, 80).map((e) =>
    `<li class="ev-${esc(e.kind)}"><time>${new Date(e.t * 1000).toLocaleTimeString()}</time><span>${esc(e.msg || e.kind)}</span></li>`).join("");
}

// ------------------------------------------------------------------------------------------ settings
function renderSettings() {
  if (document.activeElement !== $("#slots-n")) $("#slots-n").value = S.slots.filter((s) => !s.closing).length;
  const r = S.resources;
  $("#res-edit").innerHTML = Object.keys(r.total).sort().map((n) =>
    `<tr><td>${esc(n)}</td><td>${r.total[n]}</td><td>${r.total[n] - r.available[n]}</td></tr>`).join("");
}
$("#slots-apply").addEventListener("click", () => act(() => api("POST", "/api/slots", {slots: Number($("#slots-n").value)}),
  (r) => `Worker slots set to <b>${r.slots}</b>.`));
$("#res-apply").addEventListener("click", () => {
  const name = $("#res-name").value.trim(), n = Number($("#res-amount").value);
  if (!name) return showMsg("⚠ Type a resource name first.", "err");
  act(() => api("POST", "/api/resources", {resources: {[name]: n}}),
      () => n === 0 ? `Resource <b>${esc(name)}</b> removed.` : `Resource <b>${esc(name)}</b> set to ${n}.`);
});

// ------------------------------------------------------------------------------------------ get started panel
async function loadDemos() {
  try {
    const d = await api("GET", "/api/demos");
    $("#demos").innerHTML = d.demos.map((x) => `<button class="demo" data-demo="${esc(x.name)}" title="${esc(x.about)}">
      <b>${esc(x.title)}</b><span>${esc(x.about.split(". ")[0])}.</span><small>${x.jobs} jobs${x.requires && x.requires.resources ? " · adds " + esc(res(x.requires.resources)) : ""}</small></button>`).join("");
  } catch (e) { /* the state poll shows the connection problem */ }
}
async function loadPresets() {
  try {
    const d = await api("GET", "/api/presets");
    $("#presets").innerHTML = d.presets.map((p) =>
      `<button type="button" class="preset" data-preset="${esc(p.name)}" title="${esc(p.about)}">${esc(p.title)}</button>`).join("")
      || `<span class="muted small">no presets (workspace\\presets.json is missing)</span>`;
  } catch (e) { /* the state poll shows the connection problem */ }
}

function fillForm(job) {
  const f = $("#submit");
  const set = (name, v) => { f.elements[name].value = v ?? ""; };
  set("cmd", Array.isArray(job.cmd) ? job.cmd.join(" ") : job.cmd);
  set("name", job.name); set("priority", job.priority ?? 5); set("copies", 1);
  set("estimate", job.estimate); set("mem_mb", job.mem_mb || "");
  set("needs", Object.entries(job.needs || {}).map(([k, v]) => `${k}=${v}`).join(", "));
  set("after", (job.after || []).join(", ")); set("retries", job.retries ?? 0); set("timeout", job.timeout ?? "");
  set("cwd", job.cwd || "");
}

async function loadPreset(name) {
  try {
    const r = await api("POST", "/api/preset", {name});
    fillForm(r.job);
    $("#submit-msg").innerHTML = `Preset <b>${esc(r.preset.title)}</b> is in the form: check it and click Submit.` +
      (r.changed.length ? ` <span class="muted">(${esc(r.changed.join("; "))})</span>` : "");
    $("#submit-msg").className = "form-msg ok";
    document.querySelectorAll("button.preset").forEach((b) => b.classList.toggle("on", b.dataset.preset === name));
  } catch (e) { $("#submit-msg").textContent = e.message; $("#submit-msg").className = "form-msg err"; }
  tick();
}

document.addEventListener("click", async (ev) => {
  const preset = ev.target.closest("button[data-preset]");
  if (preset) return loadPreset(preset.dataset.preset);
  const demo = ev.target.closest("button[data-demo]");
  if (demo) {
    return act(() => api("POST", "/api/demo", {name: demo.dataset.demo}), (r) =>
      `Loaded <b>${esc(demo.querySelector("b").textContent)}</b>: ${r.jobs.length} job(s) submitted (#${r.jobs[0].id}–#${r.jobs[r.jobs.length - 1].id}).` +
      (r.changed.length ? ` <span class="muted">(${esc(r.changed.join("; "))})</span>` : ""));
  }
  const link = ev.target.closest("a[data-job]");
  if (link) { ev.preventDefault(); return showJob(+link.dataset.job); }
  const btn = ev.target.closest("button[data-act]");
  if (btn) {
    const id = btn.dataset.id, a = btn.dataset.act;
    return act(() => api("POST", `/api/jobs/${id}/${a}`), (r) => `#${r.job.id} ${esc(r.job.name)}: <b>${r.job.state}</b>` +
      (r.job.reason ? ` <span class="muted">(${esc(r.job.reason)})</span>` : ""));
  }
});
$("#upload-btn").addEventListener("click", () => $("#upload").click());
$("#upload").addEventListener("change", async () => {
  const f = $("#upload").files[0];
  $("#upload").value = "";
  if (!f) return;
  let data;
  try { data = JSON.parse(await f.text()); } catch (e) { return showMsg(`⚠ ${esc(f.name)} is not valid JSON: ${esc(e.message)}`, "err"); }
  act(() => api("POST", "/api/batch", {data}), (r) => `Submitted <b>${r.jobs.length}</b> job(s) from ${esc(f.name)}.` +
    (r.changed.length ? ` <span class="muted">(${esc(r.changed.join("; "))})</span>` : ""));
});
$("#check-dl").addEventListener("click", () => act(() => api("POST", "/api/deadlock/check", {}), (r) => r.deadlocked.length
  ? `<b>DEADLOCK:</b> ${(r.cycle || r.deadlocked).map((j) => "#" + j).join(" → ")} <span class="muted">(deadlocked jobs: ${r.deadlocked.map((j) => "#" + j).join(", ")})</span>`
  : "No deadlock." + (Object.keys(r.graph).length ? ` <span class="muted">Waiting: ${Object.entries(r.graph).map(([k, v]) => `#${k} waits for ${v.map((x) => "#" + x).join(", ")}`).join("; ")}</span>` : "")));
$("#clear").addEventListener("click", () => {
  if (!confirm("Remove every finished job from the list and reset the measures?")) return;
  act(() => api("POST", "/api/clear"), (r) => `Cleared ${r.cleared} finished job(s); the measures start from zero.`);
});
$("#stop").addEventListener("click", () => {
  if (!confirm("Stop the Batchmaster server? Unfinished jobs are kept and run again on the next start.")) return;
  act(() => api("POST", "/api/shutdown"), "Server stopped. Start it again with <b>Start Batchmaster.bat</b>; unfinished jobs will continue.");
});

// ------------------------------------------------------------------------------------------ benchmark
$("#bench-btn").addEventListener("click", () => {
  if (!confirm("Run the benchmark? It runs 8 test jobs under each of 6 policies and takes about a minute.")) return;
  act(() => api("POST", "/api/bench", {}), "Benchmark started: it runs in the background, you can keep using the page.");
  benchPoll = true;
});
async function pollBench() {
  let b;
  try { b = await api("GET", "/api/bench"); } catch (e) { return; }
  const box = $("#bench");
  if (b.state === "idle" && !b.report) { box.hidden = true; benchPoll = false; return; }
  box.hidden = false;
  if (b.state === "running") { box.innerHTML = `<b>Benchmark:</b> ${esc(b.progress)} <span class="spinner"></span>`; benchPoll = true; return; }
  benchPoll = false;
  if (b.state === "error") { box.innerHTML = `<b>Benchmark failed:</b> ${esc(b.error)}`; return; }
  const rows = (b.summary || []).map((r) => `<tr><td>${esc(r.policy)}</td><td>${dur(r.avg_wait)}</td><td>${dur(r.avg_tat)}</td><td>${dur(r.avg_rt)}</td><td>${r.preemptions}</td></tr>`).join("");
  box.innerHTML = `<b>Benchmark finished.</b> <a href="${b.report}" target="_blank" rel="noopener">Open the full report ↗</a>` +
    (rows ? `<table class="mini"><thead><tr><th>Policy</th><th>Avg wait</th><th>Avg turnaround</th><th>Avg response</th><th>Preemptions</th></tr></thead><tbody>${rows}</tbody></table>` : "");
}

// ------------------------------------------------------------------------------------------ header controls
async function applyPolicy() {
  const name = $("#policy-name").value, opts = $("#policy-opts").value.trim();
  policyDirty = true;                                   // keep the choice on screen until the server confirms it
  await act(() => api("POST", "/api/policy", {policy: opts ? `${name}:${opts}` : name}),
            (r) => `Scheduling policy is now <b>${esc(r.policy)}</b>.`);
  policyDirty = false;
  $("#policy-apply").blur();
}
$("#policy-apply").addEventListener("click", applyPolicy);
$("#policy-name").addEventListener("change", () => {       // choosing a policy applies it at once (default options)
  const n = $("#policy-name").value;
  $("#policy-opts").value = "";
  $("#policy-opts").placeholder = OPT_HINT[n] ? "e.g. " + OPT_HINT[n] : "no options";
  applyPolicy();
});
$("#policy-opts").addEventListener("input", () => { policyDirty = true; });
$("#policy-opts").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") applyPolicy();
  if (ev.key === "Escape") { policyDirty = false; $("#policy-opts").blur(); tick(); }   // discard the typed options
});
$("#dl-mode").addEventListener("change", () => {
  act(() => api("POST", "/api/deadlock", {mode: $("#dl-mode").value}), (r) => `Deadlock handling is now <b>${esc(r.mode)}</b>.`);
  $("#dl-mode").blur();
});
$("#show-finished").addEventListener("change", () => S && renderJobs());

// ------------------------------------------------------------------------------------------ submit form
$("#submit").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = new FormData(ev.target), spec = {cmd: f.get("cmd").trim()};
  const num = (k) => f.get(k) !== "" && f.get(k) != null ? Number(f.get(k)) : undefined;
  if (f.get("name")) spec.name = f.get("name");
  for (const k of ["priority", "estimate", "mem_mb", "retries", "timeout", "copies"]) if (num(k) !== undefined) spec[k] = num(k);
  if (spec.copies === 1) delete spec.copies;
  if (f.get("needs")) spec.needs = Object.fromEntries(f.get("needs").split(",").map((p) => p.split("=").map((s) => s.trim()))
    .filter((p) => p[0]).map(([k, v]) => [k, Number(v ?? 1)]));
  if (f.get("after")) spec.after = f.get("after").split(",").map((s) => Number(s.trim())).filter((n) => n > 0);
  if (f.get("cwd")) spec.cwd = f.get("cwd");
  const msg = $("#submit-msg");
  try {
    const r = await api("POST", "/api/jobs", spec);
    msg.textContent = r.jobs.length > 1 ? `Submitted ${r.jobs.length} jobs: #${r.jobs[0].id}–#${r.jobs[r.jobs.length - 1].id}` : `Submitted #${r.job.id} ${r.job.name}`;
    msg.className = "form-msg ok";
  } catch (e) { msg.textContent = e.message; msg.className = "form-msg err"; }
  tick();
});

// ------------------------------------------------------------------------------------------ job details
function showJob(id) {
  openJob = id; logOffset = -65536;
  $("#log-text").textContent = "";
  if (!$("#job-dlg").open) $("#job-dlg").showModal();
  refreshJob();
}
async function refreshJob() {
  const id = openJob;
  let j;
  try { j = await api("GET", `/api/jobs/${id}`); } catch (e) { $("#job-title").textContent = e.message; return; }
  if (id !== openJob) return;
  $("#job-title").innerHTML = `#${j.id} ${esc(j.name)} <span class="badge s-${j.state}">${j.state}</span>`;
  $("#job-actions").innerHTML = actionButtons(j);
  const F = [["Note", esc(j.reason) || "–"], ["Command", `<code>${esc(j.cmd)}</code>`], ["Priority", j.priority], ["Stage", `${j.stage}/${j.stages}`],
    ["Expected run", dur(j.expected)], ["Running", dur(j.run)], ["Waiting (ready)", dur(j.wait)], ["Blocked", dur(j.blocked)],
    ["Response", dur(j.rt)], ["Turnaround", dur(j.tat)], ["Holds", esc(res(j.held)) || "–"], ["Waiting for", esc(res(j.request)) || "–"],
    ["Claim", esc(res(j.claim)) || "–"], ["Memory", j.mem_mb ? `limit ${j.mem_mb} MB, peak ${j.peak_mem_mb} MB` : `peak ${j.peak_mem_mb} MB`],
    ["After", j.after.map((d) => "#" + d).join(", ") || "–"], ["Preemptions", j.preemptions],
    ["Failed attempts", `${j.attempts} (retries allowed ${j.retries})`], ["Rollbacks", j.rollbacks],
    ["Exit code", j.exit_code ?? "–"], ["Process id", j.pid ?? "–"]];
  $("#job-fields").innerHTML = F.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("");
  $("#job-stages").innerHTML = j.stages > 1 ? "<h3>Stages</h3><ol>" + j.stages_detail.map((s, i) =>
    `<li class="${i + 1 === j.stage ? "cur" : ""}"><code>${esc(Array.isArray(s.cmd) ? s.cmd.join(" ") : s.cmd)}</code>` +
    (Object.keys(s.acquire).length ? ` <span class="muted">acquire ${esc(res(s.acquire))}</span>` : "") +
    (Object.keys(s.release).length ? ` <span class="muted">release ${esc(res(s.release))}</span>` : "") + "</li>").join("") + "</ol>" : "";
  try {
    const r = await api("GET", `/api/jobs/${id}/log?offset=${logOffset}`);
    if (id !== openJob) return;
    if (logOffset < 0 || ($("#log-text").textContent === "(no output yet)" && r.text)) $("#log-text").textContent = "";
    logOffset = r.offset;
    if (r.text) { $("#log-text").textContent += r.text; $("#log-text").scrollTop = 1e9; }
    if (!$("#log-text").textContent) $("#log-text").textContent = "(no output yet)";
  } catch (e) { /* keep what is shown */ }
}
$("#job-close").addEventListener("click", () => { $("#job-dlg").close(); });
$("#job-dlg").addEventListener("close", () => { openJob = null; });

loadDemos();
loadPresets();
tick();
pollBench();
setInterval(tick, 1000);
window.addEventListener("resize", () => S && renderTimeline());
