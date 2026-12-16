'use strict';
/* ToyOS web UI: vanilla JS, no dependencies. Talks to the JSON API in toyos/web/server.py. */
const $ = (s, e = document) => e.querySelector(s);
const NS = 'http://www.w3.org/2000/svg';
const PALETTE = ['#2f6fed', '#12a594', '#f5a524', '#8e4ec6', '#e8590c', '#0b7285', '#c2255c', '#5f3dc4', '#2b8a3e', '#d9480f'];
const TOPIC_ORDER = ['Threads', 'CPU scheduling', 'Synchronization', 'Deadlocks', 'Main memory', 'Virtual memory', 'File systems', 'Disk scheduling', 'I/O systems', 'Protection'];
const STATE_LABEL = { new: 'new', ready: 'ready', running: 'running', waiting: 'waiting', terminated: 'terminated' };
const S = { scenarios: [], name: null, result: null, tab: 'overview', colors: {}, snaps: null, t: 0, timer: null, compare: null };

function el(tag, attrs = {}, ...kids) {
  const svg = tag.startsWith('svg:');
  const n = svg ? document.createElementNS(NS, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k === 'html') n.innerHTML = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return n;
}
const fmt = (v, d = 2) => (v == null ? '-' : (typeof v === 'number' && !Number.isInteger(v) ? v.toFixed(d) : String(v)));
const pct = v => (v == null ? '-' : (v * 100).toFixed(0) + '%');
async function api(path, body) {
  const res = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {});
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}
function colorsFor(pids) { const c = {}; pids.forEach((p, i) => { c[p] = PALETTE[i % PALETTE.length]; }); c.idle = '#c9cfdb'; c.CS = '#e5484d'; return c; }
function card(title, ...kids) { return el('section', { class: 'card' }, title ? el('h3', {}, title) : null, ...kids); }
function table(head, rows, opts = {}) {
  return el('div', { class: opts.scroll ? 'scroll' : '' }, el('table', {},
    el('thead', {}, el('tr', {}, head.map((h, i) => el('th', { class: opts.num && opts.num.includes(i) ? 'num' : '' }, h)))),
    el('tbody', {}, rows.map(r => el('tr', {}, r.map((c, i) => el('td', { class: opts.num && opts.num.includes(i) ? 'num' : '' }, c)))))));
}
function kv(pairs) { return el('div', { class: 'kv' }, pairs.filter(Boolean).map(([k, v]) => el('div', {}, k + ': ', el('b', {}, v)))); }
function legend(items) { return el('div', { class: 'legend' }, items.map(([name, color]) => el('span', {}, el('i', { style: `background:${color}` }), name))); }
function niceStep(range, target = 10) { const raw = Math.max(range / target, 1); const p = Math.pow(10, Math.floor(Math.log10(raw))); return [1, 2, 5, 10].map(m => m * p).find(s => s >= raw); }

/* ------------------------------------------------------------------ charts */
function gantt(segs, end, colors, cursor) {
  const W = 960, H = 74, L = 8, R = 10, sc = (W - L - R) / Math.max(end, 1);
  const g = el('svg:svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', role: 'img', 'aria-label': 'Gantt chart' });
  for (const s of segs) {
    const x = L + s.start * sc, w = (s.end - s.start) * sc;
    g.append(el('svg:rect', { x, y: 12, width: Math.max(w - 0.6, 0.5), height: 34, rx: 2, fill: colors[s.label] || '#888' }, el('svg:title', {}, `${s.label}: ${s.start} to ${s.end}`)));
    if (w > 16) g.append(el('svg:text', { x: x + w / 2, y: 33, 'text-anchor': 'middle', class: 'lab', style: s.label === 'idle' ? 'fill:#3a4256' : '' }, s.label));
  }
  const step = niceStep(end, 14);
  for (let t = 0; t <= end; t += step) {
    g.append(el('svg:line', { x1: L + t * sc, x2: L + t * sc, y1: 46, y2: 51, stroke: '#8a93a6' }));
    g.append(el('svg:text', { x: L + t * sc, y: 63, 'text-anchor': 'middle' }, t));
  }
  if (cursor != null) g.append(el('svg:line', { x1: L + cursor * sc, x2: L + cursor * sc, y1: 4, y2: 52, stroke: '#e5484d', 'stroke-width': 2 }));
  return g;
}
function barChart(items, { title, color = '#2f6fed', best = 'min', width = 700, decimals = 2 } = {}) {
  const row = 24, lw = 130, H = items.length * row + 26, vmax = Math.max(...items.map(i => i[1]), 1e-9);
  const target = (best === 'min' ? Math.min : Math.max)(...items.map(i => i[1]));
  const g = el('svg:svg', { viewBox: `0 0 ${width} ${H}`, width: '100%', style: `max-width:${width}px` });
  g.append(el('svg:text', { x: 0, y: 12, style: 'font-weight:700;fill:var(--ink)' }, title || ''));
  items.forEach(([name, v], i) => {
    const y = 24 + i * row, w = Math.max((width - lw - 60) * v / vmax, 1);
    g.append(el('svg:text', { x: lw - 8, y: y + 13, 'text-anchor': 'end' }, name));
    g.append(el('svg:rect', { x: lw, y, width: w, height: 16, rx: 3, fill: v === target ? '#12a594' : color }));
    g.append(el('svg:text', { x: lw + w + 6, y: y + 13, style: 'font-weight:700' }, v.toFixed(decimals)));
  });
  return g;
}
function lineChart(points, { title, xlabel, ylabel, color = '#2f6fed', width = 900, height = 190, ymax, markers = false }) {
  const L = 46, B = 26, T = 22, R = 12, xs = points.map(p => p[0]), ys = points.map(p => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs, x0 + 1), y1 = ymax || Math.max(...ys, 1);
  const X = x => L + (x - x0) / (x1 - x0) * (width - L - R), Y = y => height - B - y / y1 * (height - B - T);
  const g = el('svg:svg', { viewBox: `0 0 ${width} ${height}`, width: '100%' });
  g.append(el('svg:text', { x: 0, y: 12, style: 'font-weight:700;fill:var(--ink)' }, title || ''));
  const ys_step = niceStep(y1, 4);
  for (let v = 0; v <= y1; v += ys_step) {
    g.append(el('svg:line', { x1: L, x2: width - R, y1: Y(v), y2: Y(v), stroke: 'var(--line)' }));
    g.append(el('svg:text', { x: L - 5, y: Y(v) + 3, 'text-anchor': 'end' }, v));
  }
  const xs_step = niceStep(x1 - x0, 10);
  for (let v = Math.ceil(x0 / xs_step) * xs_step; v <= x1; v += xs_step) g.append(el('svg:text', { x: X(v), y: height - 10, 'text-anchor': 'middle' }, v));
  g.append(el('svg:polyline', { points: points.map(p => `${X(p[0])},${Y(p[1])}`).join(' '), fill: 'none', stroke: color, 'stroke-width': 2 }));
  if (markers) for (const p of points) g.append(el('svg:circle', { cx: X(p[0]), cy: Y(p[1]), r: 3, fill: color }));
  if (xlabel) g.append(el('svg:text', { x: width / 2, y: height - 0, 'text-anchor': 'middle' }, xlabel));
  if (ylabel) g.append(el('svg:text', { x: L, y: 12, 'text-anchor': 'start', dx: 200 }, ylabel));
  return g;
}

/* ------------------------------------------------------------------ process-state replay */
function buildSnaps(r) {
  const pids = r.metrics.rows.map(x => x.pid), end = r.metrics.end_time;
  const cur = Object.fromEntries(pids.map(p => [p, 'new'])), snaps = [], byT = {};
  for (const e of r.events) (byT[e.t] = byT[e.t] || []).push(e);
  const next = { arrive: 'ready', dispatch: 'running', quantum: 'ready', preempt: 'ready', block: 'waiting', wake: 'ready', exit: 'terminated', restart: 'ready' };
  for (let t = 0; t <= end; t++) {
    for (const e of byT[t] || []) if (e.pid && next[e.kind] && e.pid in cur) cur[e.pid] = next[e.kind];
    snaps.push({ ...cur });
  }
  return snaps;
}

/* ------------------------------------------------------------------ tabs */
function overview(r) {
  const m = r.metrics, box = el('div');
  box.append(el('div', { class: 'metrics' }, [['avg waiting', fmt(m.avg_wt)], ['avg turnaround', fmt(m.avg_tat)], ['avg response', fmt(m.avg_rt)],
    ['CPU utilization', pct(m.cpu_utilization)], ['context switches', m.context_switches], ['finished at', 't = ' + m.end_time]].map(([k, v]) => el('div', { class: 'metric' }, el('b', {}, v), el('span', {}, k)))));
  if (r.deadlock) box.append(el('div', { class: 'error' }, `DEADLOCK at t=${r.deadlock.time}: ` + r.deadlock.blocked.map(b => `${b.pid} waits on ${b.on}`).join('; ')));
  const gc = card('Gantt chart', gantt(r.timeline, m.end_time, S.colors), legend(Object.entries(S.colors).filter(([k]) => r.timeline.some(s => s.label === k)).map(([k, c]) => [k === 'CS' ? 'context switch' : k, c])));
  box.append(gc);
  box.append(card('Processes', table(['pid', 'arrival', 'burst', 'priority', 'CT', 'TAT', 'WT', 'RT', ''], m.rows.map(x => [x.pid, x.arrival, x.burst, x.priority, fmt(x.ct), fmt(x.tat), fmt(x.wt), fmt(x.rt), x.killed ? el('span', { class: 'warn' }, 'killed: ' + x.killed) : '']), { num: [1, 2, 3, 4, 5, 6, 7] })));
  return box;
}
function playback(r) {
  const end = r.metrics.end_time, box = el('div'), snaps = S.snaps;
  const slider = el('input', { type: 'range', min: 0, max: Math.max(end - 1, 0), value: S.t, 'aria-label': 'time' });
  const label = el('b', { style: 'min-width:70px' }), body = el('div');
  const draw = () => {
    S.t = +slider.value; label.textContent = 't = ' + S.t;
    body.replaceChildren(
      card('Gantt chart', gantt(r.timeline, end, S.colors, S.t)),
      card(`Process states during tick ${S.t}`, el('div', { class: 'metrics' }, Object.entries(snaps[Math.min(S.t, snaps.length - 1)]).map(([pid, st]) =>
        el('div', { class: 'metric', style: `border-left:5px solid ${S.colors[pid]}` }, el('b', {}, pid), el('span', {}, el('span', { class: 'badge s-' + st }, STATE_LABEL[st])))))),
      card(`Events at t = ${S.t}`, (() => { const ev = r.events.filter(e => e.t === S.t); return ev.length ? table(['kind', 'pid', 'details'], ev.map(e => [e.kind, e.pid || '-', details(e)])) : el('p', { class: 'muted' }, 'nothing happened at this instant'); })()));
  };
  const step = d => { slider.value = Math.max(0, Math.min(+slider.max, +slider.value + d)); draw(); };
  const play = el('button', { onclick: () => { if (S.timer) { clearInterval(S.timer); S.timer = null; play.textContent = 'Play'; } else { play.textContent = 'Pause'; S.timer = setInterval(() => { if (+slider.value >= +slider.max) { clearInterval(S.timer); S.timer = null; play.textContent = 'Play'; } else step(1); }, 140); } } }, 'Play');
  slider.addEventListener('input', draw);
  box.append(el('div', { class: 'play' }, el('button', { onclick: () => step(-1) }, '<'), play, el('button', { onclick: () => step(1) }, '>'), slider, label), body);
  draw();
  return box;
}
function details(e) { const { t, kind, pid, ...rest } = e; return Object.entries(rest).map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`).join('  '); }
function events(r) {
  const kinds = [...new Set(r.events.map(e => e.kind))].sort(), pids = [...new Set(r.events.map(e => e.pid).filter(Boolean))].sort();
  const k = el('select', {}, el('option', { value: '' }, 'all kinds'), kinds.map(x => el('option', { value: x }, x)));
  const p = el('select', {}, el('option', { value: '' }, 'all processes'), pids.map(x => el('option', { value: x }, x)));
  const q = el('input', { type: 'search', placeholder: 'search text...' }), out = el('div');
  const draw = () => {
    const rows = r.events.filter(e => (!k.value || e.kind === k.value) && (!p.value || e.pid === p.value) && (!q.value || details(e).includes(q.value) || e.kind.includes(q.value)));
    out.replaceChildren(el('p', { class: 'muted' }, `${rows.length} of ${r.events.length} events` + (rows.length > 1500 ? ' (showing the first 1500)' : '')),
      table(['t', 'kind', 'pid', 'details'], rows.slice(0, 1500).map(e => [e.t, e.kind, e.pid || '-', details(e)]), { scroll: true, num: [0] }));
  };
  [k, p, q].forEach(x => x.addEventListener('input', draw));
  draw();
  return el('div', {}, el('div', { class: 'filters' }, k, p, q), out);
}

/* ------------------------------------------------------------------ subsystem panels */
function panels(r) {
  const x = r.extras || {}, out = [];
  if (x.sync && (Object.keys(x.sync.variables || {}).length || Object.keys(x.sync.semaphores || {}).length || x.sync.violations.length || x.sync.spin_ticks)) out.push(panelSync(x.sync));
  if (x.deadlock) out.push(panelDeadlock(x.deadlock, r));
  if (x.memory) out.push(panelMemory(x.memory, r));
  if (x.vm) out.push(panelVm(x.vm, r));
  if (x.disk) out.push(panelDisk(x.disk));
  if (x.fs) out.push(panelFs(x.fs));
  return out.length ? out : [card('No subsystem data', el('p', { class: 'muted' }, 'This scenario only uses processes and the CPU scheduler. Try one of the synchronization, deadlock, memory, disk or file-system scenarios.'))];
}
function panelSync(s) {
  return card('Synchronization', kv([['spin ticks wasted', s.spin_ticks], ['violations', s.violations.length]]),
    Object.keys(s.variables).length ? table(['shared variable', 'final value'], Object.entries(s.variables)) : null,
    Object.keys(s.semaphores).length ? table(['semaphore', 'value', 'waiting'], Object.entries(s.semaphores).map(([n, v]) => [n, v.value, v.waiting.join(', ') || '-'])) : null,
    s.violations.length ? el('div', {}, el('h3', { class: 'warn' }, 'Violations'), table(['t', 'what', 'process', 'details'], s.violations.map(v => [v.t, v.what, v.pid, JSON.stringify(Object.fromEntries(Object.entries(v).filter(([k]) => !['t', 'what', 'pid'].includes(k))))]))) : el('p', { class: 'ok' }, 'No mutual-exclusion or limit violations.'));
}
function ragSvg(edges, resources) {
  const procs = [...new Set(edges.map(e => e.kind === 'request' ? e.from : e.to))], res = Object.keys(resources);
  const W = 760, H = 230, pos = {};
  procs.forEach((p, i) => { pos['p' + p] = [W * (i + .5) / procs.length, 50]; });
  res.forEach((q, i) => { pos['r' + q] = [W * (i + .5) / res.length, 180]; });
  const g = el('svg:svg', { viewBox: `0 0 ${W} ${H}`, width: '100%', style: 'max-width:' + W + 'px' });
  g.append(el('svg:defs', {}, ['a', 'b'].map((id, i) => el('svg:marker', { id: 'ah' + id, viewBox: '0 0 10 10', refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: 'auto-start-reverse' }, el('svg:path', { d: 'M0,0 L10,5 L0,10 z', fill: i ? '#12a594' : '#f5a524' })))));
  for (const e of edges) {
    const a = pos[(e.kind === 'request' ? 'p' : 'r') + e.from], b = pos[(e.kind === 'request' ? 'r' : 'p') + e.to];
    const ang = Math.atan2(b[1] - a[1], b[0] - a[0]), s = 20, t = 24;
    const x1 = a[0] + s * Math.cos(ang), y1 = a[1] + s * Math.sin(ang), x2 = b[0] - t * Math.cos(ang), y2 = b[1] - t * Math.sin(ang);
    g.append(el('svg:line', { x1, y1, x2, y2, stroke: e.kind === 'request' ? '#f5a524' : '#12a594', 'stroke-width': 2, 'stroke-dasharray': e.kind === 'request' ? '6 4' : null, 'marker-end': `url(#ah${e.kind === 'request' ? 'a' : 'b'})` }));
    if (e.n > 1) g.append(el('svg:text', { x: (x1 + x2) / 2 + 6, y: (y1 + y2) / 2, style: 'font-weight:700' }, 'x' + e.n));
  }
  procs.forEach(p => { const [x, y] = pos['p' + p]; g.append(el('svg:circle', { cx: x, cy: y, r: 19, fill: S.colors[p] || '#2f6fed' }), el('svg:text', { x, y: y + 4, 'text-anchor': 'middle', class: 'lab' }, p)); });
  res.forEach(q => { const [x, y] = pos['r' + q]; g.append(el('svg:rect', { x: x - 24, y: y - 18, width: 48, height: 36, rx: 4, fill: 'var(--card)', stroke: '#5b6475', 'stroke-width': 1.5 }), el('svg:text', { x, y: y - 4, 'text-anchor': 'middle', style: 'font-weight:700;fill:var(--ink)' }, q), el('svg:text', { x, y: y + 11, 'text-anchor': 'middle' }, '●'.repeat(Math.min(resources[q], 8))));});
  return g;
}
function panelDeadlock(d, r) {
  const dead = r.deadlock;
  return card('Deadlocks',
    kv([['mode', d.mode], ['banker denials', d.banker_denials], ['killed', d.killed.join(', ') || 'none'], ['rollbacks', Object.entries(d.rollbacks).map(([k, v]) => k + ' x' + v).join(', ') || 'none'], ['free units', Object.entries(d.available).map(([k, v]) => `${k}=${v}/${d.resources[k]}`).join('  ')]]),
    d.rag.length ? el('div', {}, el('h3', {}, dead ? 'Resource-allocation graph at the deadlock' : 'Resource-allocation graph at the end'), ragSvg(d.rag, d.resources), legend([['request (waiting for)', '#f5a524'], ['assignment (held by)', '#12a594']]), d.wait_for_cycle ? el('p', {}, 'wait-for cycle: ', el('b', {}, d.wait_for_cycle.join(' → '))) : null) : el('p', { class: 'ok' }, 'No process is blocked on a resource at the end of the run.'),
    d.detections.length ? el('div', {}, el('h3', {}, 'Detections'), table(['t', 'deadlocked processes', 'cycle'], d.detections.map(x => [x.t, x.processes.join(', '), (x.cycle || []).join(' → ')]))) : null,
    d.recoveries.length ? el('div', {}, el('h3', {}, 'Recovery actions'), table(['t', 'action', 'victim', 'resources freed'], d.recoveries.map(x => [x.t, x.action, x.victim, JSON.stringify(x.freed)]))) : null);
}
function memBlocksAt(events, t) {
  let blocks = [];
  for (const e of events) {
    if (e.t > t) break;
    if (e.kind !== 'mem') continue;
    if (e.op === 'alloc' && 'start' in e) blocks.push({ pid: e.pid, key: e.seg ? `('${e.pid}', '${e.seg}')` : e.pid, label: e.seg ? e.pid + '/' + e.seg : e.pid, start: e.start, size: e.bytes });
    else if (e.op === 'free') blocks = blocks.filter(b => !(b.key === e.pid || b.key.startsWith(`('${e.pid}'`)));
    else if (e.op === 'compact') for (const [k, , n] of e.moves) { const b = blocks.find(x => x.key === k); if (b) b.start = n; }
  }
  return blocks.sort((a, b) => a.start - b.start);
}
function memBar(blocks, size) {
  const W = 960, sc = (W - 16) / size, g = el('svg:svg', { viewBox: `0 0 ${W} 70`, width: '100%' });
  g.append(el('svg:rect', { x: 8, y: 8, width: W - 16, height: 40, fill: 'none', stroke: '#8a93a6', 'stroke-dasharray': '3 3' }));
  for (const b of blocks) {
    g.append(el('svg:rect', { x: 8 + b.start * sc, y: 8, width: Math.max(b.size * sc - 1, 1), height: 40, fill: S.colors[b.pid] || '#2f6fed' }, el('svg:title', {}, `${b.label}: ${b.size} bytes at ${b.start}`)));
    if (b.size * sc > 36) g.append(el('svg:text', { x: 8 + (b.start + b.size / 2) * sc, y: 32, 'text-anchor': 'middle', class: 'lab' }, b.label));
  }
  for (const f of [0, .25, .5, .75, 1]) g.append(el('svg:text', { x: 8 + f * size * sc, y: 64, 'text-anchor': f === 1 ? 'end' : f === 0 ? 'start' : 'middle' }, Math.round(f * size)));
  return g;
}
function framesGrid(frames, n) {
  return el('div', { style: 'display:grid;grid-template-columns:repeat(auto-fill,minmax(78px,1fr));gap:6px' }, Array.from({ length: n }, (_, i) => {
    const f = frames[i];
    return el('div', { style: `border:1px solid var(--line);border-radius:7px;padding:5px 7px;font-size:12px;background:${f ? S.colors[f.pid] : 'transparent'};color:${f ? '#fff' : 'var(--muted)'}` }, el('div', { style: 'opacity:.8;font-size:10.5px' }, 'frame ' + i), f ? `${f.pid}:p${f.page}` : 'free');
  }));
}
function panelMemory(m, r) {
  const box = card('Main memory - ' + m.mode), end = r.metrics.end_time, view = el('div');
  const slider = el('input', { type: 'range', min: 0, max: end, value: Math.min(S.memT ?? Math.floor(end / 2), end) }), lab = el('b');
  const draw = () => {
    const t = +slider.value; lab.textContent = 't = ' + t; S.memT = t;
    if (m.mode === 'paging') {
      const fr = {}; for (const e of r.events) { if (e.t > t) break; if (e.kind === 'mem' && e.op === 'alloc') e.frames.forEach((f, i) => { fr[f] = { pid: e.pid, page: (Object.values(fr).filter(x => x.pid === e.pid).length) }; }); if (e.kind === 'mem' && e.op === 'free') for (const k of Object.keys(fr)) if (fr[k].pid === e.pid) delete fr[k]; }
      view.replaceChildren(framesGrid(fr, m.frames));
    } else view.replaceChildren(memBar(memBlocksAt(r.events, t), m.size));
  };
  slider.addEventListener('input', draw);
  const stats = m.mode === 'paging'
    ? kv([['page size', m.page_size + ' B'], ['frames used (peak)', m.peak.used + '/' + m.frames], ['internal fragmentation (peak)', m.peak.internal_fragmentation_bytes + ' B'], ['page table', m.table], ['TLB hit ratio', m.tlb.size ? pct(m.tlb.hit_ratio) + ` (${m.tlb.hits}/${m.tlb.misses})` : 'no TLB'], ['TLB flushes', m.tlb.flushes], ['measured EAT', m.measured_eat_ns + ' ns'], ['faults (protection)', m.faults]])
    : kv([['fit', m.fit], ['peak external fragmentation', pct(m.peak.external_fragmentation)], ['mallocs that waited', m.malloc_blocks], ['compactions', `${m.compactions} (${m.compaction_bytes} bytes copied)`], ['peak use', m.peak.used + '/' + m.size + ' B']]);
  box.append(stats, el('div', { class: 'play' }, 'replay:', slider, lab), view);
  if (m.mode === 'paging' && Object.keys(m.table_bytes).length === 0) box.append(el('p', { class: 'muted' }, 'All memory was released when the processes exited; drag the slider to see it fill and empty.'));
  draw();
  return box;
}
function panelVm(v, r) {
  const box = card('Virtual memory'), end = r.metrics.end_time, view = el('div');
  box.append(kv([['replacement', v.replacement + ' (' + v.scope + ')'], ['frames', v.frames], ['accesses', v.accesses], ['page faults', `${v.faults} (${pct(v.fault_rate)})`], ['evictions / write-backs', `${v.evictions} / ${v.writebacks}`], ['effective access time', Math.round(v.effective_access_ns).toLocaleString() + ' ns']]));
  box.append(table(['process', 'accesses', 'faults', 'fault rate', 'frame quota', 'working set (max / mean)'], Object.entries(v.per_process).map(([p, d]) => [p, d.accesses, d.faults, pct(d.fault_rate), v.quota[p] ?? 'shared', v.working_set[p] ? `${v.working_set[p].max} / ${v.working_set[p].mean}` : '-']), { num: [1, 2] }));
  const acc = r.events.filter(e => e.kind === 'vm' && e.op === 'access');
  if (acc.length) {
    const W = 960, rowsH = 22, pids = [...new Set(acc.map(e => e.pid))], H = pids.length * rowsH + 30, g = el('svg:svg', { viewBox: `0 0 ${W} ${H}`, width: '100%' });
    pids.forEach((p, i) => { g.append(el('svg:text', { x: 0, y: 16 + i * rowsH + 4 }, p)); });
    acc.forEach(e => { const i = pids.indexOf(e.pid); g.append(el('svg:rect', { x: 60 + e.t / Math.max(end, 1) * (W - 70), y: 8 + i * rowsH, width: Math.max((W - 70) / Math.max(end, 1) * 0.9, 1.6), height: 14, fill: e.fault ? '#e5484d' : '#12a594' }, el('svg:title', {}, `t=${e.t} ${e.pid} page ${e.page}${e.fault ? ' FAULT' : ''}`))); });
    box.append(el('h3', {}, 'Accesses over time'), g, legend([['hit', '#12a594'], ['page fault', '#e5484d']]));
  }
  const slider = el('input', { type: 'range', min: 0, max: end, value: Math.floor(end / 3) }), lab = el('b');
  const draw = () => {
    const t = +slider.value; lab.textContent = 't = ' + t; const fr = {};
    for (const e of r.events) { if (e.t > t) break; if (e.kind !== 'vm') continue; if (e.op === 'access' && e.fault) fr[e.frame] = { pid: e.pid, page: e.page }; if (e.op === 'free') for (const k of Object.keys(fr)) if (fr[k].pid === e.pid) delete fr[k]; }
    view.replaceChildren(framesGrid(fr, v.frames));
  };
  slider.addEventListener('input', draw); draw();
  box.append(el('h3', {}, 'Physical frames over time'), el('div', { class: 'play' }, 'replay:', slider, lab), view);
  return box;
}
function panelDisk(d) {
  const pts = d.trace.map(([t, c]) => [t, c]), cyl = d.cylinders;
  return card('Disk - ' + d.policy.toUpperCase(), kv([['requests served', d.requests], ['total head movement', d.head_movement + ' cylinders'], ['mean / max wait', `${d.mean_wait} / ${d.max_wait} ticks`]]),
    pts.length > 1 ? lineChart(pts, { title: 'Head position over time', xlabel: 'time (ticks)', ymax: cyl, markers: true }) : null,
    el('h3', {}, 'Service order'), table(['#', 'cylinder', 'process', 'started', 'done', 'waited', 'arm moved'], d.served.slice(0, 120).map((s, i) => [i + 1, s.cyl, s.pid, s.t_start, s.t_done, s.wait, s.moved]), { scroll: true, num: [0, 1, 3, 4, 5, 6] }));
}
function panelFs(f) {
  return card('File system - ' + f.method, kv([['files', f.files], ['free blocks', `${f.free_blocks}/${f.blocks}`], ['largest free run', f.largest_free_run], ['disk accesses', `${f.disk_accesses} (${f.reads} reads, ${f.writes} writes)`], ['cache hit ratio', f.cache_blocks ? pct(f.cache_hit_ratio) : 'no cache'], ['permission denials', f.denied]]),
    f.tree.length ? table(['path', 'kind', 'bytes', 'blocks', 'links', 'owner', 'mode'], f.tree.map(t => [t.path + t.tag, t.kind, t.size, t.blocks, t.nlink, t.owner, t.mode]), { num: [2, 3, 4] }) : null,
    f.errors.length ? el('div', {}, el('h3', { class: 'warn' }, 'Errors'), table(['t', 'process', 'operation', 'error'], f.errors.map(e => [e.t, e.pid, e.op, e.error]))) : null,
    el('p', { class: f.fsck.length ? 'warn' : 'ok' }, f.fsck.length ? 'fsck: ' + f.fsck.join('; ') : 'fsck: file system is consistent'));
}

/* ------------------------------------------------------------------ compare + json tabs */
const DEFAULT_SCHEDS = ['fcfs', 'sjf', 'srtf', 'priority', 'rr:quantum=2', 'rr:quantum=4', 'mlfq:quanta=4/8'];
function compare() {
  const box = el('div'), out = el('div');
  const checks = DEFAULT_SCHEDS.map(s => el('label', { style: 'margin-right:14px' }, el('input', { type: 'checkbox', value: s, checked: true }), ' ' + s));
  const go = el('button', { class: 'primary', onclick: async () => {
    const specs = checks.map(l => l.firstChild).filter(i => i.checked).map(i => i.value);
    out.replaceChildren(el('p', { class: 'muted' }, 'running...'));
    try {
      const { rows } = await api('/api/compare', { scenario: JSON.parse($('#json').value), schedulers: specs });
      out.replaceChildren(table(['scheduler', 'avg WT', 'avg TAT', 'avg RT', 'CPU', 'switches', 'end'], rows.map(r => [r.scheduler, fmt(r.avg_wt), fmt(r.avg_tat), fmt(r.avg_rt), pct(r.cpu_utilization), r.context_switches, r.end_time]), { num: [1, 2, 3, 4, 5, 6] }),
        el('div', { style: 'margin-top:14px' }, barChart(rows.map(r => [r.scheduler, r.avg_wt ?? 0]), { title: 'Average waiting time (lower is better)' }), barChart(rows.map(r => [r.scheduler, r.avg_rt ?? 0]), { title: 'Average response time (lower is better)', color: '#8e4ec6' })));
    } catch (e) { out.replaceChildren(el('div', { class: 'error' }, e.message)); }
  } }, 'Compare');
  box.append(card('Compare CPU schedulers on this scenario', el('p', { class: 'muted' }, 'Runs the same processes under each scheduler (uses the JSON in the editor).'), el('div', { style: 'margin:8px 0' }, checks), go), out);
  return box;
}
function jsonTab(r) {
  const text = JSON.stringify(r, null, 2);
  return card('Full result (what the API returned)', el('button', { onclick: () => navigator.clipboard && navigator.clipboard.writeText(text) }, 'Copy JSON'), el('pre', {}, text.length > 200000 ? text.slice(0, 200000) + '\n... (truncated)' : text));
}

/* ------------------------------------------------------------------ app shell */
const TABS = [['overview', 'Overview'], ['playback', 'Playback'], ['events', 'Events'], ['details', 'Subsystems'], ['compare', 'Compare'], ['json', 'JSON']];
function showTabs() {
  const tabs = $('#tabs');
  tabs.replaceChildren(...TABS.map(([id, name]) => el('button', { class: 'tab' + (S.tab === id ? ' on' : ''), onclick: () => { S.tab = id; showTabs(); }, role: 'tab' }, name)));
  if (S.timer) { clearInterval(S.timer); S.timer = null; }
  const r = S.result, p = $('#panel');
  if (!r) return;
  const view = { overview: () => overview(r), playback: () => playback(r), events: () => events(r), details: () => el('div', {}, panels(r)), compare, json: () => jsonTab(r) }[S.tab]();
  p.replaceChildren(view);
}
function setError(msg) { const e = $('#error'); e.hidden = !msg; e.textContent = msg || ''; }
async function runIt() {
  setError('');
  let scn;
  try { scn = JSON.parse($('#json').value); } catch (e) { return setError('The scenario JSON is not valid: ' + e.message); }
  const btn = $('#run'); btn.disabled = true; btn.textContent = 'Running...';
  try {
    const r = await api('/api/run', { scenario: scn, scheduler: $('#scheduler').value.trim() || null });
    S.result = r; S.colors = colorsFor(r.metrics.rows.map(x => x.pid)); S.snaps = buildSnaps(r); S.t = S.initT ?? 0; S.memT = S.initMemT;
    $('#results').hidden = false; showTabs();
    $('#status').textContent = `ran "${scn.name || S.name}" with ${r.scheduler.name}` + (r.deadlock ? ' - DEADLOCK' : '');
  } catch (e) { setError(e.message); } finally { btn.disabled = false; btn.textContent = 'Run'; }
}
async function pick(name, autorun) {
  S.name = name; S.result = null; $('#results').hidden = true; setError('');
  const scn = await api('/api/scenario/' + name);
  $('#title').textContent = scn.name || name; $('#desc').textContent = scn.description || '';
  $('#json').value = JSON.stringify(scn, null, 2); $('#run').disabled = false; $('#scheduler').value = '';
  document.querySelectorAll('.item').forEach(b => b.classList.toggle('on', b.dataset.name === name));
  if (autorun) await runIt();
}
function renderList(filter = '') {
  const nav = $('#scenarios'), q = filter.toLowerCase(), groups = {};
  for (const s of S.scenarios) if (!q || (s.title + s.name + s.description).toLowerCase().includes(q)) (groups[s.topic] = groups[s.topic] || []).push(s);
  const rank = t => { const i = TOPIC_ORDER.indexOf(t); return i < 0 ? TOPIC_ORDER.length : i; };
  nav.replaceChildren(...Object.keys(groups).sort((a, b) => rank(a) - rank(b)).map(ch => el('div', { class: 'group' }, el('h4', {}, ch), groups[ch].map(s => el('button', { class: 'item' + (s.name === S.name ? ' on' : ''), 'data-name': s.name, onclick: () => pick(s.name), title: s.description }, s.name, el('small', {}, s.title))))));
}
async function init() {
  try {
    S.scenarios = await api('/api/scenarios'); renderList();
    const reg = await api('/api/registry');
    $('#schedulers').append(...reg.scheduler.flatMap(n => n === 'rr' ? ['rr:quantum=2', 'rr:quantum=4'] : n === 'mlfq' ? ['mlfq:quanta=4/8'] : n === 'priority' ? ['priority', 'priority:preemptive=true'] : [n]).map(v => el('option', { value: v })));
  } catch (e) { return setError('Could not load scenarios: ' + e.message); }
  $('#search').addEventListener('input', e => renderList(e.target.value));
  $('#run').addEventListener('click', runIt);
  const h = new URLSearchParams(location.hash.slice(1));
  if (h.get('theme')) document.documentElement.dataset.theme = h.get('theme');
  if (h.get('focus')) document.body.classList.add('focus');
  if (h.get('t')) S.initT = +h.get('t');
  if (h.get('mt')) S.initMemT = +h.get('mt');
  $('#themeBtn').addEventListener('click', () => { const d = document.documentElement, cur = d.dataset.theme; d.dataset.theme = cur === 'dark' ? 'light' : 'dark'; });
  if (h.get('tab')) S.tab = h.get('tab');
  const name = h.get('run') || h.get('open');
  if (name) {
    await pick(name, !!h.get('run'));
    if (h.get('go')) { const b = $('#panel .primary'); if (b) b.click(); }
  }
}
init();
