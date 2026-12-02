/* KrisVideos editor UI.
   State lives in P (project JSON from the server); every edit round-trips through the API, which
   rewrites project.yaml (and records undo history). The player plays the timeline live from clip
   proxies with HTML title cards, captions, crossfades, music and narration approximated in the
   browser; when a rendered preview is newer than the project it is used instead. */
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
async function api(method, url, body, raw = false) {
  const opts = { method, headers: {} };
  if (body instanceof FormData) opts.body = body;
  else if (body instanceof Blob) { opts.body = body; opts.headers['Content-Type'] = 'application/octet-stream'; }
  else if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
  const r = await fetch(url, opts);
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
  $('.msg', bar).textContent = `${pr.name} also recorded ${pr.takes === 1 ? 'a take' : `${pr.takes} takes`} you made here (${fmt(pr.seconds)})`;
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

// ================================================================== audio layers (music + narration) for live mode
const AUD = (() => {
  let music = null, vos = [], stings = [];
  function reset() { if (music) { music.pause(); music.remove(); music = null; } vos.forEach(v => { v.el.pause(); v.el.remove(); }); vos = []; stings.forEach(x => { x.el.pause(); x.el.remove(); }); stings = []; }
  function projectChanged() {
    reset();
    if (P.music && P.music.file) { music = document.createElement('audio'); music.src = `/api/projects/${P.name}/music`; music.loop = true; music.preload = 'auto'; document.body.appendChild(music); }
    for (const v of P.voiceovers || []) { if (!v.url) continue; const el = document.createElement('audio'); el.src = v.url; el.preload = 'auto'; document.body.appendChild(el); vos.push({ v, el }); }
    for (const m of P.stings || []) { if (!m.url || m.at == null) continue; const el = document.createElement('audio'); el.src = m.url; el.preload = 'auto'; el.loop = !!m.loop; document.body.appendChild(el); stings.push({ m, el }); }
  }
  // fade envelope of a sting at timeline time t (0..1)
  function stingEnv(m, t) {
    const len = m.end - m.at, off = t - m.at; if (off < 0 || off >= len) return 0;
    const fi = Math.min(m.fade_in || 0, len / 2), fo = Math.min(m.fade_out || 0, len / 2);
    let g = 1; if (fi > 0 && off < fi) g = off / fi; if (fo > 0 && off > len - fo) g = Math.min(g, (len - off) / fo); return clamp(g, 0, 1);
  }
  // returns duck factors for the current clip: {clip, music}
  function sync(t, play) {
    let voActive = false, anyVoDuck = false;
    for (const { v, el } of vos) {
      const spd = v.speed || 1;      // narration or a clip's sound unlinked from its picture: the part of its file from `in`, at its speed
      const active = t >= v.at && t < v.at + (v.duration || 0) && spd <= 16 && !(LIVE.noVoice && v.kind !== 'clip');
      if (active) { voActive = true; if (v.duck_clips) anyVoDuck = true; }
      const want = (v.in || 0) + (t - v.at) * spd;
      if (play && active) {
        VP.route(el, v.channel_effective, v.polished ? { pregain: v.pregain } : null); try { el.playbackRate = clamp(spd, 0.0625, 16); } catch { }
        el.volume = clamp(v.volume * gainFactor(v), 0, 1);
        if (el.paused || Math.abs(el.currentTime - want) > 0.35 * Math.max(1, spd)) { try { el.currentTime = Math.max(0, want); } catch { } el.play().catch(() => { }); }
      }
      else if (!el.paused) el.pause();
    }
    const L = locate(t); const speech = L && L.seg.kind === 'clip' && !L.seg.mute && L.seg.media && L.seg.media.has_audio;
    let stingActive = false;
    for (const { m, el } of stings) {
      const env = stingEnv(m, t), active = env > 0;
      if (active) stingActive = true;
      let want = (m.start || 0) + (t - m.at); if (m.loop && el.duration) want = want % el.duration;
      const duck = (m.duck !== false && (speech || voActive)) ? 0.35 : 1;
      if (play && active) { el.volume = clamp(m.volume * env * duck, 0, 1); if (el.paused || Math.abs(el.currentTime - want) > 0.35) { try { el.currentTime = Math.max(0, want); } catch { } el.play().catch(() => { }); } }
      else if (!el.paused) el.pause();
    }
    if (music) {
      const duck = (P.music.duck && (speech || voActive || stingActive)) ? 0.35 : 1;
      music.volume = clamp(P.music.volume * duck, 0, 1);
      if (play) { const want = (t + (P.music.start || 0)); if (music.paused || (music.duration && Math.abs(((music.currentTime - want) % music.duration)) > 0.5)) { try { music.currentTime = music.duration ? want % music.duration : want; } catch { } music.play().catch(() => { }); } }
      else if (!music.paused) music.pause();
    }
    return { clip: anyVoDuck || LIVE.duck ? 0.35 : 1 };
  }
  function pause() { if (music) music.pause(); vos.forEach(x => x.el.pause()); stings.forEach(x => x.el.pause()); }
  return { reset, projectChanged, sync, pause };
})();

// ================================================================== virtual player
const VP = (() => {
  const videos = [$('#vA'), $('#vB')], cards = [$('#cardA'), $('#cardB')];
  cards.forEach(c => c.classList.add('tcard'));
  const owner = new Map();   // element -> segment id it currently shows
  let rendered = false;
  const useRendered = () => !LIVE.forceLive && !!(P && P.preview && !P.preview.stale);
  const setSrc = (v, url) => { if (v.dataset.url !== url) { v.dataset.url = url; v.src = url; v.load(); } };
  // channel routing for one-sided takes (a mic on the right channel only): the element plays through Web
  // Audio and the chosen channel is copied to both ears, like render.py's pan filter. An element is hooked
  // the first time a clip needs it and keeps playing through the context from then on.
  const MIX = { stereo: [[1, 0], [0, 1]], left: [[1, 0], [1, 0]], right: [[0, 1], [0, 1]], mix: [[.5, .5], [.5, .5]] };   // [ear][source channel]
  // Voice polish, approximated live: the pre-gain and the EQ of media.voice_chain (highpass 90 Hz, -2.5 dB
  // at 250 Hz, +2 dB at 3 kHz, +1.5 dB above 9 kHz); the denoiser, de-esser and compressor only exist in
  // the render, and the level comes from the loudness measured after the real chain (s.lufs).
  const EQ = [['highpass', 90, 0.7, 0], ['peaking', 250, 1.2, -2.5], ['peaking', 3000, 1.4, 2], ['highshelf', 9000, 0.7, 1.5]];
  let actx = null; const routes = new Map();
  // ---- live lens correction. A clip whose camera has a `lenses` entry (segment.lens_effective) is drawn
  // through a WebGL twin of its <video>: a canvas laid over the element that samples each frame with ffmpeg's
  // lenscorrection model (same k1/k2, r² = 4(dx²+dy²)/(w²+h²) from the centre), so the player shows what the
  // export will. The <video> keeps playing underneath with visibility: hidden; fades still work because the
  // canvas copies the element's opacity every frame. `lensOverride` lets the inspector's sliders preview live.
  const LENS_VS = 'attribute vec2 p; varying vec2 uv; void main(){ uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }';
  const LENS_FS = `precision highp float; varying vec2 uv; uniform sampler2D tex; uniform vec2 box; uniform vec4 content; uniform vec2 vsize; uniform float k1; uniform float k2; uniform float mirror;
    void main(){
      vec2 bp = vec2(mirror > 0.5 ? 1.0 - uv.x : uv.x, 1.0 - uv.y) * box;
      vec2 vp = (bp - content.xy) / content.zw * vsize;
      if (vp.x < 0.0 || vp.y < 0.0 || vp.x > vsize.x || vp.y > vsize.y) { gl_FragColor = vec4(0.0); return; }
      vec2 c = vsize * 0.5; vec2 off = vp - c;
      float r2 = 4.0 * dot(off, off) / dot(vsize, vsize);
      float m = 1.0 + k1 * r2 + k2 * r2 * r2;
      vec2 sp = c + off * m;
      if (sp.x < 0.0 || sp.y < 0.0 || sp.x > vsize.x || sp.y > vsize.y) { gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0); return; }
      gl_FragColor = texture2D(tex, sp / vsize);
    }`;
  const twins = new Map(); let lensRaf = 0; const lensOverrides = new Map();
  function lensTwin(video) {
    let st = twins.get(video); if (st) return st;
    const cv = document.createElement('canvas'); cv.className = 'lensgl hidden'; video.insertAdjacentElement('afterend', cv);
    const gl = cv.getContext('webgl', { premultipliedAlpha: false, alpha: true, antialias: false, preserveDrawingBuffer: true });
    if (!gl) { st = { cv, gl: null, k: null }; twins.set(video, st); return st; }
    const sh = (type, src) => { const h = gl.createShader(type); gl.shaderSource(h, src); gl.compileShader(h); if (!gl.getShaderParameter(h, gl.COMPILE_STATUS)) console.error(gl.getShaderInfoLog(h)); return h; };
    const prog = gl.createProgram(); gl.attachShader(prog, sh(gl.VERTEX_SHADER, LENS_VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, LENS_FS)); gl.linkProgram(prog); gl.useProgram(prog);
    const buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, 'p'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    const u = {}; for (const n of ['box', 'content', 'vsize', 'k1', 'k2', 'mirror']) u[n] = gl.getUniformLocation(prog, n);
    st = { cv, gl, u, k: null, fit: 'contain', dirty: true, lastT: -1 };
    for (const ev of ['seeked', 'loadeddata', 'resize']) video.addEventListener(ev, () => { st.dirty = true; });
    twins.set(video, st);
    return st;
  }
  function lensDraw(video, st) {
    const { cv, gl } = st;
    const hidden = video.classList.contains('hidden') || !st.k;
    cv.classList.toggle('hidden', hidden);
    if (hidden) return;
    const cs = getComputedStyle(video);
    if (cs.position === 'absolute') {
      cv.style.left = video.style.left; cv.style.top = video.style.top; cv.style.width = video.style.width; cv.style.height = video.style.height;
      cv.style.right = video.style.right; cv.style.bottom = video.style.bottom; cv.style.transform = video.style.transform.replace(/\s*scaleX\(-1\)/, '');
    } else {   // a video in normal flow (the recorder's preview): the twin covers its box inside the same parent
      const par = video.parentElement; if (par && getComputedStyle(par).position === 'static') par.style.position = 'relative';
      cv.style.position = 'absolute'; cv.style.left = `${video.offsetLeft}px`; cv.style.top = `${video.offsetTop}px`; cv.style.width = `${video.offsetWidth}px`; cv.style.height = `${video.offsetHeight}px`;
      cv.style.right = cv.style.bottom = 'auto'; cv.style.transform = ''; cv.style.borderRadius = cs.borderRadius;
    }
    cv.style.opacity = cs.opacity; cv.style.zIndex = cs.zIndex === 'auto' ? '' : cs.zIndex;
    const mt = cs.transform, mirrored = mt && mt !== 'none' && parseFloat(mt.slice(mt.indexOf('(') + 1)) < 0;
    if (video.readyState < 2 || !video.videoWidth) return;
    const moving = !video.paused && !video.ended;
    if (!moving && !st.dirty && video.currentTime === st.lastT) return;
    st.dirty = false; st.lastT = video.currentTime;
    const r = cv.getBoundingClientRect(); if (!r.width || !r.height) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1), W = Math.min(1920, Math.round(r.width * dpr)), H = Math.round(W * r.height / r.width);
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    gl.viewport(0, 0, W, H);
    const vw = video.videoWidth, vh = video.videoHeight, sc = (st.fit === 'cover' ? Math.max : Math.min)(r.width / vw, r.height / vh);
    const cw = vw * sc, ch = vh * sc;
    gl.uniform2f(st.u.box, r.width, r.height); gl.uniform4f(st.u.content, (r.width - cw) / 2, (r.height - ch) / 2, cw, ch); gl.uniform2f(st.u.vsize, vw, vh);
    gl.uniform1f(st.u.k1, st.k.k1 || 0); gl.uniform1f(st.u.k2, st.k.k2 || 0); gl.uniform1f(st.u.mirror, mirrored ? 1 : 0);
    try { gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video); } catch { return; }
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }
  function lensLoop() {
    lensRaf = 0; let any = false;
    for (const [video, st] of twins) {
      if (!video.isConnected) { st.cv.remove(); twins.delete(video); continue; }   // a sheet's video that went away with it
      if (!st.gl) continue; if (st.k) any = true; lensDraw(video, st);
    }
    if (any) lensRaf = requestAnimationFrame(lensLoop);
  }
  // show `video` corrected with k ({k1, k2}) or plainly (null); `fit` is its object-fit
  function lensApply(video, k, fit = 'contain') {
    const on = !!(k && (Math.abs(k.k1 || 0) > 1e-6 || Math.abs(k.k2 || 0) > 1e-6));
    if (!on && !twins.has(video)) return;
    const st = lensTwin(video);
    if (!st.gl) return;
    st.k = on ? k : null; st.fit = fit; st.dirty = true;
    video.style.visibility = on ? 'hidden' : '';
    if (!on) st.cv.classList.add('hidden');
    else if (!lensRaf) lensRaf = requestAnimationFrame(lensLoop);
  }
  const lensFor = s => lensOverrides.has(s.id) ? lensOverrides.get(s.id) : s.lens_effective;
  function lensOverride(segId, k) { if (k) lensOverrides.set(segId, k); else lensOverrides.delete(segId); for (const st of twins.values()) st.dirty = true; sync(T, true); }
  function route(el, mode, fx) {
    mode = MIX[mode] ? mode : 'stereo';
    const pre = fx ? Math.pow(10, (fx.pregain || 0) / 20) : 1;
    let r = routes.get(el);
    if (!r) {
      if (mode === 'stereo' && !fx) return;
      try {
        actx = actx || new AudioContext();
        const src = actx.createMediaElementSource(el), sp = actx.createChannelSplitter(2), mg = actx.createChannelMerger(2);
        src.connect(sp);
        const gains = [[null, null], [null, null]];
        for (let o = 0; o < 2; o++) for (let i = 0; i < 2; i++) { const g = actx.createGain(); sp.connect(g, i); g.connect(mg, 0, o); gains[o][i] = g; }
        const preG = actx.createGain(); let last = mg.connect(preG);
        const eq = EQ.map(([type, f, q]) => { const b = actx.createBiquadFilter(); b.type = type; b.frequency.value = f; b.Q.value = q; b.gain.value = 0; last = last.connect(b); return b; });
        last.connect(actx.destination);
        r = { gains, preG, eq, mode: '', fx: null }; routes.set(el, r);
      } catch (e) { console.warn('audio routing unavailable', e); routes.set(el, { gains: null, mode }); return; }
    }
    if (actx && actx.state === 'suspended') actx.resume().catch(() => { });
    if (!r.gains) return;
    if (r.mode !== mode) { r.mode = mode; for (let o = 0; o < 2; o++) for (let i = 0; i < 2; i++) r.gains[o][i].gain.value = MIX[mode][o][i]; }
    const on = !!fx;
    if (r.fx !== on || r.preG.gain.value !== pre) {
      r.fx = on; r.preG.gain.value = pre;
      r.eq.forEach((b, i) => { b.gain.value = on ? EQ[i][3] : 0; if (EQ[i][0] === 'highpass') b.frequency.value = on ? EQ[i][1] : 1; });
    }
  }
  function reset() { for (const v of videos) { v.pause(); v.removeAttribute('src'); v.dataset.url = ''; v.load(); v.classList.add('hidden'); } cards.forEach(c => c.classList.add('hidden')); owner.clear(); paintLayers(-1); paintCredits(-1); syncPip(null); syncLayers(-1); }
  // keep a <video> on `want` at `rate`: the browser plays up to 16×, anything faster is stepped frame by frame
  function drive(el, rate, want, key, hold = false) {
    // hold: the footage has run out (or the time is at its very end) — park on the last frame and
    // never call play(): play() on an ended <video> restarts it from the first frame, which then
    // gets seeked back to the end, ends again… two frames flickering back and forth.
    const end = isFinite(el.duration) && el.duration > 0 ? el.duration : null;
    if (end != null && want >= end - 0.08) { hold = true; want = Math.max(0, end - 0.08); }
    const fast = rate > 16 || hold;
    try { el.playbackRate = fast ? 1 : clamp(rate, 0.0625, 16); } catch { }
    const drift = Math.abs(el.currentTime - want);
    if (fast) {
      if (!el.paused) el.pause();
      if (!el.seeking && (drift > 0.04 || el.dataset.seg !== key)) { try { el.currentTime = want; } catch { } el.dataset.seg = key; }
      return true;
    }
    // the drift we tolerate while playing is wall-clock, so it scales with the rate: a 6x inset drifts
    // 0.3 s of its own time in 50 ms of ours, and reseeking at that pace stalls the decoder and skips.
    // Never reseek while a seek is in flight (the stall from the last seek is what causes the drift).
    const tol = playing ? 0.3 * Math.max(1, rate) : 0.04;
    if (el.dataset.seg !== key || (!el.seeking && drift > tol)) { try { el.currentTime = want; } catch { } el.dataset.seg = key; }
    if (playing && el.paused && !el.ended) el.play().catch(() => { });
    if (!playing && !el.paused) el.pause();
    return false;
  }
  // the inset (picture in picture) of the clip on screen, from its proxy, in sync with the clip
  function syncPip(s, t, opacity = 1, z = 1) {
    const box = $('#pipBox'), v = $('#vP');
    const pip = s && s.kind === 'clip' && s.placed && s.pip && !s.pip.hidden && !s.pip.missing ? s.pip : null;
    const url = pip && (pip.proxy_url || pip.src_url);
    if (!url) { box.classList.add('hidden'); box.dataset.seg = ''; if (!v.paused) v.pause(); return; }
    setSrc(v, url);
    // inset time = offset + inset speed × clip source time; it runs at its own speed on top of the clip's
    let want = Math.max(0, (pip.offset || 0) + (pip.speed || 1) * ((s.in || 0) + (t - s.placed.start) * (s.speed || 1)));
    const rate = (s.speed || 1) * (pip.speed || 1), full = pipIsFull(pip);
    // when its footage runs out before the clip does, it dissolves away over PIP_FADE and the clip shows again
    const pd = pip.media && pip.media.duration, pend = pd ? s.placed.start + (pd - ((pip.offset || 0) + (pip.speed || 1) * (s.in || 0))) / rate : Infinity;
    const ends = pend < s.placed.end - 0.05, over = ends && t >= pend - 0.08, gone = ends && t >= pend;
    if (gone) { box.classList.add('hidden'); box.dataset.seg = ''; if (!v.paused) v.pause(); return; }
    const fadeK = ends ? clamp((pend - t) / PIP_FADE, 0, 1) : 1;
    if (over) want = Math.max(0, pd - 0.08);
    v.muted = !(pip.volume > 0) || !playing || rate > MUTE_ABOVE || over;
    v.volume = clamp((pip.volume || 0) * opacity * fadeK, 0, 1);
    drive(v, rate, want, s.id, over);
    opacity *= fadeK;
    const [W, H] = canvasWH(), cr = $('#canvas').getBoundingClientRect();
    box.className = `pipbox ${pip.shape || 'round'}${sel === s.id ? ' sel' : ''}${full ? ' full' : ''}`;
    box.style.borderRadius = pip.shape === 'circle' ? '50%' : pip.shape === 'rect' ? '0' : `${Math.round(Math.min(cr.width, cr.height) * 0.02)}px`;
    boxStyle(box, pip.box, W, H, pipAspect(pip.media), pip.shape);
    v.style.objectFit = pip.fit === 'contain' ? 'contain' : 'cover';
    lensApply(v, pip.lens_effective, pip.fit === 'contain' ? 'contain' : 'cover');
    box.style.opacity = opacity; box.style.zIndex = z; box.dataset.seg = s.id;
  }
  // videos over the video (V2): the one on top at time t plays in a <video> above the main picture (two
  // elements, so the next one is loaded before it comes in and back-to-back pieces cut cleanly)
  const lyrVids = [$('#vL0'), $('#vL1')], lyrOwner = new Map();
  function syncLayers(t) {
    const list = (!P || rendered || t < 0) ? [] : (P.videos || []).filter(b => !b.missing && (b.proxy_url || b.src_url));
    const act = list.filter(b => t >= b.at - 1e-3 && t < b.end);
    const top = act.length ? act[act.length - 1] : null;
    const next = list.find(b => b !== top && b.at > t && b.at - t < 2.5);
    const elFor = (b, avoid) => { let el = lyrVids.find(e => lyrOwner.get(e) === b.id && e !== avoid); if (!el) { el = lyrVids.find(e => e !== avoid) || lyrVids[0]; lyrOwner.set(el, b.id); } return el; };
    let shown = null;
    if (top) {
      const el = shown = elFor(top, null), spd = top.speed || 1;
      setSrc(el, top.proxy_url || top.src_url);
      const f = Math.min(top.fade || 0, top.duration / 3), off = t - top.at;
      el.classList.remove('hidden'); el.style.opacity = f > 0.02 ? clamp(Math.min(off / f, (top.end - t) / f), 0, 1) : 1;
      el.classList.toggle('boxed', !!top.box);
      if (top.box) { const [W, H] = canvasWH(), cr = $('#canvas').getBoundingClientRect(); boxStyle(el, top.box, W, H, pipAspect(top.media), top.shape); el.style.borderRadius = top.shape === 'circle' ? '50%' : top.shape === 'rect' ? '0' : `${Math.round(Math.min(cr.width, cr.height) * 0.02)}px`; }
      else { el.style.left = el.style.top = el.style.width = el.style.height = el.style.borderRadius = ''; }
      el.style.objectFit = top.fit === 'cover' || top.box ? 'cover' : 'contain';
      el.muted = !(top.volume > 0) || !playing || spd > MUTE_ABOVE;
      el.volume = clamp((top.volume || 0) * gainFactor(top), 0, 1);
      lensApply(el, top.lens_effective, top.fit === 'cover' ? 'cover' : 'contain');
      drive(el, spd, (top.in || 0) + off * spd, top.id);
    }
    if (next) {            // warm the other element up on the next one's first frame
      const el = elFor(next, shown);
      if (el !== shown && el.dataset.url !== (next.proxy_url || next.src_url)) { setSrc(el, next.proxy_url || next.src_url); el.muted = true; el.dataset.seg = ''; el.addEventListener('loadedmetadata', () => { try { el.currentTime = next.in || 0; } catch { } }, { once: true }); }
    }
    for (const el of lyrVids) if (el !== shown) { el.classList.add('hidden'); if (!el.paused) el.pause(); lensApply(el, null); }
  }
  // music credits: small attribution text in a corner while a song comes in (like render.py's credit overlay)
  let creditKey = '';
  function paintCredits(t) {
    const host = $('#creditLayer'); if (!host) return;
    const list = [];
    if (P && !rendered && t >= 0) {
      const def = CORNERS[P.style.credit_position] ? P.style.credit_position : 'tl', hold = P.style.credit_seconds || 6;
      for (const m of P.stings || []) if (m.credit && m.at != null) list.push({ text: m.credit, at: m.at, d: m.credit_for || hold, pos: CORNERS[m.credit_pos] ? m.credit_pos : def });
      if (P.music && P.music.file && P.music.credit) list.push({ text: P.music.credit, at: 0, d: hold, pos: def });
    }
    const live = list.filter(c => t >= c.at && t < c.at + c.d);
    const cr = $('#canvas').getBoundingClientRect(); host.style.fontSize = `${Math.max(9, Math.min(cr.width, cr.height) * 0.024)}px`;
    const key = live.map(c => c.pos + c.text).join('|');
    if (key !== creditKey) { creditKey = key; host.innerHTML = live.map(c => `<div class="credit ${c.pos}">${esc(c.text).replace(/\n/g, '<br>')}</div>`).join(''); }
    $$('.credit', host).forEach((el, i) => { const c = live[i], f = Math.min(0.4, c.d / 3), off = t - c.at; el.style.opacity = clamp(Math.min(off / f, (c.d - off) / f), 0, 1); });
  }
  // pictures over the video: one element per visible picture, positioned like the render does
  const lyrEls = new Map();
  function paintLayers(t) {
    const host = $('#layerLayer'); if (!host) return;
    const live = (!P || rendered || t < 0) ? [] : (P.images || []).filter(L => L.url && t >= L.at - 1e-3 && t < L.at + L.duration);
    const keep = new Set(live.map(L => L.id));
    for (const [id, el] of lyrEls) if (!keep.has(id)) { el.remove(); lyrEls.delete(id); }
    if (!live.length) return;
    const cr = $('#canvas').getBoundingClientRect(); host.style.setProperty('--lyr-rad', `${Math.round(Math.min(cr.width, cr.height) * 0.02)}px`);
    for (const L of live) {
      const kind = L.box ? 'box' : 'full'; let el = lyrEls.get(L.id);
      if (!el || el.dataset.kind !== kind || el.dataset.url !== L.url) {
        if (el) el.remove();
        el = document.createElement('div'); el.className = `lyr ${kind}`; el.dataset.kind = kind; el.dataset.url = L.url;
        el.innerHTML = (kind === 'full' ? `<div class="bg" style="background-image:url('${L.url}')"></div>` : '') + `<img src="${L.url}" draggable="false">` +
          (kind === 'box' ? '<i class="rz tl" data-c="tl"></i><i class="rz tr" data-c="tr"></i><i class="rz bl" data-c="bl"></i><i class="rz br" data-c="br"></i>' : '');
        const id = L.id; el.addEventListener('pointerdown', e => layerPointer(e, id));
        host.appendChild(el); lyrEls.set(L.id, el);
      }
      el.style.zIndex = String(1 + P.images.indexOf(L));
      el.classList.toggle('cover', L.fit === 'cover'); el.classList.toggle('sel', L.id === selImg);
      if (L.box) { el.style.left = `${L.box[0] * 100}%`; el.style.top = `${L.box[1] * 100}%`; el.style.width = `${L.box[2] * 100}%`; }
      const f = Math.min(L.fade || 0, L.duration / 3), off = t - L.at;
      el.style.opacity = (L.id === selImg && !playing) || f <= 0 ? 1 : clamp(Math.min(off / f, (L.duration - off) / f), 0, 1);
    }
  }
  function projectChanged() {
    const r = useRendered();
    if (r !== rendered) { rendered = r; owner.clear(); }
    const pending = P.timeline.filter(s => s.kind === 'clip' && !s.missing && !s.proxy_url && !s.prep_failed).length;
    $('#modeChip').textContent = !P.timeline.length ? '' : rendered ? 'Rendered preview' : pending ? `Preparing ${pending} clip${pending > 1 ? 's' : ''}…` : 'Live';
    $('#stageEmpty').classList.toggle('hidden', !!P.timeline.length);
    $('#stageEmpty').innerHTML = 'Nothing here yet.<br><small>Use <b>+ Add</b>, or press <b>R</b> to record.</small>';
    fitCanvas();
    sync(T, true);
  }
  function fitCanvas() {
    const L = P && P.layout; const ar = L ? L.width / L.height : 16 / 9; const box = $('#playerBox'), c = $('#canvas');
    c.style.aspectRatio = `${ar}`; const boxAr = box.clientWidth / Math.max(1, box.clientHeight);
    c.style.height = boxAr > ar ? '100%' : 'auto'; c.style.width = boxAr > ar ? 'auto' : '100%';
  }
  // ---- layer assignment: a segment gets a video or card element; two active at once during a fade
  function layerFor(s, other) {
    const pool = s.kind === 'title' ? cards : videos;
    let el = pool.find(e => owner.get(e) === s.id);
    if (!el) el = pool.find(e => owner.get(e) !== (other && other.id)) || pool[0];
    owner.set(el, s.id);
    return el;
  }
  function paintCard(el, s) {
    const bg = s.bg || P.style.title_bg, hasText = !!(s.title || s.subtitle || s.kicker);
    el.style.background = bg; el.style.color = s.fg || P.style.title_fg; el.style.setProperty('--cardbg', bg);
    el.classList.toggle('lower', s.layout === 'lower' && !s.image_url);
    el.classList.toggle('img', !!s.image_url); el.classList.toggle('cover', s.fit === 'cover'); el.classList.toggle('text', hasText);
    const url = s.image_url ? `url("${s.image_url}")` : '';
    $('.bg', el).style.backgroundImage = url; $('.pic', el).style.backgroundImage = url;
    $('.k', el).textContent = s.kicker || ''; $('.k', el).style.display = s.kicker ? '' : 'none'; $('.k', el).style.color = P.style.title_accent;
    $('.rule', el).style.display = hasText ? '' : 'none';
    $('.t', el).textContent = s.title; $('.s', el).textContent = s.subtitle || ''; $('.s', el).style.color = P.style.title_accent; $('.rule', el).style.background = P.style.title_accent;
    $('.t', el).style.fontFamily = $('.k', el).style.fontFamily = `"${P.style.font}", -apple-system, sans-serif`;
  }
  function captions(s, off) {
    const L = $('#capLayer'); L.innerHTML = '';
    if (!s || s.kind !== 'clip') return;
    const items = [];
    if (s.caption) items.push({ text: s.caption, position: 'bottom', style: 'caption' });
    for (const o of s.overlays || []) { const a = o.at || 0, b = o.for == null ? Infinity : a + o.for; if (off >= a && off < b) items.push(o); }
    for (const o of items) { const d = document.createElement('div'); d.className = (o.style === 'big' ? 'capBig ' : 'capPill ') + (o.position || 'bottom'); d.textContent = o.text; L.appendChild(d); }
  }
  // show one segment on its layer at timeline time t with the given opacity / audio weight
  function present(s, t, opacity, weight, other, duck) {
    const el = layerFor(s, other);
    el.classList.remove('hidden'); el.style.opacity = opacity;
    if (s.kind === 'title') { paintCard(el, s); return el; }
    const url = s.proxy_url || s.src_url;
    if (!url || s.missing) { el.classList.add('hidden'); return el; }
    setSrc(el, url);
    const want = (s.in || 0) + (t - s.placed.start) * (s.speed || 1);
    el.style.objectFit = s.fit === 'cover' ? 'cover' : 'contain';
    mainBoxStyle(el, s.box);
    el.muted = !!s.mute || !playing || (s.speed || 1) > MUTE_ABOVE;
    el.volume = clamp((s.volume ?? 1) * gainFactor(s) * weight * duck, 0, 1);
    lensApply(el, lensFor(s), s.fit === 'cover' ? 'cover' : 'contain');
    route(el, s.channel_effective, s.polished ? { pregain: s.pregain } : null);
    drive(el, s.speed || 1, want, s.id);
    return el;
  }
  function sync(t, hard = false) {
    if (!P || !P.timeline.length) { reset(); captions(null); return; }
    paintLayers(t); paintCredits(t);
    if (rendered) {
      cards.forEach(c => c.classList.add('hidden')); captions(null); videos[1].classList.add('hidden');
      syncPip(null); syncLayers(-1);
      const v = videos[0]; setSrc(v, P.preview.url); v.classList.remove('hidden'); v.style.opacity = 1; v.style.objectFit = 'contain'; mainBoxStyle(v, null); v.muted = false; v.volume = 1; v.playbackRate = 1; route(v, 'stereo', null);
      videos.forEach(x => lensApply(x, null));
      if (hard || Math.abs(v.currentTime - t) > 0.25) { try { v.currentTime = t; } catch { } }
      return;
    }
    const L = locate(t); if (!L) return;
    const s = L.seg, n = nextSeg(s);
    const duck = AUD.sync(t, playing).clip;
    syncLayers(t);
    const overlap = n && n.placed && n.placed.transition !== 'cut' && t >= n.placed.start;
    const active = [];
    if (overlap) {
      const d = n.placed.transition_duration || 0.5, frac = clamp((t - n.placed.start) / d, 0, 1);
      let oA = 1, oB = frac;
      if (n.placed.transition === 'dip') { oA = 1 - clamp(frac * 2, 0, 1); oB = clamp(frac * 2 - 1, 0, 1); }
      const a = present(s, t, oA, 1 - frac, n, duck), b = present(n, t, oB, frac, s, duck);
      b.classList.add('top'); a.classList.remove('top'); active.push(a, b);
      captions(frac < 0.5 ? s : n, frac < 0.5 ? L.off : t - n.placed.start);
      if (frac < 0.5) syncPip(s, t, oA, 1); else syncPip(n, t, oB, 3);
    } else {
      const a = present(s, t, 1, 1, null, duck); a.classList.remove('top'); active.push(a);
      captions(s, L.off);
      syncPip(s, t, 1, 1);
      // preload the next clip into the spare video element
      if (n && n.kind === 'clip' && (n.proxy_url || n.src_url) && s.placed.end - t < 2.5) {
        const spare = videos.find(v => v !== a); const nu = n.proxy_url || n.src_url;
        if (spare && owner.get(spare) !== n.id) { owner.set(spare, n.id); setSrc(spare, nu); spare.muted = true; spare.dataset.seg = ''; spare.addEventListener('loadedmetadata', () => { try { spare.currentTime = n.in || 0; } catch { } }, { once: true }); }
      }
    }
    for (const el of [...videos, ...cards]) if (!active.includes(el)) { el.classList.add('hidden'); if (el.tagName === 'VIDEO' && !el.paused) el.pause(); }
  }
  function showSource(s, srcTime) {   // trim-handle drag: show an arbitrary source frame
    const el = layerFor(s, null); const url = s.proxy_url || s.src_url; if (!url) return;
    cards.forEach(c => c.classList.add('hidden')); videos.forEach(v => v.classList.toggle('hidden', v !== el)); paintLayers(-1); paintCredits(-1); syncPip(null); syncLayers(-1);
    setSrc(el, url); el.pause(); el.muted = true; el.style.opacity = 1; el.style.objectFit = s.fit === 'cover' ? 'cover' : 'contain'; mainBoxStyle(el, s.box);
    try { el.currentTime = srcTime; } catch { } el.dataset.seg = '';
  }
  function pauseAll() { videos.forEach(v => v.pause()); lyrVids.forEach(v => v.pause()); $('#vP').pause(); AUD.pause(); }
  const mainVideo = () => videos[0];
  return { sync, showSource, pauseAll, reset, projectChanged, fitCanvas, route, lensApply, lensOverride, isRendered: () => rendered, mainVideo, channelRoutes: () => [...routes].map(([el, r]) => el.id + ":" + (r.gains ? r.mode : "unavailable")) };
})();

function play() {
  if (!P || !P.timeline.length) return;
  if (T >= total() - 0.05) T = 0;
  playing = true; clock.t0 = T; clock.wall = performance.now();
  if (VP.isRendered()) { VP.sync(T, true); VP.mainVideo().play().catch(() => { }); }
  $('#playIcon').setAttribute('d', PAUSE_D);
  requestAnimationFrame(tick);
}
function stop() { playing = false; VP.pauseAll(); $('#playIcon').setAttribute('d', PLAY_D); if (P) VP.sync(T); }
function togglePlay() { playing ? stop() : play(); }
function tick() {
  if (!playing) return;
  T = VP.isRendered() ? VP.mainVideo().currentTime : clock.t0 + (performance.now() - clock.wall) / 1000;
  if (T >= total()) { T = total(); stop(); }
  else VP.sync(T);
  updatePlayhead();
  if (playing) requestAnimationFrame(tick);
}
function seek(t, hard = false) { T = clamp(t, 0, total()); if (playing) { clock.t0 = T; clock.wall = performance.now(); if (VP.isRendered()) VP.mainVideo().currentTime = T; } VP.sync(T, hard); updatePlayhead(); }
$('#playBtn').onclick = togglePlay;
$('#vA').addEventListener('ended', () => { if (playing && VP.isRendered()) { T = total(); stop(); updatePlayhead(); } });

// ================================================================== timeline
// Every segment gets a block whose width grows with log(duration) (or linearly), so a 2-second clip
// stays visible next to a 2-minute take. Time is linear inside each block; tToX / xToT map between
// time and pixels, and everything on the timeline (ruler, lanes, marks, playhead) goes through them.
const TL = { W: 0, blocks: [], zoom: 1, log: lsGet('kv.tlScale', 'log') !== 'linear', dragging: false };
const LOG_TAU = 2;      // seconds: widths grow ~linearly below this and logarithmically above
const MIN_BLOCK = 34;   // px: even a 0.3 s card stays clickable
const TL_GAP = 2;       // px between blocks
function layoutTimeline() {
  const segs = P.timeline.filter(s => s.placed), n = segs.length, tot = total();
  const avail = Math.max(240, $('#tl').clientWidth - 16);   // #tl has 8px of padding on each side
  if (!n) { TL.blocks = []; TL.W = avail; return; }
  // each block's time span; boundaries sit in the middle of transition overlaps, so spans tile [0, total]
  const cuts = [0];
  for (let i = 1; i < n; i++) cuts.push(clamp((segs[i].placed.start + segs[i - 1].placed.end) / 2, cuts[i - 1], tot));
  cuts.push(tot);
  const weight = i => { const d = Math.max(0.001, cuts[i + 1] - cuts[i]); return TL.log ? Math.log1p(d / LOG_TAU) : d; };
  // beyond the floors there is always room that goes by length: 150 clips × the floor is already wider than the
  // window, and without it every block came out the same width (a clip going from 30 s to 11 min did not grow,
  // and zooming in did nothing until 4×)
  const W = Math.max(avail * TL.zoom, n * MIN_BLOCK + avail * 0.6 * TL.zoom);
  // widths proportional to weight, with a floor: blocks under it are pinned and the rest share what is left
  const w = new Array(n).fill(0), pinned = new Array(n).fill(false);
  for (let pass = 0; pass <= n; pass++) {
    let free = W, sum = 0;
    for (let i = 0; i < n; i++) if (pinned[i]) free -= MIN_BLOCK; else sum += weight(i);
    let changed = false;
    for (let i = 0; i < n; i++) {
      w[i] = pinned[i] ? MIN_BLOCK : free * weight(i) / (sum || 1);
      if (!pinned[i] && w[i] < MIN_BLOCK) { pinned[i] = true; changed = true; }
    }
    if (!changed) break;
  }
  let x = 0;
  TL.blocks = segs.map((s, i) => { const b = { s, t0: cuts[i], t1: cuts[i + 1], x0: x, x1: x + w[i] }; x += w[i]; return b; });
  TL.W = x;
}
function tToX(t) {
  if (!TL.blocks.length) return 0;
  for (const b of TL.blocks) if (t < b.t1) return b.x0 + (b.x1 - b.x0) * clamp((t - b.t0) / Math.max(1e-6, b.t1 - b.t0), 0, 1);
  return TL.W;
}
function xToT(x) {
  if (!TL.blocks.length) return 0;
  for (const b of TL.blocks) if (x < b.x1) return b.t0 + (b.t1 - b.t0) * clamp((x - b.x0) / Math.max(1e-6, b.x1 - b.x0), 0, 1);
  return total();
}
// markers (source-clip seconds on a clip) that fall inside the part of the clip in use, with their timeline time
function segMarkers(s) {
  if (!s || s.kind !== 'clip' || !s.placed || !(s.markers || []).length) return [];
  const spd = s.speed || 1, a = s.placed.src_in, b = s.placed.src_out;
  return s.markers.filter(m => m >= a - 1e-3 && m <= b + 1e-3).map(m => ({ src: m, t: s.placed.start + (m - a) / spd, seg: s }));
}
const allMarkers = () => (P ? P.timeline.flatMap(segMarkers).sort((x, y) => x.t - y.t) : []);
const pxPerSecIn = b => (b.x1 - b.x0) / Math.max(1e-6, b.t1 - b.t0);
const contentX = ev => ev.clientX - $('#tlInner').getBoundingClientRect().left;
const NICE_STEPS = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 1800];
function renderRuler() {
  let html = '', lastLab = -1e9;
  const lab = (x, t, d) => { if (x - lastLab < 50 || TL.W - x < 26) return ''; lastLab = x; return `<div class="lab" style="left:${x}px">${fmt(t, d)}</div>`; };
  for (const b of TL.blocks) {
    const k = pxPerSecIn(b), frac = b.t0 % 1;
    html += `<div class="tick edge" style="left:${b.x0}px"></div>` + lab(b.x0, b.t0, frac > 0.05 && frac < 0.95 ? 1 : 0);
    const step = NICE_STEPS.find(st => st * k >= 70) || 1800, d = step < 1 ? 1 : 0;
    for (let j = Math.floor(b.t0 / step + 1e-9) + 1; j * step < b.t1 - 1e-6; j++) {
      const t = j * step, x = b.x0 + (t - b.t0) * k;
      if (x - b.x0 < 12 || b.x1 - x < 12) continue;
      html += `<div class="tick" style="left:${x}px"></div>` + lab(x, t, d);
    }
    const ms = [step / 5, step / 2].find(m => m * k >= 9);
    if (ms) for (let j = Math.floor(b.t0 / ms + 1e-9) + 1; j * ms < b.t1 - 1e-6; j++) {
      const t = j * ms; if (Math.abs(t / step - Math.round(t / step)) < 1e-6) continue;
      const x = b.x0 + (t - b.t0) * k; if (x - b.x0 < 6 || b.x1 - x < 6) continue;
      html += `<div class="tick minor" style="left:${x}px"></div>`;
    }
  }
  $('#ruler').innerHTML = html + '<div id="hoverTime" class="hidden"></div>';
}
function renderTimeline() {
  if (TL.dragging) { TL.pending = true; return; }    // rebuilt when the drag ends
  // Stacked tracks, like an NLE: V3 pictures · V2 videos over the video (B-roll) · V1 the clips (filmstrips) · A1 the clips' own sound
  // (waveforms, one block per clip, selected together) · voice · music. Thin, no file names: the
  // picture is the label; details live in the inspector and the hover title.
  const track = $('#track'), atrack = $('#atrack');
  $$('.block, .tlbl', track).forEach(b => b.remove()); atrack.innerHTML = '';
  $('#tlEmpty').classList.toggle('hidden', !!P.timeline.length);
  layoutTimeline();
  $('#tlInner').style.width = `${TL.W}px`;
  renderRuler();
  track.insertAdjacentHTML('afterbegin', trackLabel('V1', 'Video: the clips in order'));
  atrack.innerHTML = trackLabel('A1', "Audio: each clip's own sound");
  for (const blk of TL.blocks) {
    const s = blk.s, b = document.createElement('div');
    const w = Math.max(6, blk.x1 - blk.x0 - TL_GAP);
    b.className = `block ${s.kind}${s.missing ? ' missing' : ''}${SELS.has(s.id) ? ' selected' : ''}${s.kind === 'clip' && !s.missing && !s.proxy_url ? ' pending' : ''}${s.group ? ' grouped' : ''}`;
    if (s.group) b.style.setProperty('--gc', groupColor(s.group));
    b.style.left = `${blk.x0}px`; b.style.width = `${w}px`; b.dataset.id = s.id; b.draggable = true;
    const xf = s.placed.transition !== 'cut' ? '<div class="xf"></div>' : '';
    const flags = `${s.speed && s.speed !== 1 ? (speedZone(s) === 'slow' ? ` <span class="spslow" title="Slow to export: use ${fmtSpeed(s.smooth_speed)}">⚠${fmtSpeed(s.speed)}</span>` : ` ${fmtSpeed(s.speed)}`) : ''}${s.fit === 'cover' ? ' ⤢' : ''}${s.pip && !s.pip.hidden ? ' ⧉' : ''}`;
    const meta = w > 44 ? `<div class="meta">${fmt(s.placed.duration)}${flags}</div>` : '';
    if (s.kind === 'title') {
      const black = !s.title && !s.image && (s.bg || '').toLowerCase() === '#000000';
      b.classList.toggle('img', !!s.image_url); b.classList.toggle('black', black);
      b.style.background = s.bg && !s.image_url ? s.bg : ''; b.style.color = s.fg ? s.fg : '';
      const lbl = s.title || (s.image ? s.image.replace(/^assets\//, '') : black ? '' : 'card');
      b.innerHTML = `${s.image_url ? `<img class="strip" src="${s.image_url}" draggable="false">` : ''}${xf}${w > 64 ? meta : ''}<div class="lbl">${esc(lbl)}</div>`;
      b.title = `${lbl || 'black'} · ${fmt(s.placed.duration)}`;
    } else {
      const m = s.media || {}; const ar = m.width && m.height ? m.width / m.height : 16 / 9;
      const n = clamp(Math.ceil(w / (V1_H * ar)), 1, 80);
      const q = `src=${encodeURIComponent(s.clip)}&start=${s.placed.src_in}&end=${s.placed.src_out}`;
      const strip = s.proxy_url ? `<img class="strip" src="/api/projects/${P.name}/strip?v=2&${q}&n=${n}&h=${V1_H}" draggable="false">` : (s.thumb_url ? `<img class="strip" src="${s.thumb_url}" draggable="false">` : '');
      const mks = segMarkers(s).map(mk => `<i class="mk" style="left:${tToX(mk.t) - blk.x0}px"></i>`).join('');
      b.innerHTML = `${strip}${xf}${mks}${meta}${s.caption ? `<div class="cap">${esc(s.caption)}</div>` : ''}<div class="handle l"></div><div class="handle r"></div>`;
      b.title = `${s.clip.replace(/^clips\//, '')} · ${fmt(s.placed.duration)}${flags}${s.group ? ` · group ${s.group}` : ''} · double-click to re-trim against the whole clip`;
      // its sound, on the audio track: silent when muted, too fast to keep speech, or without a track
      const unlinked = !!s.audio_unlinked, a = document.createElement('div'), silent = !!s.mute || !m.has_audio || (s.speed || 1) > MUTE_ABOVE;
      a.className = `ablk${silent ? ' silent' : ''}${unlinked ? ' unlinked' : ''}${SELS.has(s.id) ? ' selected' : ''}`; a.dataset.id = s.id;
      a.style.left = `${blk.x0}px`; a.style.width = `${w}px`;
      a.innerHTML = (!silent && s.proxy_url && w > 10) ? `<img src="/api/projects/${P.name}/wave?${q}&w=${Math.ceil(w / 50) * 50}&h=${A1_H}&color=ffffff" draggable="false">` : '';
      a.title = unlinked ? 'Sound unlinked: it plays from its own block on A2 (⌘L links it back)' : silent ? (s.mute ? 'Muted' : !m.has_audio ? 'No sound in this clip' : 'Silent: faster than ' + MUTE_ABOVE + '×') : `${s.clip.replace(/^clips\//, '')} · sound${s.polished ? ' · voice polished' : ''} · ⌘L unlinks it from the picture`;
      a.onclick = e => { const md = mods(e); select(s.id, md); if (!md.toggle && !md.range) seek(xToT(contentX(e)), true); };
      a.ondblclick = e => { if (!s.missing) { e.preventDefault(); openTrimmer([s.clip], { segId: s.id }); } };
      atrack.appendChild(a);
    }
    b.onclick = e => { if (e.target.classList.contains('handle')) return; const md = mods(e); select(s.id, md); if (!md.toggle && !md.range) seek(xToT(contentX(e)), true); };
    b.ondblclick = e => { if (s.kind === 'clip' && !s.missing) { e.preventDefault(); openTrimmer([s.clip], { segId: s.id }); } };
    b.ondragstart = e => { e.dataTransfer.setData('text/seg', s.id); e.dataTransfer.effectAllowed = 'move'; };
    b.ondragend = () => { $('#v2Lane').classList.remove('dragover'); ghostAt(null); };
    b.ondragover = e => { e.preventDefault(); b.classList.add('dragover'); };
    b.ondragleave = () => b.classList.remove('dragover');
    b.ondrop = e => { e.preventDefault(); b.classList.remove('dragover'); onDrop(e, s.id); };
    if (s.kind === 'clip') { $('.handle.l', b).onpointerdown = e => trimDrag(e, s, 'in'); $('.handle.r', b).onpointerdown = e => trimDrag(e, s, 'out'); }
    track.appendChild(b);
  }
  track.ondragover = e => e.preventDefault(); track.ondrop = e => { if (e.target === track) onDrop(e, null); };
  renderImageLane(); renderV2Lane(); renderLanes(); renderMarks(); updatePlayhead();
}
const V1_H = 40, A1_H = 20;    // px: the video and audio track heights (style.css #track / #atrack)
const trackLabel = (name, tip) => `<i class="tlbl" title="${esc(tip)}">${name}</i>`;
function renderLanes() {
  const lanes = $('#lanes'); lanes.innerHTML = '';
  const W = TL.W, tot = Math.max(total(), 1);
  const place = (el, a, b) => { const x0 = tToX(a), w = Math.max(14, tToX(b) - x0); el.style.left = `${x0}px`; el.style.width = `${w}px`; return w; };
  const vos = P.voiceovers || [];
  // A2: clips' sound unlinked from their pictures · VO: narration. Sounds that overlap stack in rows.
  for (const [kind, label, tip, cls] of [['clip', 'A2', "Sound unlinked from its clip: drag it in time, ⌘L links it back", 'snd'], ['voice', 'VO', 'Narration recorded over the clips', 'vo']]) {
    const items = vos.filter(v => (v.kind || 'voice') === kind); if (!items.length) continue;
    const rows = [], rowOf = new Map();
    for (const v of [...items].sort((a, b) => a.at - b.at)) { let r = rows.findIndex(end => end <= v.at + 1e-3); if (r < 0) { r = rows.length; rows.push(0); } rows[r] = v.at + (v.duration || 1); rowOf.set(v.id, r); }
    const l = document.createElement('div'); l.className = 'lane'; l.style.width = `${W}px`; l.style.height = `${rows.length * 17 - 1}px`; l.innerHTML = trackLabel(label, tip);
    for (const v of items) {
      const d = document.createElement('div'); d.className = cls + (SELS.has(v.id) ? ' selected' : '') + (v.missing ? ' missing' : ''); d.dataset.id = v.id;
      const w = place(d, v.at, v.at + (v.duration || 1)); d.style.top = `${1 + rowOf.get(v.id) * 17}px`;
      const q = `src=${encodeURIComponent(v.file)}&start=${v.in || 0}&end=${v.out}`;
      d.innerHTML = `${v.url ? `<img src="/api/projects/${P.name}/wave?${q}&w=${Math.ceil(w / 50) * 50}&h=16&color=ffffff">` : ''}<span>${kind === 'clip' ? `⛓ ${esc(v.file.replace(/^clips\//, ''))}${(v.speed || 1) !== 1 ? ' ' + fmtSpeed(v.speed) : ''} · ` : ''}${fmt(v.duration || 0)}</span>`;
      d.title = kind === 'clip' ? `The sound of ${v.from || 'a clip'}${v.from_present ? '' : ' (that clip is gone)'} · drag to move it · ⌘L links it back · select it and ✂ splits it at the playhead` : `Narration · ${fmt(v.duration || 0)} · drag to move it · select it and ✂ splits it at the playhead`;
      voDrag(d, v);
      l.appendChild(d);
    }
    lanes.appendChild(l);
  }
  const stings = (P.stings || []).filter(m => m.at != null);
  if (stings.length) {
    const l = document.createElement('div'); l.className = 'lane'; l.style.width = `${W}px`; l.innerHTML = trackLabel('M', 'Music');
    for (const m of stings) {
      const d = document.createElement('div'); d.className = 'st' + (m.id === selSting ? ' selected' : ''); const w = place(d, m.at, m.end);
      d.title = `${m.file.split('/').pop()} · from ${fmt(m.start || 0)} in the song${m.loop ? ' · repeats' : ''}${m.credit ? ' · shows a credit' : ''}`;
      d.innerHTML = `${m.url ? `<img src="/api/projects/${P.name}/wave?src=${encodeURIComponent(m.file)}&start=${m.start || 0}&end=${(m.start || 0) + (m.end - m.at)}&w=${Math.ceil(w / 50) * 50}&h=16&color=ffffff">` : ''}<span>♪ ${esc(m.file.split('/').pop())}${m.loop ? ' ⟳' : ''}${m.credit ? ' ©' : ''}</span>`;
      d.onclick = e => { e.stopPropagation(); selSting = m.id; SELS.clear(); sel = selB = selVo = selImg = null; selMusic = false; renderTimeline(); renderInspector(); seek(m.at, true); }; l.appendChild(d);
    }
    lanes.appendChild(l);
  }
  if (P.music && P.music.file) {
    const l = document.createElement('div'); l.className = 'lane'; l.style.width = `${W}px`; l.innerHTML = trackLabel('M', 'Music under everything');
    const d = document.createElement('div'); d.className = 'mu' + (selMusic ? ' selected' : '');
    // the waveform image is linear in time, so it only lines up with a linear timeline
    d.innerHTML = `${TL.log ? '' : `<img src="/api/projects/${P.name}/wave?src=music&start=${P.music.start || 0}&end=${(P.music.start || 0) + tot}&w=${Math.ceil(W / 100) * 100}&h=16&color=ffffff">`}<span>♫ ${esc(P.music.file.split('/').pop())} · ${Math.round(P.music.volume * 100)}%${P.music.duck ? ' · ducks under speech' : ''}</span>`;
    d.onclick = e => { e.stopPropagation(); selMusic = true; SELS.clear(); sel = selB = selVo = selSting = selImg = null; renderTimeline(); renderInspector(); }; l.appendChild(d); lanes.appendChild(l);
  }
}
// ---- V2: videos over the main track (P.videos). A block lives in timeline time: drag it anywhere, drag an end to
// trim it, drop a clip from V1 on the lane to put it over the video there. It covers the picture while the main
// track's sound carries on (its own sound is a slider in the inspector).
const V2_H = 26;
function snapTimes(skipId) {      // where a dragged block or edge snaps: the playhead, the main track's cuts, other blocks' ends
  const out = [T];
  for (const s of P.timeline) if (s.placed) out.push(s.placed.start, s.placed.end);
  for (const b of P.videos || []) if (b.id !== skipId) out.push(b.at, b.end);
  return out;
}
function snapTo(t, cands) { let best = t, bd = 8; const x = tToX(t); for (const c of cands) { const d = Math.abs(tToX(c) - x); if (d < bd) { bd = d; best = c; } } return best; }
function renderV2Lane() {
  const lane = $('#v2Lane'); if (!lane) return;
  const vids = P.videos || [], ROW = V2_H + 2;
  const rows = [], rowOf = new Map();       // blocks that overlap get their own rows (the later one is on top in the picture)
  for (const b of [...vids].sort((a, c) => a.at - c.at)) { let r = rows.findIndex(end => end <= b.at + 1e-3); if (r < 0) { r = rows.length; rows.push(0); } rows[r] = b.end; rowOf.set(b.id, r); }
  lane.style.width = `${TL.W}px`; lane.style.height = vids.length ? `${rows.length * ROW}px` : '20px';
  const tip = 'Videos over the video: drag a clip up here (or select clips and press B) and it plays over the main track while its sound carries on';
  lane.innerHTML = trackLabel('V2', tip) + (vids.length || !P.timeline.length ? '' : '<span class="hint">drag a clip up here (or press B) to play it over the video</span>');
  for (const b of vids) {
    const d = document.createElement('div');
    d.className = 'bblk' + (SELS.has(b.id) ? ' selected' : '') + (b.missing ? ' missing' : ''); d.dataset.id = b.id;
    const place = (a, e) => { const x0 = tToX(a), w = Math.max(10, tToX(e) - x0 - 1); d.style.left = `${x0}px`; d.style.width = `${w}px`; return w; };
    const w = place(b.at, b.end); d.style.top = `${(rows.length - 1 - rowOf.get(b.id)) * ROW}px`;
    const m = b.media || {}, ar = m.width && m.height ? m.width / m.height : 16 / 9, n = clamp(Math.ceil(w / (V2_H * ar)), 1, 60);
    const strip = b.proxy_url ? `<img class="strip" src="/api/projects/${P.name}/strip?v=2&src=${encodeURIComponent(b.file)}&start=${b.in}&end=${b.out}&n=${n}&h=${V2_H}" draggable="false">` : (b.thumb_url ? `<img class="strip" src="${b.thumb_url}" draggable="false">` : '');
    const flags = `${(b.speed || 1) !== 1 ? ' ' + fmtSpeed(b.speed) : ''}${b.volume > 0 ? ' ♪' : ''}${b.box ? ' ◲' : ''}${b.take ? ' · you' : ''}`;
    d.innerHTML = `${strip}<span class="meta">${fmt(b.duration)}${flags}</span><div class="eh l"></div><div class="eh r"></div>`;
    d.title = `${b.file.replace(/^clips\//, '')} · ${fmt(b.duration)}${flags} · over the video: drag to move it, drag an end to trim it, B puts it into the main track`;
    dragOn(d, {
      down: e => { const eh = e.target.closest('.eh'); return { edge: eh ? (eh.classList.contains('l') ? 'l' : 'r') : null, x: e.clientX, a: b.at, e: b.end, in0: b.in, out0: b.out, moved: false, e0: e, snaps: snapTimes(b.id) }; },
      move: (ev, c) => {
        const dx = ev.clientX - c.x; if (!c.moved && Math.abs(dx) < 4) return;
        if (!c.moved) { c.moved = true; stop(); if (!SELS.has(b.id)) selectB(b.id); }
        const spd = b.speed || 1;
        if (c.edge === 'l') {            // the start moves, the end stays where it is
          const a = clamp(snapTo(xToT(tToX(c.a) + dx), c.snaps), Math.max(0, c.a - c.in0 / spd), c.e - 0.2);
          b.at = a; b.in = c.in0 + (a - c.a) * spd;
        } else if (c.edge === 'r') {
          const e = clamp(snapTo(xToT(tToX(c.e) + dx), c.snaps), c.a + 0.2, c.a + ((b.file_duration || c.out0) - c.in0) / spd);
          b.out = c.in0 + (e - c.a) * spd; b.end = e;
        } else {
          const len = c.e - c.a; let a = xToT(tToX(c.a) + dx);
          const sa = snapTo(a, c.snaps), se = snapTo(a + len, c.snaps);
          a = clamp(sa !== a ? sa : se !== a + len ? se - len : a, 0, Math.max(0, total() - 0.1));
          b.at = a; b.end = a + len;
        }
        b.duration = b.end - b.at;
        place(b.at, b.end); $('.meta', d).textContent = c.edge ? fmt(b.duration) : `at ${fmt(b.at)}`;
        seek(c.edge === 'r' ? Math.max(b.at, b.end - 0.04) : b.at + 0.01);      // the player shows the frame at that edge
      },
      up: (ev, c) => {
        if (!c.moved) { const md = mods(c.e0); selectB(b.id, { toggle: md.toggle || md.range }); if (!md.toggle && !md.range) seek(clamp(xToT(contentX(c.e0)), b.at + 0.01, b.end - 0.01), true); return; }
        patchB(b.id, c.edge === 'l' ? { at: +b.at.toFixed(3), in: +b.in.toFixed(3) } : c.edge === 'r' ? { out: +b.out.toFixed(3) } : { at: +b.at.toFixed(3) });
      },
    });
    lane.appendChild(d);
  }
  // a clip dragged up from the main track lands here, at the time it is dropped (snapping to the playhead / cuts)
  const isSeg = e => [...(e.dataTransfer ? e.dataTransfer.types : [])].includes('text/seg');
  lane.ondragover = e => { if (!isSeg(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = 'move'; lane.classList.add('dragover'); ghostAt(tToX(snapTo(xToT(contentX(e)), snapTimes()))); };
  lane.ondragleave = () => lane.classList.remove('dragover');
  lane.ondrop = e => {
    const id = e.dataTransfer.getData('text/seg'); lane.classList.remove('dragover'); ghostAt(null); if (!id) return; e.preventDefault();
    liftSegs(SELS.has(id) ? P.timeline.filter(x => SELS.has(x.id)).map(x => x.id) : groupOf(id), snapTo(xToT(contentX(e)), snapTimes()));
  };
}
// clips leave the main track and play over the video from `at`, one after another
async function liftSegs(ids, at) {
  const clips = ids.filter(id => { const x = P.timeline.find(q => q.id === id); return x && x.kind === 'clip'; });
  if (!clips.length) return toast('Only clips can go over the video (not title cards)');
  stop();
  await guard(async () => {
    const p = await api('POST', `/api/projects/${P.name}/segments/lift`, { ids: clips, at });
    SELS.clear(); sel = selB = selVo = null; setProject(p);
    (p.new_ids || []).forEach(i => SELS.add(i)); selB = (p.new_ids || [])[0] || null; selectionChanged();
    const b = bOf(selB); if (b) seek(b.at + 0.01, true);
    toast(`${clips.length > 1 ? `${clips.length} clips now play` : 'It now plays'} over the video; the main track's sound carries on · drag to move · ⌘Z undoes`);
  });
}
// a video over the video goes into the main track instead, at the time it starts
async function dropB(id) {
  stop();
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/videos/${id}/drop`); SELS.clear(); selB = selVo = null; setProject(p); if (p.new_id) { select(p.new_id); const ns = seg(); if (ns && ns.placed) seek(ns.placed.start, true); } toast('Now in the main track: what was under it comes after · ⌘Z undoes'); });
}
async function splitB(b) {
  if (!(T > b.at + 0.1 && T < b.end - 0.1)) return toast('Put the playhead inside the video to split it');
  await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/videos/${b.id}/split`, { at: T })); toast('Split: two pieces that play on from each other'); });
}
// B: the selected clips go over the video at the playhead; a selected video over the video goes back into the main track
function overKey() {
  const bl = bOf(selB);
  if (bl && SELS.size <= 1) return dropB(bl.id);
  const clips = selSegs().filter(x => x.kind === 'clip' && x.placed);
  if (!clips.length) return toast('Select a clip (or several) first: B puts them over the video, starting at the playhead');
  if (clips.some(x => T >= x.placed.start - 1e-3 && T < x.placed.end)) return toast('Put the playhead where they should start: click the ruler over the part of the main track they go on, then press B (or drag them up onto V2)');
  liftSegs(clips.map(x => x.id), snapTo(T, P.timeline.filter(x => x.placed).flatMap(x => [x.placed.start, x.placed.end])));   // (a playhead a hair off a cut means the cut)
}
function renderVideoInspector(el, b, close) {
  const zone = speedZone(b);
  el.innerHTML = `<h3>${b.take ? 'You, on camera' : 'Over the video'} <span class="sub" title="${esc(b.file)}">${esc(b.file.replace(/^clips\//, ''))}</span> ${close}</h3><div class="muted" style="margin:-6px 0 12px">${fmt(b.duration)} · covers the picture; the main track's sound carries on</div>` +
    field('Starts at', `<div class="inline"><input type="text" id="bAt" value="${fmt(b.at, 2)}"><button class="link" id="bAtPh" title="move it to the playhead">← playhead</button></div>`) +
    field('In → out (in the clip)', `<div class="inline"><input type="text" id="bIn" value="${fmt(b.in || 0, 2)}"><span class="muted">→</span><input type="text" id="bOut" value="${fmt(b.out || 0, 2)}"></div>`) +
    field('Speed', speedControl('bSpeed', b.speed || 1) + (zone === 'slow' ? `<span class="speedwarn">⚠ Slow to export at ${fmtSpeed(b.speed)}. <button class="link" id="bQuick">Use ${fmtSpeed(b.smooth_speed)}</button> — just as smooth.</span>` : '')) +
    field('Its own sound', `<div class="inline"><input type="range" id="bVol" min="0" max="1.5" step="0.05" value="${b.volume || 0}"><span class="muted" id="bVolLbl">${b.volume > 0 ? Math.round(b.volume * 100) + '%' : 'off'}</span></div>`) +
    field('Where', `<select id="bLayout">${[['full', 'The whole picture'], ['corner:br', 'In a frame, bottom right'], ['corner:bl', 'In a frame, bottom left'], ['corner:tr', 'In a frame, top right'], ['corner:tl', 'In a frame, top left']].map(([x, l]) => `<option value="${x}" ${x === (b.box ? 'corner:' + ((b.box[1] > 0.5 ? 'b' : 't') + (b.box[0] > 0.5 ? 'r' : 'l')) : 'full') ? 'selected' : ''}>${l}</option>`).join('')}</select>`) +
    field('Picture', `<select id="bFit"><option value="contain" ${b.fit !== 'cover' ? 'selected' : ''}>Whole picture</option><option value="cover" ${b.fit === 'cover' ? 'selected' : ''}>Fill the frame (crop)</option></select>`) +
    field('Comes and goes with', `<select id="bFade">${[[0, 'a cut'], [0.25, 'a quick dissolve (¼ s)'], [0.5, 'a dissolve (½ s)'], [1, 'a slow dissolve (1 s)']].map(([x, l]) => `<option value="${x}" ${Math.abs((b.fade || 0) - x) < 0.01 ? 'selected' : ''}>${l}</option>`).join('')}</select>`) +
    `<div class="sep"></div><div class="actions"><button class="link" id="bSplit" title="Split this video at the playhead into two pieces that play on from each other">✂ Split at playhead</button><button class="link" id="bDrop" title="Put it into the main track at the time it starts: what is under it comes after it (B)">⬇ Into the main track</button><span class="spacer"></span><button class="link danger" id="bDel" title="⌫">Delete</button></div>`;
  $('#inspClose').onclick = () => select(null);
  const patch = body => patchB(b.id, body);
  const enter = id => { const x = $(id); if (x) x.onkeydown = e => { if (e.key === 'Enter') e.target.blur(); }; };
  $('#bAt').onchange = e => patch({ at: e.target.value }); enter('#bAt');
  $('#bAtPh').onclick = () => patch({ at: T });
  $('#bIn').onchange = e => patch({ in: e.target.value }); enter('#bIn'); $('#bOut').onchange = e => patch({ out: e.target.value }); enter('#bOut');
  bindSpeed('bSpeed', x => patch({ speed: x }));
  if ($('#bQuick')) $('#bQuick').onclick = () => patch({ speed: b.smooth_speed });
  $('#bVol').oninput = e => { $('#bVolLbl').textContent = +e.target.value > 0 ? Math.round(e.target.value * 100) + '%' : 'off'; };
  $('#bVol').onchange = e => patch({ volume: +e.target.value });
  $('#bFit').onchange = e => patch({ fit: e.target.value });
  $('#bLayout').onchange = e => patch({ layout: e.target.value });
  $('#bFade').onchange = e => patch({ fade: +e.target.value });
  $('#bSplit').onclick = () => splitB(b);
  $('#bDrop').onclick = () => dropB(b.id);
  $('#bDel').onclick = () => guard(async () => { setProject(await api('DELETE', `/api/projects/${P.name}/videos/${b.id}`)); SELS.delete(b.id); selB = null; renderInspector(); });
}
// a sound block on A2 / VO: a click selects it (⌘ / ⇧ add it to the selection), a drag moves it in time
// (snapping to the playhead); the time it lands on is written as its `at`
function voDrag(d, v) {
  dragOn(d, {
    down: e => ({ x0: e.clientX, moved: false, nat: v.at, e0: e }),
    move: (ev, c) => {
      const dx = ev.clientX - c.x0; if (!c.moved && Math.abs(dx) < 4) return; c.moved = true;
      c.nat = clamp(xToT(tToX(v.at) + dx), 0, Math.max(0, total() - 0.05));
      if (Math.abs(tToX(c.nat) - tToX(T)) < 8) c.nat = T;
      d.style.left = `${tToX(c.nat)}px`; $('span', d).textContent = fmt(c.nat);
    },
    up: (ev, c) => {
      if (!c.moved) { const md = mods(c.e0); selectVo(v.id, { toggle: md.toggle || md.range }); if (!md.toggle && !md.range) seek(v.at, true); return; }
      if (Math.abs(c.nat - v.at) < 0.005) { renderTimeline(); return; }
      patchVo(v.id, { at: c.nat });
    },
  });
}
function updatePlayhead() {
  const x = tToX(T), ph = $('#playhead');
  ph.style.left = `${x}px`; ph.classList.toggle('hidden', !P.timeline.length);
  $('#tNow').textContent = fmt(T); $('#tTotal').textContent = fmt(total());
  const tl = $('#tl');
  if (!TL.dragging && (x < tl.scrollLeft + 8 || x > tl.scrollLeft + tl.clientWidth - 40)) tl.scrollLeft = Math.max(0, playing ? x - 60 : x - tl.clientWidth / 2);
  if (MK.in != null && MK.out == null) renderMarks();   // an open range follows the playhead
  updateCtx();
}
// the selected audio layer when the playhead is inside it: ✂ then splits the layer rather than the clip
function voUnderPlayhead() {
  const v = (P.voiceovers || []).find(x => x.id === selVo);
  return v && T > v.at + 0.1 && T < v.at + (v.duration || 0) - 0.1 ? v : null;
}
async function splitVo(v) {
  if (!voUnderPlayhead() || voUnderPlayhead().id !== v.id) return toast('Put the playhead inside the sound to split it');
  await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/voiceovers/${v.id}/split`, { at: T })); renderTimeline(); renderInspector(); toast('Split: two pieces that play on from each other'); });
}
function updateCtx() {
  const L = locate(T); const overClip = L && L.seg.kind === 'clip' && L.off > 0.15 && L.seg.placed.duration - L.off > 0.15;
  const lyr = [...(P.voiceovers || []).map(v => [v.at, v.at + (v.duration || 0)]), ...(P.videos || []).map(b => [b.at, b.end])].some(([a, e]) => T > a + 0.1 && T < e - 0.1);
  const bl = bOf(selB), blUnder = !!bl && T > bl.at + 0.1 && T < bl.end - 0.1;
  $('[data-act=split]').disabled = LINKED() ? !(overClip || lyr) : (!overClip && !voUnderPlayhead() && !blUnder);
  $('[data-act=split]').title = LINKED() ? 'Split everything under the playhead: the clip, the narration and sounds, the videos over the video (S)' : voUnderPlayhead() ? 'Split the selected sound at the playhead' : blUnder ? 'Split the selected video at the playhead' : 'Split the clip at the playhead';
}

// ---- in / out marks, in timeline time: I / O set them, ⌫ cuts that part out, K keeps only it
const MK = { in: null, out: null };
function markRange() {
  if (MK.in == null || MK.out == null) return null;
  const a = Math.min(MK.in, MK.out), b = Math.max(MK.in, MK.out);
  return b - a >= 0.04 ? [a, b] : null;
}
function renderMarks() {
  const band = $('#range'), chip = $('#rangeChip');
  if (!P || (MK.in == null && MK.out == null)) { band.classList.add('hidden'); chip.classList.add('hidden'); return; }
  const live = MK.in != null && MK.out == null;
  const a = MK.in ?? MK.out, b = MK.out ?? Math.max(MK.in, T);
  const x0 = tToX(Math.min(a, b)), x1 = tToX(Math.max(a, b));
  band.classList.remove('hidden'); band.classList.toggle('live', live); band.classList.toggle('single', MK.in == null);
  band.style.left = `${x0}px`; band.style.width = `${Math.max(0, x1 - x0)}px`;
  const r = markRange();
  chip.classList.remove('hidden');
  $('#rangeLbl').textContent = r ? `${fmt(r[1] - r[0])} marked` : MK.in != null ? 'In set · O at the end' : 'Out set · I at the start';
  $$('[data-act=keepRange], [data-act=cutRange]', chip).forEach(x => { x.disabled = !r; });
}
function setMark(which, t) {
  if (!P || !P.timeline.length) return;
  t = clamp(t, 0, total());
  if (which === 'in') { MK.in = t; if (MK.out != null && MK.out <= t + 0.04) MK.out = null; }
  else { MK.out = t; if (MK.in != null && MK.in >= t - 0.04) MK.in = null; }
  renderMarks();
}
function clearMarks() { MK.in = MK.out = null; renderMarks(); }
function markClip() { const L = locate(T); if (!L) return; MK.in = L.seg.placed.start; MK.out = L.seg.placed.end; renderMarks(); }
async function cutRange() {
  const r = markRange(); if (!r) return toast('Mark the part to cut first: I at its start, O at its end');
  stop();
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/cut`, { start: r[0], end: r[1], linked: LINKED() }); MK.in = MK.out = null; setProject(p); seek(r[0], true); toast(`Cut out ${fmt(p.removed)} · ⌘Z undoes`); });
}
async function keepRange() {
  const r = markRange(); if (!r) return toast('Mark the part to keep first: I at its start, O at its end');
  stop();
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/keep`, { start: r[0], end: r[1] }); MK.in = MK.out = null; setProject(p); seek(p.at, true); toast(`Kept the marked part, trimmed ${fmt(p.removed)} · ⌘Z undoes`); });
}

// ---- scrubbing: the ruler and the playhead's red head; shift-drag on the ruler marks a range
function dragOn(el, { down, move, up }) {
  el.addEventListener('pointerdown', e => {
    if (e.button !== 0) return;
    const ctx = down(e); if (ctx === false) return;
    e.preventDefault(); e.stopPropagation(); TL.dragging = true;
    try { el.setPointerCapture(e.pointerId); } catch { }
    const mv = ev => move && move(ev, ctx);
    const end = ev => { el.removeEventListener('pointermove', mv); el.removeEventListener('pointerup', end); el.removeEventListener('pointercancel', end); TL.dragging = false; if (up) up(ev, ctx); if (TL.pending) { TL.pending = false; renderTimeline(); } };
    el.addEventListener('pointermove', mv); el.addEventListener('pointerup', end); el.addEventListener('pointercancel', end);
  });
}
const scrubState = { was: false };
const scrubStart = () => { scrubState.was = playing; stop(); };
const scrubEnd = () => { if (scrubState.was) play(); };
// The ruler: a *click* (press + release without moving) jumps the playhead to that point. Dragging
// scrubs only while paused; while playing the playhead stays put until you let go, so a hand that
// drifts never moves it. A faint red ghost line (#ghost) follows the mouse to show where a click lands.
dragOn($('#ruler'), {
  down: e => { if (!P || !P.timeline.length) return false; const t = xToT(contentX(e)); if (e.shiftKey) { MK.in = MK.out = t; renderMarks(); return { from: t }; } return { x0: e.clientX, scrub: false }; },
  move: (ev, c) => {
    const t = xToT(contentX(ev));
    if (c.from != null) { MK.in = Math.min(c.from, t); MK.out = Math.max(c.from, t); renderMarks(); if (!playing) seek(t); return; }
    if (!c.scrub && !playing && Math.abs(ev.clientX - c.x0) > 4) { c.scrub = true; scrubStart(); }
    if (c.scrub) seek(t); else ghostAt(contentX(ev));
  },
  up: (ev, c) => { if (c.from != null) { if (!markRange()) clearMarks(); return; } if (c.scrub) { scrubEnd(); return; } seek(xToT(contentX(ev)), true); },
});
dragOn($('#playhead .head'), { down: () => { scrubStart(); return {}; }, move: ev => seek(xToT(contentX(ev))), up: scrubEnd });
for (const side of ['l', 'r']) dragOn($(`#range .edge.${side}`), {
  down: () => { const r = markRange(); if (!r) return false; stop(); return { other: side === 'l' ? r[1] : r[0] }; },
  move: (ev, c) => { const t = xToT(contentX(ev)); if (side === 'l') { MK.in = Math.min(t, c.other - 0.05); MK.out = c.other; } else { MK.in = c.other; MK.out = Math.max(t, c.other + 0.05); } renderMarks(); if (!playing) seek(t); },
});
function ghostAt(x) {   // the "where a click would take you" line + time label; null hides it
  const hv = $('#hoverTime'), g = $('#ghost');
  if (x == null || !P || !P.timeline.length) { if (hv) hv.classList.add('hidden'); g.classList.add('hidden'); return; }
  x = clamp(x, 0, TL.W || x); g.classList.remove('hidden'); g.style.left = `${x}px`;
  if (hv) { hv.classList.remove('hidden'); hv.style.left = `${x}px`; hv.textContent = fmt(xToT(x)); }
}
$('#tl').addEventListener('pointermove', e => {
  if (TL.dragging || !(e.target.closest && e.target.closest('#tlInner')) || e.target.closest('#playhead')) return ghostAt(null);
  ghostAt(contentX(e));
});
$('#tl').addEventListener('pointerleave', () => ghostAt(null));
$('#track').addEventListener('pointerdown', e => { if (e.target === $('#track') || e.target.id === 'tlEmpty') select(null); });

// ---- zoom and scale
function setZoom(z, anchorT = T, anchorClientX = null) {
  const tl = $('#tl');
  const sx = anchorClientX != null ? anchorClientX - tl.getBoundingClientRect().left : tToX(anchorT) - tl.scrollLeft;
  TL.zoom = clamp(z, 1, 80); renderTimeline();
  tl.scrollLeft = Math.max(0, tToX(anchorT) - sx);
}
$('#zoomIn').onclick = () => setZoom(TL.zoom * 1.5);
$('#zoomOut').onclick = () => setZoom(TL.zoom / 1.5);
$('#zoomFit').onclick = () => setZoom(1);
$('#tl').addEventListener('wheel', e => { if (!(e.metaKey || e.ctrlKey)) return; e.preventDefault(); setZoom(TL.zoom * (e.deltaY < 0 ? 1.2 : 1 / 1.2), xToT(contentX(e)), e.clientX); }, { passive: false });
function updateScaleBtn() {
  const b = $('#scaleBtn'); b.textContent = TL.log ? 'Log' : 'Linear';
  b.title = TL.log ? 'Clip widths follow log(length) so short clips stay visible. Click for true-length widths.' : 'Clip widths are proportional to length. Click for log widths (short clips stay visible).';
}
$('#scaleBtn').onclick = () => { TL.log = !TL.log; lsSet('kv.tlScale', TL.log ? 'log' : 'linear'); updateScaleBtn(); if (P) setZoom(TL.zoom); };
updateScaleBtn();

function trimDrag(e, s, which) {
  e.preventDefault(); e.stopPropagation(); stop(); select(s.id);
  const b = e.currentTarget.closest('.block'); const x0 = e.clientX; const m = s.media || {}; const dur = m.duration || s.placed.src_out;
  const blk = TL.blocks.find(k => k.s.id === s.id); const k = blk ? pxPerSecIn(blk) : 20;   // px per timeline second in this block
  const left0 = parseFloat(b.style.left), width0 = parseFloat(b.style.width), spd = s.speed || 1;
  const in0 = s.placed.src_in, out0 = s.placed.src_out; let nin = in0, nout = out0;
  const h = e.currentTarget; try { h.setPointerCapture(e.pointerId); } catch { } TL.dragging = true;
  const phSrc = (T >= s.placed.start && T <= s.placed.end) ? in0 + (T - s.placed.start) * spd : null;  // snap target
  h.onpointermove = ev => {
    const ds = (ev.clientX - x0) / k * spd;
    if (which === 'in') {
      nin = clamp(in0 + ds, 0, out0 - 0.2);
      if (phSrc != null && Math.abs(nin - phSrc) / spd * k < 8) nin = phSrc;
      const dx = (nin - in0) / spd * k;
      VP.showSource(s, nin); b.style.left = `${left0 + dx}px`; b.style.width = `${Math.max(8, width0 - dx)}px`;
    } else {
      nout = clamp(out0 + ds, in0 + 0.2, dur);
      if (phSrc != null && Math.abs(nout - phSrc) / spd * k < 8) nout = phSrc;
      VP.showSource(s, nout); b.style.width = `${Math.max(8, width0 + (nout - out0) / spd * k)}px`;
    }
    $('.meta', b).textContent = fmt((nout - nin) / spd);
  };
  h.onpointerup = () => {
    h.onpointermove = h.onpointerup = null; TL.dragging = false;
    if (Math.abs(nin - in0) < 0.01 && Math.abs(nout - out0) < 0.01) { renderTimeline(); VP.sync(T, true); return; }
    patchSeg(s.id, which === 'in' ? { in: nin } : { out: nout }).then(() => { const ns = seg(); if (ns) seek(which === 'in' ? ns.placed.start : Math.max(ns.placed.start, ns.placed.end - 0.05), true); });
  };
}
async function onDrop(e, targetId) {
  const segId = e.dataTransfer.getData('text/seg'); if (!segId) return;
  const ids = P.timeline.map(s => s.id); let at = targetId ? ids.indexOf(targetId) : ids.length;
  if (targetId) { const r = e.currentTarget.getBoundingClientRect(); if (e.clientX > r.left + r.width / 2) at++; }
  // a selected block drags the whole selection (and groups) along, in their order
  const moving = SELS.has(segId) ? ids.filter(i => SELS.has(i)) : groupOf(segId);
  if (!moving.length || moving.includes(targetId)) return;
  at -= ids.slice(0, at).filter(i => moving.includes(i)).length;
  const rest = ids.filter(i => !moving.includes(i)); rest.splice(at, 0, ...moving);
  await guard(async () => setProject(await api('POST', `/api/projects/${P.name}/reorder`, { ids: rest })));
}
// ---- selection. A click selects one clip (and its group); ⌘-click adds it to / takes it out of the selection;
// ⇧-click selects every clip between the last one clicked and this one. SELS holds the ids, `sel` is the
// clip the inspector and the keyboard act on, `selVo` the sound (A2 / narration) they act on.
let selAnchor = null;
const groupOf = id => { const s = P.timeline.find(x => x.id === id); return s && s.group ? P.timeline.filter(x => x.group === s.group).map(x => x.id) : [id]; };
const selSegs = () => P ? P.timeline.filter(s => SELS.has(s.id)) : [];
const selVos = () => P ? (P.voiceovers || []).filter(v => SELS.has(v.id)) : [];
const selBs = () => P ? (P.videos || []).filter(b => SELS.has(b.id)) : [];
const bOf = id => P ? (P.videos || []).find(b => b.id === id) : null;
const mods = e => ({ toggle: e.metaKey || e.ctrlKey, range: e.shiftKey });
const groupColor = tag => `hsl(${(parseInt(String(tag).replace(/\D/g, '') || '1', 10) * 67) % 360} 70% 55%)`;
function paintSelection() {
  $$('#track .block, #atrack .ablk, #lanes .vo, #lanes .snd, #v2Lane .bblk').forEach(b => b.classList.toggle('selected', SELS.has(b.dataset.id)));
  $$('#lanes .st, #lanes .mu, #imgLane .imgblk').forEach(x => x.classList.remove('selected'));
}
function selectionChanged() { if (sel && !SELS.has(sel)) sel = (selSegs()[0] || {}).id || null; if (selVo && !SELS.has(selVo)) selVo = (selVos()[0] || {}).id || null; if (selB && !SELS.has(selB)) selB = (selBs()[0] || {}).id || null; if (P) setTimeout(() => VP.sync(T), 0); paintSelection(); renderInspector(); updateCtx(); }
function select(id, { toggle = false, range = false } = {}) {
  selSting = selImg = null; selMusic = false;
  if (id == null) { SELS.clear(); sel = selB = selVo = selAnchor = null; }
  else if (range && selAnchor && P.timeline.some(x => x.id === selAnchor)) {
    const ids = P.timeline.map(x => x.id), a = ids.indexOf(selAnchor), b = ids.indexOf(id);
    if (!toggle) { SELS.clear(); selVo = selB = null; }
    ids.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(x => groupOf(x).forEach(y => SELS.add(y)));
    sel = id;
  } else if (toggle) {
    if (SELS.has(id)) groupOf(id).forEach(x => SELS.delete(x));
    else { groupOf(id).forEach(x => SELS.add(x)); sel = id; selAnchor = id; }
  } else { SELS.clear(); selVo = selB = null; groupOf(id).forEach(x => SELS.add(x)); sel = id; selAnchor = id; }
  selectionChanged();
}
function selectVo(id, { toggle = false } = {}) {
  selSting = selImg = null; selMusic = false;
  if (toggle && SELS.has(id)) SELS.delete(id);
  else { if (!toggle) { SELS.clear(); sel = selB = null; } SELS.add(id); selVo = id; }
  selectionChanged();
}
// a video on the track above (V2): selected like a sound
function selectB(id, { toggle = false } = {}) {
  selSting = selImg = null; selMusic = false;
  if (toggle && SELS.has(id)) SELS.delete(id);
  else { if (!toggle) { SELS.clear(); sel = selVo = null; } SELS.add(id); selB = id; }
  selectionChanged();
}
function selectAll() { if (!P) return; SELS.clear(); P.timeline.forEach(s => SELS.add(s.id)); sel = P.timeline.length ? P.timeline[P.timeline.length - 1].id : null; selVo = selB = null; selectionChanged(); }
// ---- what the selection can do together (one undo step each)
const patchSegs = (ids, patch) => guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/segments/patch`, { ids, patch })); });
const patchB = (id, body) => guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/videos/${id}`, body)); });
// "All tracks" (on unless switched off): Split, Cut out and Delete go through every track at once — the clip,
// the narration and sounds over it, the videos over the video — so everything stays in step, as with a
// razor and a ripple delete across all tracks. Off: an edit touches only the clip (or the selected sound).
const LINKED = () => lsGet('kv.linked', '1') !== '0';
function paintLinked() {
  const b = $('#linkedBtn'); if (!b) return; const on = LINKED();
  b.classList.toggle('on', on); b.textContent = on ? '⛓ All tracks' : '⛓ One track';
  b.title = on ? 'Split, Cut out and Delete go through every track: the clip, the narration and sounds over it, and the videos over the video, so they stay in step. Click to edit one track at a time.'
    : 'Split, Cut out and Delete touch only the clip (or the selected sound / video); what is over it stays as it is. Click to edit every track together.';
}
const patchVo = (id, body) => guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/voiceovers/${id}`, body)); });
async function removeSel() {
  const ids = [...SELS]; if (!ids.length) return;
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/remove`, { ids, linked: LINKED() }); SELS.clear(); sel = selB = selVo = null; setProject(p); toast(`Deleted ${p.removed}${p.also ? ` and what was over ${p.removed > 1 ? 'them' : 'it'} (${p.also})` : ''} · ⌘Z undoes`); });
}
async function groupSel() {
  const ids = selSegs().map(s => s.id); if (ids.length < 2) return toast('Select two or more clips first (⇧-click a range, ⌘-click to add)');
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/group`, { ids }); setProject(p); toast(`Grouped: they now select and move together · ⇧⌘G ungroups`); });
}
async function ungroupSel() {
  const ids = selSegs().filter(s => s.group).map(s => s.id); if (!ids.length) return toast('Nothing grouped is selected');
  await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/segments/ungroup`, { ids })); toast('Ungrouped'); });
}
const unlinkSeg = id => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/${id}/unlink`); setProject(p); toast('Sound unlinked: it is its own block on A2 now — drag it, or ⌘L on it to link it back'); });
const linkVo = id => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/voiceovers/${id}/link`); if (SELS.has(id)) { SELS.delete(id); SELS.add(p.seg_id); sel = p.seg_id; selVo = null; } setProject(p); toast('Sound linked back to its clip'); });
async function toggleLinkSel() {
  const segs = selSegs().filter(s => s.kind === 'clip' && s.media && s.media.has_audio), vos = selVos().filter(v => (v.kind || 'voice') === 'clip' && v.from_present);
  const toUnlink = segs.filter(s => !s.audio_unlinked), toLink = [...vos, ...segs.filter(s => s.audio_unlinked && !vos.some(v => v.id === s.audio_unlinked)).map(s => ({ id: s.audio_unlinked }))];
  if (!toUnlink.length && !toLink.length) return toast('Select a clip with sound (⌘L unlinks it) or an unlinked sound on A2 (⌘L links it back)');
  if (toUnlink.length) { for (const s of toUnlink) await unlinkSeg(s.id); }
  else for (const v of toLink) await linkVo(v.id);
}
async function moveSelection(d) {
  const moving = P.timeline.filter(s => SELS.has(s.id)).map(s => s.id); if (!moving.length) return;
  const ids = P.timeline.map(s => s.id), rest = ids.filter(i => !moving.includes(i));
  const first = ids.indexOf(moving[0]), last = ids.indexOf(moving[moving.length - 1]);
  const at = d < 0 ? rest.indexOf(ids[first - 1]) : rest.indexOf(ids[last + 1]) + 1;   // hop over the neighbour
  if ((d < 0 && first === 0) || (d > 0 && last === ids.length - 1)) return;
  rest.splice(Math.max(0, at), 0, ...moving);
  await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/reorder`, { ids: rest })); const ns = seg(); if (ns && ns.placed) seek(ns.placed.start, true); });
}

// the recorder's preview shows a calibrated camera straightened (the config `lenses` entry its label falls under)
async function recPreviewLens() {
  const v = $('#recPreview'); if (!v) return;
  const cam = selectedCamLabel(); let k = null;
  if (cam) {
    try {
      const cfg = await api('GET', '/api/settings');
      const hit = (cfg.lenses || []).find(l => { const m = String(l.match || ''); if (!m) return false; if (cam.toLowerCase().includes(m.toLowerCase())) return true; try { return new RegExp(m, 'i').test(cam); } catch { return false; } });
      if (hit) k = { k1: hit.k1, k2: hit.k2 };
    } catch { }
  }
  if ($('#recPreview') === v) VP.lensApply(v, k, 'contain');
  const line = $('#recLens');
  if (line && cam) {
    line.innerHTML = k ? `Lens straightened (k1 ${k.k1}, k2 ${k.k2})` : `Lens not measured yet · <a href="#" id="recLensCal">straighten it…</a>`;
    const a = $('#recLensCal'); if (a) a.onclick = e => { e.preventDefault(); closeSheet(); openCalibration(cam); };
  } else if (line) line.textContent = '';
}
// ================================================================== lens calibration
// The printed checkerboard (/calibration) is held in front of the camera; every frame goes to the server, each
// distinct view of the board adds its rows and columns as lines that should be straight, and once the 3×3 grid is
// covered the k1/k2 that straighten them is fitted (calib.py) and shown live through the player's lens shader.
// "Save" keeps it in config `lenses` under the camera's label: every take from it is corrected from then on.
const CAL = { id: null, stream: null, timer: 0, busy: false, fit: null, cam: '', devices: [], dead: false };
async function openCalibration(camLabel) {
  let devices = [];
  try { devices = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput'); } catch { }
  if (!devices.length || !devices[0].label) {   // labels only come after a permission grant: ask once, then list again
    try { const tmp = await navigator.mediaDevices.getUserMedia({ video: true }); tmp.getTracks().forEach(t => t.stop()); devices = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'videoinput'); } catch (e) { return toast('No camera: ' + e.message, true); }
  }
  CAL.devices = devices;
  const pick = devices.find(d => d.label === camLabel) || devices.find(d => camLabel && d.label.toLowerCase().includes(camLabel.toLowerCase().split(' ')[0])) || devices.find(d => d.deviceId === lsGet('kv.cam', '')) || devices[0];
  const cells = Array.from({ length: 9 }, (_, i) => `<i data-i="${i}"></i>`).join('');
  sheet(`<h2>Straighten a camera</h2>
    <div class="calib">
      <div class="calib-cam"><video id="calVid" autoplay playsinline muted></video><div class="calib-grid" id="calGrid">${cells}</div><svg id="calPts" viewBox="0 0 100 100" preserveAspectRatio="none"></svg><div id="calBadge" class="calib-badge">starting the camera…</div></div>
      <div class="calib-side">
        ${field('Camera', `<select id="calCam">${devices.map(d => `<option value="${esc(d.deviceId)}" ${d === pick ? 'selected' : ''}>${esc(d.label || 'camera')}</option>`).join('')}</select>`)}
        <ol class="calib-steps">
          <li><a href="/calibration" target="_blank" rel="noopener">Print the checkerboard</a> (landscape, 100 %) and tape it to something flat — or open that page on a phone or tablet and hold the screen up.</li>
          <li>Hold it so it fills about a quarter of the picture, tilted a little, and move it around until every square of the grid is green. The edges and corners decide the fit.</li>
          <li>The correction appears on its own and the picture switches to the straightened view. <b>Save</b> keeps it for this camera.</li>
        </ol>
        <div id="calStatus" class="muted calib-status">Looking for the board…</div>
        <div id="calResult" class="calib-result hidden"></div>
      </div>
    </div>
    <div class="foot"><label class="check" id="calLiveWrap" style="margin:0;display:none"><input type="checkbox" id="calLive" checked><span>Show corrected</span></label><button class="link" id="calSolve" disabled>Measure now</button><span class="spacer"></span><button class="link" data-close>Cancel</button><button class="primary" id="calSave" disabled>Save for this camera</button></div>`, { xl: true });
  sheetOnClose = calStop;
  $('#calCam').onchange = () => calStart($('#calCam').value);
  $('#calSolve').onclick = () => calSolve();
  $('#calSave').onclick = () => guard(async () => {
    const r = await api('POST', `/api/calibration/${CAL.id}/save`, { cam: CAL.cam });
    toast(`Saved: takes from “${CAL.cam}” are straightened (k1 ${r.saved.k1}, k2 ${r.saved.k2})`);
    closeSheet(); await refresh();
  });
  $('#calLive').onchange = () => calShowLive();
  await calStart(pick ? pick.deviceId : '');
}
async function calStart(deviceId) {
  calStopStream();
  CAL.fit = null; CAL.dead = false; $('#calResult').classList.add('hidden'); $('#calSave').disabled = true; $('#calLiveWrap').style.display = 'none';
  $$('#calGrid i').forEach(i => i.className = ''); $('#calPts').innerHTML = '';
  try {
    CAL.stream = await navigator.mediaDevices.getUserMedia({ video: { deviceId: deviceId ? { exact: deviceId } : undefined, width: { ideal: 1280 }, height: { ideal: 720 } } });
  } catch (e) { $('#calBadge').textContent = 'cannot open the camera: ' + e.message; return; }
  const tr = CAL.stream.getVideoTracks()[0];
  CAL.cam = tr.label || ($('#calCam').selectedOptions[0] || {}).textContent || '';
  const v = $('#calVid'); v.srcObject = CAL.stream; VP.lensApply(v, null);
  const r = await api('POST', '/api/calibration/start', { cam: CAL.cam }); CAL.id = r.id;
  $('#calBadge').textContent = 'show the whole checkerboard to the camera';
  CAL.timer = setInterval(calTick, 650);
}
function calStopStream() { clearInterval(CAL.timer); CAL.timer = 0; if (CAL.stream) { CAL.stream.getTracks().forEach(t => t.stop()); CAL.stream = null; } }
function calStop() { calStopStream(); const v = $('#calVid'); if (v) VP.lensApply(v, null); CAL.id = null; CAL.dead = true; }
async function calTick() {
  const v = $('#calVid'); if (!v || CAL.busy || CAL.dead || !CAL.id || v.readyState < 2 || !v.videoWidth) return;
  CAL.busy = true;
  try {
    const W = Math.min(1280, v.videoWidth), H = Math.round(W * v.videoHeight / v.videoWidth);
    const c = CAL.canvas || (CAL.canvas = document.createElement('canvas')); c.width = W; c.height = H;
    c.getContext('2d').drawImage(v, 0, 0, W, H);
    const blob = await new Promise(res => c.toBlob(res, 'image/jpeg', 0.85));
    const r = await fetch(`/api/calibration/${CAL.id}/frame`, { method: 'POST', body: blob, headers: { 'Content-Type': 'image/jpeg' } });
    if (!r.ok) throw new Error((await r.json()).detail || r.statusText);
    const st = await r.json();
    if (CAL.dead) return;
    $$('#calGrid i').forEach((el, i) => el.className = st.coverage[i] ? 'on' : '');
    $('#calBadge').textContent = st.found ? (st.accepted ? `board ${st.boards} ✓` : 'board found — move it somewhere new') : 'no complete board in view';
    $('#calBadge').classList.toggle('ok', st.found);
    const svg = $('#calPts'); svg.innerHTML = st.found ? st.corners.map(([x, y]) => `<circle cx="${(x / st.width * 100).toFixed(2)}" cy="${(y / st.height * 100).toFixed(2)}" r="0.6"/>`).join('') : '';
    const done = st.coverage.every(Boolean);
    $('#calStatus').textContent = `${st.boards} view${st.boards === 1 ? '' : 's'} of the board · ${done ? 'the whole frame is covered' : st.hint}`;
    $('#calSolve').disabled = !st.ready;
    $('#calSolve').textContent = CAL.fit ? 'Measure again' : 'Measure now';
    // the running estimate (refined after every new view) goes onto the live picture straight away
    if (st.fit && st.accepted) calShowFit(st.fit);
    // enough views spread over the frame: the full measurement (and again as more views come in)
    const want = done ? 6 : 14;
    if (st.boards >= want && st.accepted && (!CAL.fit || CAL.fit.provisional || st.boards >= CAL.fit.boards + 3)) await calSolve();
  } catch (e) { console.error(e); $('#calBadge').textContent = e.message; }
  finally { CAL.busy = false; }
}
async function calSolve() {
  if (!CAL.id) return;
  const r = await api('POST', `/api/calibration/${CAL.id}/solve`).catch(e => { toast(e.message, true); return null; });
  if (!r || !r.fit || CAL.dead) return;
  calShowFit(r.fit);
}
// a fit (the running estimate, or the full measurement): numbers in the panel, the live picture straightened
function calShowFit(f) {
  CAL.fit = f;
  const box = $('#calResult'); box.classList.remove('hidden');
  const weak = f.improvement < 0.5 || f.rms_before < 0.25, covered = f.coverage.every(Boolean);
  box.innerHTML = `<div class="calib-k"><b>k1 ${f.k1 >= 0 ? '+' : ''}${f.k1.toFixed(3)}</b> · <b>k2 ${f.k2 >= 0 ? '+' : ''}${f.k2.toFixed(3)}</b>${f.provisional ? ' <span class="muted">estimate so far — keep moving the board</span>' : ''}</div>
    <div class="muted">Lines were ${f.rms_before.toFixed(2)} px off straight, now ${f.rms_after.toFixed(2)} px (${Math.round(f.improvement * 100)}% straighter, ${f.boards} view${f.boards === 1 ? '' : 's'}). The picture shows the result.${weak && covered ? ' That is a small change — this lens is nearly straight already, or the board was not near the edges.' : ''}${covered ? '' : ' Cover the rest of the grid for a better fit.'}</div>`;
  $('#calSave').disabled = false; $('#calLiveWrap').style.display = ''; $('#calSolve').textContent = 'Measure again';
  calShowLive();
}
function calShowLive() { const v = $('#calVid'); if (!v || !CAL.fit) return; VP.lensApply(v, $('#calLive').checked ? { k1: CAL.fit.k1, k2: CAL.fit.k2 } : null, 'contain'); }

// ================================================================== edits
async function patchSeg(id, body) { return guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/segments/${id}`, body)); }); }
async function patchProject(body) { return guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}`, body)); }); }
async function undo() { if (!P.can_undo) return; await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/undo`)); toast('Undo'); }); }
async function redo() { if (!P.can_redo) return; await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/redo`)); toast('Redo'); }); }
$('#undoBtn').onclick = undo; $('#redoBtn').onclick = redo;
const ctxActions = {
  split: () => {
    if (LINKED()) {      // the razor through every track
      if ($('[data-act=split]').disabled) return toast('Nothing to split here: put the playhead inside a clip, a sound or a video over the video');
      return guard(async () => { const p = await api('POST', `/api/projects/${P.name}/split`, { time: T, all: true }); setProject(p); toast(p.pieces > 1 ? `Split ${p.pieces} tracks here · ⌘Z undoes` : 'Split · ⌘Z undoes'); });
    }
    const v = voUnderPlayhead(); if (v) return splitVo(v);
    const bl = bOf(selB); if (bl && T > bl.at + 0.1 && T < bl.end - 0.1) return splitB(bl);
    if ($('[data-act=split]').disabled) return toast('Put the playhead inside a clip (or select a sound it is inside) to split it'); guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/split`, { time: T })); });
  },
  linked: () => { lsSet('kv.linked', LINKED() ? '0' : '1'); paintLinked(); updateCtx(); toast(LINKED() ? 'Split, Cut out and Delete now go through every track' : 'Split, Cut out and Delete now touch one track at a time'); },
  keepRange: () => keepRange(),
  cutRange: () => cutRange(),
  clearRange: () => clearMarks(),
  title: () => titleAt(T),
  trimStart: () => { const L = locate(T); if (L && L.seg.kind === 'clip') patchSeg(L.seg.id, { in: L.seg.placed.src_in + L.off * (L.seg.speed || 1) }).then(() => seek(L.seg.placed.start, true)); },
  trimEnd: () => { const L = locate(T); if (L && L.seg.kind === 'clip') patchSeg(L.seg.id, { out: L.seg.placed.src_in + L.off * (L.seg.speed || 1) }); },
  music: () => { selMusic = true; SELS.clear(); sel = selB = selVo = selSting = selImg = null; renderInspector(); renderTimeline(); if (!(P.music && P.music.file)) pickMusic(); },
  musicMenu: () => musicMenu($('[data-act=musicMenu]')),
};
$$('#ctx [data-act]').forEach(b => b.onclick = () => ctxActions[b.dataset.act]());
paintLinked();
function titleAt(t) {
  sheet(`<h2>Cut to a title card at ${fmt(t)}</h2>
    ${field('Title', '<input id="m_t" type="text" placeholder="Lunch">')}${field('Subtitle', '<input id="m_s" type="text" placeholder="optional">')}
    ${field('Seconds on screen', '<input id="m_d" type="number" value="2.5" step="0.5" min="0.5">')}
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Insert</button></div>`);
  $('#s_ok').onclick = () => guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/title-at`, { time: t, text: $('#m_t').value || 'Title', subtitle: $('#m_s').value, duration: +$('#m_d').value })); closeSheet(); });
}
async function pickMusic() { await guard(async () => { const r = await pickPaths('music'); if (r.paths[0]) await patchProject({ music: { file: r.paths[0] } }); }); }

// ================================================================== inspector
function openInspector() { $('#app').classList.add('with-inspector'); $('#inspector').classList.remove('hidden'); setTimeout(() => { renderTimeline(); VP.fitCanvas(); }, 220); }
function closeInspector() { if (!$('#inspector').classList.contains('hidden')) { $('#app').classList.remove('with-inspector'); $('#inspector').classList.add('hidden'); setTimeout(() => { renderTimeline(); VP.fitCanvas(); }, 220); } }
function renderInspector() {
  const el = $('#inspBody'); const s = seg(); const v = (P.voiceovers || []).find(x => x.id === selVo); const m = (P.stings || []).find(x => x.id === selSting); const im = imgOf(selImg); const bl = bOf(selB);
  if (!s && !v && !m && !im && !selMusic && !bl) { closeInspector(); return; }
  openInspector();
  const close = '<button class="close" id="inspClose">✕</button>';
  if (SELS.size > 1) { renderMultiInspector(el, close); return; }
  if (selMusic) { renderMusicInspector(el, close); return; }
  if (v) { renderVoInspector(el, v, close); return; }
  if (bl) { renderVideoInspector(el, bl, close); return; }
  if (m) { renderStingInspector(el, m, close); return; }
  if (im) { renderImageInspector(el, im, close); return; }
  const trOpts = ['', 'cut', 'fade', 'dip'].map(x => `<option value="${x}" ${(s.transition || '') === x ? 'selected' : ''}>${x || `default (${P.style.transition})`}</option>`).join('');
  let html;
  if (s.kind === 'title') {
    const imgRow = s.image
      ? `<div class="insp-img">${s.image_url ? `<img src="${s.image_url}">` : ''}<span class="sub" title="${esc(s.image)}">${esc(s.image.replace(/^assets\//, ''))}${s.image_missing ? ' <b style="color:var(--danger)">missing</b>' : ''}</span><span class="spacer"></span><select data-k="fit" style="flex:0 0 auto"><option value="contain" ${s.fit !== 'cover' ? 'selected' : ''}>Fit</option><option value="cover" ${s.fit === 'cover' ? 'selected' : ''}>Fill</option></select><button class="link" id="imgPick">Change…</button><button class="link muted" id="imgClear">Remove</button></div>`
      : `<div class="inline"><button class="link" id="imgPick">Choose an image…</button></div>`;
    html = `<h3>${s.image && !s.title ? 'Image card' : 'Title card'} ${close}</h3>` + field('Kicker (small line above)', `<input type="text" data-k="kicker" value="${esc(s.kicker || '')}" placeholder="e.g. Daily Vlogs">`) +
      field('Title', `<input type="text" data-k="text" value="${esc(s.title)}">`) + field('Subtitle', `<input type="text" data-k="subtitle" value="${esc(s.subtitle || '')}">`) +
      field('Background image', imgRow) +
      `<div class="inline">${field('Seconds', `<input type="number" data-k="duration" step="0.5" min="0.5" value="${s.duration}">`)}${field('Layout', `<select data-k="layout" ${s.image ? 'disabled' : ''}><option value="center" ${s.layout !== 'lower' ? 'selected' : ''}>Centered</option><option value="lower" ${s.layout === 'lower' ? 'selected' : ''}>Lower third</option></select>`)}</div>` +
      field('Colors', `<div class="inline"><input type="color" data-k="bg" value="${s.bg || P.style.title_bg}" title="background"><input type="color" data-k="fg" value="${s.fg || P.style.title_fg}" title="text"><button class="link muted" id="titleColorsReset">use project colors</button></div>`);
  } else {
    const m = s.media || {};
    html = `<h3>Clip <span class="sub" title="${esc(s.clip)}">${esc(s.clip.replace(/^clips\//, ''))}</span>${close}</h3>` +
      `<div class="muted" style="margin:-6px 0 12px">${m.width ? `${m.width}×${m.height}${m.hdr ? ' HDR' : ''} · ${fmt(m.duration)}` : ''}${s.lufs != null ? ` · ${s.lufs.toFixed(0)} LUFS${P.match_levels ? ` (${(20 * Math.log10(gainFactor(s))).toFixed(0) >= 0 ? '+' : ''}${(20 * Math.log10(gainFactor(s))).toFixed(0)} dB)` : ''}` : ''}${s.missing ? ' · <b style="color:var(--danger)">file missing</b>' : ''}${s.group ? ` · group ${s.group} (${P.timeline.filter(x => x.group === s.group).length} clips move together · ⇧⌘G ungroups)` : ''}</div>` +
      field('In → out (source time)', `<div class="inline"><input type="text" data-k="in" value="${fmt(s.in || 0, 2)}"><span class="muted">→</span><input type="text" data-k="out" value="${s.out == null ? 'end' : fmt(s.out, 2)}"></div>`) +
      `<button class="link" id="segTrim" style="margin:-8px 0 10px -8px" ${s.missing ? 'disabled' : ''}>Re-trim against the whole clip…</button>` +
      (segMarkers(s).length ? field('Markers', `<div class="mklist">${segMarkers(s).map(mk => `<span class="mkchip"><button class="link" data-mkgo="${mk.t}" title="Jump here">◆ ${fmt(mk.t)}</button><button class="link muted" data-mkrm="${mk.src}" title="Remove this marker">✕</button></span>`).join('')}</div>`) : '') +
      field('Caption', `<input type="text" data-k="caption" value="${esc(s.caption || '')}" placeholder="lower third for the whole clip">`) +
      `<div class="field"><label>Text overlays</label><div id="ovList"></div><button class="link" id="ovAdd" style="align-self:flex-start">+ Add overlay at playhead</button></div>` +
      field('Speed', speedControl('segSpeed', s.speed || 1) + speedHint(s)) +
      field('Fit', `<select data-k="fit"><option value="contain" ${s.fit !== 'cover' ? 'selected' : ''}>Letterbox (show everything)</option><option value="cover" ${s.fit === 'cover' ? 'selected' : ''}>Crop to fill</option></select>`) +
      lensInspectorHtml(s) +
      pipInspectorHtml(s) +
      `<div class="check"><input type="checkbox" id="muteChk" ${s.mute ? 'checked' : ''}><label for="muteChk">Mute</label>${m.has_audio ? (s.audio_unlinked ? `<button class="link muted" id="segLink" title="⌘L" style="margin-left:auto">sound unlinked → link it back</button>` : `<button class="link muted" id="segUnlink" title="⌘L: the sound becomes its own block on A2 that you can move on its own" style="margin-left:auto">unlink sound</button>`) : ''}</div>` +
      field('Volume', `<input type="range" data-k="volume" min="0" max="2" step="0.1" value="${s.volume ?? 1}">`) +
      (m.has_audio ? field('Channels', `<select data-k="channel">${channelOptions(s)}</select>`) : '') +
      (m.has_audio ? field('Voice', `<select data-k="polish">${polishOptions(s.good_mic && s.polish !== 'on' ? 'off' : s.polish, s.mic, s.good_mic)}</select>` + (s.polished ? `<span class="muted" style="font-size:11px">Polished: room noise down, sibilance tamed, a little presence and evenness. The live player only approximates it — judge it in a preview.</span>` : '')) : '');
  }
  html += field('Transition in', `<div class="inline"><select data-k="transition">${trOpts}</select><input type="number" data-k="transition_duration" step="0.1" min="0.1" max="3" value="${s.transition_duration ?? ''}" placeholder="${P.style.transition_duration}s" style="flex:0 0 64px"></div>`);
  html += `<div class="sep"></div><div class="actions"><button class="link" id="segUp" title="[">← Move</button><button class="link" id="segDown" title="]">Move →</button><button class="link" id="segDup">Duplicate</button>${s.kind === 'clip' ? `<button class="link" id="segOver" title="Take it off the main track and play it over the video, starting at the playhead; the main track's sound carries on (B). Or drag it up onto V2.">⬆ Over the video</button>` : ''}<span class="spacer"></span><button class="link danger" id="segDelete">Delete</button></div>`;
  el.innerHTML = html;
  $('#inspClose').onclick = () => select(null);
  $$('[data-k]', el).forEach(inp => {
    const k = inp.dataset.k;
    const commit = () => {
      if (k === 'polish' && s.good_mic && inp.value === 'on') {    // a good mic's take stays as recorded unless Kris forces it
        if (!confirm(`This take was recorded with ${micShort(s.mic)}, a good mic, and is kept as recorded.\nClean it up anyway?`)) { renderInspector(); return; }
        return patchSeg(s.id, { polish: 'on', force: true });
      }
      patchSeg(s.id, { [k]: inp.type === 'number' || inp.type === 'range' ? (inp.value === '' ? '' : +inp.value) : inp.value });
    };
    if (inp.type === 'range') inp.onchange = commit;
    else { inp.onchange = commit; inp.onkeydown = e => { if (e.key === 'Enter') inp.blur(); }; }
  });
  if ($('#titleColorsReset')) $('#titleColorsReset').onclick = () => patchSeg(s.id, { bg: '', fg: '' });
  if ($('#imgPick')) $('#imgPick').onclick = () => guard(async () => { const r = await pickPaths('image'); if (r.paths[0]) await patchSeg(s.id, { image: r.paths[0] }); });
  if ($('#imgClear')) $('#imgClear').onclick = () => patchSeg(s.id, { image: '' });
  if ($('#muteChk')) $('#muteChk').onchange = e => patchSeg(s.id, { mute: e.target.checked });
  if ($('#segUnlink')) $('#segUnlink').onclick = () => unlinkSeg(s.id);
  if ($('#segLink')) $('#segLink').onclick = () => linkVo(s.audio_unlinked);
  bindSpeed('segSpeed', v => patchSeg(s.id, { speed: v }));
  if ($('#spQuick')) $('#spQuick').onclick = () => patchSeg(s.id, { speed: s.smooth_speed });
  if (s.kind === 'clip') { bindPipInspector(s); bindLensInspector(s); }
  if ($('#segTrim')) $('#segTrim').onclick = () => openTrimmer([s.clip], { segId: s.id });
  $$('[data-mkgo]', el).forEach(b => b.onclick = () => { stop(); seek(+b.dataset.mkgo, true); });
  $$('[data-mkrm]', el).forEach(b => b.onclick = () => patchSeg(s.id, { markers: (s.markers || []).filter(m => Math.abs(m - +b.dataset.mkrm) > 1e-4) }));
  $('#segDelete').onclick = () => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/remove`, { ids: [s.id], linked: LINKED() }); setProject(p); if (p.also) toast(`Deleted the clip and what was over it (${p.also}) · ⌘Z undoes`); });
  const move = d => { const ids = P.timeline.map(x => x.id); const i = ids.indexOf(s.id); const j = clamp(i + d, 0, ids.length - 1); if (i === j) return; ids.splice(i, 1); ids.splice(j, 0, s.id); guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/reorder`, { ids })); const ns = seg(); if (ns) seek(ns.placed.start, true); }); };
  $('#segUp').onclick = () => move(-1); $('#segDown').onclick = () => move(1);
  if ($('#segOver')) $('#segOver').onclick = overKey;
  $('#segDup').onclick = () => guard(async () => {
    const at = P.timeline.findIndex(x => x.id === s.id) + 1;
    const p = await api('POST', `/api/projects/${P.name}/segments`, s.kind === 'title' ? { kind: 'title', text: s.title, subtitle: s.subtitle, kicker: s.kicker, image: s.image, duration: s.duration, bg: s.bg, fg: s.fg, at } : { kind: 'clip', src: s.clip, at });
    if (s.kind === 'clip') await api('PATCH', `/api/projects/${P.name}/segments/${p.timeline[at].id}`, { in: s.in, out: s.out ?? '', speed: s.speed, mute: s.mute, caption: s.caption || '', fit: s.fit });
    else if (s.layout !== 'center' || s.fit === 'cover' || s.transition) await api('PATCH', `/api/projects/${P.name}/segments/${p.timeline[at].id}`, { layout: s.layout, fit: s.fit, transition: s.transition || '', transition_duration: s.transition_duration ?? '' });
    await refresh();
  });
  if (s.kind === 'clip') renderOverlays(s);
}
// lens: straighten a wide-angle webcam's barrel distortion in the export (ffmpeg lenscorrection k1/k2).
// "For this camera" writes the config's `lenses` entry for the take's camera label (every clip from it follows);
// "this clip only" keeps k1/k2 on the segment (`lens:`), "every clip in this vlog" writes the same onto all of them,
// "no correction" is `lens: off`. The live player draws the result (VP.lensApply); a corrected still from GET /frame
// shows the exact export. A clip with no camera label (imported, or recorded before the app kept camera names) can be
// told which camera shot it (`cam`), so the camera's saved correction applies to it like to every take from it.
const lensSame = (a, b) => !!a && !!b && typeof a === 'object' && typeof b === 'object' && Math.abs((a.k1 || 0) - (b.k1 || 0)) < 1e-6 && Math.abs((a.k2 || 0) - (b.k2 || 0)) < 1e-6;
const allClips = () => P.timeline.filter(x => x.kind === 'clip');
function lensModeOf(s) {
  if (s.lens === 'off') return 'off';
  if (s.lens && typeof s.lens === 'object') { const cs = allClips(); return cs.length > 1 && cs.every(x => lensSame(x.lens, s.lens)) ? 'all' : 'clip'; }
  return s.cam ? 'camera' : 'clip';
}
// camera labels the app knows: this vlog's takes, the config's lens entries, the browser's cameras (labels only after a permission grant)
async function knownCameras() {
  const names = new Set();
  for (const x of P.timeline) { if (x.cam) names.add(x.cam); if (x.pip && x.pip.cam) names.add(x.pip.cam); }
  try { for (const l of (await api('GET', '/api/settings')).lenses || []) if (l.match) names.add(l.match); } catch { }
  try { for (const d of await navigator.mediaDevices.enumerateDevices()) if (d.kind === 'videoinput' && d.label) names.add(d.label); } catch { }
  return [...names];
}
function lensInspectorHtml(s) {
  const k = s.lens_effective || { k1: 0, k2: 0 }, mode = lensModeOf(s), cam = s.cam || '';
  const slider = (id, label, v) => `<div class="inline lens-k"><span class="muted" style="width:18px">${label}</span><input type="range" id="${id}" min="-0.5" max="0.5" step="0.005" value="${v}"><span id="${id}Lbl" class="lens-val">${(+v).toFixed(3)}</span></div>`;
  return `<div class="field" id="lensField"><label>Lens (wide-angle correction)</label>
    <div class="muted lens-cam">${cam ? `Camera: ${esc(cam)}` : `Camera unknown (an imported file, or recorded before the app kept camera names) · <select id="lensCamPick" title="Tell the clip which camera shot it: that camera's saved correction then applies here too"><option value="">shot with…</option></select>`}</div>
    <select id="lensMode"><option value="camera" ${mode === 'camera' ? 'selected' : ''} ${cam ? '' : 'disabled'}>For this camera (every clip from it)</option><option value="all" ${mode === 'all' ? 'selected' : ''}>Every clip in this vlog</option><option value="clip" ${mode === 'clip' ? 'selected' : ''}>This clip only</option><option value="off" ${mode === 'off' ? 'selected' : ''}>No correction</option></select>
    <div id="lensK" class="${mode === 'off' ? 'hidden' : ''}">${slider('lensK1', 'k1', k.k1)}${slider('lensK2', 'k2', k.k2)}
      <div class="lens-prev"><img alt="corrected still"></div>
      <div class="muted lens-note">k1 below 0 straightens barrel distortion (a 0.1-step is a lot). The player, this still, previews and the export all apply it.</div>
    </div>
    <div class="actions" style="margin-top:6px"><button class="link" id="lensCalib" title="Hold the printed checkerboard in front of the camera: the right k1/k2 are measured and saved for every take from it">⌖ Measure it automatically…</button></div>
  </div>`;
}
function bindLensInspector(s) {
  const modeEl = $('#lensMode'); if (!modeEl) return;
  const k1 = $('#lensK1'), k2 = $('#lensK2'), img = $('#lensField .lens-prev img');
  const vals = () => ({ k1: +(+k1.value).toFixed(3), k2: +(+k2.value).toFixed(3) });
  const srcT = () => { const L = locate(T); return L && L.seg.id === s.id ? L.seg.placed.src_in + L.off * (L.seg.speed || 1) : (s.in || 0); };
  const preview = () => { const v = vals(); img.src = `/api/projects/${P.name}/frame?src=${encodeURIComponent(s.clip)}&t=${srcT().toFixed(2)}&k1=${v.k1}&k2=${v.k2}&w=640`; };
  let timer = 0;
  const onInput = () => { $('#lensK1Lbl').textContent = (+k1.value).toFixed(3); $('#lensK2Lbl').textContent = (+k2.value).toFixed(3); VP.lensOverride(s.id, modeEl.value === 'off' ? null : vals()); clearTimeout(timer); timer = setTimeout(preview, 250); };
  $('#lensCalib').onclick = () => openCalibration(s.cam || '');
  const pick = $('#lensCamPick');
  if (pick) {
    knownCameras().then(names => { if (!pick.isConnected) return; for (const n of names) { const o = document.createElement('option'); o.value = o.textContent = n; pick.appendChild(o); } });
    pick.onchange = () => { if (pick.value) patchSeg(s.id, { cam: pick.value }); };
  }
  const everyClip = () => allClips().map(x => x.id);
  const saveCamera = async v => {   // the config entry this camera matches (or a new one named after it)
    const cfg = await api('GET', '/api/settings'), lenses = (cfg.lenses || []).slice();
    const i = lenses.findIndex(l => l.match === s.lens_match);
    if (i >= 0) lenses[i] = { ...lenses[i], ...v }; else lenses.push({ match: s.cam, ...v });
    await api('PUT', '/api/settings', { lenses });
    await refresh();
  };
  const commit = () => guard(async () => {
    const v = vals();
    if (modeEl.value === 'camera' && s.cam) await saveCamera(v);
    else if (modeEl.value === 'all') await patchSegs(everyClip(), { lens: v });
    else if (modeEl.value !== 'off') await patchSeg(s.id, { lens: v });
    VP.lensOverride(s.id, null);
  });
  k1.oninput = k2.oninput = onInput; k1.onchange = k2.onchange = commit;
  modeEl.onchange = () => {
    const m = modeEl.value;
    if (m === 'off') return patchSeg(s.id, { lens: 'off' });
    if (m === 'clip') return patchSeg(s.id, { lens: vals() });
    if (m === 'all') { const ids = everyClip(); patchSegs(ids, { lens: vals() }); toast(`Lens set on all ${ids.length} clips`); return; }
    patchSeg(s.id, { lens: null });     // back to the camera's configured correction
  };
  if (modeEl.value !== 'off' && !s.missing) preview();
}
// picture in picture: the inset's layout (small / large corner, stacked, hidden), corner, shape, swap
function pipInspectorHtml(s) {
  const pp = s.pip;
  if (!pp) return `<div class="field"><label>Video over this clip</label><div class="inline"><button class="link" id="pipAdd" title="B-roll: its picture replaces this clip's for as long as it runs; this clip's sound carries on">+ Put a video over this clip…</button><button class="link muted" id="pipLib" title="Pick a clip already in this project; in the trimmer choose “Over the video at the playhead”">from this project…</button></div></div>`;
  const [W, H] = canvasWH(), lay = pipLayoutOf(s), anchor = pipAnchorOf(s);
  return `<div class="field"><label>Video over this clip</label>
    <div class="insp-img">${pp.thumb_url ? `<img src="${pp.thumb_url}">` : ''}<span class="sub" title="${esc(pp.src)}">${esc(pp.src.replace(/^clips\//, ''))}${pp.missing ? ' <b style="color:var(--danger)">missing</b>' : ''}</span><span class="spacer"></span><button class="link" id="pipSwap" title="Show the inset big and this clip in the box instead">⇄ Swap</button><button class="link muted" id="pipRm">Remove</button></div>
    <div class="seg" id="pipLayout">${pipLayoutNames(W, H).map(([k, l]) => `<button data-k="${k}" class="${k === lay ? 'on' : ''}">${l}</button>`).join('')}</div>
    ${!pp.hidden && lay !== 'full' && !(s.box && pp.box[3] != null) ? `<div class="inline" style="margin-top:8px"><div class="grid9" id="pipPos">${POS9.map(p => `<button data-p="${p}" class="${p === anchor ? 'on' : ''}"></button>`).join('')}</div><span class="muted" style="font-size:11.5px;line-height:1.4">or drag it on the video;<br>drag a corner to resize</span></div>` : ''}
    ${!pp.hidden && lay !== 'full' ? `<div class="seg" id="pipShape" style="margin-top:8px"><button data-v="round" class="${pp.shape === 'round' ? 'on' : ''}">Rounded</button><button data-v="rect" class="${pp.shape === 'rect' ? 'on' : ''}">Square corners</button><button data-v="circle" class="${pp.shape === 'circle' ? 'on' : ''}">Circle</button></div>` : ''}
    <div class="inline" style="margin-top:10px;align-items:flex-end"><div class="field" style="margin:0;flex:1"><label>Its speed (on top of the clip's)</label>${speedControl('pipSpeed', pp.speed || 1)}</div><div class="field" style="margin:0;flex:0 0 86px"><label>Starts at (its own time)</label><input type="text" id="pipIn" value="${fmt((pp.offset || 0) + (pp.speed || 1) * (s.in || 0), 2)}" title="Where in its file the inset is when this clip starts"></div></div>
    <div class="field" style="margin:10px 0 0"><label>Its sound</label><div class="inline"><input type="range" id="pipVol" min="0" max="1" step="0.05" value="${pp.volume || 0}" style="flex:1"><span class="muted" style="font-size:11px;flex:0 0 150px">${(pp.volume || 0) > 0 ? `mixed in at ${Math.round((pp.volume || 0) * 100)}%` : 'off: this clip\'s sound carries on'}</span></div></div>
  </div>`;
}
function bindPipInspector(s) {
  const lay = pipLayoutOf(s), anchor = pipAnchorOf(s);
  if ($('#pipAdd')) $('#pipAdd').onclick = () => guard(async () => { const r = await pickPaths('files'); if (r.paths[0]) { await patchSeg(s.id, { pip: { clip: r.paths[0] }, pip_layout: 'full' }); toast('Video added over the clip — pick “Small inset” to put it in a frame instead'); } });
  if ($('#pipLib')) $('#pipLib').onclick = () => { seek(s.placed.start, true); lsSet('kv.trWhere', 'over'); openLibrary('clips'); };
  if ($('#pipVol')) $('#pipVol').onchange = e => patchSeg(s.id, { pip: { volume: +e.target.value } });
  bindSpeed('pipSpeed', v => patchSeg(s.id, { pip: { speed: v } }));
  if ($('#pipIn')) { $('#pipIn').onchange = e => patchSeg(s.id, { pip_in: e.target.value }); $('#pipIn').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); }; }
  if ($('#pipSwap')) $('#pipSwap').onclick = () => patchSeg(s.id, { pip_swap: true });
  if ($('#pipRm')) $('#pipRm').onclick = () => patchSeg(s.id, { pip: null, box: null });
  $$('#pipLayout button').forEach(b => b.onclick = () => patchSeg(s.id, { pip_layout: b.dataset.k + (b.dataset.k.startsWith('corner') && anchor ? ':' + anchor : '') }));
  $$('#pipPos button').forEach(b => b.onclick = () => patchSeg(s.id, { pip_layout: `${lay === 'corner-large' ? 'corner-large' : 'corner'}:${b.dataset.p}` }));
  $$('#pipShape button').forEach(b => b.onclick = () => patchSeg(s.id, { pip: { shape: b.dataset.v } }));
}
function renderOverlays(s) {
  const box = $('#ovList');
  box.innerHTML = s.overlays.map(o => `<div class="ov"><input type="text" class="ov-text" value="${esc(o.text)}" placeholder="text" style="width:100%">
      <div class="inline"><span class="muted">at</span><input type="number" class="ov-at" step="0.5" min="0" value="${o.at}"><span class="muted">for</span><input type="number" class="ov-for" step="0.5" min="0.5" value="${o.for ?? ''}" placeholder="rest">
        <select class="ov-pos"><option ${o.position === 'bottom' || !o.position ? 'selected' : ''}>bottom</option><option ${o.position === 'top' ? 'selected' : ''}>top</option><option ${o.position === 'center' ? 'selected' : ''}>center</option></select>
        <select class="ov-style"><option value="caption" ${o.style !== 'big' ? 'selected' : ''}>pill</option><option value="big" ${o.style === 'big' ? 'selected' : ''}>big</option></select>
        <button class="link muted ov-del">✕</button></div></div>`).join('');
  const commit = () => patchSeg(s.id, { overlays: $$('.ov', box).map(d => { const o = { text: $('.ov-text', d).value, at: +$('.ov-at', d).value || 0, position: $('.ov-pos', d).value, style: $('.ov-style', d).value }; if ($('.ov-for', d).value !== '') o.for = +$('.ov-for', d).value; return o; }) });
  $$('input, select', box).forEach(i => { i.onchange = commit; i.onkeydown = e => { if (e.key === 'Enter') i.blur(); }; });
  $$('.ov-del', box).forEach(b => b.onclick = () => { b.closest('.ov').remove(); commit(); });
  $('#ovAdd').onclick = () => { const L = locate(T); const at = L && L.seg.id === s.id ? +L.off.toFixed(2) : 0; patchSeg(s.id, { overlays: [...s.overlays, { text: 'new overlay', at, for: 3 }] }); };
}
function renderVoInspector(el, v, close) {
  const snd = (v.kind || 'voice') === 'clip';     // a clip's sound unlinked from its picture
  el.innerHTML = `<h3>${snd ? `Sound of ${esc(v.from || 'a clip')} <span class="sub" title="${esc(v.file)}">${esc(v.file.replace(/^clips\//, ''))}</span>` : 'Narration'} ${close}</h3><div class="muted" style="margin:-6px 0 12px">${fmt(v.duration || 0)}${v.lufs != null ? ` · ${v.lufs.toFixed(0)} LUFS` : ''}${snd ? ` · unlinked from its picture: it plays wherever you put it${v.from_present ? '' : ' (that clip is gone)'}` : ''}</div>` +
    field('Starts at', `<div class="inline"><input type="text" id="voAt" value="${fmt(v.at, 2)}"><button class="link" id="voAtPh" title="move to playhead">← playhead</button></div>`) +
    field('In → out (in the recording)', `<div class="inline"><input type="text" id="voIn" value="${fmt(v.in || 0, 2)}"><span class="muted">→</span><input type="text" id="voOut" value="${fmt(v.out || 0, 2)}"></div>`) + (snd ? field('Speed', speedControl('voSpeed', v.speed || 1)) : '') +
    field('Volume', `<input type="range" id="voVol" min="0" max="2" step="0.1" value="${v.volume}">`) +
    field('Channels', `<select id="voChannel">${channelOptions(v)}</select>`) +
    (snd ? '' : `<div class="check"><input type="checkbox" id="voDuck" ${v.duck_clips ? 'checked' : ''}><label for="voDuck">Lower clip audio while this plays</label></div>`) +
    field('Voice', `<select id="voPolish">${polishOptions(v.polish, v.mic, false)}</select>`) +
    `<div class="sep"></div><div class="actions"><button class="link" id="voSplit" title="Split this sound at the playhead into two pieces that play on from each other, so each can be moved, trimmed or deleted on its own">✂ Split at playhead</button>${snd && v.from_present ? `<button class="link" id="voLink" title="⌘L">⛓ Link back to its clip</button>` : ''}<span class="spacer"></span><button class="link danger" id="voDel">Delete</button></div>`;
  $('#inspClose').onclick = () => select(null);
  const patch = body => patchVo(v.id, body);
  const enter = id => { const x = $(id); if (x) x.onkeydown = e => { if (e.key === 'Enter') e.target.blur(); }; };
  $('#voAt').onchange = e => patch({ at: e.target.value }); enter('#voAt');
  $('#voAtPh').onclick = () => patch({ at: T });
  $('#voVol').onchange = e => patch({ volume: +e.target.value });
  if ($('#voDuck')) $('#voDuck').onchange = e => patch({ duck_clips: e.target.checked });
  if ($('#voIn')) { $('#voIn').onchange = e => patch({ in: e.target.value }); enter('#voIn'); $('#voOut').onchange = e => patch({ out: e.target.value }); enter('#voOut'); }
  bindSpeed('voSpeed', x => patch({ speed: x }));
  if ($('#voChannel')) $('#voChannel').onchange = e => patch({ channel: e.target.value });
  $('#voPolish').onchange = e => patch({ polish: e.target.value });
  if ($('#voLink')) $('#voLink').onclick = () => linkVo(v.id);
  $('#voSplit').onclick = () => splitVo(v);
  $('#voDel').onclick = () => guard(async () => { setProject(await api('DELETE', `/api/projects/${P.name}/voiceovers/${v.id}`)); SELS.delete(v.id); selVo = null; renderInspector(); });
}
// several things selected: what they can do together
function renderMultiInspector(el, close) {
  const segs = selSegs(), vos = selVos(), bls = selBs(), clips = segs.filter(s => s.kind === 'clip');
  const dur = segs.reduce((a, s) => a + (s.placed ? s.placed.duration : 0), 0) + vos.reduce((a, v) => a + (v.duration || 0), 0) + bls.reduce((a, b) => a + (b.duration || 0), 0);
  const allGrouped = segs.length > 1 && segs.every(s => s.group && s.group === segs[0].group);
  const canUnlink = clips.filter(s => !s.audio_unlinked && s.media && s.media.has_audio), canLink = vos.filter(v => (v.kind || 'voice') === 'clip' && v.from_present);
  const what = [segs.length ? `${segs.length} clip${segs.length > 1 ? 's' : ''}` : '', vos.length ? `${vos.length} sound${vos.length > 1 ? 's' : ''}` : '', bls.length ? `${bls.length} over the video` : ''].filter(Boolean).join(' + ');
  el.innerHTML = `<h3>${what} ${close}</h3><div class="muted" style="margin:-6px 0 12px">${fmt(dur)} together · ⇧-click a range, ⌘-click to add or take out</div>
    <div class="actions" style="flex-wrap:wrap;gap:4px 12px">${segs.length > 1 ? `<button class="link" id="mGroup" title="${allGrouped ? '⇧⌘G' : '⌘G'}">${allGrouped ? 'Ungroup' : 'Group'}</button>` : ''}${clips.length ? `<button class="link" id="mMute">${clips.every(s => s.mute) ? 'Unmute' : 'Mute'}</button>` : ''}${canUnlink.length ? `<button class="link" id="mUnlink" title="⌘L">Unlink sound</button>` : ''}${canLink.length ? `<button class="link" id="mLink" title="⌘L">Link sound back</button>` : ''}${clips.length ? `<button class="link" id="mOver" title="Take them off the main track and play them over the video one after another, starting at the playhead; the main track's sound carries on (B). Or drag them up onto V2.">⬆ Over the video</button>` : ''}<span class="spacer"></span><button class="link danger" id="mDelete" title="⌫">Delete all</button></div>` +
    (clips.length ? `<div class="sep"></div>` + field('Speed (every clip)', speedControl('mSpeed', clips[0].speed || 1) + (clips.some(c => speedZone(c) === 'slow') ? `<span class="speedwarn">⚠ ${clips.filter(c => speedZone(c) === 'slow').length} of these export slowly at their speed (every frame decoded). <button class="link" id="mQuick">Set them to their quick speed (${[...new Set(clips.filter(c => speedZone(c) === 'slow').map(c => fmtSpeed(c.smooth_speed)))].join(', ')})</button> — just as smooth; the vlog gets shorter.</span>` : '')) + (clips.some(s => s.media && s.media.has_audio) ? field('Voice (every clip)', `<select id="mPolish"><option value="">— leave as is —</option>${polishOptions(null)}</select>`) : '') +
      field('Lens (every clip)', `<select id="mLens"><option value="">— leave as is —</option><option value="same">Same as the first one (k1 ${((clips[0].lens_effective || {}).k1 || 0).toFixed(3)}, k2 ${((clips[0].lens_effective || {}).k2 || 0).toFixed(3)})</option><option value="camera">Each camera's own setting</option><option value="off">No correction</option></select>`) : '') +
    (segs.length ? field('Transition in (every segment)', `<select id="mTrans"><option value="">— leave as is —</option><option value="cut">cut</option><option value="fade">fade</option><option value="dip">dip</option><option value="default">default (${P.style.transition})</option></select>`) : '') +
    `<div class="sep"></div><div class="actions"><button class="link" id="mUp" title="[">← Move</button><button class="link" id="mDown" title="]">Move →</button></div>`;
  $('#inspClose').onclick = () => select(null);
  const ids = segs.map(s => s.id), cids = clips.map(s => s.id);
  if ($('#mGroup')) $('#mGroup').onclick = () => allGrouped ? ungroupSel() : groupSel();
  if ($('#mMute')) $('#mMute').onclick = () => patchSegs(cids, { mute: !clips.every(s => s.mute) });
  if ($('#mUnlink')) $('#mUnlink').onclick = async () => { for (const s of canUnlink) await unlinkSeg(s.id); };
  if ($('#mLink')) $('#mLink').onclick = async () => { for (const v of canLink) await linkVo(v.id); };
  $('#mDelete').onclick = removeSel;
  if ($('#mOver')) $('#mOver').onclick = overKey;
  bindSpeed('mSpeed', x => patchSegs(cids, { speed: x }));
  if ($('#mQuick')) $('#mQuick').onclick = () => guard(async () => {
    const by = new Map(); clips.filter(c => speedZone(c) === 'slow').forEach(c => by.set(c.smooth_speed, [...(by.get(c.smooth_speed) || []), c.id]));
    for (const [t, ids] of by) await patchSegs(ids, { speed: t });
  });
  if ($('#mPolish')) $('#mPolish').onchange = e => {
    const val = e.target.value; if (!val) return;
    const good = clips.filter(s => s.good_mic);
    if (val === 'on' && good.length && !confirm(`${good.length} of these take${good.length > 1 ? 's were' : ' was'} recorded with a good mic and ${good.length > 1 ? 'are' : 'is'} kept as recorded.\nClean them up anyway?`)) { renderInspector(); return; }
    patchSegs(cids, { polish: val, force: true });
  };
  if ($('#mTrans')) $('#mTrans').onchange = e => { const val = e.target.value; if (val) patchSegs(ids, { transition: val === 'default' ? '' : val }); };
  if ($('#mLens')) $('#mLens').onchange = e => {
    const val = e.target.value; if (!val) return;
    const k = clips[0].lens_effective || { k1: 0, k2: 0 };
    patchSegs(cids, { lens: val === 'same' ? { k1: k.k1 || 0, k2: k.k2 || 0 } : val === 'off' ? 'off' : null });
  };
  $('#mUp').onclick = () => moveSelection(-1); $('#mDown').onclick = () => moveSelection(1);
}
function renderStingInspector(el, m, close) {
  const segOpt = cur => P.timeline.map(s => `<option value="${s.id}" ${s.id === cur ? 'selected' : ''}>${esc(s.kind === 'title' ? (s.title || (s.image ? s.image.split('/').pop() : 'black')) : s.clip.replace(/^clips\//, ''))}</option>`).join('');
  const fd = m.file_duration || 0, len = m.at != null ? m.end - m.at : 0, st0 = m.start || 0;
  const a = fd ? clamp(st0 / fd, 0, 1) : 0, w = fd ? clamp(len / fd, 0, 1 - a) : 0, wrap = m.loop && fd && st0 + len > fd ? clamp((st0 + len - fd) / fd, 0, 1) : 0;
  const posBtn = (v, l, t) => `<button data-v="${v}" class="${(m.credit_pos || '') === v ? 'on' : ''}" title="${t}">${l}</button>`;
  el.innerHTML = `<h3>Music ${close}</h3><div class="muted" style="margin:-6px 0 12px">${esc(m.file.split('/').pop())}${m.at != null ? ` · plays ${fmt(m.at)} → ${fmt(m.end)} (${fmt(len)})` : ' · <b style="color:var(--danger)">its segments are gone</b>'}${m.missing ? ' · <b style="color:var(--danger)">file missing</b>' : ''}</div>` +
    (fd && m.url ? `<div class="field"><label>Which part of the song plays — drag the window to pick where it begins</label><div class="songstrip" id="songStrip"><img src="/api/projects/${P.name}/wave?src=${encodeURIComponent(m.file)}&start=0&end=${fd}&w=600&h=36&color=b8632a" draggable="false"><div class="win" style="left:${a * 100}%;width:${Math.max(0.5, w * 100)}%"></div>${wrap ? `<div class="win wrap" style="left:0;width:${wrap * 100}%"></div>` : ''}<span class="t t0">0:00</span><span class="t t1">${fmt(fd)}</span></div></div>` : '') +
    field('Starts in the song at', `<div class="inline"><input type="text" id="stStart" value="${fmt(st0, 2)}"><span class="muted">of ${fmt(fd)}${fd && !m.loop && st0 + len > fd + 0.05 ? ' · <b>the song runs out before the clips do</b>' : ''}</span></div>`) +
    `<div class="inline">${field('From', `<select id="stFrom">${segOpt(m.from)}</select>`)}${field('Through', `<select id="stTo">${segOpt(m.to)}</select>`)}</div>` +
    field('Volume', `<input type="range" id="stVol" min="0" max="1.5" step="0.05" value="${m.volume}">`) +
    `<div class="inline">${field('Fade in (s)', `<input type="number" id="stFi" step="0.1" min="0" value="${m.fade_in}">`)}${field('Fade out (s)', `<input type="number" id="stFo" step="0.1" min="0" value="${m.fade_out}">`)}</div>` +
    `<div class="check"><input type="checkbox" id="stDuck" ${m.duck !== false ? 'checked' : ''}><label for="stDuck">Lower it while people talk</label></div>` +
    `<div class="check"><input type="checkbox" id="stLoop" ${m.loop ? 'checked' : ''}><label for="stLoop">Repeat the song if the clips run longer than it</label></div>` +
    `<div class="field"><label>Credit shown in a corner when the music starts (license / attribution)</label><textarea id="stCredit" rows="3" placeholder="Music: Song by Artist&#10;CC BY 3.0 — link">${esc(m.credit || '')}</textarea></div>` +
    (m.credit ? `<div class="inline" style="margin:-6px 0 12px"><div class="seg" id="stPos">${posBtn('', 'Default', `the vlog's default corner (${CORNERS[P.style.credit_position] || 'top left'}, Settings → This vlog)`)}${posBtn('tl', '↖', 'top left')}${posBtn('tr', '↗', 'top right')}${posBtn('bl', '↙', 'bottom left')}${posBtn('br', '↘', 'bottom right')}</div><input type="number" id="stCreditFor" step="0.5" min="0.5" value="${m.credit_for ?? ''}" placeholder="${P.style.credit_seconds || 6}" style="flex:0 0 64px" title="seconds on screen"><span class="muted">s on screen</span></div>` : '') +
    `<div class="sep"></div><div class="actions"><button class="link" id="stSplit" title="Split the music at the playhead into two pieces that play on seamlessly (the clip under the playhead is split there too), so each piece can be faded, moved or deleted on its own">✂ Split at playhead</button><button class="link" id="stCont" title="Add the rest of the song over the next clip as its own piece">Continue over the next clip</button><span class="spacer"></span><button class="link danger" id="stDel">Delete</button></div>`;
  $('#inspClose').onclick = () => { selSting = null; renderTimeline(); renderInspector(); };
  const patch = body => guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/stings/${m.id}`, body)); });
  $('#stFrom').onchange = e => patch({ from: e.target.value }); $('#stTo').onchange = e => patch({ to: e.target.value });
  $('#stStart').onchange = e => patch({ start: e.target.value }); $('#stStart').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  $('#stVol').onchange = e => patch({ volume: +e.target.value });
  $('#stFi').onchange = e => patch({ fade_in: +e.target.value }); $('#stFo').onchange = e => patch({ fade_out: +e.target.value });
  $('#stDuck').onchange = e => patch({ duck: e.target.checked }); $('#stLoop').onchange = e => patch({ loop: e.target.checked });
  $('#stCredit').onchange = e => patch({ credit: e.target.value });
  $$('#stPos button').forEach(b => b.onclick = () => patch({ credit_pos: b.dataset.v }));
  if ($('#stCreditFor')) $('#stCreditFor').onchange = e => patch({ credit_for: e.target.value === '' ? '' : +e.target.value });
  $('#stSplit').onclick = () => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/stings/${m.id}/split`, { at: T }); setProject(p); selSting = p.new_id; renderTimeline(); renderInspector(); toast('Music split: two pieces that play on from each other'); });
  $('#stCont').onclick = () => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/stings/${m.id}/continue`, {}); setProject(p); selSting = p.new_id; renderTimeline(); renderInspector(); const n = p.stings.find(x => x.id === p.new_id); if (n && n.at != null) seek(n.at, true); });
  $('#stDel').onclick = () => guard(async () => { setProject(await api('DELETE', `/api/projects/${P.name}/stings/${m.id}`)); selSting = null; renderInspector(); });
  // the song strip: drag the window (or click elsewhere) to choose where in the song the music begins
  const strip = $('#songStrip');
  if (strip && fd) {
    const win = $('.win', strip), t1 = $('.t1', strip);
    dragOn(strip, {
      down: e => { const r = strip.getBoundingClientRect(); const x = clamp((e.clientX - r.left) / r.width, 0, 1); const inWin = x >= a && x <= a + w; return { r, start0: inWin ? st0 : clamp(x * fd - len / 2, 0, Math.max(0, fd - (m.loop ? 0 : Math.min(len, fd)))), x0: x, cur: null }; },
      move: (ev, c) => { const x = clamp((ev.clientX - c.r.left) / c.r.width, 0, 1); c.cur = clamp(c.start0 + (x - c.x0) * fd, 0, Math.max(0, fd - (m.loop ? 0 : Math.min(len, fd)))); win.style.left = `${c.cur / fd * 100}%`; $('#stStart').value = fmt(c.cur, 2); t1.textContent = `from ${fmt(c.cur, 1)}`; },
      up: (ev, c) => { const v = c.cur != null ? c.cur : c.start0; if (Math.abs(v - st0) > 0.02) patch({ start: v }); },
    });
  }
}
function renderMusicInspector(el, close) {
  const m = P.music;
  el.innerHTML = `<h3>Background loop ${close}</h3><p class="muted" style="margin:-6px 0 12px">One song looping under the whole vlog. For music you can split, fade and move with the clips, use <b>♫ Music</b> instead (or turn this one into that below).</p>` +
    field('File', `<div class="inline"><input type="text" id="muFile" value="${esc(m.file || '')}" placeholder="none"><button class="link" id="muPick">Choose…</button></div>`) +
    (m.file ? field('Volume', `<input type="range" id="muVol" min="0" max="1" step="0.02" value="${m.volume}">`) +
      `<div class="check"><input type="checkbox" id="muDuck" ${m.duck ? 'checked' : ''}><label for="muDuck">Duck under speech</label></div>` +
      field('Start offset into the song (s)', `<input type="number" id="muStart" step="1" min="0" value="${m.start}">`) +
      `<div class="field"><label>Credit shown in a corner at the start (license / attribution)</label><textarea id="muCredit" rows="3" placeholder="Music: Song by Artist&#10;CC BY 3.0 — link">${esc(m.credit || '')}</textarea></div>` +
      `<div class="sep"></div><div class="actions"><button class="link" id="muConvert" title="Replace the loop with a music cue over all the clips: it then splits with them, and each piece can be faded or removed">Turn into music over the clips</button><span class="spacer"></span><button class="link danger" id="muRm">Remove music</button></div>` : '');
  $('#inspClose').onclick = () => { selMusic = false; renderTimeline(); renderInspector(); };
  $('#muFile').onchange = e => patchProject({ music: { file: e.target.value } }); $('#muPick').onclick = pickMusic;
  if (m.file) {
    $('#muVol').onchange = e => patchProject({ music: { volume: +e.target.value } }); $('#muDuck').onchange = e => patchProject({ music: { duck: e.target.checked } }); $('#muStart').onchange = e => patchProject({ music: { start: +e.target.value } });
    $('#muCredit').onchange = e => patchProject({ music: { credit: e.target.value } });
    $('#muRm').onclick = () => patchProject({ music: { file: '' } }).then(() => { selMusic = false; renderInspector(); });
    $('#muConvert').onclick = () => guard(async () => {
      const p = await api('POST', `/api/projects/${P.name}/stings`, { file: m.file, whole: true, loop: true, volume: m.volume, start: m.start || 0, duck: m.duck, fade_in: 1, fade_out: m.fade_out, credit: m.credit || '' });
      setProject(p); const nid = p.new_id;
      await patchProject({ music: { file: '', credit: '' } });
      selMusic = false; selSting = nid; renderTimeline(); renderInspector(); toast('The loop is now music over the clips: split it at the playhead, fade each piece, or delete parts');
    });
  }
}

// ================================================================== add menu / library
// One menu for everything that goes *into* the vlog. Recording has its own two buttons (● Voiceover, ⏺ Camera),
// music its own menu next to the timeline; nothing is offered in two places.
$('#addBtn').onclick = e => popover(e.currentTarget, [
  { label: "Pick the day's clips…", k: 'P', fn: () => openPicker() },
  { label: "This week's footage → first pass…", fn: () => openPicker({}) },
  { label: 'From Immich (any clip)…', fn: () => openLibrary('immich') },
  { label: 'From files…', fn: () => openLibrary('files') },
  '-',
  { label: 'Title card at the playhead…', k: 'T', fn: () => titleAt(T) },
  { label: 'Picture over the video…', k: '⌘V pastes', fn: () => pickImages() },
  { label: 'Masthead card', fn: () => guard(async () => { const at = sel ? P.timeline.findIndex(s => s.id === sel) + 1 : null; const p = await api('POST', `/api/projects/${P.name}/segments`, { kind: 'masthead', at }); setProject(p); const ns = at == null ? p.timeline[p.timeline.length - 1] : p.timeline[at]; if (ns) { select(ns.id); seek(ns.placed.start, true); } }) },
  '-',
  { label: 'Put clips in shooting order', fn: () => guard(async () => { const r = await api('POST', `/api/projects/${P.name}/sort`); setProject(r); toast(r.moved ? 'Clips are in the order they were shot (⌘Z undoes)' : 'Already in shooting order'); }) },
]);
// Music goes over clips as cues anchored to them (the orange lane). The default is to continue the intro
// song where it last stopped; "Other music here…" opens a sheet to pick a song and where in it to begin.
// The target is the marked range (I/O: the clips are split there), else the selection (several clips: from the
// first to the last of them, one cue over them all), else the clip under the playhead.
const songName = f => /(^|\/)sting\.[a-z0-9]+$/i.test(f || '') ? 'the intro song' : (f || '').split('/').pop().replace(/\.[a-z0-9]+$/i, '').replace(/[_-]+/g, ' ').trim();
function musicTarget() {
  const r = markRange(); if (r) return { body: { range: r }, label: `over ${fmt(r[0])} → ${fmt(r[1])}`, length: r[1] - r[0] };
  const many = selSegs().filter(x => x.placed);
  if (many.length > 1) { const a = many[0], b = many[many.length - 1]; return { body: { from: a.id, to: b.id }, label: `over the ${many.length} selected clips`, length: b.placed.end - a.placed.start, many: many.length }; }
  const s = seg() || (locate(T) || {}).seg;
  if (s && s.placed) return { body: { from: s.id, to: s.id }, label: `over ${s.kind === 'clip' ? s.clip.replace(/^clips\//, '') : (s.title || 'the card')}`, length: s.placed.duration };
  return null;
}
function musicItems() {
  const tgt = musicTarget(), songs = [...new Set((P.stings || []).map(m => m.file))];
  const items = [{ label: 'Continue the intro song here', k: tgt ? tgt.label : 'select a clip first', disabled: !tgt, fn: () => addMusic('intro', true) }];
  for (const f of songs.filter(f => songName(f) !== 'the intro song')) items.push({ label: `Continue “${songName(f)}” here`, k: tgt ? tgt.label : '', disabled: !tgt, fn: () => addMusic(f, true) });
  items.push({ label: 'Other music here…', fn: () => musicSheet() });
  if (P.music && P.music.file) items.push({ label: 'Background loop…', fn: () => ctxActions.music() });
  return items;
}
function musicMenu(anchor) { popover(anchor, musicItems()); }
async function addMusic(file, cont = false, extra = {}) {
  const tgt = musicTarget(); if (!tgt && !extra.whole) return toast('Select a clip or mark a range first');
  await guard(async () => {
    const body = { file, continue: !!cont, ...(extra.whole ? { whole: true } : tgt.body), ...extra };
    if (cont) { body.fade_in = body.fade_in ?? 1.5; body.fade_out = body.fade_out ?? 2; }
    const p = await api('POST', `/api/projects/${P.name}/stings`, body);
    setProject(p); selSting = p.new_id; sel = null; SELS.clear(); clearMarks(); renderTimeline(); renderInspector();
    const m = (p.stings || []).find(x => x.id === p.new_id); if (m && m.at != null) seek(m.at, true);
    toast(`${songName(m ? m.file : file) === 'the intro song' ? 'The intro song' : 'Music'} ${cont ? 'continues ' : 'added '}${extra.whole ? 'over the whole vlog' : tgt.label}`);
  });
}
// pick a song and where in it to begin: a strip of the whole song with the part that will play as a window
// (drag it), ▶ to listen from there, and where on the timeline it goes
const MS = { songs: [], song: null, start: 0, audio: null };
async function musicSheet() {
  const info = await guard(() => api('GET', `/api/projects/${P.name}/songs`)); if (!info) return;
  MS.songs = info.songs; MS.start = 0; MS.song = null; MS.lib = info.library || []; MS.autoCredit = ''; MS.volSet = false;
  const tgt = musicTarget(), tot = total();
  // the library: songs kept on the server (config music_dir, library.py); picking one copies it into this vlog
  const libOpts = MS.lib.length ? `<optgroup label="Your music">${MS.lib.map((sg, i) => `<option value="lib:${i}">${esc(sg.name)}</option>`).join('')}</optgroup>` : '';
  const wheres = [];
  if (markRange()) wheres.push(['range', `the marked range (${fmt(MK.in)} → ${fmt(MK.out)})`]);
  if (tgt && !markRange()) wheres.push(['seg', tgt.many ? `the ${tgt.many} selected clips (${fmt(tgt.length)})` : `${seg() ? 'the selected clip' : 'the clip at the playhead'} (${esc(tgt.label.replace(/^over /, ''))})`]);
  wheres.push(['whole', 'the whole vlog']);
  sheet(`<h2>Music here</h2>
    ${field('Song', `<div class="inline"><select id="ms_song" style="flex:1">${!info.songs.length && !info.intro_available && MS.lib.length ? '<option value="" disabled>Pick a song…</option>' : ''}${info.songs.map(sg => `<option value="${esc(sg.file)}">${esc(sg.name)}${sg.used ? ' · in use' : ''}</option>`).join('')}${!info.songs.some(sg => sg.intro) && info.intro_available ? '<option value="intro">the intro song</option>' : ''}${libOpts}<option value="__pick">Choose a file…</option></select><button class="link" id="ms_pick">Choose…</button></div>`)}
    <div class="field"><label>Where in the song it begins — drag the window, ▶ to listen from there</label>
      <div class="songstrip big" id="ms_strip"><img alt="" draggable="false"><div class="win"></div><span class="t t0">0:00</span><span class="t t1"></span></div>
      <div class="inline" style="margin-top:6px"><button class="playbtn" id="ms_play" title="Listen from the start point"><svg viewBox="0 0 16 16" width="14" height="14"><path id="ms_playIcon" d="M4 2.5v11l9-5.5z" fill="currentColor"/></svg></button><span class="muted">starts at</span><input type="text" id="ms_start" value="0:00.00" style="flex:0 0 84px"><span class="muted" id="ms_len"></span></div>
      <div class="check" id="ms_contRow" style="margin-top:8px"><input type="checkbox" id="ms_cont"><label for="ms_cont">Pick up where this song last stopped</label></div>
    </div>
    ${field('Over', `<select id="ms_where">${wheres.map(([v, l], i) => `<option value="${v}" ${i === 0 ? 'selected' : ''}>${l}</option>`).join('')}</select>`)}
    <div class="inline">${field('Fade in (s)', '<input type="number" id="ms_fi" step="0.1" min="0" value="1">')}${field('Fade out (s)', '<input type="number" id="ms_fo" step="0.1" min="0" value="2">')}${field('Volume', '<input type="number" id="ms_vol" step="0.05" min="0" max="1.5" value="0.7">')}</div>
    <div class="check"><input type="checkbox" id="ms_loop"><label for="ms_loop">Repeat the song if the clips run longer than it</label></div>
    ${field('Credit shown in a corner when it starts (license / attribution, optional)', '<textarea id="ms_credit" rows="2" placeholder="Music: Song by Artist&#10;CC BY 3.0 — link"></textarea>')}
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Add music</button></div>`);
  const strip = $('#ms_strip'), win = $('.win', strip), img = $('img', strip);
  const spanLen = () => { const w = $('#ms_where').value; return w === 'range' ? MK.out - MK.in : w === 'whole' ? tot : (tgt ? tgt.length : 0); };
  const stopAudio = () => { if (MS.audio) { MS.audio.pause(); MS.audio.remove(); MS.audio = null; } const i = $('#ms_playIcon'); if (i) i.setAttribute('d', 'M4 2.5v11l9-5.5z'); };
  const paint = () => {
    const sg = MS.song, d = sg ? sg.duration : 0, L = spanLen();
    if (!sg) { img.removeAttribute('src'); win.style.width = '0'; $('#ms_len').textContent = ''; return; }
    if (img.dataset.file !== sg.file) { img.dataset.file = sg.file; img.src = `/api/projects/${P.name}/wave?src=${encodeURIComponent(sg.file)}&start=0&end=${d}&w=800&h=48&color=b8632a`; }
    const w = d ? clamp(L / d, 0, 1 - clamp(MS.start / d, 0, 1)) : 0;
    win.style.left = `${d ? MS.start / d * 100 : 0}%`; win.style.width = `${Math.max(0.5, w * 100)}%`;
    $('.t1', strip).textContent = fmt(d); $('#ms_start').value = fmt(MS.start, 2);
    $('#ms_len').textContent = `plays ${fmt(L)}${d && MS.start + L > d + 0.05 ? ($('#ms_loop').checked ? ' (repeats)' : ' · the song runs out first') : ''}`;
    const prev = (P.stings || []).filter(m => m.file === sg.file && m.at != null).length;
    $('#ms_contRow').style.display = prev ? '' : 'none'; if (!prev) $('#ms_cont').checked = false;
    strip.classList.toggle('dim', $('#ms_cont').checked); $('#ms_start').disabled = $('#ms_cont').checked;
  };
  // a song's remembered credit line / level fill the form, unless Kris typed his own credit
  const recall = sg => { const c = $('#ms_credit'); if (!c.value.trim() || c.value === MS.autoCredit) { c.value = sg.credit || ''; MS.autoCredit = c.value; } if (!MS.volSet) $('#ms_vol').value = sg.volume || 0.7; };
  const choose = sg => { stopAudio(); MS.song = sg; MS.start = 0; $('#ms_cont').checked = (P.stings || []).some(m => m.file === sg.file && m.at != null); recall(sg); paint(); };
  const pickFile = (path, lib) => guard(async () => {
    const r = path ? { paths: [path] } : await pickPaths('music'); if (!r.paths[0]) return;
    const sg = await api('POST', `/api/projects/${P.name}/songs`, { path: r.paths[0] });
    if (lib) { sg.name = lib.name; sg.credit = lib.credit; sg.volume = lib.volume; }
    const sel = $('#ms_song'), first = sel.querySelector('optgroup') || sel.querySelector('option[value=__pick]');
    if (!MS.songs.some(x => x.file === sg.file)) { MS.songs.push(sg); const o = document.createElement('option'); o.value = sg.file; o.textContent = sg.name; sel.insertBefore(o, first); }
    if (lib) { const o = sel.querySelector(`option[value="lib:${MS.lib.indexOf(lib)}"]`); if (o) o.remove(); }
    sel.value = sg.file; choose(MS.songs.find(x => x.file === sg.file));
  });
  $('#ms_song').onchange = e => { const v = e.target.value; if (v === '__pick') pickFile(); else if (v === 'intro') pickFile('intro'); else if (v.startsWith('lib:')) { const l = MS.lib[+v.slice(4)]; pickFile(l.path, l); } else choose(MS.songs.find(x => x.file === v)); };
  $('#ms_pick').onclick = () => pickFile();
  $('#ms_where').onchange = () => { $('#ms_loop').checked = $('#ms_where').value === 'whole'; paint(); };
  $('#ms_loop').onchange = paint; $('#ms_cont').onchange = paint;
  $('#ms_vol').oninput = () => { MS.volSet = true; };
  $('#ms_start').onchange = e => { MS.start = clamp(parseTime(e.target.value), 0, MS.song ? MS.song.duration : 0); paint(); };
  dragOn(strip, {
    down: e => { if (!MS.song || $('#ms_cont').checked) return false; const r = strip.getBoundingClientRect(), d = MS.song.duration, x = clamp((e.clientX - r.left) / r.width, 0, 1); const a = MS.start / d, w = clamp(spanLen() / d, 0, 1); return { r, d, x0: x, s0: x >= a && x <= a + w ? MS.start : clamp(x * d - spanLen() / 2, 0, Math.max(0, d - Math.min(spanLen(), d))) }; },
    move: (ev, c) => { const x = clamp((ev.clientX - c.r.left) / c.r.width, 0, 1); MS.start = clamp(c.s0 + (x - c.x0) * c.d, 0, Math.max(0, c.d - Math.min(spanLen(), c.d))); paint(); },
    up: () => { if (MS.audio) { try { MS.audio.currentTime = MS.start; } catch { } } },
  });
  $('#ms_play').onclick = () => {
    if (!MS.song) return;
    if (MS.audio && !MS.audio.paused) return stopAudio();
    stopAudio(); const el = document.createElement('audio'); el.src = MS.song.url; el.volume = 0.8; document.body.appendChild(el); MS.audio = el;
    el.addEventListener('loadedmetadata', () => { try { el.currentTime = MS.start; } catch { } }, { once: true });
    el.play().catch(() => { }); $('#ms_playIcon').setAttribute('d', 'M3 2.5h3.5v11H3zM9.5 2.5H13v11H9.5z');
    el.ontimeupdate = () => { if (MS.song && el.currentTime >= MS.start + spanLen()) stopAudio(); };
  };
  $('#s_ok').onclick = async () => {
    if (!MS.song) return toast('Pick a song first', true);
    const where = $('#ms_where').value, body = { fade_in: +$('#ms_fi').value, fade_out: +$('#ms_fo').value, volume: +$('#ms_vol').value, loop: $('#ms_loop').checked, credit: $('#ms_credit').value };
    if (!$('#ms_cont').checked) body.start = MS.start;
    const cont = $('#ms_cont').checked, file = MS.song.file;
    stopAudio(); closeSheet();
    await addMusic(file, cont, where === 'whole' ? { ...body, whole: true } : body);
  };
  const first = info.songs.find(sg => !sg.intro) || info.songs[0];
  if (first) { $('#ms_song').value = first.file; choose(first); } else if (info.intro_available) { $('#ms_song').value = 'intro'; pickFile('intro'); } else { $('#ms_song').value = MS.lib.length ? '' : '__pick'; }
  const obs = new MutationObserver(() => { if (!$('#ms_strip')) { stopAudio(); obs.disconnect(); } }); obs.observe($('#sheetBody'), { childList: true });
}
let immichVids = [], picked = new Set();
const trimOnImport = () => lsGet('kv.trimImport', '1') === '1';
function openLibrary(tab) {
  sheet(`<div class="inline libhead"><div class="tabs"><button class="tab ${tab === 'immich' ? 'active' : ''}" data-t="immich">Immich</button><button class="tab ${tab === 'files' ? 'active' : ''}" data-t="files">Files</button><button class="tab ${tab === 'clips' ? 'active' : ''}" data-t="clips">In this project</button></div><span class="spacer"></span>
    <label class="check libtrim" title="New clips open in the trimmer: pick each one's part and speed (Enter to queue it, N to leave it out), then they all go on the timeline together"><input type="checkbox" id="libTrim" ${trimOnImport() ? 'checked' : ''}> Pick each clip's part and speed before it goes on the timeline</label></div>
    <div id="libBody"></div>`, { wide: true });
  $('#libTrim').onchange = e => lsSet('kv.trimImport', e.target.checked ? '1' : '0');
  $$('.tabs .tab').forEach(b => b.onclick = () => { $$('.tabs .tab').forEach(x => x.classList.toggle('active', x === b)); renderLib(b.dataset.t); });
  renderLib(tab);
}
function renderLib(tab) {
  const b = $('#libBody');
  if (tab === 'files') {
    b.innerHTML = `<div class="actions"><button class="pill" id="pickFiles">Choose files…</button><button class="pill" id="pickFolder">Choose a folder…</button></div><div class="drop" id="dropZone">…or drop videos anywhere in the window</div><p class="muted">Clips are copied into the project and ordered by the time they were shot.</p>`;
    $('#pickFiles').onclick = () => guard(async () => { if (await isRemote()) { const fs = await chooseLocalFiles('files'); if (fs.length) uploadVideos(fs); return; } const r = await pickPaths('files'); if (r.paths.length) importPaths(r.paths); });
    $('#pickFolder').onclick = () => guard(async () => { if (await isRemote()) { const fs = await chooseLocalFiles('folder'); if (fs.length) uploadVideos(fs); else toast('No videos in that folder'); return; } const r = await pickPaths('folder'); if (r.paths.length) importPaths(r.paths); });
  } else if (tab === 'clips') {
    b.innerHTML = P.clips.length ? `<div class="cards">${P.clips.map(c => `<div class="card ${c.in_timeline ? 'inproj' : ''}" data-src="${esc(c.src)}" title="Click to pick the part you want">${c.thumb_url ? `<img src="${c.thumb_url}">` : '<div class="noimg">…</div>'}<div class="ci">${esc(c.name)}${c.media ? ` · ${fmt(c.media.duration)}` : ''}</div>${c.in_timeline ? '<span class="badge">in timeline</span>' : ''}<button class="quick" title="Add the whole clip to the end">+ whole</button></div>`).join('')}</div><p class="muted">Click a clip to pick the part you want. <b>+ whole</b> adds all of it.</p>` : '<div class="hint">No clips in this project yet.</div>';
    $$('.card', b).forEach(c => c.onclick = e => {
      if (e.target.closest('.quick')) { e.stopPropagation(); return guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/segments`, { kind: 'clip', src: c.dataset.src })); toast('Added the whole clip'); }); }
      openTrimmer([c.dataset.src]);
    });
  } else {
    b.innerHTML = `<div class="inline" style="margin-bottom:10px"><button class="iconbtn" id="dayPrev" title="previous day">‹</button><input type="date" id="immichDate" value="${P.date || new Date().toISOString().slice(0, 10)}" style="flex:0 0 150px"><button class="iconbtn" id="dayNext" title="next day">›</button><select id="immichDays" style="flex:0 0 90px"><option value="1">1 day</option><option value="2">2 days</option><option value="7">week</option></select><span id="immichCount" class="muted"></span><span class="spacer"></span><button class="pill sm" id="immichAddSel" disabled>Add selected</button><button class="pill sm primary" id="immichAddAll">Add all</button></div><div id="immichList"><div class="hint">Loading…</div></div>`;
    $('#immichDate').onchange = $('#immichDays').onchange = loadImmich;
    const shift = d => { const x = new Date($('#immichDate').value + 'T12:00:00'); x.setDate(x.getDate() + d); $('#immichDate').value = x.toISOString().slice(0, 10); loadImmich(); };
    $('#dayPrev').onclick = () => shift(-1); $('#dayNext').onclick = () => shift(1);
    $('#immichAddAll').onclick = () => { const have = new Set(P.clips.map(c => c.name)); importImmich(immichVids.filter(v => !have.has(v.filename))); };
    $('#immichAddSel').onclick = () => importImmich(immichVids.filter(v => picked.has(v.id)));
    loadImmich();
  }
}
async function loadImmich() {
  const box = $('#immichList'); if (!box) return; picked.clear(); $('#immichAddSel').disabled = true;
  box.innerHTML = '<div class="hint">Loading…</div>';
  try { immichVids = await api('GET', `/api/immich/videos?date=${$('#immichDate').value}&days=${$('#immichDays').value}`); }
  catch (e) { box.innerHTML = `<div class="hint">${esc(e.message)}<br><br><button class="pill" onclick="openSettings('app')">Set up Immich</button></div>`; return; }
  const have = new Set(P.clips.map(c => c.name)); const fresh = immichVids.filter(v => !have.has(v.filename));
  $('#immichCount').textContent = immichVids.length ? `${immichVids.length} video${immichVids.length > 1 ? 's' : ''}${fresh.length !== immichVids.length ? ` · ${immichVids.length - fresh.length} already in` : ''}` : '';
  $('#immichAddAll').disabled = !fresh.length;
  if (!immichVids.length) { box.innerHTML = '<div class="hint">No videos on that day.</div>'; return; }
  box.innerHTML = `<div class="cards">${immichVids.map(v => `<div class="card ${have.has(v.filename) ? 'inproj' : ''}" data-id="${v.id}"><img src="${v.thumb_url}" loading="lazy"><div class="ci">${esc((v.taken_at || '').slice(11, 16))} · ${esc((v.duration || '').replace(/^0?0:|\.\d+$/g, ''))}</div>${have.has(v.filename) ? '<span class="badge">✓</span>' : ''}</div>`).join('')}</div><p class="muted">Click to select, then <b>Add selected</b> — or <b>Add all</b>. Clips land in the order they were shot.</p>`;
  $$('.card', box).forEach(c => c.onclick = () => { if (c.classList.contains('inproj')) return; c.classList.toggle('picked'); c.classList.contains('picked') ? picked.add(c.dataset.id) : picked.delete(c.dataset.id); $('#immichAddSel').disabled = !picked.size; });
}
async function importPaths(paths) {
  const trim = trimOnImport();
  await guard(async () => { const r = await api('POST', `/api/projects/${P.name}/import`, { paths, add: !trim }); setProject(r.project); closeSheet(); if (trim && r.added.length) openTrimmer(r.added); else toast(`Imported ${r.added.length} clip(s)`); });
}
async function importImmich(assets) {
  if (!assets.length) return toast('Nothing to add');
  closeSheet(); const trim = trimOnImport();
  await guard(async () => { const j = await api('POST', `/api/projects/${P.name}/import-immich`, { assets: assets.map(a => ({ id: a.id, filename: a.filename, created_utc: a.created_utc, device: a.device })), add: !trim }); watchJob(j, async done => { await refresh(); if (trim && done.added && done.added.length) openTrimmer(done.added); else toast(`Added ${assets.length} clip(s)`); }); });
}
// whole-window drop of files
let dragDepth = 0;
window.addEventListener('dragenter', e => { if (e.dataTransfer.types.includes('Files') && P) { dragDepth++; if (!$('#dropHint')) { const d = document.createElement('div'); d.id = 'dropHint'; d.textContent = 'Drop videos to add clips, or pictures to show them over the video'; document.body.appendChild(d); } } });
window.addEventListener('dragleave', () => { if (--dragDepth <= 0) { dragDepth = 0; $('#dropHint') && $('#dropHint').remove(); } });
window.addEventListener('dragover', e => { if (e.dataTransfer.types.includes('Files')) e.preventDefault(); });
window.addEventListener('drop', e => {
  dragDepth = 0; $('#dropHint') && $('#dropHint').remove();
  if (!e.dataTransfer.files.length || !P) return; e.preventDefault();
  const all = [...e.dataTransfer.files];
  const pics = all.filter(f => /^image\//.test(f.type) || /\.(jpe?g|png|webp|heic|heif|gif)$/i.test(f.name)), vids = all.filter(f => !pics.includes(f));
  if (pics.length) uploadImages(pics, e.target.closest && e.target.closest('#tl') ? xToT(contentX(e)) : T);
  if (vids.length) uploadVideos(vids);
});
function uploadVideos(vids) {
  const fd = new FormData(); for (const f of vids) fd.append('files', f);
  toast(`Uploading ${vids.length} file(s)…`);
  const trim = trimOnImport();
  return guard(async () => { const r = await api('POST', `/api/projects/${P.name}/upload?add=${!trim}`, fd); setProject(r.project); closeSheet(); if (trim && r.added.length) openTrimmer(r.added); else toast(`Imported ${r.added.length} clip(s)`); });
}

// ================================================================== pictures over the video (the images track)
// Each picture shows for a while, full screen or in a box. They sit on the pink lane above the clips
// (drag to move, drag an end to change how long), and in the player (drag to place, corners resize).
const imgOf = id => (P && id ? (P.images || []).find(x => x.id === id) : null);
const IMG_SIZES = [['full', 'Full screen', null], ['large', 'Large', 0.8], ['half', 'Half', 0.5], ['small', 'Small', 0.32]];
const POS9 = ['tl', 't', 'tr', 'l', 'c', 'r', 'bl', 'b', 'br'];
// ---- picture in picture (a second clip in a box over a clip): layout math shared by the player,
// the inspector and the recorder preview. Boxes are [x, y, w, h] fractions of the frame (centre and
// size; h null = the picture's own aspect). Mirrors edits.pip_layout on the server.
const canvasWH = () => (P && P.layout) ? [P.layout.width, P.layout.height] : [1920, 1080];
const pipAspect = m => (m && m.width && m.height) ? m.height / m.width : 9 / 16;   // height / width of the inset's picture
function pipAnchorBox(w, pos, W, H, aspect, m = 0.04) {
  const hf = w * W / H * aspect, i = Math.max(0, POS9.indexOf(pos)), col = i % 3, row = Math.floor(i / 3);
  return [[m + w / 2, 0.5, 1 - m - w / 2][col], [m + hf / 2, 0.5, 1 - m - hf / 2][row], w, null].map(v => v == null ? null : +v.toFixed(4));
}
const pipIsFull = pp => !!(pp && !pp.hidden && pp.box && pp.box[3] != null && pp.box[2] >= 0.999 && pp.box[3] >= 0.999);   // B-roll: covers the picture
function pipLayoutBoxes(name, pos, W, H, aspect) {   // -> { box: main clip's box or null, pip: inset box, shape }
  const portrait = H > W;
  if (name === 'full') return { box: null, pip: [0.5, 0.5, 1, 1], shape: 'rect' };
  if (name === 'stacked') {
    if (!portrait) return { box: [0.69, 0.5, 0.62, 1], pip: [0.19, 0.5, 0.38, 1], shape: 'rect' };
    const hc = +(W / H).toFixed(4);
    return { box: [0.5, +((1 + hc) / 2).toFixed(4), 1, +(1 - hc).toFixed(4)], pip: [0.5, +(hc / 2).toFixed(4), 1, hc], shape: 'rect' };
  }
  const w = name === 'corner-large' ? (portrait ? 0.6 : 0.45) : (portrait ? 0.42 : 0.3);
  return { box: null, pip: pipAnchorBox(w, pos || 'br', W, H, aspect), shape: 'round' };
}
const pipLayoutNames = (W, H) => [['full', 'Over the picture'], ['corner', 'Small inset'], ['corner-large', 'Large inset'], ['stacked', H > W ? 'Stacked' : 'Side by side'], ['hidden', 'Hide']];
function pipLayoutOf(s) {      // which standard layout a clip + inset currently is in ('' = custom)
  const pp = s.pip; if (!pp) return '';
  if (pp.hidden) return 'hidden';
  if (pipIsFull(pp) && !s.box) return 'full';
  const [W, H] = canvasWH(), portrait = H > W;
  if (s.box && pp.box[3] != null) return 'stacked';
  if (pp.box[3] != null) return '';
  const w = pp.box[2];
  return Math.abs(w - (portrait ? 0.42 : 0.3)) < 0.01 ? 'corner' : Math.abs(w - (portrait ? 0.6 : 0.45)) < 0.01 ? 'corner-large' : '';
}
function pipAnchorOf(s) {
  const pp = s.pip; if (!pp || pp.box[3] != null) return null;
  const [W, H] = canvasWH(), ar = pipAspect(pp.media);
  return POS9.find(p => { const [ax, ay] = pipAnchorBox(pp.box[2], p, W, H, ar); return Math.abs(ax - pp.box[0]) < 0.01 && Math.abs(ay - pp.box[1]) < 0.01; }) || null;
}
const boxH = (box, W, H, aspect, shape) => box[3] != null ? box[3] : box[2] * W / H * (shape === 'circle' ? 1 : aspect);
function boxStyle(el, box, W, H, aspect, shape) {   // position an absolutely placed element (centre-anchored) in a box
  el.style.left = `${box[0] * 100}%`; el.style.top = `${box[1] * 100}%`; el.style.width = `${box[2] * 100}%`; el.style.height = `${boxH(box, W, H, aspect, shape) * 100}%`;
}
function mainBoxStyle(el, box, mirror = false, W = null, H = null) {   // a <video> that normally fills its container, placed in a box (or back to full)
  if (box) { if (W == null) [W, H] = canvasWH(); boxStyle(el, box, W, H, 9 / 16); el.style.right = el.style.bottom = 'auto'; el.style.transform = `translate(-50%, -50%)${mirror ? ' scaleX(-1)' : ''}`; }
  else { el.style.left = el.style.top = el.style.width = el.style.height = el.style.right = el.style.bottom = ''; el.style.transform = mirror ? 'scaleX(-1)' : ''; }
}
function imgHeightFrac(L, w) {   // the picture's height as a fraction of the frame height, at width fraction w
  const fw = (P.layout && P.layout.width) || 1920, fh = (P.layout && P.layout.height) || 1080;
  return w * fw / fh * ((L.ih || 9) / (L.iw || 16));
}
function anchorBox(L, w, pos, m = 0.05) {
  const hf = imgHeightFrac(L, w), i = Math.max(0, POS9.indexOf(pos)), col = i % 3, row = Math.floor(i / 3);
  return [[m + w / 2, 0.5, 1 - m - w / 2][col], [m + hf / 2, 0.5, 1 - m - hf / 2][row], w].map(v => +v.toFixed(4));
}
function currentAnchor(L) {
  if (!L.box) return null;
  return POS9.find(p => { const [ax, ay] = anchorBox(L, L.box[2], p); return Math.abs(ax - L.box[0]) < 0.01 && Math.abs(ay - L.box[1]) < 0.01; }) || null;
}
const sizeName = L => !L.box ? 'full' : ((IMG_SIZES.find(z => z[2] && Math.abs(z[2] - L.box[2]) < 0.01) || [0, 'box'])[1]).toLowerCase();
function selectImage(id, { seekInto = true } = {}) {
  selImg = id; SELS.clear(); sel = selB = selVo = selSting = null; selMusic = false;
  $$('#track .block.selected, #lanes .selected').forEach(x => x.classList.remove('selected'));
  $$('#imgLane .imgblk').forEach(x => x.classList.toggle('selected', x.dataset.id === id));
  const L = imgOf(id);
  if (L && seekInto && !(T >= L.at && T < L.at + L.duration)) seek(Math.min(L.at + Math.min(0.5, L.duration / 2), total()), true);
  else VP.sync(T, true);
  renderInspector();
}
async function patchImage(id, body) {
  try { setProject(await api('PATCH', `/api/projects/${P.name}/images/${id}`, body)); }
  catch (e) { toast(e.message, true); refresh(); }
}
async function deleteImage(id) { await guard(async () => { setProject(await api('DELETE', `/api/projects/${P.name}/images/${id}`)); selImg = null; renderInspector(); VP.sync(T, true); toast('Picture removed · ⌘Z undoes'); }); }
async function addImages(files, at = T) {
  await guard(async () => {
    const p = await api('POST', `/api/projects/${P.name}/images`, { files, at, for: 3 });
    setProject(p); if (p.new_ids && p.new_ids.length) selectImage(p.new_ids[0]);
    toast(`${files.length > 1 ? `${files.length} pictures` : 'Picture'} added at ${fmt(at)} · drag it on the timeline or on the video`);
  });
}
async function uploadImages(list, at = T) {
  const fd = new FormData(); for (const f of list) fd.append('files', f, f.name || 'pasted.png'); fd.append('at', at); fd.append('dur', 3);
  await guard(async () => {
    const p = await api('POST', `/api/projects/${P.name}/images/upload`, fd);
    setProject(p); if (p.new_ids && p.new_ids.length) selectImage(p.new_ids[0]);
    toast(`${p.new_ids.length > 1 ? `${p.new_ids.length} pictures` : 'Picture'} added at ${fmt(at)} · drag it on the timeline or on the video`);
  });
}
const pickImages = () => guard(async () => { const r = await pickPaths('images'); if (r.paths.length) await addImages(r.paths, T); });
document.addEventListener('paste', e => {
  if (!P || sheetOpen()) return;
  const tag = document.activeElement && document.activeElement.tagName; if (tag === 'INPUT' || tag === 'TEXTAREA') return;
  const files = [...((e.clipboardData && e.clipboardData.files) || [])].filter(f => f.type.startsWith('image/'));
  if (!files.length) return;
  e.preventDefault(); uploadImages(files, T);
});
function renderImageLane() {
  const lane = $('#imgLane'), imgs = P.images || [], ROW = 18;
  const rows = [], rowOf = new Map();       // overlapping pictures get their own rows
  for (const L of [...imgs].sort((a, b) => a.at - b.at)) { let r = rows.findIndex(end => end <= L.at + 1e-3); if (r < 0) { r = rows.length; rows.push(0); } rows[r] = L.at + L.duration; rowOf.set(L.id, r); }
  const marks = allMarkers();
  lane.style.width = `${TL.W}px`; lane.style.height = imgs.length ? `${rows.length * ROW + 2}px` : '14px';
  lane.innerHTML = trackLabel('V3', 'Pictures over the video: drop or paste one (⌘V), or + Add ▸ Picture');
  lane.title = imgs.length ? '' : 'Pictures over the video go here: drop or paste one (⌘V), or + Add ▸ Picture';
  for (const L of imgs) {
    const d = document.createElement('div');
    d.className = 'imgblk' + (L.id === selImg ? ' selected' : '') + (L.missing ? ' missing' : ''); d.dataset.id = L.id;
    const place = (a, b) => { const x0 = tToX(a); d.style.left = `${x0}px`; d.style.width = `${Math.max(22, tToX(b) - x0)}px`; };
    place(L.at, L.at + L.duration); d.style.top = `${1 + rowOf.get(L.id) * ROW}px`;
    d.innerHTML = `${L.url ? `<img src="${L.url}" draggable="false">` : ''}<span>${fmt(L.duration)}</span><div class="eh l"></div><div class="eh r"></div>`;
    d.title = `${L.file.split('/').pop()}: drag to move, drag an end to change how long it shows`;
    dragOn(d, {
      down: e => { stop(); const eh = e.target.closest('.eh'); selectImage(L.id, { seekInto: false }); return { edge: eh ? (eh.classList.contains('l') ? 'l' : 'r') : null, x: e.clientX, a: L.at, b: L.at + L.duration, ph: T, moved: false }; },
      move: (ev, c) => {
        const dx = ev.clientX - c.x; if (!c.moved && Math.abs(dx) < 3) return; c.moved = true;
        const snap = t => (Math.abs(tToX(t) - tToX(c.ph)) < 8 ? c.ph : t);    // to where the playhead was when the drag began
        let a = c.a, b = c.b;
        if (c.edge === 'l') a = clamp(snap(xToT(tToX(c.a) + dx)), 0, c.b - 0.3);
        else if (c.edge === 'r') b = Math.max(c.a + 0.3, snap(xToT(tToX(c.b) + dx)));
        else { a = clamp(snap(xToT(tToX(c.a) + dx)), 0, Math.max(0, total() - 0.2)); b = a + (c.b - c.a); }
        c.na = a; c.nb = b; place(a, b); $('span', d).textContent = `${fmt(b - a)} · ${sizeName(L)}`;
        L.at = a; L.duration = b - a;                   // live preview in the player
        seek(c.edge === 'r' ? Math.max(a, b - 0.04) : a + 0.01);
      },
      up: (ev, c) => {
        if (c.moved && c.na != null) patchImage(L.id, { at: +c.na.toFixed(3), for: +(c.nb - c.na).toFixed(3) });
        else if (!(T >= L.at && T < L.at + L.duration)) seek(L.at + Math.min(0.5, L.duration / 2), true);
      },
    });
    lane.appendChild(d);
  }
  for (const mk of marks) {
    const done = imgs.some(L => Math.abs(L.at - mk.t) < 0.35 || (L.at <= mk.t && mk.t < L.at + L.duration));
    const pin = document.createElement('button');
    pin.className = 'mkpin' + (done ? ' done' : ''); pin.style.left = `${tToX(mk.t)}px`; pin.textContent = done ? '' : '+';
    pin.title = done ? `Marker at ${fmt(mk.t)}` : `Marker at ${fmt(mk.t)}: click to add pictures here (or jump here and ⌘V / drop)`;
    pin.onpointerdown = e => e.stopPropagation();
    pin.onclick = e => { e.stopPropagation(); stop(); seek(mk.t, true); if (!done) pickImages(); };
    lane.appendChild(pin);
  }
}
async function toggleMarker() {      // M: add a marker on the clip at the playhead, or remove the one right there
  const L = locate(T); if (!L || L.seg.kind !== 'clip') return toast('Markers go on clips: put the playhead over a clip');
  const s = L.seg, spd = s.speed || 1, src = s.placed.src_in + L.off * spd;
  const near = segMarkers(s).find(mk => Math.abs(tToX(mk.t) - tToX(T)) < 6 || Math.abs(mk.t - T) < 0.1);
  const markers = near ? s.markers.filter(m => m !== near.src) : [...(s.markers || []), +src.toFixed(3)];
  await patchSeg(s.id, { markers });
  toast(near ? 'Marker removed' : `◆ Marker at ${fmt(T)} · add pictures with the + above it, ⌘V or a drop`);
}
function jumpMarker(dir) {           // , and . : previous / next marker
  const ms = allMarkers(); if (!ms.length) return toast('No markers yet: press M here, or Space while recording');
  const m = dir > 0 ? ms.find(x => x.t > T + 0.02) : [...ms].reverse().find(x => x.t < T - 0.02);
  if (m) { stop(); seek(m.t, true); } else toast(dir > 0 ? 'No more markers after this' : 'No markers before this');
}
dragOn($('#imgLane'), {   // a click on the empty lane jumps there (a press that drifts does nothing)
  down: e => (e.target !== $('#imgLane') || !P || !P.timeline.length) ? false : { x0: e.clientX },
  up: (ev, c) => { if (Math.abs(ev.clientX - c.x0) < 4) { select(null); seek(xToT(contentX(ev)), true); } },
});
// dragging a picture on the video moves it; its corners resize it from the opposite corner
function layerPointer(e, id) {
  if (e.button !== 0) return;
  const L = imgOf(id); if (!L) return;
  e.preventDefault(); e.stopPropagation(); stop();
  if (selImg !== id) selectImage(id, { seekInto: false });
  if (!L.box) return;
  const el = e.currentTarget, cr = $('#canvas').getBoundingClientRect(), cw = cr.width, ch = cr.height;
  const handle = e.target.closest('.rz'), x0 = e.clientX, y0 = e.clientY, box0 = [...L.box];
  const ar = (L.ih || 9) / (L.iw || 16), hfOf = w => w * cw * ar / ch;
  try { el.setPointerCapture(e.pointerId); } catch { }
  let moved = false;
  const move = ev => {
    let [x, y, w] = box0;
    if (handle) {
      const c = handle.dataset.c, sx = c.includes('l') ? -1 : 1, sy = c.includes('t') ? -1 : 1;
      const ox = x - sx * w / 2, oy = y - sy * hfOf(w) / 2;
      const px = (ev.clientX - cr.left) / cw, py = (ev.clientY - cr.top) / ch;
      w = clamp(Math.max(sx * (px - ox), sy * (py - oy) * ch / (cw * ar)), 0.06, 1.6);
      x = ox + sx * w / 2; y = oy + sy * hfOf(w) / 2;
    } else {
      x += (ev.clientX - x0) / cw; y += (ev.clientY - y0) / ch;
      const hf = hfOf(w), m = 0.05, tol = 0.012;       // snap to the centre lines and to a 5% margin
      for (const cx of [0.5, m + w / 2, 1 - m - w / 2]) if (Math.abs(x - cx) < tol) { x = cx; break; }
      for (const cy of [0.5, m + hf / 2, 1 - m - hf / 2]) if (Math.abs(y - cy) < tol) { y = cy; break; }
    }
    moved = true; L.box = [x, y, w];
    el.style.left = `${x * 100}%`; el.style.top = `${y * 100}%`; el.style.width = `${w * 100}%`;
  };
  const up = () => {
    el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); el.removeEventListener('pointercancel', up);
    if (moved) patchImage(id, { box: L.box.map(v => +v.toFixed(4)) });
  };
  el.addEventListener('pointermove', move); el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up);
}
// dragging the inset on the video moves it; its corners resize it from the opposite corner (aspect kept)
$('#pipBox').addEventListener('pointerdown', e => {
  if (e.button !== 0 || !P) return;
  const box = $('#pipBox'), id = box.dataset.seg, s = P.timeline.find(x => x.id === id); if (!s || !s.pip) return;
  if (pipIsFull(s.pip)) { if (sel !== id) select(id); return; }     // B-roll over the whole picture: nothing to drag
  e.preventDefault(); e.stopPropagation(); stop();
  if (sel !== id) select(id);
  const cr = $('#canvas').getBoundingClientRect(), cw = cr.width, ch = cr.height, [W, H] = canvasWH();
  const handle = e.target.closest('.rz'), x0 = e.clientX, y0 = e.clientY, b0 = [...s.pip.box], ar = pipAspect(s.pip.media);
  const hfOf = w => boxH([0, 0, w, b0[3] != null ? b0[3] * w / b0[2] : null], W, H, ar, s.pip.shape);
  try { box.setPointerCapture(e.pointerId); } catch { }
  let moved = false;
  const move = ev => {
    let [x, y, w] = b0;
    if (handle) {
      const c = handle.dataset.c, sx = c.includes('l') ? -1 : 1, sy = c.includes('t') ? -1 : 1;
      const ox = x - sx * w / 2, oy = y - sy * hfOf(w) / 2;
      const px = (ev.clientX - cr.left) / cw, py = (ev.clientY - cr.top) / ch;
      w = clamp(Math.max(sx * (px - ox), sy * (py - oy) * w / hfOf(w)), 0.08, 1);
      x = ox + sx * w / 2; y = oy + sy * hfOf(w) / 2;
    } else {
      x += (ev.clientX - x0) / cw; y += (ev.clientY - y0) / ch;
      const hf = hfOf(w), m = 0.04, tol = 0.012;       // snap to the centre lines and to the margin
      for (const cx of [0.5, m + w / 2, 1 - m - w / 2]) if (Math.abs(x - cx) < tol) { x = cx; break; }
      for (const cy of [0.5, m + hf / 2, 1 - m - hf / 2]) if (Math.abs(y - cy) < tol) { y = cy; break; }
    }
    moved = true; s.pip.box = [x, y, w, b0[3] != null ? hfOf(w) : null];
    boxStyle(box, s.pip.box, W, H, ar, s.pip.shape);
  };
  const up = () => {
    box.removeEventListener('pointermove', move); box.removeEventListener('pointerup', up); box.removeEventListener('pointercancel', up);
    if (moved) { const [x, y, w, h] = s.pip.box; patchSeg(id, { pip: { box: { x: +x.toFixed(4), y: +y.toFixed(4), w: +w.toFixed(4), h: h == null ? null : +h.toFixed(4) } } }); }
  };
  box.addEventListener('pointermove', move); box.addEventListener('pointerup', up); box.addEventListener('pointercancel', up);
});
function renderImageInspector(el, L, close) {
  const sk = !L.box ? 'full' : (IMG_SIZES.find(z => z[2] && Math.abs(z[2] - L.box[2]) < 0.01) || [''])[0], anchor = currentAnchor(L);
  el.innerHTML = `<h3>Picture <span class="sub" title="${esc(L.file)}">${esc(L.file.split('/').pop())}</span>${close}</h3>` +
    `<div class="insp-img" style="margin-bottom:12px">${L.url ? `<img src="${L.url}">` : ''}${L.missing ? '<b style="color:var(--danger)">file missing</b>' : ''}<span class="spacer"></span><button class="link" id="imChange">Change picture…</button></div>` +
    field('Starts at', `<div class="inline"><input type="text" id="imAt" value="${fmt(L.at, 2)}"><button class="link" id="imAtPh" title="Start it at the playhead">← playhead</button></div>`) +
    field('Shows for (seconds)', `<input type="number" id="imFor" step="0.5" min="0.3" value="${+L.duration.toFixed(2)}" style="width:80px">`) +
    field('Size', `<div class="seg" id="imSize">${IMG_SIZES.map(([k, label]) => `<button data-k="${k}" class="${k === sk ? 'on' : ''}">${label}</button>`).join('')}</div>`) +
    (L.box ? field('Position', `<div class="inline"><div class="grid9" id="imPos">${POS9.map(p => `<button data-p="${p}" class="${p === anchor ? 'on' : ''}"></button>`).join('')}</div><span class="muted" style="font-size:11.5px;line-height:1.4">or drag it on the video;<br>drag a corner to resize</span></div>`)
           : field('Fit', `<div class="seg" id="imFit"><button data-v="contain" class="${L.fit !== 'cover' ? 'on' : ''}">Whole picture</button><button data-v="cover" class="${L.fit === 'cover' ? 'on' : ''}">Fill the frame</button></div>`)) +
    field('Fade in / out (seconds)', `<input type="number" id="imFade" step="0.05" min="0" max="2" value="${L.fade}" style="width:70px">`) +
    `<div class="sep"></div><div class="actions"><button class="link" id="imFront" title="Draw it above the other pictures">Bring to front</button><button class="link" id="imDup">Duplicate</button><span class="spacer"></span><button class="link danger" id="imDel">Delete</button></div>`;
  $('#inspClose').onclick = () => { selImg = null; renderTimeline(); renderInspector(); VP.sync(T, true); };
  $('#imChange').onclick = () => guard(async () => { const r = await pickPaths('image'); if (r.paths[0]) await patchImage(L.id, { file: r.paths[0] }); });
  $('#imAt').onchange = e => patchImage(L.id, { at: e.target.value }); $('#imAt').onkeydown = e => { if (e.key === 'Enter') e.target.blur(); };
  $('#imAtPh').onclick = () => patchImage(L.id, { at: T });
  $('#imFor').onchange = e => patchImage(L.id, { for: Math.max(0.3, +e.target.value || 3) });
  $$('#imSize button').forEach(b => b.onclick = () => {
    const z = IMG_SIZES.find(x => x[0] === b.dataset.k);
    if (!z[2]) return patchImage(L.id, { box: null });
    const pos = L.box ? currentAnchor(L) : (z[0] === 'small' ? 'tr' : 'c');
    patchImage(L.id, { box: pos ? anchorBox(L, z[2], pos) : [L.box[0], L.box[1], z[2]] });
  });
  $$('#imPos button').forEach(b => b.onclick = () => patchImage(L.id, { box: anchorBox(L, L.box[2], b.dataset.p) }));
  $$('#imFit button').forEach(b => b.onclick = () => patchImage(L.id, { fit: b.dataset.v }));
  $('#imFade').onchange = e => patchImage(L.id, { fade: Math.max(0, +e.target.value || 0) });
  $('#imFront').onclick = () => patchImage(L.id, { front: true });
  $('#imDup').onclick = () => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/images`, { file: L.file, at: L.at + L.duration, for: L.duration, box: L.box, fit: L.fit }); setProject(p); if (p.new_ids) selectImage(p.new_ids[0]); });
  $('#imDel').onclick = () => deleteImage(L.id);
}

// ================================================================== trimmer (source viewer)
// Watch a clip, drag the yellow handles (or press I / O) around the part you want, press Enter.
// After an import the new clips come through one by one (Enter adds and moves on, N skips). For a
// clip already on the timeline (double-click it) the handles start at its in/out on the whole source.
// The trimmer: the source viewer for imports (a queue of clips: pick each one's part and speed, then add
// them all at once), library clips and re-trimming a timeline clip. TR.items keeps every queued clip's
// in / out / speed / decision so you can move between them freely; TR.in/out/speed/dur are the live copy
// of the current item.
const TR = { queue: [], items: [], i: 0, src: null, segId: null, dur: 0, in: 0, out: 0, speed: 1, playing: false, stopAt: 0, raf: 0, poll: 0, added: 0 };
const trMulti = () => !TR.segId && TR.items.length > 1;
const trItem = () => TR.items[TR.i];
const trQueued = () => TR.items.filter(it => it.take);
function openTrimmer(srcs, { segId = null } = {}) {
  srcs = (Array.isArray(srcs) ? srcs : [srcs]).filter(Boolean);
  if (!srcs.length || !P) return;
  stop();
  Object.assign(TR, { queue: srcs, items: srcs.map(src => ({ src, in: 0, out: null, speed: 1, take: false, seen: false })), i: 0, segId, added: 0, src: null, dur: 0, speed: 1, playing: false });
  const edit = !!segId, where = lsGet('kv.trWhere', 'end'), multi = !edit && srcs.length > 1;
  sheet(`<div id="trimBox">
    <div class="trhead"><h2 id="trName"></h2><span id="trCount" class="muted"></span><span class="spacer"></span><button class="iconbtn" id="trClose" title="Close (esc)">✕</button></div>
    <div id="trQueue" class="${multi ? '' : 'hidden'}"></div>
    <div class="trstage"><video id="trVideo" playsinline preload="auto"></video><div id="trWait" class="hidden">Preparing a preview of this clip…</div></div>
    <div id="trBar"><div class="frames"></div><img class="wave hidden" alt=""><div class="shade l"></div><div class="shade r"></div><div class="win"><div class="h l" title="Drag to set the start"></div><div class="h r" title="Drag to set the end"></div></div><div class="ph"></div></div>
    <div id="trUsed"></div>
    <div class="trctl">
      <button class="playbtn" id="trPlay" title="Play / pause (space)"><svg viewBox="0 0 16 16" width="14" height="14"><path id="trPlayIcon" d="${PLAY_D}" fill="currentColor"/></svg></button>
      <span class="tc" id="trTime"></span>
      <button class="link" id="trIn" title="Start the part at the playhead (I)">Mark in <kbd>I</kbd></button>
      <button class="link" id="trOut" title="End the part at the playhead (O)">Mark out <kbd>O</kbd></button>
      <span id="trSel"></span>
      ${edit ? '' : `<span class="trspeed" title="Play the part at this speed and put it on the timeline at this speed (8× turns a minute into 7½ s)">${speedControl('trSpeed', 1)}<span id="trLen" class="muted"></span></span>`}
      <span class="spacer"></span>
      ${edit ? '' : `<select id="trWhere" title="Where the part goes on the timeline"><option value="end" ${where === 'end' ? 'selected' : ''}>Add at the end</option><option value="playhead" ${where === 'playhead' ? 'selected' : ''}>Insert at the playhead</option><option value="over" ${where === 'over' ? 'selected' : ''}>Over the video at the playhead (V2: the main track's sound carries on)</option><option value="frame" ${where === 'frame' ? 'selected' : ''}>In a small frame over the clip at the playhead</option></select>`}
    </div>
    <div class="foot">
      ${edit ? `<span class="muted trhint">Drag the yellow handles, or play and press I / O.</span><span class="spacer"></span><button class="pill" id="trCancel">Cancel</button><button class="pill primary" id="trApply">Update clip <kbd>⏎</kbd></button>`
             : `<span class="muted trhint" id="trHint"></span><span class="spacer"></span><button class="pill ghost" id="trSkip" title="${multi ? 'Leave this clip out (N)' : 'Leave this clip in the library (N)'}">Skip <kbd>N</kbd></button><button class="pill" id="trMore" title="Add this part now and keep picking parts of the same clip (⇧⏎)">Add & pick more <kbd>⇧⏎</kbd></button>${multi ? `<button class="pill primary" id="trAdd" title="Keep this part, with its speed, for the batch; queueing the last clip adds the whole batch (⏎)">Queue <kbd>⏎</kbd></button><button class="pill primary hidden" id="trAddAll" title="Put every queued part on the timeline, in this order, as one step">Add queued</button>` : `<button class="pill primary" id="trAdd">Add <kbd>⏎</kbd></button>`}`}
    </div>
  </div>`, { xl: true });
  $('#trClose').onclick = closeTrimmer;
  $('#trPlay').onclick = () => TR.playing ? trPause() : trPlay();
  $('#trIn').onclick = () => trMark('in'); $('#trOut').onclick = () => trMark('out');
  if (edit) { $('#trApply').onclick = trApply; $('#trCancel').onclick = closeTrimmer; }
  else {
    $('#trAdd').onclick = () => multi ? trQueue() : trAdd(false); $('#trMore').onclick = () => trAdd(true); $('#trSkip').onclick = trSkip;
    if ($('#trAddAll')) $('#trAddAll').onclick = trAddAll;
    $('#trWhere').onchange = e => { lsSet('kv.trWhere', e.target.value); e.target.blur(); trRender(); };
    bindSpeed('trSpeed', v => { TR.speed = Math.max(0.01, v); trSave(); trRate(); trRender(); });
  }
  $('#trVideo').onclick = () => TR.playing ? trPause() : trPlay();
  dragOn($('#trBar'), {
    down: e => { if (!TR.dur) return false; trPause(); const h = e.target.closest('.h'); if (h) return { h: h.classList.contains('l') ? 'in' : 'out' }; trSeek(trBarT(e)); return {}; },
    move: (ev, c) => {
      const t = trBarT(ev);
      if (c.h === 'in') { TR.in = clamp(t, 0, TR.out - 0.1); trSeek(TR.in); }
      else if (c.h === 'out') { TR.out = clamp(t, TR.in + 0.1, TR.dur); trSeek(TR.out); }
      else trSeek(t);
    },
    up: (ev, c) => { if (c.h) { trSave(); trQueueRender(); } },
  });
  trQueueRender();
  trLoad();
}
function trBarT(ev) { const r = $('#trBar').getBoundingClientRect(); return clamp((ev.clientX - r.left) / r.width, 0, 1) * TR.dur; }
// Can this browser play the source file itself? Chrome on a Mac decodes HEVC (iPhone clips, HDR included)
// in hardware, so there is no need to wait for the proxy to start trimming.
const _probeVideo = document.createElement('video');
function canPlaySource(m) {
  if (!m || !m.codec) return false;
  if (m.width && m.height && Math.max(m.width, m.height) > 3840) return false;
  const codecs = { hevc: 'video/mp4; codecs="hvc1.1.6.L93.B0"', h265: 'video/mp4; codecs="hvc1.1.6.L93.B0"', h264: 'video/mp4; codecs="avc1.640028"', av1: 'video/mp4; codecs="av01.0.08M.08"', vp9: 'video/webm; codecs="vp9"' };
  return codecs[m.codec] ? !!_probeVideo.canPlayType(codecs[m.codec]) : false;
}
function trSource(src) {
  const s = TR.segId ? P.timeline.find(x => x.id === TR.segId) : null;
  const c = (P.clips || []).find(x => x.src === src);
  const media = (s && s.media) || (c && c.media) || null;
  const own = (s && s.src_url) || (c && c.src_url) || null;
  return { seg: s, media, url: (s && s.proxy_url) || (c && c.proxy_url) || (own && canPlaySource(media) ? own : null) };
}
// keep the current item's marks and speed (so you can come back to it)
function trSave() {
  const it = trItem(); if (!it || !TR.dur || TR.segId) return;
  it.in = TR.in; it.out = TR.out >= TR.dur - 0.01 ? null : TR.out; it.speed = TR.speed; it.dur = TR.dur;
}
function trQueueRender() {
  const q = $('#trQueue'); if (!q || !trMulti()) return;
  q.innerHTML = TR.items.map((it, i) => {
    const c = (P.clips || []).find(x => x.src === it.src), d = it.dur || (c && c.media ? c.media.duration : 0) || 0;
    const len = it.take ? fmt(((it.out == null ? d : it.out) - it.in) / (it.speed || 1)) : fmt(d);
    return `<div class="qi ${i === TR.i ? 'cur' : ''} ${it.take ? 'take' : it.seen ? 'skip' : ''}" data-i="${i}" title="${esc(it.src.replace(/^clips\//, ''))}${it.take ? ' · queued' : it.seen ? ' · skipped' : ''}">${c && c.thumb_url ? `<img src="${c.thumb_url}" alt="">` : '<div class="noimg">…</div>'}<span class="qt">${it.take ? '✓ ' : it.seen ? '– ' : ''}${len}${it.take && (it.speed || 1) !== 1 ? ' · ' + fmtSpeed(it.speed) : ''}</span></div>`;
  }).join('');
  $$('.qi', q).forEach(el => el.onclick = () => { trSave(); trPause(); TR.i = +el.dataset.i; trLoad(); });
  const cur = $('.qi.cur', q); if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}
async function trLoad() {
  clearTimeout(TR.poll); cancelAnimationFrame(TR.raf); TR.playing = false;
  const box = $('#trimBox'); if (!box) return;
  const it = trItem(), src = it.src; TR.src = src;
  $('#trName').textContent = src.replace(/^clips\//, '');
  $('#trCount').textContent = TR.items.length > 1 ? `${TR.i + 1} of ${TR.items.length}` : '';
  const { seg, media, url } = trSource(src), v = $('#trVideo');
  if (!url || !media) {      // a proxy is being made for a source the browser cannot play: check back shortly
    TR.dur = 0; $('#trWait').classList.remove('hidden'); v.removeAttribute('src'); v.dataset.url = ''; trQueueRender(); trRender();
    TR.poll = setTimeout(async () => { try { await refresh(); } catch { } trLoad(); }, 1500);
    return;
  }
  $('#trWait').classList.add('hidden');
  TR.dur = media.duration || 0;
  if (seg) { TR.in = seg.in || 0; TR.out = seg.out == null ? TR.dur : Math.min(seg.out, TR.dur); TR.speed = 1; }
  else { TR.in = clamp(it.in || 0, 0, TR.dur); TR.out = it.out == null ? TR.dur : clamp(it.out, TR.in + 0.1, TR.dur); TR.speed = it.speed || 1; it.dur = TR.dur; }
  const sp = $('#trSpeed'); if (sp) { $('.sp-slider', sp).value = speedToSlider(TR.speed); $('.sp-num', sp).value = +(+TR.speed).toFixed(3); }
  if (v.dataset.url !== url) { v.dataset.url = url; v.src = url; }
  trRate();
  const toStart = () => { try { v.currentTime = TR.in; } catch { } trRender(); };
  if (v.readyState >= 1) toStart(); else v.onloadedmetadata = toStart;
  v.ontimeupdate = () => { if (v.paused) trRender(); };
  trQueueRender();
  // filmstrip + waveform of the whole source
  const bar = $('#trBar'), bw = bar.clientWidth || 800;
  const ar = media.width && media.height ? media.width / media.height : 16 / 9;
  const q = `src=${encodeURIComponent(src)}&start=0&end=${TR.dur}`;
  $('.frames', bar).style.backgroundImage = `url("/api/projects/${P.name}/strip?v=2&${q}&n=${clamp(Math.round(bw / (58 * ar)), 4, 40)}&h=58")`;
  const wv = $('.wave', bar);
  if (media.has_audio) { wv.src = `/api/projects/${P.name}/wave?${q}&w=${Math.ceil(bw / 50) * 50}&h=22&color=ffffff`; wv.classList.remove('hidden'); } else wv.classList.add('hidden');
  trLoadUsed();
  trRender();
}
function trRender() {
  const bar = $('#trBar'); if (!bar) return;
  const v = $('#trVideo'), d = TR.dur || 1, t = v ? v.currentTime || 0 : 0, pct = x => `${clamp(x / d, 0, 1) * 100}%`;
  $('.shade.l', bar).style.width = pct(TR.in);
  $('.shade.r', bar).style.width = `${(1 - clamp(TR.out / d, 0, 1)) * 100}%`;
  const win = $('.win', bar); win.style.left = pct(TR.in); win.style.width = `${clamp((TR.out - TR.in) / d, 0, 1) * 100}%`;
  $('.ph', bar).style.left = pct(t);
  $('#trTime').textContent = TR.dur ? `${fmt(t)} / ${fmt(TR.dur)}` : '';
  const whole = TR.in <= 0.01 && TR.out >= TR.dur - 0.01;
  $('#trSel').innerHTML = !TR.dur ? '' : whole ? `<span class="muted">whole clip · ${fmt(TR.dur)}</span>` : `<b>${fmt(TR.out - TR.in)}</b> <span class="muted">· ${fmt(TR.in)} → ${fmt(TR.out)}</span>`;
  const len = $('#trLen'); if (len) len.textContent = TR.dur && (TR.speed || 1) !== 1 ? `→ ${fmt((TR.out - TR.in) / TR.speed)} on the timeline${TR.speed > MUTE_ABOVE ? ', silent' : ''}` : '';
  const hint = $('#trHint'), n = trQueued().length, it = trItem();
  if (hint) hint.textContent = TR.added ? `${TR.added} part${TR.added > 1 ? 's' : ''} added` : trMulti() ? (n ? `${n} queued · they go on the timeline together when you queue or skip the last clip` : 'Pick the part and speed of each clip, Enter to queue it, N to leave it out · click a clip above to go back to it') : '';
  const qb = $('#trAdd'); if (qb && trMulti()) qb.innerHTML = it && it.take ? 'Queued ✓ · next <kbd>⏎</kbd>' : 'Queue <kbd>⏎</kbd>';
  const all = $('#trAddAll'); if (all) { all.classList.toggle('hidden', !n); all.textContent = `Add ${n} queued`; }
}
function trSeek(t) { const v = $('#trVideo'); if (!v || !TR.dur) return; try { v.currentTime = clamp(t, 0, TR.dur); } catch { } trRender(); }
// the preview plays at the chosen speed: the browser does up to 16×, faster is stepped frame by frame
function trRate() { const v = $('#trVideo'); if (!v) return; try { v.playbackRate = TR.speed > 16 ? 1 : clamp(TR.speed || 1, 0.0625, 16); } catch { } v.muted = TR.speed > MUTE_ABOVE; }
function trPlay() {
  const v = $('#trVideo'); if (!v || !TR.dur) return;
  let t = v.currentTime || 0;
  if (Math.abs(t - TR.out) < 0.08 || t >= TR.dur - 0.05) { t = TR.in; v.currentTime = t; }   // at the end of the part: replay it
  TR.stopAt = (t >= TR.in - 0.05 && t < TR.out) ? TR.out : TR.dur;                         // inside the part: stop at its end
  TR.playing = true; trRate();
  const fast = TR.speed > 16;
  if (!fast) v.play().catch(() => { });
  $('#trPlayIcon').setAttribute('d', PAUSE_D);
  let last = performance.now();
  const tick = now => {
    if (!$('#trimBox') || !TR.playing) return;
    if (fast) { if (!v.seeking) { try { v.currentTime = Math.min(TR.stopAt, (v.currentTime || 0) + TR.speed * (now - last) / 1000); } catch { } } last = now; }
    else if (v.paused) return;
    if (v.currentTime >= TR.stopAt - 0.001) { v.pause(); v.currentTime = TR.stopAt; trPause(); return; }
    trRender(); TR.raf = requestAnimationFrame(tick);
  };
  cancelAnimationFrame(TR.raf); TR.raf = requestAnimationFrame(tick);
}
function trPause() { TR.playing = false; const v = $('#trVideo'); if (v) v.pause(); cancelAnimationFrame(TR.raf); const ic = $('#trPlayIcon'); if (ic) ic.setAttribute('d', PLAY_D); trRender(); }
function trMark(which) {
  const v = $('#trVideo'); if (!v || !TR.dur) return; const t = clamp(v.currentTime || 0, 0, TR.dur);
  if (which === 'in') { TR.in = Math.min(t, TR.dur - 0.1); if (TR.out <= TR.in + 0.1) TR.out = TR.dur; }
  else { TR.out = Math.max(t, 0.1); if (TR.in >= TR.out - 0.1) TR.in = 0; }
  trSave(); trQueueRender(); trRender();
}
function trBody(it) {    // the add-segment body for one queued part
  const body = { src: it.src };
  if (it.in > 0.01) body.in = +it.in.toFixed(3);
  if (it.out != null && it.out < (it.dur || Infinity) - 0.01) body.out = +it.out.toFixed(3);
  if ((it.speed || 1) !== 1) body.speed = +it.speed;
  return body;
}
async function trAdd(more = false) {
  if (!TR.src || !TR.dur) return;
  trSave();
  const where = $('#trWhere') ? $('#trWhere').value : 'end', it = trItem();
  const body = { kind: 'clip', ...trBody({ src: TR.src, in: TR.in, out: TR.out, speed: TR.speed, dur: TR.dur }) };
  if (where === 'playhead') body.at_time = T;
  if (where === 'over') {          // onto the track above (V2), from the playhead
    trPause();
    return guard(async () => {
      const p = await api('POST', `/api/projects/${P.name}/videos`, { src: TR.src, at: T, in: +TR.in.toFixed(3), out: +TR.out.toFixed(3), speed: TR.speed || 1 });
      setProject(p); TR.added++; if (it) { it.seen = true; it.take = false; }
      const nb = bOf((p.new_ids || [])[0]); if (nb) { selectB(nb.id); T = Math.min(nb.end, total()); updatePlayhead(); }
      toast(`Over the video for ${fmt(nb ? nb.duration : 0)}: the main track's sound carries on · drag it on V2 to move it`); trAdvance();
    });
  }
  const over = where === 'frame';
  if (over) { body.kind = 'pip'; body.at_time = T; body.in = +TR.in.toFixed(3); body.out = +TR.out.toFixed(3); body.speed = TR.speed || 1; body.layout = where === 'over' ? 'full' : 'corner:' + lsGet('kv.recPos', 'br'); }
  trPause();
  await guard(async () => {
    const p = await api('POST', `/api/projects/${P.name}/segments`, body);
    setProject(p); TR.added++;
    if (it) { it.seen = true; it.take = false; }       // it is on the timeline already, not waiting in the queue
    const ns = p.new_id && p.timeline.find(x => x.id === p.new_id);
    if (where === 'playhead' && ns && ns.placed) { T = ns.placed.end; updatePlayhead(); }   // the next part lands after this one
    if (over && ns) { select(ns.id); T = ns.placed.end; updatePlayhead(); toast(where === 'over' ? `Over the video for ${fmt(ns.placed.duration)} — the clip's sound carries on; its own sound and speed are in the inspector` : 'In a frame over the clip — set its speed and corner in the inspector, or drag it on the video'); trAdvance(); return; }
    toast(`Added ${fmt((TR.out - TR.in) / (TR.speed || 1))} to the timeline${(TR.speed || 1) !== 1 ? ` at ${fmtSpeed(TR.speed)}` : ''}`);
    if (more) { const from = TR.out >= TR.dur - 0.1 ? 0 : TR.out; TR.in = from; TR.out = TR.dur; trSave(); trSeek(from); trLoadUsed(); trQueueRender(); }
    else trAdvance();
  });
}
// queue mode (several clips): Enter keeps this clip's part + speed for the batch, N leaves it out; the
// batch goes on the timeline, in order and as one undo step, when the last clip has been decided
function trQueue() { const it = trItem(); if (!it || !TR.dur) return; trSave(); it.take = true; it.seen = true; trAdvance(); }
function trSkip() { const it = trItem(); if (it) { trSave(); it.take = false; it.seen = true; } trAdvance(); }
function trAdvance() {
  trPause();
  const next = TR.items.findIndex((x, i) => i > TR.i && !x.seen);
  if (next >= 0) { TR.i = next; trLoad(); return; }
  const left = TR.items.findIndex(x => !x.seen);
  if (left >= 0 && trMulti()) { TR.i = left; trLoad(); return; }
  if (trMulti() && trQueued().length) { trAddAll(); return; }
  const n = TR.added, many = TR.items.length > 1; closeTrimmer();
  if (many) toast(n ? `Done: ${n} part${n > 1 ? 's' : ''} added` : 'Done');
}
async function trAddAll() {
  trSave();
  const items = trQueued(); if (!items.length) return;
  const where = $('#trWhere') ? $('#trWhere').value : 'end';
  trPause();
  await guard(async () => {
    let p;
    if (where === 'over') {            // onto the track above (V2), one after another from the playhead
      p = await api('POST', `/api/projects/${P.name}/videos`, { at: T, items: items.map(it => ({ src: it.src, in: it.in, out: it.out == null ? it.dur : it.out, speed: it.speed || 1 })) });
      T = Math.min(p.end, p.layout ? p.layout.total : p.end);
    } else if (where === 'frame') {       // placed one by one, each after the last (each splits the clip under the playhead)
      for (const it of items) { p = await api('POST', `/api/projects/${P.name}/segments`, { kind: 'pip', at_time: T, in: it.in, out: it.out == null ? it.dur : it.out, speed: it.speed || 1, src: it.src, layout: where === 'over' ? 'full' : 'corner:' + lsGet('kv.recPos', 'br') }); const ns = p.timeline.find(x => x.id === p.new_id); if (ns) T = ns.placed.end; }
    } else {
      const body = { items: items.map(trBody) }; if (where === 'playhead') body.at_time = T;
      p = await api('POST', `/api/projects/${P.name}/segments/batch`, body);
      const last = p.timeline.find(x => x.id === p.new_id); if (where === 'playhead' && last && last.placed) T = last.placed.end;
    }
    setProject(p); TR.added += items.length; updatePlayhead();
    const total = items.reduce((a, it) => a + ((it.out == null ? it.dur : it.out) - it.in) / (it.speed || 1), 0);
    closeTrimmer();
    toast(`Added ${items.length} clip${items.length > 1 ? 's' : ''} · ${fmt(total)} on the timeline`);
  });
}
function trLoadUsed() {    // parts of this clip that are already on the timeline, in green under the strip
  if (!$('#trUsed') || !TR.dur) return;
  const mk = [...new Set(P.timeline.filter(x => x.kind === 'clip' && x.clip === TR.src).flatMap(x => x.markers || []))];
  $$('#trBar .trmk').forEach(x => x.remove());
  for (const m of mk) { const i = document.createElement('i'); i.className = 'trmk'; i.style.left = `${clamp(m / TR.dur, 0, 1) * 100}%`; i.title = `marker at ${fmt(m)}`; $('#trBar').appendChild(i); }
  $('#trUsed').innerHTML = P.timeline.filter(x => x.kind === 'clip' && x.clip === TR.src && x.id !== TR.segId).map(x => { const a = x.in || 0, b = x.out == null ? TR.dur : x.out; return `<i style="left:${a / TR.dur * 100}%;width:${Math.max(0.3, (b - a) / TR.dur * 100)}%" title="already on the timeline: ${fmt(a)} → ${fmt(b)}"></i>`; }).join('');
}
async function trApply() {
  const s = P.timeline.find(x => x.id === TR.segId); if (!s || !TR.dur) return closeTrimmer();
  const body = { in: +TR.in.toFixed(3), out: TR.out >= TR.dur - 0.01 ? '' : +TR.out.toFixed(3) };
  await guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/segments/${s.id}`, body)); closeTrimmer(); const ns = P.timeline.find(x => x.id === s.id); if (ns && ns.placed) seek(ns.placed.start, true); toast('Clip updated'); });
}
function closeTrimmer() {
  clearTimeout(TR.poll); cancelAnimationFrame(TR.raf); TR.playing = false;
  const v = $('#trVideo'); if (v) { v.pause(); v.removeAttribute('src'); v.load(); }
  closeSheet();
}
function trimKey(e) {
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key, v = $('#trVideo');
  if (k === 'Escape') { e.preventDefault(); closeTrimmer(); return; }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  switch (k) {
    case ' ': e.preventDefault(); TR.playing ? trPause() : trPlay(); break;
    case 'i': trMark('in'); break;
    case 'o': trMark('out'); break;
    case 'Enter': e.preventDefault(); TR.segId ? trApply() : e.shiftKey ? trAdd(true) : trMulti() ? trQueue() : trAdd(false); break;
    case 'n': if (!TR.segId) trSkip(); break;
    case 'j': if (trMulti() && TR.i > 0) { trSave(); trPause(); TR.i--; trLoad(); } break;
    case 'l': if (trMulti() && TR.i + 1 < TR.items.length) { trSave(); trPause(); TR.i++; trLoad(); } break;
    case 'ArrowLeft': e.preventDefault(); trPause(); trSeek((v.currentTime || 0) - (e.shiftKey ? 1 : 1 / 30)); break;
    case 'ArrowRight': e.preventDefault(); trPause(); trSeek((v.currentTime || 0) + (e.shiftKey ? 1 : 1 / 30)); break;
    case 'Home': trPause(); trSeek(TR.in); break;
    case 'End': trPause(); trSeek(TR.out); break;
  }
}

// ================================================================== jobs / render / export
function watchJob(j, onDone) {
  job = j; const bar = $('#jobBar'); bar.classList.remove('hidden'); $('#doneBar').classList.add('hidden');
  $('#exportBtn').disabled = true; clearInterval(pollTimer);
  const label = { preview: 'Rendering preview', render: 'Exporting', import: 'Importing', firstpass: 'First pass' }[j.kind] || j.kind;
  const t0 = Date.now();
  pollTimer = setInterval(async () => {
    try { j = await api('GET', `/api/jobs/${j.id}`); } catch { return; }
    const pct = Math.round(j.progress * 100); const el = (Date.now() - t0) / 1000; const eta = j.progress > 0.05 && j.kind !== 'firstpass' ? Math.round(el / j.progress - el) : null;   // a first pass says its own
    $('#jobBar .fill').style.width = `${pct}%`;
    $('#jobBar .msg').textContent = `${label} · ${pct}%${eta != null && eta > 1 ? ` · about ${eta}s left` : ''}${j.message ? ' · ' + j.message : ''}`;
    if (j.status !== 'running') {
      clearInterval(pollTimer); job = null; bar.classList.add('hidden'); $('#exportBtn').disabled = false;
      if (j.status === 'error') toast(`${label} failed: ${j.error.split('\n').slice(-2).join(' ')}`, true);
      else if (j.status === 'cancelled') toast('Cancelled');
      else { if (j.kind !== 'firstpass') (j.warnings || []).forEach(w => toast(w, true)); if (onDone) await onDone(j); }   // a first pass shows its warnings in its result
    }
  }, 400);
}
$('#jobCancel').onclick = () => job && api('POST', `/api/jobs/${job.id}/cancel`);
function startRender(kind) {
  if (!P.timeline.length) return toast('Nothing to render yet');
  stop();
  if (job && job.kind === kind && job.status === 'running') return toast(kind === 'render' ? 'Already exporting — it carries on' : 'Already rendering');
  guard(async () => { const j = await api('POST', `/api/projects/${P.name}/${kind}`); watchJob(j, jobDone(kind, T)); });
}
const PRESETS = [
  { label: 'Share · 1080p H.264', desc: 'iMessage / AirDrop friendly', output: { resolution: 1080, codec: 'h264', quality: 'high' } },
  { label: 'Small · 720p H.264', desc: 'smaller file', output: { resolution: 720, codec: 'h264', quality: 'medium' } },
  { label: 'High quality · 1080p HEVC', desc: 'better quality per MB', output: { resolution: 1080, codec: 'hevc', quality: 'high' } },
  { label: '4K · HEVC', desc: 'only if the clips are 4K', output: { resolution: 2160, codec: 'hevc', quality: 'high' } },
];
$('#exportBtn').onclick = e => {
  const cur = P.output;
  popover(e.currentTarget, [{ label: 'Preview render', k: 'half size, quick · ⌘⏎', fn: () => startRender('preview') }, '-', ...PRESETS.map(pr => ({ label: pr.label, k: pr.desc, sel: pr.output.resolution === cur.resolution && pr.output.codec === cur.codec && pr.output.quality === cur.quality, fn: () => guard(async () => { await patchProject({ output: pr.output }); startRender('render'); }) }))]);
};
$('#revealBtn').onclick = async () => { if (!P.final) return; if (await isRemote()) downloadUrl(P.final.url, P.final.path.split('/').pop()); else api('POST', '/api/reveal', { path: P.final.path }); };
$('#openBtn').onclick = async () => { if (!P.final) return; if (await isRemote()) window.open(P.final.url, '_blank'); else api('POST', '/api/open', { path: P.final.path }); };
isRemote().then(r => { if (r) $('#revealBtn').textContent = 'Download'; }).catch(() => { });
$('#doneClose').onclick = () => $('#doneBar').classList.add('hidden');

// ================================================================== script / settings / projects / help
function openScript() {
  sheet(`<h2>Script <span class="muted" style="font-weight:400;font-size:12px">project.yaml · ⌘⏎ to apply</span></h2><textarea id="script" spellcheck="false">${esc(P.yaml)}</textarea>
    <div class="foot"><button class="link muted" id="showCmd">ffmpeg command</button><span class="spacer"></span><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Apply</button></div>`, { wide: true });
  $('#s_ok').onclick = () => guard(async () => { setProject(await api('PUT', `/api/projects/${P.name}/yaml`, { yaml: $('#script').value })); closeSheet(); toast('Applied'); });
  $('#script').onkeydown = e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); $('#s_ok').click(); } if (e.key === 'Tab') { e.preventDefault(); document.execCommand('insertText', false, '  '); } };
  $('#showCmd').onclick = () => guard(async () => { const r = await api('GET', `/api/projects/${P.name}/command`); sheet(`<h2>ffmpeg command</h2><pre>${esc(r.command)}</pre><div class="foot"><button class="pill" data-close>Close</button></div>`, { wide: true }); });
}
$('#gearBtn').onclick = () => openSettings('vlog');
async function openSettings(tab) {
  const s = await api('GET', '/api/settings');
  const opt = (vals, cur) => vals.map(v => `<option ${String(v) === String(cur) ? 'selected' : ''}>${v}</option>`).join('');
  const o = P ? P.output : {}, st = P ? P.style : {}, a = P ? P.audio : {};
  sheet(`<div class="tabs"><button class="tab ${tab === 'vlog' ? 'active' : ''}" data-t="vlog" ${P ? '' : 'disabled'}>This vlog</button><button class="tab ${tab === 'app' ? 'active' : ''}" data-t="app">App & Immich</button></div>
    <div id="setVlog" class="${tab === 'vlog' ? '' : 'hidden'}">
      ${field('Title', `<div class="inline"><input type="text" id="v_title" value="${esc(P ? P.title : '')}"><button class="link" id="v_rename" title="title, day and folder">Day / folder…</button></div>`)}
      <div class="inline">${field('Orientation', `<select id="v_or">${opt(['auto', 'portrait', 'landscape', 'square'], o.orientation)}</select>`)}${field('Transitions', `<select id="v_tr">${opt(['cut', 'fade', 'dip'], st.transition)}</select>`)}${field('Length (s)', `<input type="number" id="v_trd" step="0.1" min="0.1" value="${st.transition_duration}">`)}</div>
      <div class="inline">${field('Fade in (s)', `<input type="number" id="v_fi" step="0.1" min="0" value="${st.fade_in}">`)}${field('Fade out (s)', `<input type="number" id="v_fo" step="0.1" min="0" value="${st.fade_out}">`)}${field('FPS', `<select id="v_fps">${opt([24, 30, 60], o.fps)}</select>`)}</div>
      ${field('Title cards', `<div class="inline"><input type="color" id="v_bg" value="${st.title_bg}" title="background"><input type="color" id="v_fg" value="${st.title_fg}" title="text"><input type="color" id="v_ac" value="${st.title_accent}" title="subtitle / accent"><input type="text" id="v_font" value="${esc(st.font)}" placeholder="font family"></div>`)}
      <div class="inline">${field('Music credits appear', `<select id="v_cpos">${[['tl', 'top left'], ['tr', 'top right'], ['bl', 'bottom left'], ['br', 'bottom right']].map(([v, l]) => `<option value="${v}" ${(st.credit_position || 'tl') === v ? 'selected' : ''}>${l}</option>`).join('')}</select>`)}${field('for (s)', `<input type="number" id="v_csec" step="0.5" min="1" value="${st.credit_seconds ?? 6}">`)}</div>
      <div class="check"><input type="checkbox" id="v_norm" ${a.normalize ? 'checked' : ''}><label for="v_norm">Normalize final loudness</label></div>
      <div class="check"><input type="checkbox" id="v_match" ${a.match_levels ? 'checked' : ''}><label for="v_match">Match clip & voice levels</label></div>
      <div class="check"><input type="checkbox" id="v_polish" ${a.polish !== false ? 'checked' : ''}><label for="v_polish">Polish voices (denoise, de-ess, EQ, compress every clip and narration; the inspector's <i>Voice</i> overrides it per clip)</label></div>
      ${field('Noise reduction (dB)', `<input type="number" id="v_denoise" step="1" min="0" max="30" value="${a.denoise ?? 10}" style="width:80px">`)}
      ${field('Cameras', `<button class="link" id="v_calib" title="Measure a webcam's barrel distortion with the printed checkerboard; saved per camera, applied to every take from it">⌖ Straighten a camera lens…</button>`)}
      <div class="actions"><button class="link" id="openFolder">Open project folder</button><span class="spacer"></span><button class="link danger" id="delProj">Delete this vlog…</button></div>
    </div>
    <div id="setApp" class="${tab === 'app' ? '' : 'hidden'}">
      ${field('Immich URL', `<input id="s_url" type="text" value="${esc(s.immich_url)}" placeholder="http://immich.local:2283">`)}
      ${field('Immich API key', `<input id="s_key" type="password" value="${esc(s.immich_api_key)}" placeholder="Immich → Account settings → API keys">`)}
      ${field('Vlogs folder', `<input id="s_dir" type="text" value="${esc(s.vlogs_dir)}">`)}
      ${field('Masthead image (shown before the opening card)', `<div class="inline"><input id="s_mast" type="text" value="${esc(s.masthead_image)}" placeholder="optional path to an image"><button class="link" id="s_mastPick">Choose…</button></div>`)}
      <div class="inline">${field('Opening card kicker', `<input id="s_kick" type="text" value="${esc(s.default_title_kicker)}" placeholder="e.g. Daily Vlogs">`)}${field('Masthead (s)', `<input id="s_ms" type="number" step="0.5" min="0.5" value="${s.intro_masthead_seconds}">`)}${field('Date card (s)', `<input id="s_ts" type="number" step="0.5" min="0.5" value="${s.intro_title_seconds}">`)}${field('Black hold (s)', `<input id="s_hold" type="number" step="0.5" min="0" value="${s.intro_black_hold}">`)}</div>
      ${field('Intro music sting (plays over masthead + date card)', `<div class="inline"><input id="s_sting" type="text" value="${esc(s.intro_sting)}" placeholder="optional path to a song"><button class="link" id="s_stingPick">Choose…</button></div>`)}
      <div class="inline">${field('Start in the song', `<input id="s_stingStart" type="text" value="${fmt(s.intro_sting_start || 0, 2)}">`)}${field('Sting volume', `<input id="s_stingVol" type="number" step="0.05" min="0" max="1.5" value="${s.intro_sting_volume}">`)}</div>
      ${field('Opening card subtitle', `<input id="s_sub" type="text" value="${esc(s.default_title_subtitle)}" placeholder="e.g. a daily vlog">`)}
      ${field('Default music', `<input id="s_music" type="text" value="${esc(s.default_music)}" placeholder="optional path">`)}
      <div class="inline">${field('Default orientation', `<select id="s_or">${opt(['auto', 'portrait', 'landscape', 'square'], s.default_orientation)}</select>`)}${field('Default transition', `<select id="s_tr">${opt(['cut', 'fade', 'dip'], s.default_transition)}</select>`)}</div>
      <p class="muted">${esc(s.config_file)}</p>
    </div>
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Save</button></div>`);
  $$('.tabs .tab').forEach(b => b.onclick = () => { $$('.tabs .tab').forEach(x => x.classList.toggle('active', x === b)); $('#setVlog').classList.toggle('hidden', b.dataset.t !== 'vlog'); $('#setApp').classList.toggle('hidden', b.dataset.t !== 'app'); });
  $('#s_mastPick').onclick = () => guard(async () => { const r = await pickPaths('image'); if (r.paths[0]) $('#s_mast').value = r.paths[0]; });
  $('#s_stingPick').onclick = () => guard(async () => { const r = await pickPaths('music'); if (r.paths[0]) $('#s_sting').value = r.paths[0]; });
  if ($('#v_calib')) $('#v_calib').onclick = () => openCalibration('');
  if (P) { $('#v_rename').onclick = () => { closeSheet(); renameSheet(); }; $('#openFolder').onclick = async () => { if (await isRemote()) toast(`On the server: ${P.folder}`); else api('POST', '/api/open', { path: P.folder }); }; $('#delProj').onclick = () => { if (!confirm(`Move “${P.name}” to the Trash?`)) return; guard(async () => { await api('DELETE', `/api/projects/${P.name}`); closeSheet(); localStorage.removeItem('kv.project'); P = null; await loadProjects(); }); }; }
  $('#s_ok').onclick = () => guard(async () => {
    await api('PUT', '/api/settings', { immich_url: $('#s_url').value, immich_api_key: $('#s_key').value, vlogs_dir: $('#s_dir').value, default_title_subtitle: $('#s_sub').value, default_title_kicker: $('#s_kick').value, masthead_image: $('#s_mast').value, intro_black_hold: +$('#s_hold').value || 0, intro_masthead_seconds: +$('#s_ms').value || 2.5, intro_title_seconds: +$('#s_ts').value || 2, intro_sting: $('#s_sting').value, intro_sting_start: parseTime($('#s_stingStart').value), intro_sting_volume: +$('#s_stingVol').value || 0, default_music: $('#s_music').value, default_orientation: $('#s_or').value, default_transition: $('#s_tr').value });
    if (P && $('#v_title').value.trim() && $('#v_title').value.trim() !== P.title) setProject((await api('POST', `/api/projects/${P.name}/rename`, { title: $('#v_title').value.trim() })).project);
    if (P) await api('PATCH', `/api/projects/${P.name}`, { output: { orientation: $('#v_or').value, fps: +$('#v_fps').value }, style: { transition: $('#v_tr').value, transition_duration: +$('#v_trd').value, fade_in: +$('#v_fi').value, fade_out: +$('#v_fo').value, title_bg: $('#v_bg').value, title_fg: $('#v_fg').value, title_accent: $('#v_ac').value, font: $('#v_font').value, credit_position: $('#v_cpos').value, credit_seconds: +$('#v_csec').value || 6 }, audio: { normalize: $('#v_norm').checked, match_levels: $('#v_match').checked, polish: $('#v_polish').checked, denoise: Math.max(0, +$('#v_denoise').value || 0) } });
    closeSheet(); await loadProjects(P && P.name); toast('Saved');
  });
}
$('#projBtn').onclick = async e => {
  const anchor = e.currentTarget;   // currentTarget is null once the await has yielded
  const list = await api('GET', '/api/projects');
  const today = todayIso();
  popover(anchor, [...list.slice(0, 12).map(p => ({ label: `${p.name}${p.title && p.title !== p.name ? ' · ' + p.title : ''}`, k: p.rendered ? 'exported' : `${p.segments} seg`, sel: P && p.name === P.name, fn: () => openProject(p.name) })), '-',
    ...(P ? [{ label: 'Rename this vlog…', k: 'title · date', fn: renameSheet }, { label: 'Move this vlog to today', k: today, disabled: P.date === today && (P.name === today || !isIsoDate(P.name)), fn: moveToToday }, '-'] : []),
    { label: 'New vlog…', k: '⌘N', fn: newProjectSheet }, ...(P ? ['-', { label: 'Edit the script…', k: 'project.yaml', fn: openScript }] : [])]);
};
const todayIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const isIsoDate = s => /^\d{4}-\d{2}-\d{2}$/.test(s || '');
const prettyDate = iso => { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || ''); return m ? new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' }) : iso; };
// rename: title, day and folder name; the server moves the opening date card and the title card along
async function renameProject(body) {
  const r = await api('POST', `/api/projects/${P.name}/rename`, body);
  closeSheet();
  if (r.name !== P.name) localStorage.setItem('kv.project', r.name);
  await loadProjects(r.name);
  return r;
}
function moveToToday() { guard(async () => { const r = await renameProject({ today: true }); toast(`Moved to ${r.project.date}${r.name !== r.project.date ? '' : ' (folder renamed too)'}`); }); }
function renameSheet() {
  if (!P) return;
  const follows = isIsoDate(P.name) && (P.name === P.date || !P.date);
  sheet(`<h2>Rename vlog</h2>
    ${field('Title', `<input id="r_title" type="text" value="${esc(P.title || '')}" placeholder="${esc(prettyDate(P.date || P.name))}">`)}
    ${field('Day', `<div class="inline"><input id="r_date" type="date" value="${esc(P.date || (isIsoDate(P.name) ? P.name : ''))}" style="flex:0 0 160px"><button class="link" id="r_today">Today</button><span class="muted" style="font-size:11px">The opening date card follows the day.</span></div>`)}
    ${field('Folder', `<div class="inline"><input id="r_name" type="text" value="${esc(P.name)}" ${follows ? 'disabled' : ''}><label class="check" style="margin:0"><input type="checkbox" id="r_follow" ${follows ? 'checked' : ''}> follows the day</label></div>`)}
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Rename</button></div>`);
  const sync = () => { if ($('#r_follow').checked) { $('#r_name').value = $('#r_date').value || P.name; $('#r_name').disabled = true; } else $('#r_name').disabled = false; };
  $('#r_follow').onchange = sync; $('#r_date').onchange = sync;
  $('#r_today').onclick = () => { $('#r_date').value = todayIso(); sync(); };
  $('#s_ok').onclick = () => guard(async () => {
    const body = {};
    const title = $('#r_title').value.trim(); if (title && title !== P.title) body.title = title;
    const date = $('#r_date').value; if (date && date !== P.date) body.date = date;
    const name = $('#r_name').value.trim(); if (name && name !== P.name) body.name = name;
    if (!Object.keys(body).length) return closeSheet();
    const r = await renameProject(body);
    toast(`Now “${r.project.title}”${r.name !== P.name ? ` in ${r.name}` : ''}`);
  });
}
$('#welcomeNew').onclick = () => newProjectSheet('day');
$('#welcomeWeek').onclick = () => newProjectSheet('week');
/* New vlog: "This week's footage" (a vlog named after the week's first day, "2026-11-21-week", titled "Week of
   Nov 21"; opens the picker on the whole week, where F makes the first pass) or "One day" (the daily vlog).
   The choice is remembered (kv.newKind). */
async function newProjectSheet(kind) {
  kind = kind === 'week' || kind === 'day' ? kind : lsGet('kv.newKind', 'week');
  const today = todayIso();
  const imm = await api('GET', '/api/immich/status').catch(() => ({ ok: false }));
  let wk = pkDefaultWeek();
  const dayTitle = new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
  sheet(`<h2>New vlog</h2>
    <div class="np-kinds">
      <button class="np-kind" data-k="week"><i class="np-ic"><svg viewBox="0 0 22 18" width="22" height="18"><rect x="1" y="1" width="20" height="16" rx="3.5" fill="none" stroke="currentColor" stroke-width="1.6"/>${[3, 5, 2, 6, 7, 4, 5].map((h, k) => `<rect x="${3.6 + k * 2.2}" y="${13 - h}" width="1.4" height="${h}" rx=".7" fill="currentColor"/>`).join('')}</svg></i><b>This week's footage</b><span id="np_wk"></span><em>Everything from the week, cut into one vlog you narrate over</em></button>
      <button class="np-kind" data-k="day"><i class="np-ic"><svg viewBox="0 0 22 18" width="22" height="18"><circle cx="11" cy="9" r="3.6" fill="currentColor"/><g stroke="currentColor" stroke-width="1.6" stroke-linecap="round">${[0, 1, 2, 3, 4, 5, 6, 7].map(k => { const a = k * Math.PI / 4, c = Math.cos(a), s = Math.sin(a); return `<line x1="${(11 + 5.8 * c).toFixed(1)}" y1="${(9 + 5.8 * s).toFixed(1)}" x2="${(11 + 7.6 * c).toFixed(1)}" y2="${(9 + 7.6 * s).toFixed(1)}"/>`; }).join('')}</g></svg></i><b>One day</b><span>${esc(dayTitle)}</span><em>The daily vlog: pick that day's clips</em></button>
    </div>
    <div class="np-week" id="np_wrow"><button class="iconbtn" id="np_prev" title="A week earlier">‹</button><span id="np_wlbl"></span><button class="iconbtn" id="np_next" title="A week later">›</button></div>
    ${field('Folder', `<input id="m_n" type="text" value="${today}">`)}${field('Title', `<input id="m_t" type="text" placeholder="${esc(dayTitle)}">`)}
    <div class="check"><input type="checkbox" id="m_o" checked><label for="m_o">Start with the intro (masthead → black → date card)</label></div>
    <div class="check" id="m_irow"><input type="checkbox" id="m_i" ${imm.ok ? 'checked' : 'disabled'}><label for="m_i"><span id="m_ilbl">Pick that day's clips</span>${imm.ok ? '' : ' <span class="muted">(Immich not connected)</span>'}</label></div>
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Create</button></div>`);
  let typed = false;
  $('#m_n').oninput = $('#m_t').oninput = () => { typed = true; };
  const paint = () => {
    $$('.np-kind').forEach(b => b.classList.toggle('on', b.dataset.k === kind));
    $('#np_wrow').classList.toggle('hidden', kind !== 'week');
    const lbl = pkRangeLabel(wk.start, wk.end);
    $('#np_wk').textContent = lbl; $('#np_wlbl').textContent = lbl;
    $('#m_ilbl').textContent = kind === 'week' ? "Pick the week's clips (then F makes the first pass)" : "Pick that day's clips";
    $('#s_ok').textContent = kind === 'week' ? 'Create and pick the week' : 'Create';
    if (!typed) {
      $('#m_n').value = kind === 'week' ? pkWeekName(wk.start) : today;
      $('#m_t').value = ''; $('#m_t').placeholder = kind === 'week' ? pkWeekTitle(wk.start) : dayTitle;
    }
  };
  $$('.np-kind').forEach(b => b.onclick = () => { kind = b.dataset.k; lsSet('kv.newKind', kind); typed = false; paint(); });
  $('#np_prev').onclick = () => { wk = { start: pkShift(wk.start, -7), end: pkShift(wk.end, -7) }; typed = false; paint(); };
  $('#np_next').onclick = () => { wk = { start: pkShift(wk.start, 7), end: pkShift(wk.end, 7) }; typed = false; paint(); };
  paint();
  $('#s_ok').onclick = () => guard(async () => {
    const trim = trimOnImport();
    const pick = $('#m_i') && $('#m_i').checked;
    const week = kind === 'week';
    const title = $('#m_t').value.trim() || (week ? pkWeekTitle(wk.start) : null);
    const r = await api('POST', '/api/projects', { name: $('#m_n').value.trim(), title, opening: $('#m_o').checked, pull_immich: false, trim });
    closeSheet(); await loadProjects(r.project.name);
    if (week && pick) openPicker({ start: wk.start, end: wk.end });
    else if (pick) openPicker(/^\d{4}-\d\d-\d\d$/.test(r.project.name) ? r.project.name : r.project.date);
  });
}
$('#helpBtn').onclick = showHelp;
function showHelp() {
  const rows = [['space', 'play / pause'], ['I / O', 'mark in / out at the playhead'], ['X', 'mark the whole clip under the playhead'], ['⌫', 'cut out the marked part (no marks: delete the selected segment)'], ['K', 'keep only the marked part of the clip(s)'], ['S', 'split everything under the playhead: clip, narration, videos over the video (also C, ⌘K; ⛓ All tracks off = just the clip)'], ['B', 'put the selected clip(s) over the video at the playhead (track V2) / a selected V2 video back into the main track'], ['Q / W', 'trim the clip\'s start / end to the playhead'], ['T', 'cut to a title card here'], ['← →', 'step one frame (⇧ for a second)'], ['↑ ↓', 'select previous / next segment (⇧ extends the selection)'], ['⇧-click / ⌘-click', 'select a range of clips / add or take out one (groups come along)'], ['⌘A', 'select every clip'], ['⌘G / ⇧⌘G', 'group the selected clips so they select and move together / ungroup'], ['⌘L', 'unlink a clip\'s sound from its picture (it gets its own block on A2) / link it back'], ['[ ]', 'move the selected segment(s)'], ['R', 'make clips: record the camera or the screen, clip after clip (R starts and stops one, Space while recording drops a marker, esc goes back to Mix)'], ['N', 'voiceover: opens the recorder under the player, N again records over the marked part / the selected clips / from the playhead (Space ends the take, ⇧N redoes it, L listens, esc closes)'], ['M', 'add / remove a marker at the playhead'], [', .', 'jump to the previous / next marker'], ['⌘V', 'paste a picture over the video at the playhead'], ['⌘Z / ⇧⌘Z', 'undo / redo'], ['⌘+ ⌘− ⌘0', 'zoom the timeline / fit'], ['esc', 'clear the marks / deselect / close'], ['F', 'fullscreen player'], ['⌘⏎', 'render preview'], ['⇧⌘⏎', 'export'], ['⌘N', 'new vlog']];
  sheet(`<h2>Keyboard</h2><div class="kbd-grid">${rows.map(([k, d]) => `<kbd>${k}</kbd><span>${d}</span>`).join('')}</div><p class="muted" style="margin-top:14px">Click the ruler to jump there (the faint red line shows where a click lands); drag the red playhead, or drag on the ruler while paused, to scrub — while playing, the playhead only moves when you let go. Shift-drag the ruler to mark a range and drag its edges to adjust it. Double-click a clip to re-trim it against the whole source. Pictures over the video sit on the pink lane above the clips: drag them to move, drag their ends to change how long they show, and drag them on the video to place them (corners resize). Drag the blue handles on a selected clip to trim, drag blocks to reorder. Music lives on the orange lane, anchored to the clips: splitting a clip keeps the song playing over both halves; select the music and use <b>✂ Split at playhead</b> to make pieces you can fade or delete on their own. <b>Log / Linear</b> switches how wide clips are drawn; ⌘-scroll zooms.</p><div class="foot"><button class="pill" data-close>Close</button></div>`);
}

// ================================================================== recorder (streams chunks to disk as it goes)
const REC = { stream: null, screen: null, recorder: null, recorder2: null, mode: 'clip', ctx: null, raf: 0, start: 0, playFrom: 0, timer: 0, session: null, seq: 0, seq2: 0, queue: Promise.resolve(), queue2: Promise.resolve(), bytes: 0, failed: 0, chunks: [], known: null, pending: 0, t0: {} };
// Screen takes: what is big and what sits in the box. The layout is only the starting point: it can
// be changed on the clip afterwards (inspector ▸ Picture in picture, or drag the inset on the video).
const REC_LAYOUTS = { 'screen-corner': { main: 'screen', pip: 'cam', layout: 'corner' }, 'cam-corner': { main: 'cam', pip: 'screen', layout: 'corner-large' }, 'stacked': { main: 'screen', pip: 'cam', layout: 'stacked' }, 'screen-only': { main: 'screen', pip: null, layout: null } };
const recRoles = () => REC_LAYOUTS[lsGet('kv.recLayout', 'screen-corner')] || REC_LAYOUTS['screen-corner'];
const recIsScreen = () => REC.mode === 'screen';
const REC_KEEP = 150e6;          // bytes of a take kept in the page as a fallback for a failed save (longer takes: Recover reads the server's copy)
const isRecording = () => !!(REC.recorder && REC.recorder.state === 'recording');
function pickMime(kind) {
  const c = kind === 'voiceover' ? ['audio/mp4;codecs=mp4a.40.2', 'audio/mp4', 'audio/webm;codecs=opus', 'audio/webm']
    : ['video/mp4;codecs=avc1.640028,mp4a.40.2', 'video/mp4;codecs=avc1.42E01E,mp4a.40.2', 'video/mp4', 'video/webm;codecs=vp9,opus', 'video/webm;codecs=vp8,opus', 'video/webm'];
  return c.find(m => MediaRecorder.isTypeSupported(m)) || '';
}
// Make clips: the camera / screen recorder as a page of its own (the header's Make clips · Mix switch, or R).
// He records clip after clip, as long as he likes; each goes onto the end of the main track, in order, and is
// listed on the right (play it back, or take it off again). Mix is the editor, where it all comes together.
// Voice over the finished vlog is recorded in the editor itself: narrate.js, openNarrate().
async function openRecorder(mode = 'clip') {
  if (mode === 'voiceover') return openNarrate();
  if (!P) return;
  if (!navigator.mediaDevices) return toast('Recording needs a secure page: open https://videos.kmicinski.com (or localhost)', true);
  if ($('#recBox')) return;
  closeNarrate();
  stop();
  const portrait = P.layout && P.layout.orientation === 'portrait';
  const ratio = (canvasWH()[0] / canvasWH()[1]).toFixed(4);
  REC.mode = mode;
  sheet(`<div id="recBox">
    <div class="mk-main">
      <div class="mk-head"><div class="tabs" style="margin:0"><button class="tab ${mode === 'clip' ? 'active' : ''}" data-rm="clip">Camera</button><button class="tab ${mode === 'screen' ? 'active' : ''}" data-rm="screen">Screen</button></div><span class="muted"><kbd>R</kbd> starts and stops a clip · <kbd>space</kbd> while recording leaves a ◆ marker where pictures should go</span></div>
      <div id="recView">
        <video id="recPreview" autoplay muted playsinline class="${portrait ? 'portrait' : ''}"></video>
        <div id="recStage" class="recstage hidden" style="aspect-ratio:${canvasWH()[0]}/${canvasWH()[1]};width:min(100%, calc((100vh - 400px) * ${ratio}))"><video id="recMain" autoplay muted playsinline></video><div id="recPipBox" class="pipbox hidden"><video id="recPip" autoplay muted playsinline></video></div><div id="recShareHint" class="sharehint">Choose a screen or window to share.<br><small>Share a window (not the whole screen) if this app would otherwise be in the recording.</small></div></div>
        <div id="recPlay" class="hidden"><video playsinline controls></video><button class="pill sm" id="recPlayX">● Back to the camera</button></div>
      </div>
      <div class="meter"><div class="lvl" id="recLvl"></div></div>
      <div id="micWarn" class="micwarn hidden"></div>
      <div class="recctl"><button class="recbtn" id="recGo" title="Record / stop (R)"><i></i></button><span id="recTime">0:00.0</span><button class="pill sm" id="recMark" disabled title="Drop a marker where you'll want to show pictures (Space)">◆ Marker <kbd>space</kbd></button><span id="recMarks"></span><span id="recMicBadge" class="hidden">⚠ not a good mic</span><span id="recStatus" class="muted"></span></div>
      <div id="recScreenOpts" class="hidden">
        ${field('Screen', '<div class="inline"><button class="pill" id="recShare">Choose screen or window…</button><span id="recShareLbl" class="muted"></span></div>')}
        <div class="inline" style="align-items:flex-start;gap:18px">
          ${field('Layout', `<div class="seg" id="recLayout">${[['screen-corner', 'Screen · me in a corner'], ['cam-corner', 'Me · screen in a corner'], ['stacked', portrait ? 'Stacked: me on top' : 'Side by side'], ['screen-only', 'Screen only']].map(([k, l]) => `<button data-k="${k}" class="${lsGet('kv.recLayout', 'screen-corner') === k ? 'on' : ''}">${l}</button>`).join('')}</div>`)}
          ${field('Corner', `<div class="grid9" id="recPos">${POS9.map(p => `<button data-p="${p}" class="${lsGet('kv.recPos', 'br') === p ? 'on' : ''}"></button>`).join('')}</div>`)}
          ${field('Sound', '<label class="check" style="margin:4px 0 0"><input type="checkbox" id="recSys"> include computer sound</label>')}
        </div>
      </div>
      <div class="recgrid">
        ${field('Camera', '<select id="recCam"></select><div class="muted lens-cam" id="recLens"></div>')}${field('Microphone', '<select id="recMic"></select>')}
        ${field('Quality', '<select id="recQ"><option value="1080">1080p</option><option value="720">720p</option><option value="2160">4K (if supported)</option></select>')}
        ${field('Options', `<div class="inline"><label class="check" style="margin:0"><input type="checkbox" id="recMirror" checked> mirror</label><label class="check" style="margin:0"><input type="checkbox" id="recCover" ${portrait ? 'checked' : ''}> crop to fill</label></div>`)}
      </div>
    </div>
    <aside class="mk-side"><h3>Clips you've made</h3><div id="recList"></div><div id="recSum" class="muted"></div></aside>
  </div>`, { page: true });
  document.body.classList.add('making'); paintMode();
  recPaintList();
  $('#recPlayX').onclick = () => recPlayClip(null);
  $('#recList').onclick = e => {
    const row = e.target.closest('[data-id]'); if (!row || isRecording()) return;
    if (e.target.closest('[data-del]')) return guard(async () => { if (REC.playing === row.dataset.id) recPlayClip(null); setProject(await api('POST', `/api/projects/${P.name}/segments/remove`, { ids: [row.dataset.id], linked: LINKED() })); toast('Clip taken off the vlog · ⌘Z brings it back'); });
    recPlayClip(REC.playing === row.dataset.id ? null : row.dataset.id);
  };
  $$('[data-rm]').forEach(b => b.onclick = () => { if (isRecording()) return; $$('[data-rm]').forEach(x => x.classList.toggle('active', x === b)); REC.mode = b.dataset.rm; if (!recIsScreen()) stopScreen(); applyRecMode(); startPreview(); });
  $('#recShare').onclick = () => chooseScreen();
  $$('#recLayout button').forEach(b => b.onclick = () => { if (isRecording()) return; lsSet('kv.recLayout', b.dataset.k); $$('#recLayout button').forEach(x => x.classList.toggle('on', x === b)); startPreview(); });
  $$('#recPos button').forEach(b => b.onclick = () => { if (isRecording()) return; lsSet('kv.recPos', b.dataset.p); $$('#recPos button').forEach(x => x.classList.toggle('on', x === b)); applyRecLayout(); });
  $('#recMirror').addEventListener('change', applyRecLayout);
  $('#recQ').onchange = startPreview; $('#recMirror').onchange = e => $('#recPreview').classList.toggle('nomirror', !e.target.checked);
  $('#recGo').onclick = () => { $('#recGo').blur(); recToggle(); };
  $('#recMark').onclick = () => { $('#recMark').blur(); recMarker(); };
  try {
    const tmp = await navigator.mediaDevices.getUserMedia({ audio: true, video: true }).catch(() => navigator.mediaDevices.getUserMedia({ audio: true }));
    tmp.getTracks().forEach(t => t.stop());
    REC.known = null;
    await refreshDevices();
  } catch (e) { toast('Camera/microphone permission denied: ' + e.message, true); }
  applyRecMode(); startPreview();
}
// Device lists refresh whenever something is plugged in or unplugged while the sheet is open. A newly
// connected mic (e.g. the DJI receiver) is switched to automatically, and a good mic is preferred
// over webcam / computer mics whenever one is connected.
const GOOD_MIC = /\bdji\b|wireless mic|mic mini|\bmic 2\b|\brx\b|\br[øo]de\b|yeti|snowball|shure|\bsm7|\bmv7|audio-?technica|\bat20\d\d|elgato wave|\bwave[: ]?[13]\b|wave link|focusrite|scarlett|clarett|\bmotu\b|apollo|universal audio|\bvolt \d|audient|\bevo \d|presonus|behringer|\bumc\d|tascam|\bzoom [hfp]\d|sennheiser|hollyland|\blark\b|saramonic|\bboya\b|samson|fifine|maono|quadcast|seiren|\bssl ?\d|steinberg|\bur\d\d|apogee|\brme\b|babyface|minifuse|\bm-?audio\b|komplete audio|audio interface/i;
const BAD_MIC = /webcam|cam\b|camera|\bc9\d\d\b|brio|logitech|anker|powerconf|facetime|built-?in|internal|macbook|imac|mac ?mini|mac studio|studio display|display audio|ultrafine|airpods|beats|iphone|ipad|continuity|zoom ?audio|teams|virtual|blackhole|loopback|soundflower|krisp|aggregate|default/i;
const trustedMics = () => { try { return JSON.parse(lsGet('kv.goodMics', '[]')); } catch { return []; } };
function micQuality(label) {
  label = (label || '').trim();
  if (!label) return 'none';
  if (trustedMics().includes(label)) return 'good';
  if (GOOD_MIC.test(label)) return 'good';
  return BAD_MIC.test(label) ? 'bad' : 'unknown';
}
function trustMic(label) {   // remembered in the browser (the recorder's warning) and in the config (the server keeps such takes as recorded)
  const l = trustedMics(); if (!l.includes(label)) l.push(label); lsSet('kv.goodMics', JSON.stringify(l));
  api('PUT', '/api/settings', { good_mics: l }).catch(() => { });
}
function selectedMicLabel() {
  const tr = REC.stream && REC.stream.getAudioTracks()[0];
  if (tr && tr.label) return tr.label;
  const o = $('#recMic') && $('#recMic').selectedOptions[0];
  return o && o.value ? o.textContent.replace(/ ✓$/, '') : '';
}
// the camera's device label goes on the take (Segment.cam) so the export can straighten a wide-angle webcam
function selectedCamLabel() {
  const tr = REC.stream && REC.stream.getVideoTracks()[0];
  if (tr && tr.label) return tr.label;
  const o = $('#recCam') && $('#recCam').selectedOptions[0];
  return o && o.value ? o.textContent : '';
}
function updateMicWarn() {
  const el = $('#micWarn'); if (!el) return;
  const label = selectedMicLabel(), q = micQuality(label);
  if (q === 'good') { el.classList.add('hidden'); el.innerHTML = ''; return; }
  el.classList.remove('hidden'); el.classList.toggle('soft', q === 'unknown');
  el.innerHTML = q === 'none' ? '<b>⚠ No microphone found.</b> Plug in your DJI Mic Mini, Yeti or audio interface.'
    : q === 'bad' ? `<b>⚠ Not using a good mic.</b> “${esc(label)}” is a webcam or computer mic. Plug in your DJI Mic Mini, Yeti or audio interface. <button class="link muted" id="micTrust">It's fine, stop warning</button>`
    : `<b>⚠ Is this a good mic?</b> “${esc(label)}” isn't one I recognize. <button class="link" id="micTrust">Yes, it's a good mic</button>`;
  const b = $('#micTrust'); if (b) b.onclick = () => { trustMic(label); updateMicWarn(); };
}
function flashWarn(title, detail) {
  let el = $('#micFlash'); if (!el) { el = document.createElement('div'); el.id = 'micFlash'; document.body.appendChild(el); }
  el.innerHTML = `${esc(title)}${detail ? `<small>${esc(detail)}</small>` : ''}`;
  el.classList.remove('show'); void el.offsetWidth; el.classList.add('show');
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('show'), 4500);
}
async function refreshDevices() {
  if (!$('#recBox')) return;
  const devs = await navigator.mediaDevices.enumerateDevices();
  const first = REC.known === null, known = REC.known || new Set();
  let switched = null;
  const fill = (sel, kind, key) => {
    const list = devs.filter(d => d.kind === kind && d.deviceId !== 'default' && d.deviceId !== 'communications');
    const cur = sel.value, saved = lsGet(key, '');
    sel.innerHTML = list.map(d => `<option value="${d.deviceId}">${esc(d.label || kind)}${kind === 'audioinput' && micQuality(d.label) === 'good' ? ' ✓' : ''}</option>`).join('') || '<option value="">none</option>';
    const fresh = first ? null : list.find(d => !known.has(d.deviceId) && (kind !== 'audioinput' || micQuality(d.label) !== 'bad'));
    let pick = null;
    if (fresh) { pick = fresh; switched = fresh.label || kind; }
    else if (!first && list.some(d => d.deviceId === cur)) pick = list.find(d => d.deviceId === cur);
    else if (kind === 'audioinput') { const good = list.filter(d => micQuality(d.label) === 'good'); pick = good.find(d => d.deviceId === saved) || good[0] || list.find(d => d.deviceId === saved) || list.find(d => micQuality(d.label) !== 'bad') || list[0]; }
    else pick = list.find(d => d.deviceId === saved) || list[0];
    if (pick) sel.value = pick.deviceId;
    sel.onchange = () => { lsSet(key, sel.value); startPreview(); };
  };
  const camBefore = $('#recCam').value, micBefore = $('#recMic').value;
  fill($('#recCam'), 'videoinput', 'kv.cam'); fill($('#recMic'), 'audioinput', 'kv.mic');
  REC.known = new Set(devs.map(d => d.deviceId));
  if (!first && ($('#recCam').value !== camBefore || $('#recMic').value !== micBefore)) {
    if (switched) toast(`Using ${switched}`);
    if (!(REC.recorder && REC.recorder.state === 'recording')) startPreview();
  }
  updateMicWarn();
}
if (navigator.mediaDevices) navigator.mediaDevices.addEventListener('devicechange', () => refreshDevices().catch(() => { }));
function applyRecMode() {
  const sc = recIsScreen();
  $('#recPreview').classList.toggle('hidden', sc); $('#recStage').classList.toggle('hidden', !sc); $('#recScreenOpts').classList.toggle('hidden', !sc);
  $('#recCover').closest('label').classList.toggle('hidden', sc);
  if (sc) applyRecLayout();
}
// ---- screen takes: the shared screen/window and the camera, previewed in the chosen layout
async function chooseScreen() {
  if (isRecording()) return;
  stopScreen();
  try {
    REC.screen = await navigator.mediaDevices.getDisplayMedia({ video: { frameRate: { ideal: 30 }, width: { max: 1920 }, height: { max: 1200 } }, audio: true, selfBrowserSurface: 'exclude', surfaceSwitching: 'include', systemAudio: 'include' });
  } catch (e) { if (e.name !== 'NotAllowedError') toast('Could not share the screen: ' + e.message, true); applyRecLayout(); return; }
  const vt = REC.screen.getVideoTracks()[0];
  vt.onended = () => {           // "Stop sharing" in the browser's bar
    if (isRecording() && recIsScreen()) { flashWarn('Screen sharing stopped', 'Recording stopped; the take so far is saved'); stopRecording(); }
    REC.screen = null; applyRecLayout();
  };
  applyRecLayout();
}
function stopScreen() { if (REC.screen) { REC.screen.getTracks().forEach(t => t.stop()); REC.screen = null; } }
function screenLabel() {
  const vt = REC.screen && REC.screen.getVideoTracks()[0]; if (!vt) return '';
  const st = vt.getSettings(), kind = { monitor: 'Screen', window: 'Window', browser: 'Tab' }[st.displaySurface] || 'Screen';
  return `${kind} · ${st.width}×${st.height}${REC.screen.getAudioTracks().length ? ' · sound available' : ''}`;
}
function recSources() {        // the live tracks for the main picture and the inset in the chosen layout
  const r = recRoles(), cam = REC.stream && REC.stream.getVideoTracks()[0], scr = REC.screen && REC.screen.getVideoTracks()[0];
  const pick = role => role === 'cam' ? cam : role === 'screen' ? scr : null;
  return { roles: r, main: pick(r.main), pip: pick(r.pip), mainIsCam: r.main === 'cam', pipIsCam: r.pip === 'cam' };
}
const trackAspect = (tr, dflt = 9 / 16) => { const s = tr && tr.getSettings(); return s && s.width && s.height ? s.height / s.width : dflt; };
function recLayoutBoxes() {    // -> { box, pip, shape } for the current layout, canvas and inset aspect (null pip = no inset)
  const src = recSources(); if (!src.roles.pip) return { box: null, pip: null, shape: 'round', aspect: 9 / 16 };
  const [W, H] = canvasWH(), aspect = trackAspect(src.pip, src.pipIsCam ? 9 / 16 : 10 / 16);
  return { ...pipLayoutBoxes(src.roles.layout, lsGet('kv.recPos', 'br'), W, H, aspect), aspect };
}
function applyRecLayout() {
  if (!$('#recStage') || !recIsScreen()) return;
  const src = recSources(), L = recLayoutBoxes(), [W, H] = canvasWH(), mirror = $('#recMirror').checked;
  const main = $('#recMain'), pipBox = $('#recPipBox'), pipV = $('#recPip');
  const lbl = $('#recShareLbl'); if (lbl) lbl.textContent = screenLabel();
  const mainStream = src.main ? new MediaStream([src.main]) : null;
  if ((main.srcObject && main.srcObject.getVideoTracks()[0]) !== src.main) main.srcObject = mainStream;
  main.style.objectFit = src.mainIsCam ? 'cover' : 'contain';
  mainBoxStyle(main, L.box, mirror && src.mainIsCam, W, H);
  $('#recShareHint').classList.toggle('hidden', !!REC.screen);
  $('#recPos').closest('.field').classList.toggle('hidden', !(src.roles.layout || '').startsWith('corner'));
  $('#recSys').closest('.field').classList.toggle('hidden', !(REC.screen && REC.screen.getAudioTracks().length));
  if (src.pip && L.pip) {
    if ((pipV.srcObject && pipV.srcObject.getVideoTracks()[0]) !== src.pip) pipV.srcObject = new MediaStream([src.pip]);
    pipBox.className = `pipbox ${L.shape}`; pipBox.classList.remove('hidden');
    const cr = $('#recStage').getBoundingClientRect();
    pipBox.style.borderRadius = L.shape === 'rect' ? '0' : `${Math.round(Math.min(cr.width || 300, cr.height || 300) * 0.02)}px`;
    boxStyle(pipBox, L.pip, W, H, L.aspect, L.shape);
    pipV.style.transform = mirror && src.pipIsCam ? 'scaleX(-1)' : '';
  } else { pipBox.classList.add('hidden'); pipV.srcObject = null; }
}
function recAudioTrack() {     // the microphone, mixed with the computer's sound when asked for
  const mic = REC.stream && REC.stream.getAudioTracks()[0];
  const sys = recIsScreen() && REC.screen && $('#recSys') && $('#recSys').checked ? REC.screen.getAudioTracks()[0] : null;
  if (!sys) return mic || null;
  try {
    REC.ctx = REC.ctx || new AudioContext(); REC.ctx.resume && REC.ctx.resume();
    const dest = REC.ctx.createMediaStreamDestination();
    if (mic) REC.ctx.createMediaStreamSource(new MediaStream([mic])).connect(dest);
    REC.ctx.createMediaStreamSource(new MediaStream([sys])).connect(dest);
    return dest.stream.getAudioTracks()[0];
  } catch (e) { console.warn('audio mix failed', e); return mic || null; }
}
async function startPreview() {
  stopStream(); const q = +$('#recQ').value;
  const needCam = REC.mode === 'clip' || (recIsScreen() && !!recRoles().pip);
  const constraints = { audio: { deviceId: $('#recMic').value ? { exact: $('#recMic').value } : undefined, echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 2 },
    video: !needCam ? false : { deviceId: $('#recCam').value ? { exact: $('#recCam').value } : undefined, width: { ideal: q === 2160 ? 3840 : q === 720 ? 1280 : 1920 }, height: { ideal: q === 2160 ? 2160 : q }, frameRate: { ideal: 30 } } };
  try { REC.stream = await navigator.mediaDevices.getUserMedia(constraints); } catch (e) { $('#recStatus').textContent = 'cannot open device: ' + e.message; updateMicWarn(); return; }
  if (!$('#recPreview')) { stopStream(); return; }
  updateMicWarn();
  $('#recPreview').srcObject = REC.stream;
  recPreviewLens();
  if (recIsScreen()) applyRecLayout();
  const vt = REC.stream.getVideoTracks()[0];
  $('#recStatus').textContent = vt ? `${vt.getSettings().width}×${vt.getSettings().height}` : recIsScreen() ? '' : 'audio only';
  try {
    REC.ctx = REC.ctx || new AudioContext(); const src = REC.ctx.createMediaStreamSource(REC.stream); const an = REC.ctx.createAnalyser(); an.fftSize = 1024; src.connect(an); const buf = new Float32Array(an.fftSize);
    const tickM = () => { an.getFloatTimeDomainData(buf); let s = 0; for (const x of buf) s += x * x; const db = 20 * Math.log10(Math.sqrt(s / buf.length) || 1e-6); const el = $('#recLvl'); if (el) el.style.width = `${clamp((db + 60) / 60 * 100, 0, 100)}%`; REC.raf = requestAnimationFrame(tickM); };
    cancelAnimationFrame(REC.raf); tickM();
  } catch { }
}
const recToggle = () => { if (!$('#recBox')) return; if (isRecording()) stopRecording(); else { recPlayClip(null); startRecording(); } };
// the clips recorded in the app that are on the main track, in order
const recMade = () => (P ? P.timeline.filter(s => s.kind === 'clip' && /(^|\/)REC_[^/]*$/.test(s.clip || '') && s.placed) : []);
function recPaintList() {
  const host = $('#recList'); if (!host) return;
  const list = recMade();
  host.innerHTML = list.length ? list.map((s, i) => `<div class="mk-row${REC.playing === s.id ? ' on' : ''}" data-id="${s.id}" title="Play it back">${s.thumb_url ? `<img src="${s.thumb_url}" alt="">` : '<i class="mk-ph"></i>'}<div><b>Clip ${i + 1}</b><small>${fmt(s.placed.duration)}${(s.markers || []).length ? ` · ◆ ${s.markers.length}` : ''}${s.pip ? ' · screen + camera' : ''}</small></div><span class="mk-play">${REC.playing === s.id ? '■' : '▶'}</span><button class="iconbtn sm" data-del title="Take this clip off the vlog (⌘Z brings it back)">✕</button></div>`).join('')
    : '<p class="muted mk-empty">Nothing yet. Press <kbd>R</kbd> or the red button and talk for as long as you like; <kbd>R</kbd> again ends the clip.<br><br>Each clip goes onto the end of the vlog, in the order you make them. Switch to <b>Mix</b> to cut them and put your other footage over them.</p>';
  $('#recSum').textContent = list.length ? `${list.length} clip${list.length > 1 ? 's' : ''} · ${fmt(list.reduce((a, s) => a + s.placed.duration, 0))} · the vlog is ${fmt(total())}` : '';
}
// play one of them back where the camera is (null: back to the camera)
function recPlayClip(id) {
  const box = $('#recPlay'); if (!box) return;
  const v = $('video', box), s = id && P.timeline.find(x => x.id === id), url = s && (s.proxy_url || s.src_url);
  REC.playing = url ? id : null;
  v.ontimeupdate = null; v.pause();
  if (!url) { v.removeAttribute('src'); v.load(); box.classList.add('hidden'); return recPaintList(); }
  const a = s.in || 0, b = s.out;
  v.src = url; v.currentTime = a; box.classList.remove('hidden');
  v.ontimeupdate = () => { if (b != null && v.currentTime >= b) v.pause(); };
  v.play().catch(() => { });
  recPaintList();
}
// the header's switch: Make clips (this page) · Mix (the editor)
function paintMode() { const make = !!$('#recBox'); $$('#modeSw button').forEach(b => b.classList.toggle('on', (b.dataset.mode === 'make') === make)); }
function leaveMake() { stopStream(); stopScreen(); REC.playing = null; document.body.classList.remove('making'); requestAnimationFrame(paintMode); }
$('#modeSw').onclick = e => { const b = e.target.closest('[data-mode]'); if (!b || !P) return; b.blur(); if (b.dataset.mode === 'make') return openRecorder('clip');
  if (isRecording()) { REC.leave = true; stopRecording(); } else closeRecorder();      // Mix while a clip records: it ends here and is kept
};
window.addEventListener('keydown', e => {           // the page's own keys (the editor's are off while it is open)
  if (!$('#recBox') || e.altKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  if (e.metaKey || e.ctrlKey) { if (e.key.toLowerCase() === 'z' && !isRecording()) { e.preventDefault(); e.stopPropagation(); e.shiftKey ? redo() : undo(); } return; }
  if (e.key === 'r' || e.key === 'R') { e.preventDefault(); e.stopPropagation(); if (!e.repeat) recToggle(); }
  else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); if (isRecording()) return; REC.playing ? recPlayClip(null) : closeRecorder(); }    // (never ends a clip by accident)
}, true);
function stopStream() { cancelAnimationFrame(REC.raf); if (REC.stream) { REC.stream.getTracks().forEach(t => t.stop()); REC.stream = null; } }
function closeRecorder() { if (!$('#recBox')) return; if (isRecording()) return toast('Stop the recording first (R)'); closeSheet(); if (P) { seek(T, true); requestAnimationFrame(() => VP.fitCanvas()); } }
window.addEventListener('beforeunload', e => { if (REC.recorder && REC.recorder.state === 'recording') { e.preventDefault(); e.returnValue = ''; } });
async function startRecording() {
  if (!REC.stream) return toast('No input device', true);
  const mime = pickMime('clip');
  REC.playFrom = 1e9;           // every clip made here goes onto the end of the main track
  // what gets recorded: the camera/mic stream, or for a screen take the shared screen (+ the camera as a
  // second stream, the inset) with the mic (+ computer sound) on both so either can be the main picture later
  const cam = selectedCamLabel();
  let mainStream = REC.stream, pipStream = null, body = { kind: REC.mode, at: REC.playFrom, fit: $('#recCover').checked ? 'cover' : 'contain', mime, mic: selectedMicLabel(), cam };
  if (recIsScreen()) {
    if (!REC.screen) return toast('Choose a screen or window first', true);
    const src = recSources(), L = recLayoutBoxes();
    if (!src.main) return toast(src.roles.main === 'cam' ? 'No camera' : 'No screen', true);
    const audio = recAudioTrack();
    mainStream = new MediaStream([src.main, ...(audio ? [audio] : [])]);
    if (src.pip) pipStream = new MediaStream([src.pip, ...(audio ? [audio.clone()] : [])]);
    const boxObj = b => b ? { x: b[0], y: b[1], w: b[2], h: b[3] } : null;
    body = { kind: 'clip', at: REC.playFrom, fit: src.mainIsCam ? 'cover' : 'contain', mime, name: src.roles.main, box: boxObj(L.box), mic: selectedMicLabel(), cam,
             pip: pipStream ? { name: src.roles.pip, mime, box: boxObj(L.pip), shape: L.shape, fit: 'cover' } : null };
  }
  try { const r = await api('POST', `/api/projects/${P.name}/record/start`, body); REC.session = r.id; }
  catch (e) { return toast('Could not start a recording session: ' + e.message, true); }
  REC.seq = REC.seq2 = 0; REC.bytes = 0; REC.failed = 0; REC.chunks = []; REC.kept = 0; REC.queue = REC.queue2 = Promise.resolve(); REC.markers = []; REC.t0 = {};
  if ($('#recMark')) { $('#recMark').disabled = false; $('#recMarks').textContent = ''; }
  const opts = { mimeType: mime || undefined, videoBitsPerSecond: 16_000_000, audioBitsPerSecond: 192_000 };
  REC.recorder = new MediaRecorder(mainStream, opts);
  // (the chunks go to the server's disk as they come; a copy stays in the page only while the take is small: REC_KEEP)
  REC.recorder.ondataavailable = e => { if (!e.data.size) return; if (REC.chunks) { REC.kept += e.data.size; if (REC.kept > REC_KEEP) REC.chunks = null; else REC.chunks.push(e.data); } const seq = REC.seq++; REC.queue = REC.queue.then(() => sendChunk(seq, e.data)); };
  REC.pending = pipStream ? 2 : 1;
  const oneStopped = () => { if (--REC.pending <= 0) finishRecording(); };
  REC.recorder.onstop = oneStopped;
  REC.recorder2 = null;
  if (pipStream) {
    REC.recorder2 = new MediaRecorder(pipStream, opts);
    REC.recorder2.ondataavailable = e => { if (!e.data.size) return; const seq = REC.seq2++; REC.queue2 = REC.queue2.then(() => sendChunk(seq, e.data, 0, 'pip')); };
    REC.recorder2.onstop = oneStopped;
    // the two streams start a few ms apart: tell the server so the inset plays in sync
    const sync = () => { if (REC.t0.main != null && REC.t0.pip != null) api('POST', `/api/projects/${P.name}/record/${REC.session}/sync`, { offset: -(REC.t0.pip - REC.t0.main) / 1000 }).catch(() => { }); };
    REC.recorder.onstart = () => { REC.t0.main = performance.now(); sync(); };
    REC.recorder2.onstart = () => { REC.t0.pip = performance.now(); sync(); };
  }
  REC.start = performance.now();
  REC.recorder.start(500);
  if (REC.recorder2) REC.recorder2.start(500);
  $('#recGo').classList.add('on');
  const micLabel = selectedMicLabel(), q = micQuality(micLabel);
  if (q !== 'good') { flashWarn('⚠ Not using a good mic', q === 'none' ? 'No microphone is connected' : `Recording with “${micLabel}”`); $('#recMicBadge').classList.remove('hidden'); }
  const audioTrack = REC.stream.getAudioTracks()[0];
  if (audioTrack) audioTrack.onended = () => { if (REC.recorder && REC.recorder.state === 'recording') { flashWarn('⚠ Microphone disconnected', 'Recording stopped; the take so far is saved'); stopRecording(); } };
  REC.timer = setInterval(() => { const el = $('#recTime'); if (!el) return; el.textContent = fmt((performance.now() - REC.start) / 1000); $('#recStatus').textContent = REC.failed ? `⚠ ${REC.failed} chunk(s) not saved yet` : `saved ${(REC.bytes / 1e6).toFixed(1)} MB`; }, 250);
}
async function sendChunk(seq, blob, attempt = 0, track = 'main') {
  try { const r = await api('POST', `/api/projects/${P.name}/record/${REC.session}/chunk?seq=${seq}&track=${track}`, blob); if (track === 'main') REC.bytes = r.bytes; REC.failed = 0; }
  catch (e) { if (attempt < 5 && e.status !== 409) { await new Promise(r => setTimeout(r, 500 * (attempt + 1))); return sendChunk(seq, blob, attempt + 1, track); } REC.failed++; }
}
// Space during a recording: a marker at this moment of the take
function recMarker() {
  if (!(REC.recorder && REC.recorder.state === 'recording')) return;
  const t = (performance.now() - REC.start) / 1000;
  REC.markers.push(t);
  api('POST', `/api/projects/${P.name}/record/${REC.session}/marker`, { t }).catch(() => { });   // kept with the take on disk
  const c = $('#recMarks'); if (!c) return;
  c.textContent = `◆ ${REC.markers.length}`; c.title = `${REC.markers.length} marker${REC.markers.length > 1 ? 's' : ''}, the last at ${fmt(t)}`;
  c.classList.remove('pulse'); void c.offsetWidth; c.classList.add('pulse');
}
window.addEventListener('keydown', e => {
  if (e.key !== ' ' || !(REC.recorder && REC.recorder.state === 'recording')) return;
  e.preventDefault(); e.stopPropagation();          // never let Space press a focused button (that would stop the take)
  if (!e.repeat) recMarker();
}, true);
window.addEventListener('keyup', e => { if (e.key === ' ' && REC.recorder && REC.recorder.state === 'recording') { e.preventDefault(); e.stopPropagation(); } }, true);
function stopRecording() { clearInterval(REC.timer); if ($('#recMark')) $('#recMark').disabled = true; $('#recGo') && $('#recGo').classList.remove('on'); $('#recMicBadge') && $('#recMicBadge').classList.add('hidden'); if (REC.recorder2 && REC.recorder2.state === 'recording') REC.recorder2.stop(); if (REC.recorder && REC.recorder.state === 'recording') REC.recorder.stop(); }
async function finishRecording() {
  try { await finishRecording1(); }
  finally { if (REC.leave) { REC.leave = false; closeRecorder(); } }     // he switched to Mix mid-clip: the clip is kept, then the page goes
}
async function finishRecording1() {
  const secs = (performance.now() - REC.start) / 1000;
  if ($('#recStatus')) $('#recStatus').textContent = 'finishing…';
  await REC.queue; await REC.queue2;
  if (secs < 0.5) { await api('DELETE', `/api/projects/${P.name}/recordings/${REC.session}`).catch(() => { }); return toast('Too short, discarded'); }
  try {
    const r = await api('POST', `/api/projects/${P.name}/record/${REC.session}/finish`);
    setProject(r.project);
    const nm = r.markers ? ` · ${r.markers} marker${r.markers > 1 ? 's' : ''} to add pictures at` : '';
    toast((recIsScreen() ? 'Screen take saved · its layout can be changed in Mix' : 'Clip saved') + nm);
    if (r.id) { select(r.id); const s = seg(); if (s && s.placed) seek(s.placed.start, true); }
    if ($('#recStatus')) { $('#recStatus').textContent = 'saved'; $('#recTime').textContent = '0:00.0'; }
  } catch (e) {
    if (!REC.chunks) { toast('Save failed: ' + e.message + '. The recording is kept on disk: use Recover', true); return checkRecoverable(); }
    toast('Save failed: ' + e.message + ' — trying again', true);
    try {
      const fd = new FormData(); fd.append('file', new Blob(REC.chunks, { type: REC.recorder.mimeType || 'video/webm' }), 'rec'); fd.append('kind', REC.mode); fd.append('at', REC.playFrom); fd.append('fit', $('#recCover') && $('#recCover').checked ? 'cover' : 'contain'); fd.append('markers', JSON.stringify(REC.markers || []));
      const r = await api('POST', `/api/projects/${P.name}/record`, fd); setProject(r.project); toast('Recording saved');
    } catch (e2) { toast('Recording kept on disk; use Recover after restarting the app', true); checkRecoverable(); }
  }
}
async function checkRecoverable() {
  const bar = $('#recoverBar');
  try {
    const list = (await api('GET', `/api/projects/${P.name}/recordings`)).filter(m => m.recoverable);
    if (!list.length) { bar.classList.add('hidden'); return; }
    const m = list[0];
    $('#recoverBar .msg').textContent = `Unfinished ${m.kind === 'voiceover' ? 'voiceover' : 'recording'} from ${m.started.slice(11, 16)} · ${(m.bytes / 1e6).toFixed(1)} MB${list.length > 1 ? ` (+${list.length - 1} more)` : ''}`;
    bar.classList.remove('hidden');
    $('#recoverBtn').onclick = () => guard(async () => { bar.classList.add('hidden'); const r = await api('POST', `/api/projects/${P.name}/record/${m.id}/finish`); setProject(r.project); toast('Recovered'); checkRecoverable(); });
    $('#discardBtn').onclick = () => guard(async () => { await api('DELETE', `/api/projects/${P.name}/recordings/${m.id}`); checkRecoverable(); });
  } catch { bar.classList.add('hidden'); }
}

// ================================================================== keyboard
document.addEventListener('keydown', e => {
  if (!P) return;
  const tag = e.target.tagName; const mod = isMac ? e.metaKey : e.ctrlKey;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') { if (e.key === 'Escape') e.target.blur(); return; }
  if ($('#trimBox')) { trimKey(e); return; }
  if (e.key === 'Escape') { if (sheetOpen() && !$('#recBox')) closeSheet(); else if (MK.in != null || MK.out != null) clearMarks(); else if (sel || selB || selVo || selSting || selImg || selMusic) select(null); return; }
  if (sheetOpen()) return;
  if (mod && e.key === 'Enter') { e.preventDefault(); startRender(e.shiftKey ? 'render' : 'preview'); return; }
  if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
  if (mod && e.key === 'n') { e.preventDefault(); newProjectSheet(); return; }
  if (mod && (e.key === '=' || e.key === '+')) { e.preventDefault(); $('#zoomIn').click(); return; }
  if (mod && e.key === '-') { e.preventDefault(); $('#zoomOut').click(); return; }
  if (mod && e.key === '0') { e.preventDefault(); $('#zoomFit').click(); return; }
  if (mod && e.key.toLowerCase() === 'k') { e.preventDefault(); ctxActions.split(); return; }   // Premiere's "add edit"
  if (mod && e.key.toLowerCase() === 'a') { e.preventDefault(); selectAll(); return; }
  if (mod && e.key.toLowerCase() === 'g') { e.preventDefault(); e.shiftKey ? ungroupSel() : groupSel(); return; }
  if (mod && e.key.toLowerCase() === 'l') { e.preventDefault(); toggleLinkSel(); return; }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const s = seg(); const fr = 1 / ((P.layout && P.layout.fps) || 30);
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  switch (k) {
    case ' ': e.preventDefault(); togglePlay(); break;
    case 'i': setMark('in', T); break;
    case 'o': setMark('out', T); break;
    case 'x': markClip(); break;
    case 'k': keepRange(); break;
    case 'm': toggleMarker(); break;
    case ',': jumpMarker(-1); break;
    case '.': jumpMarker(1); break;
    case 's': case 'c': ctxActions.split(); break;
    case 'b': overKey(); break;
    case 'q': ctxActions.trimStart(); break;
    case 'w': ctxActions.trimEnd(); break;
    case 't': ctxActions.title(); break;
    case 'r': openRecorder('clip'); break;
    case 'p': openPicker(); break;
    case 'n': openNarrate(); break;      // the voice recorder (narrate.js; while it is open it takes N itself: record)
    case 'f': { const c = $('#canvas'); document.fullscreenElement ? document.exitFullscreen() : c.requestFullscreen && c.requestFullscreen(); break; }
    case '?': showHelp(); break;
    case 'Backspace': case 'Delete': e.preventDefault(); if (markRange()) cutRange(); else if (SELS.size > 1) removeSel(); else if (s) $('#segDelete').click(); else if (selImg) deleteImage(selImg); else if (selB && $('#bDel')) $('#bDel').click(); else if (selVo) $('#voDel').click(); else if (selSting) $('#stDel').click(); break;
    case 'ArrowLeft': e.preventDefault(); stop(); seek(T - (e.shiftKey ? 1 : fr), true); break;
    case 'ArrowRight': e.preventDefault(); stop(); seek(T + (e.shiftKey ? 1 : fr), true); break;
    case 'Home': seek(0, true); break;
    case 'End': seek(total(), true); break;
    case 'ArrowUp': case 'ArrowDown': { if (!P.timeline.length) break; e.preventDefault(); const i = P.timeline.findIndex(x => x.id === sel); const n = clamp(i + (e.key === 'ArrowUp' ? -1 : 1), 0, P.timeline.length - 1); select(P.timeline[n].id, { range: e.shiftKey, toggle: e.shiftKey }); seek(P.timeline[n].placed.start, true); break; }
    case '[': if (SELS.size > 1) moveSelection(-1); else if (s) $('#segUp').click(); break;
    case ']': if (SELS.size > 1) moveSelection(1); else if (s) $('#segDown').click(); break;
  }
});
document.addEventListener('fullscreenchange', () => VP.fitCanvas());
window.addEventListener('resize', () => { if (P) { renderTimeline(); VP.fitCanvas(); } });

// ================================================================== boot
// `?record` (or `?record=screen` / `?record=voiceover`) is the quick-capture launch: open today's vlog
// (made with the intro if it doesn't exist yet), put the playhead at the end so takes pile up in order,
// and open the recorder with the camera live. The Mac's "Record vlog" launcher opens this URL.
// `?record=voiceover` opens the voice recorder instead (the same strip as N; the playhead goes to the first clip).
async function quickRecord(mode) {
  const d = new Date(), today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const list = await api('GET', '/api/projects');
  if (!list.some(p => p.name === today)) await api('POST', '/api/projects', { name: today, opening: true });
  await loadProjects(today);
  if (mode === 'voiceover') return openNarrate();
  seek(total(), true);
  await openRecorder(mode === 'screen' ? 'screen' : 'clip');
}
(async () => {
  const q = new URLSearchParams(location.search);
  if (!q.has('record')) return guard(loadProjects);
  history.replaceState(null, '', location.pathname);   // a reload is then an ordinary launch
  await guard(() => quickRecord(q.get('record')));
})();
