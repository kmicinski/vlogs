/* KrisVideos editor UI.
   State lives in P (project JSON from the server); every edit round-trips through the API, which
   rewrites project.yaml (and records undo history). The player plays the timeline live from clip
   proxies with HTML title cards, captions, crossfades, music and narration approximated in the
   browser; when a rendered preview is newer than the project it is used instead.

   Classic scripts sharing one global scope, loaded by index.html in this order (it matters: top-level
   const / let are in their dead zone until their file has run, and code that runs at load may only call
   what an earlier file — or its own — declares). No modules, no build step.
     app.js        this file: state (P, T, the selection ids), helpers, sheet / popover, opening a project
     player.js     the live player (VP), its music and narration (AUD), play / stop / seek
     timeline.js   the timeline: blocks, lanes, the V2 track, playhead, marks, scrubbing, zoom, trim / reorder drags
     selection.js  the selection and what it can do together; the All tracks switch
     calibrate.js  lens correction in the recorder preview, the lens calibration sheet
     inspector.js  undo / redo, the toolbar actions, the inspector panel
     add.js        the + Add menu: music and the music sheet, the clip library, dropped files
     layers.js     pictures over the video (V3), markers, picture-in-picture layout and dragging
     trimmer.js    the trimmer (source viewer)
     sheets.js     render jobs and export; script, settings, projects, rename, new vlog, help
     recorder.js   Make clips: the camera / screen recorder page
     main.js       keyboard shortcuts, boot
     picker.js     the clip picker (a day or a week) and the first pass
     narrate.js    the voice recorder strip */
'use strict';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const fmt = (t, d = 1) => { t = Math.max(0, +t || 0); const m = Math.floor(t / 60); const s = t - m * 60; return `${m}:${s.toFixed(d).padStart(d ? 3 + d : 2, '0')}`; };
const parseTime = v => { const s = String(v ?? '').trim(); if (!s) return 0; const parts = s.split(':').map(Number); if (parts.some(isNaN)) return 0; return parts.length === 2 ? parts[0] * 60 + parts[1] : parts.length === 3 ? parts[0] * 3600 + parts[1] * 60 + parts[2] : parts[0]; };
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const isMac = navigator.platform.includes('Mac');

let P = null, sel = null, selB = null, selVo = null, selSting = null, selImg = null, selMusic = false;
const SELS = new Set();   // every selected id: clips (sN) and sounds on A2 / narration (vN); `sel` / `selVo` are the primary ones
let T = 0, playing = false, job = null, pollTimer = null, lastYaml = '';
const clock = { t0: 0, wall: 0 };
// the voice recorder (narrate.js) steers the live player: noVoice = narration layers stay silent while a take records
// over them, duck = clip sound ducked as if narration played, forceLive = never switch to the rendered preview
const LIVE = { noVoice: false, duck: false, forceLive: false };

// ================================================================== helpers
// how long edits take, in the console: "[kv] POST /api/…/split 63 ms · render 41 ms" (the server's part, then the page's)
const PERF = { last: null };
async function api(method, url, body, raw = false) {
  const opts = { method, headers: {} };
  if (body instanceof FormData) opts.body = body;
  else if (body instanceof Blob) { opts.body = body; opts.headers['Content-Type'] = 'application/octet-stream'; }
  else if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const t0 = performance.now();
  const r = await fetch(url, opts);
  if (method !== 'GET') PERF.last = { what: `${method} ${url.replace(/^\/api\/projects\/[^/]+/, '')}`, server: performance.now() - t0, at: performance.now() };
  if (!r.ok) { let msg = r.statusText; try { const j = await r.json(); msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail); } catch { } const e = new Error(msg); e.status = r.status; throw e; }
  return raw ? r : r.json();
}
// Files. On the Mac the server opens the macOS dialog (/api/pick). When the server is another machine
// (sonic), the browser picks the files and uploads them (/api/uploads), which answers with server paths
// just the same, so every caller of pickPaths gets {paths}. Clip imports upload straight into the project.
let REMOTE = null;
const isRemote = async () => REMOTE ?? (REMOTE = !!(await api('GET', '/api/settings')).remote);
const VIDEO_RE = /\.(mov|mp4|m4v|mkv|webm|avi|mts|hevc)$/i;
const PICK_ACCEPT = { files: 'video/*,.mov,.mp4,.m4v,.mkv,.webm', music: 'audio/*,.mp3,.m4a,.wav,.aif,.aiff,.flac,.ogg', image: 'image/*', images: 'image/*' };
function chooseLocalFiles(kind) {
  return new Promise(resolve => {
    const inp = document.createElement('input'); inp.type = 'file'; inp.style.display = 'none';
    if (PICK_ACCEPT[kind]) inp.accept = PICK_ACCEPT[kind];
    if (kind === 'files' || kind === 'images' || kind === 'folder') inp.multiple = true;
    if (kind === 'folder') inp.webkitdirectory = true;
    document.body.appendChild(inp);
    const done = files => { inp.remove(); resolve(kind === 'folder' ? files.filter(f => VIDEO_RE.test(f.name)) : files); };
    inp.addEventListener('change', () => done([...inp.files]));
    inp.addEventListener('cancel', () => done([]));
    inp.click();
  });
}
async function pickPaths(kind) {
  if (!(await isRemote())) return api('POST', '/api/pick', { kind });
  const files = await chooseLocalFiles(kind);
  if (!files.length) return { paths: [] };
  const fd = new FormData(); for (const f of files) fd.append('files', f, f.name); fd.append('kind', kind);
  toast(`Uploading ${files.length} file(s)…`);
  return api('POST', '/api/uploads', fd);
}
function downloadUrl(url, name) { const a = document.createElement('a'); a.href = url; a.download = name || ''; document.body.appendChild(a); a.click(); a.remove(); }

function toast(msg, err = false) { const t = $('#toast'); t.textContent = msg; t.className = err ? 'err' : ''; t.classList.remove('hidden'); clearTimeout(t._t); t._t = setTimeout(() => t.classList.add('hidden'), err ? 6000 : 2200); }
const lsGet = (k, d) => { try { const v = localStorage.getItem(k); return v == null ? d : v; } catch { return d; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch { } };
const PLAY_D = 'M4 2.5v11l9-5.5z', PAUSE_D = 'M3 2h4v12H3zM9 2h4v12H9z';
async function guard(fn) { try { return await fn(); } catch (e) { toast(e.message, true); console.error(e); } }
function sheet(html, { wide = false, xl = false, page = false } = {}) {
  if ($('#recBox')) leaveMake();          // (another sheet takes the place of the Make clips page)
  $('#sheetBody').innerHTML = html; $('#sheet').classList.remove('hidden'); $('.sheetbox').classList.toggle('wide', wide); $('.sheetbox').classList.toggle('xl', xl);
  $('#sheet').classList.toggle('page', page);
  const f = $('#sheetBody input[type=text], #sheetBody input:not([type=checkbox]):not([type=color]), #sheetBody textarea'); if (f) setTimeout(() => f.focus(), 30);
  $$('[data-close]').forEach(b => b.onclick = closeSheet);
  $('#sheetBody').onkeydown = e => { if (e.key === 'Enter' && e.target.tagName === 'INPUT' && e.target.type !== 'checkbox' && $('#s_ok')) { e.preventDefault(); $('#s_ok').click(); } };
}
const sheetOpen = () => $('#sheetBody').children.length > 0;
let sheetOnClose = null;
function closeSheet() { const f = sheetOnClose; sheetOnClose = null; if (f) { try { f(); } catch { } } if ($('#recBox')) leaveMake(); $('#sheet').classList.add('hidden'); $('#sheet').classList.remove('page'); $('#sheetBody').innerHTML = ''; }
$('#sheet').onclick = e => { if (e.target.id === 'sheet' && !$('#recBox') && !$('#trimBox')) closeSheet(); };
function popover(anchor, items) {
  const el = $('#popover');
  el.innerHTML = items.map((it, i) => it === '-' ? '<div class="sep"></div>' : `<button class="item ${it.sel ? 'sel' : ''}" data-i="${i}" ${it.disabled ? 'disabled' : ''}>${esc(it.label)}${it.k ? `<span class="k">${esc(it.k)}</span>` : ''}</button>`).join('');
  const r = anchor.getBoundingClientRect(); el.classList.remove('hidden');
  el.style.left = `${clamp(r.left, 8, innerWidth - el.offsetWidth - 8)}px`; el.style.top = `${r.bottom + 6}px`;
  $$('.item', el).forEach(b => b.onclick = () => { closePopover(); items[+b.dataset.i].fn(); });
  // close on a mousedown outside the menu (a mousedown inside must not hide it before the click lands)
  if (el._onDown) document.removeEventListener('mousedown', el._onDown);
  el._onDown = e => { if (!el.contains(e.target)) closePopover(); };
  setTimeout(() => document.addEventListener('mousedown', el._onDown), 0);
}
function closePopover() { const el = $('#popover'); el.classList.add('hidden'); if (el._onDown) { document.removeEventListener('mousedown', el._onDown); el._onDown = null; } }
const field = (label, inner) => `<div class="field"><label>${label}</label>${inner}</div>`;
// speed: a log slider from 0.1× to 1000× (1× in the middle, detents at round numbers) plus a typed number
// that takes any positive value. The browser can only *play* up to 16×; faster clips are stepped frame by frame.
const SPEED_MIN = 0.1, SPEED_MAX = 1000, MUTE_ABOVE = 20, PIP_FADE = 0.5;   // PIP_FADE: a video over a clip dissolves out over this when its footage runs out first (render.PIP_FADE)
const speedToSlider = v => Math.round(clamp(Math.log10(Math.max(SPEED_MIN, Math.min(SPEED_MAX, +v || 1))) + 1, 0, 4) * 100);   // 0..400
const sliderToSpeed = x => { const v = Math.pow(10, x / 100 - 1); return v >= 10 ? Math.round(v) : v >= 2 ? Math.round(v * 4) / 4 : Math.round(v * 20) / 20; };
const fmtSpeed = v => { v = +v || 1; return (v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1).replace(/\.0$/, '') : (+v.toFixed(3)).toString()) + '×'; };
// A timelapse's export cost. Each clip has a quick speed (`smooth_speed`: its keyframe gap × the frame rate, 28×
// for iPhone footage): from there up the export reads keyframes only, and at exactly that speed (or twice it)
// every output frame is one keyframe, as smooth as it gets. A timelapse slower than that has every frame of
// its footage decoded for the few that are shown: 'slow' (20× takes about five times as long as 28×).
const SLOW_FROM = 4;
function speedZone(s) {
  const t = s && s.kind === 'clip' && s.smooth_speed, v = (s && s.speed) || 1;
  if (!t || t > 240 || v < SLOW_FROM) return null;
  if (v < t - 0.01) return 'slow';
  const k = v / t; return Math.abs(k - Math.round(k)) < 0.02 ? 'best' : 'quick';
}
const speedHint = s => {
  const z = speedZone(s), t = s.smooth_speed, v = s.speed || 1;
  const snd = v > MUTE_ABOVE ? ` Faster than ${MUTE_ABOVE}×: the sound is dropped.` : '';
  if (z === 'slow') return `<span class="speedwarn">⚠ Slow to export at ${fmtSpeed(v)}: every frame of this footage is decoded for the few that are shown. <button class="link" id="spQuick">Use ${fmtSpeed(t)}</button> — just as smooth, and the export takes less than half as long (the sound is dropped).</span>`;
  if (z === 'best') return `<span class="speedok">✓ ${fmtSpeed(v)} is this clip's quick speed: one keyframe per frame, smooth and quick to export.${snd}</span>`;
  if (z === 'quick') return `<span class="muted" style="font-size:11px">Quick to export. ${fmtSpeed(t)} and ${fmtSpeed(2 * t)} move the most evenly for this footage.${snd}</span>`;
  return `<span class="muted" style="font-size:11px">${v > MUTE_ABOVE ? `Faster than ${MUTE_ABOVE}×: the sound is dropped (timelapse).` : `Drag for the usual speeds, or type any number${t && t <= 240 ? ` — a timelapse exports quickest at ${fmtSpeed(t)} (slower ones, from ${SLOW_FROM}×, decode every frame)` : ' — 60× turns a minute into a second'}.`}</span>`;
};
const speedControl = (id, v) => `<div class="speedctl" id="${id}"><input type="range" class="sp-slider" min="0" max="400" step="1" value="${speedToSlider(v)}"><input type="number" class="sp-num" min="0.01" step="any" value="${+(+v || 1).toFixed(3)}"><span class="muted sp-x">×</span></div>`;
function bindSpeed(id, onCommit) {
  const box = $('#' + id); if (!box) return; const sl = $('.sp-slider', box), num = $('.sp-num', box);
  sl.oninput = () => { num.value = sliderToSpeed(+sl.value); };
  sl.onchange = () => onCommit(sliderToSpeed(+sl.value));
  num.onchange = () => { const v = Math.max(0.01, +num.value || 1); sl.value = speedToSlider(v); onCommit(v); };
  num.onkeydown = e => { if (e.key === 'Enter') num.blur(); };
}
const CORNERS = { tl: 'top left', tr: 'top right', bl: 'bottom left', br: 'bottom right' };
// the Voice select of a clip / narration: auto follows the vlog's audio.polish setting
const micShort = mic => (mic || '').replace(/\s*\(.*\)\s*$/, '');
const polishOptions = (cur, mic = '', good = false) => (good
  ? [['off', `As recorded — ${micShort(mic)} is a good mic`], ['on', 'Cleaned up anyway (forced)']]
  : [['auto', `${P && P.audio && P.audio.polish === false ? 'As recorded' : 'Polished'} (vlog setting)`], ['on', 'Polished'], ['off', 'As recorded']])
  .map(([v, l]) => `<option value="${v}" ${(cur || 'auto') === v ? 'selected' : ''}>${l}</option>`).join('');
// the Channels select of a clip: what `auto` does to this file is spelled out
const channelOptions = s => {
  const auto = s.one_sided ? `Auto: only the ${s.one_sided} channel has sound → copied to both ears` : s.lufs == null && !s.media ? 'Auto' : 'Auto: stereo as recorded';
  return [['auto', auto], ['stereo', 'Stereo as recorded'], ['left', 'Left channel to both ears'], ['right', 'Right channel to both ears'], ['mix', 'Mix both to mono']]
    .map(([v, l]) => `<option value="${v}" ${(s.channel || 'auto') === v ? 'selected' : ''}>${l}</option>`).join('');
};
const gainFactor = s => { if (!P.match_levels || s.lufs == null) return 1; return Math.pow(10, clamp(P.target_lufs - s.lufs, -12, 12) / 20); };

// ================================================================== projects
async function loadProjects(selectName) {
  const list = await api('GET', '/api/projects');
  if (!list.length) { $('#welcome').classList.remove('hidden'); $('#app').classList.add('hidden'); $('#projTitle').textContent = 'KrisVideos'; return; }
  $('#welcome').classList.add('hidden'); $('#app').classList.remove('hidden');
  const name = selectName || new URLSearchParams(location.search).get('project') || localStorage.getItem('kv.project') || list[0].name;
  await openProject(list.some(p => p.name === name) ? name : list[0].name);
}
async function openProject(name) {
  localStorage.setItem('kv.project', name);
  SELS.clear(); sel = selB = selVo = selSting = selImg = null; selMusic = false; T = 0; stop(); TL.zoom = 1; MK.in = MK.out = null;
  VP.reset(); AUD.reset();
  setProject(await api('GET', `/api/projects/${name}`));
  checkRecoverable();
  // a render or export still running for this vlog (the page was reloaded while it ran): show it again
  try {
    const run = (await api('GET', '/api/jobs')).find(j => j.status === 'running' && j.project === name && (j.kind === 'render' || j.kind === 'preview'));
    if (run) watchJob(run, jobDone(run.kind, 0));
  } catch { }
  if (typeof fpReattach === 'function') fpReattach(name);     // a first pass still running (picker.js)
}
const jobDone = (kind, t) => async () => { if (typeof nrJobDone === 'function' && nrJobDone(kind)) return;   // the voice recorder is open: it takes the news without moving the playhead
  await refresh(); if (kind === 'preview') { seek(t, true); toast('Preview ready — the player now shows the real mix'); } else toast('Export complete'); };
// The playhead stays on the frame it shows when an edit changes how long things run (a clip's speed, a trim, a
// card's length): its time is re-derived from the clip under it and where in that clip's footage it was. Only when
// the clips before it are the same ones as before — inserting, removing or moving clips leaves the time alone.
function playheadAnchor() {
  if (!P || !P.timeline.length) return null;
  const L = locate(T); if (!L) return null;
  const s = L.seg, before = [];
  for (const x of P.timeline) { if (x === s) break; before.push(x.id); }
  return { id: s.id, before: before.join(','), off: L.off, src: s.kind === 'clip' ? s.placed.src_in + L.off * (s.speed || 1) : null };
}
function anchoredTime(a) {
  const s = P.timeline.find(x => x.id === a.id); if (!s || !s.placed) return null;
  const before = []; for (const x of P.timeline) { if (x === s) break; before.push(x.id); }
  if (before.join(',') !== a.before) return null;
  const off = a.src != null && s.kind === 'clip' ? (a.src - s.placed.src_in) / (s.speed || 1) : a.off;
  return s.placed.start + clamp(off, 0, Math.max(0, s.placed.duration - 1 / 30));
}
function setProject(p) {
  const t0 = performance.now();
  try { setProjectNow(p); }
  finally {
    const n = PERF.last; PERF.last = null;
    if (n && performance.now() - n.at < 5000) console.info(`[kv] ${n.what} ${n.server.toFixed(0)} ms · render ${(performance.now() - t0).toFixed(0)} ms`);
  }
}
function setProjectNow(p) {
  const anchor = P && p && P.name === p.name ? playheadAnchor() : null;
  P = p;
  for (const id of [...SELS]) if (!P.timeline.some(s => s.id === id) && !(P.voiceovers || []).some(v => v.id === id)) SELS.delete(id);
  if (sel && !P.timeline.some(s => s.id === sel)) sel = null;
  if (selVo && !(P.voiceovers || []).some(v => v.id === selVo)) selVo = null;
  if (selB && !(P.videos || []).some(b => b.id === selB)) selB = null;
  if (selSting && !(P.stings || []).some(m => m.id === selSting)) selSting = null;
  if (selImg && !(P.images || []).some(m => m.id === selImg)) selImg = null;
  $('#projTitle').textContent = P.title || P.name;
  if ($('#recList')) recPaintList();
  const ai = P.ai || {};
  $('#projMeta').textContent = (P.layout ? `${fmt(P.layout.total)} · ${P.layout.width}×${P.layout.height}` : '') + (ai.busy ? ` · AI looking at ${ai.busy} clip${ai.busy > 1 ? 's' : ''}…` : '');
  aiNotices(ai);
  $('#undoBtn').disabled = !P.can_undo; $('#redoBtn').disabled = !P.can_redo;
  lastYaml = P.yaml;
  const at = anchor ? anchoredTime(anchor) : null;
  if (at != null && Math.abs(at - T) > 1e-3) { T = at; if (playing) { clock.t0 = T; clock.wall = performance.now(); } }
  T = clamp(T, 0, total());
  renderTimeline(); renderInspector();
  AUD.projectChanged(); VP.projectChanged();
  paintPairs();
  if (P.final && !P.final.stale) { $('#doneBar').classList.remove('hidden'); $('#doneBar .msg').textContent = `Exported ${P.final.path.split('/').pop()} · ${(P.final.size / 1e6).toFixed(1)} MB`; }
  else $('#doneBar').classList.add('hidden');
}
// A clip that turned out to be a second recording of takes made here (a better camera rolling on its own,
// found by its sound: pairing.py): one bar offers to use its picture for them.
function paintPairs() {
  const bar = $('#pairBar'), pr = (P.pairs || [])[0];
  if (!pr) { bar.classList.add('hidden'); return; }
  bar.classList.remove('hidden');
  $('.msg', bar).textContent = `${pr.name} also recorded ${pr.takes === 1 ? 'a take' : `${pr.takes} takes`} you made here (${fmt(pr.seconds)}${pr.blips ? ', by their sync blip' : ''})`;
  $('#pairUse').onclick = () => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/pair`, { src: pr.src }); setProject(p); toast(`Your picture now comes from ${pr.name}, lined up by its sound; the sound is still your microphone's · ⌘Z undoes`); });
  $('#pairNo').onclick = () => guard(async () => setProject(await api('POST', `/api/projects/${P.name}/pair`, { src: pr.src, dismiss: true })));
}
// The auto-cut runs in the background as clips are analyzed: say what it took out (once per event)
const AI_SEEN = {};
function aiNotices(ai) {
  const log = ai.log || [], last = log.length ? log[log.length - 1].t : 0;
  if (!(P.name in AI_SEEN)) { AI_SEEN[P.name] = last; return; }      // opening a vlog: old news
  const fresh = log.filter(e => e.t > AI_SEEN[P.name]); AI_SEEN[P.name] = Math.max(AI_SEEN[P.name], last);
  if (!fresh.length) return;
  const secs = fresh.reduce((a, e) => a + (e.removed || 0), 0), gone = fresh.filter(e => e.gone).length;
  const names = [...new Set(fresh.map(e => (e.src || '').replace(/^clips\//, '')))];
  toast(`Auto-cut ${fmt(secs, 0)} with nobody in frame${gone ? ` (${gone} clip${gone > 1 ? 's' : ''} had nobody at all)` : ''} from ${names.length > 2 ? names.length + ' clips' : names.join(', ')} · ⌘Z undoes`);
}
async function refresh() { if (P) setProject(await api('GET', `/api/projects/${P.name}`)); }
// The one background poll: a tiny signature of everything the editor draws (the project file, each clip's
// thumbnail / proxy, the AI's queue, renders). The whole project is fetched and redrawn only when it changed,
// and never under a playing timeline. (It used to be refetched and fully redrawn every 2 s for as long as
// any clip was "preparing" — forever, if one clip's proxy could not be made — also during playback.)
let pollBusy = false;
setInterval(async () => {
  if (!P || job || sheetOpen() || playing || pollBusy || document.hidden) return;
  pollBusy = true;
  try {
    const name = P.name, st = await api('GET', `/api/projects/${name}/state`);
    if (P && P.name === name && st.sig !== P.sig) { const p = await api('GET', `/api/projects/${name}`); if (P && P.name === name && !playing && !sheetOpen()) setProject(p); }
  } catch { } finally { pollBusy = false; }
}, 2000);
const seg = () => P && P.timeline.find(s => s.id === sel);
const total = () => (P && P.layout) ? P.layout.total : 0;
function locate(t) {
  if (!P) return null;
  const segs = P.timeline.filter(s => s.placed);
  for (const s of segs) if (t >= s.placed.start && t < s.placed.end) return { seg: s, off: t - s.placed.start };
  const last = segs[segs.length - 1];
  return last && t >= last.placed.end ? { seg: last, off: last.placed.duration } : (segs[0] ? { seg: segs[0], off: 0 } : null);
}
const nextSeg = s => P.timeline[P.timeline.indexOf(s) + 1];
