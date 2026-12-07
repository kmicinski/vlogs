/* The picker: decide which clips go in the vlog, fast. One day, or a whole week in one scrolling grid.
   A dark full-window grid of the videos in shooting order (server: GET /day per date, chrono.shot_at), with
   gaps in a day shown as dividers and, in week mode, a big header per day. Hover plays a clip muted at 2×,
   moving across it scrubs. Click / Space picks, Enter looks closer (with sound), A picks every clip no earlier
   vlog used, [ ] change day (a week in week mode), W switches day / week, ⌘⏎ applies (POST /day/apply:
   downloads, places the picked clips in shooting order, takes unpicked ones off the timeline, one undo step).
   F = "Make first pass": the picked footage becomes a vlog to narrate over (POST /firstpass: download →
   analyze → plan → apply → preview), with a progress view that can be minimized to the job bar.
   Clips an earlier vlog used start unpicked and say where they went; picking one anyway is fine. Picks
   survive switching days until they are applied. */
'use strict';

// focus / anchor / lb are clip uids ("<date>|<key>") so they survive days loading in any order
const PK = { open: false, mode: 'day', date: null, dates: [], days: {}, project: null, focus: null, filter: 'all', anchor: null, hv: null, lb: null, flat: [], byU: new Map(), gen: 0, fp: null, touched: new Set() };

const pkTime = local => { if (!local) return ''; const [h, m] = local.slice(11, 16).split(':').map(Number); return `${(h % 12) || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
const pkDur = s => { s = Math.round(+s || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}`; };
const pkLong = s => { s = Math.round(+s || 0); const h = Math.floor(s / 3600), m = Math.round(s % 3600 / 60); return h ? `${h} h ${m} min` : s >= 60 ? `${m} min` : `${s} s`; };
const pkDayLabel = iso => new Date(iso + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
const pkIso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const pkShift = (iso, n) => { const d = new Date(iso + 'T12:00:00'); d.setDate(d.getDate() + n); return pkIso(d); };
const pkToday = () => pkIso(new Date());
const pkShort = iso => new Date(iso + 'T12:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
const pkRangeLabel = (a, b) => {
  const da = new Date(a + 'T12:00:00'), db = new Date(b + 'T12:00:00');
  const yr = da.getFullYear() !== new Date().getFullYear() ? `, ${da.getFullYear()}` : '';
  return da.getMonth() === db.getMonth() ? `${pkShort(a)} – ${db.getDate()}${yr}` : `${pkShort(a)} – ${pkShort(b)}${yr}`;
};
const pkDates = (a, b) => { const out = []; for (let d = a; d <= b && out.length < 31; d = pkShift(d, 1)) out.push(d); return out; };
const pkVlogName = n => /^\d{4}-\d\d-\d\d/.test(n) ? new Date(n.slice(0, 10) + 'T12:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : n;
// a week vlog is named after its first day ("2026-11-21-week": sorts with the day vlogs) or an ISO week ("2026-W48")
function pkWeekOf(name) {
  let m = /^(\d{4}-\d\d-\d\d)-week$/.exec(name || '');
  if (m) return { start: m[1], end: pkShift(m[1], 6) };
  m = /^(\d{4})-W(\d\d)$/.exec(name || '');
  if (!m) return null;
  const jan4 = new Date(+m[1], 0, 4, 12), mon = new Date(jan4); mon.setDate(jan4.getDate() - (jan4.getDay() + 6) % 7 + 7 * (+m[2] - 1));
  return { start: pkIso(mon), end: pkShift(pkIso(mon), 6) };
}
const pkDefaultWeek = () => ({ start: pkShift(pkToday(), -6), end: pkToday() });     // the 7 days ending today
const pkWeekName = start => `${start}-week`;
const pkWeekTitle = start => `Week of ${pkShort(start)}`;

const PK_FILTERS = {
  all: () => true,
  picked: (it, d) => d.picked.has(it.key),
  unpicked: (it, d) => !d.picked.has(it.key),
  used: it => it.used_in.length > 0,
  camera: it => !!it.pair || it.paired.length > 0,       // a camera's own recording of takes made in the app (pairing.py), and the takes
};
const pkWeek = () => PK.mode === 'week';
const pkEntry = u => PK.byU.get(u);
const pkVisible = () => { const f = PK_FILTERS[PK.filter] || PK_FILTERS.all; return PK.flat.filter(e => f(e.it, e.d)); };
const pkLoc = local => local ? new Date(local) : null;   // the clip's local wall time (the server put it in the shooting zone)
// the days an action covers: in week mode the week on screen; for one day, that day and every day whose picks were
// changed (picks survive switching days: a clip just after midnight can go in yesterday's vlog)
const pkScope = () => (pkWeek() ? PK.dates : [...new Set([PK.date, ...PK.touched])]).filter(dt => PK.days[dt] && !PK.days[dt].failed && !PK.days[dt].loading);

function pkDefaults(d) {
  // first visit: every clip no earlier vlog used (and not a pocket-tap under a second); once the vlog has clips: what is on it
  return new Set(d.items.filter(it => d.timeline_has_clips ? it.on_timeline : (!it.used_in.length && it.duration >= 1)).map(it => it.key));
}
function pkBuildFlat() {
  PK.flat = []; PK.byU = new Map();
  for (const date of PK.dates) {
    const d = PK.days[date]; if (!d || d.failed) continue;
    d.items.forEach((it, i) => { const e = { u: `${date}|${it.key}`, date, i, it, d }; PK.flat.push(e); PK.byU.set(e.u, e); });
  }
}

/* openPicker()                → week mode for a week vlog (by its name), else the vlog's day
   openPicker('2026-11-23')    → that day
   openPicker({start, end})    → those days in one grid; openPicker({}) → the vlog's week or the 7 days ending today */
async function openPicker(arg) {
  if (!P) return;
  if (PK.project !== P.name) { PK.days = {}; PK.touched.clear(); PK.project = P.name; }
  PK.open = true; PK.filter = 'all';
  if (!$('#picker')) document.body.insertAdjacentHTML('beforeend', pkShell());
  const el = $('#picker'); el.classList.remove('hidden'); document.body.classList.add('pk-on');
  pkWire();
  let range = null;
  if (arg && typeof arg === 'object') range = arg.start ? { start: arg.start, end: arg.end || pkShift(arg.start, 6) } : (pkWeekOf(P.name) || pkDefaultWeek());
  else if (!arg) range = pkWeekOf(P.name);
  if (range) await pkLoadWeek(range.start, range.end);
  else await pkLoad(arg || P.date || pkToday());
}

function pkShell() {
  return `<div id="picker" class="pk hidden" role="dialog" aria-label="Pick the clips">
  <header class="pk-top">
    <div class="pk-day"><button class="pk-nav" id="pkPrev" title="Previous day  [">‹</button>
      <div class="pk-dtxt"><div class="pk-date" id="pkDate">…</div><div class="pk-sub" id="pkSub"></div></div>
      <button class="pk-nav" id="pkNext" title="Next day  ]">›</button></div>
    <div class="pk-seg pk-mode" id="pkMode" title="One day or the whole week  W"><button data-m="day">Day</button><button data-m="week">Week</button></div>
    <div class="pk-strip" id="pkStrip"></div>
    <div class="pk-seg" id="pkFilters">
      <button data-f="all">All</button><button data-f="picked">Picked</button><button data-f="unpicked">Not picked</button><button data-f="used">Used before</button><button data-f="camera" title="Files from a camera that recorded takes you made in the app (found by the sync blip or their sound)">Camera takes</button>
    </div>
    <span class="spacer"></span>
    <button class="pk-btn" id="pkAll" title="Pick every clip no earlier vlog used">Pick all new <kbd>A</kbd></button>
    <button class="pk-btn" id="pkNone">None <kbd>⇧A</kbd></button>
    <button class="pk-btn" id="pkReload" title="Look again (new uploads in Immich)">↻</button>
    <button class="pk-x" id="pkClose" title="Close  Esc">✕</button>
  </header>
  <div class="pk-scroll" id="pkScroll"><div class="pk-grid" id="pkGrid"></div></div>
  <footer class="pk-foot">
    <div class="pk-stat" id="pkStat"></div><span class="spacer"></span>
    <span class="pk-keys" id="pkKeys"></span>
    <label class="pk-trim" title="Open the picked clips in the trimmer first instead of putting them straight on the timeline"><input type="checkbox" id="pkTrim"> Trim first</label>
    <button class="pk-btn pk-add" id="pkGo">Add to vlog <kbd>⌘⏎</kbd></button>
    <button class="pk-go pk-fpgo" id="pkFpGo" title="Make the vlog from the picked footage, ready to narrate over">✦ Make first pass <kbd>F</kbd></button>
  </footer>
  <div class="pk-lb hidden" id="pkLb"><div class="pk-lbin"><video id="pkLbV" controls playsinline></video>
    <div class="pk-lbbar"><div class="pk-lbinfo" id="pkLbInfo"></div><span class="spacer"></span>
      <span class="pk-keys">← → previous / next · X pick · Esc back</span><button class="pk-go pk-pair hidden" id="pkLbPair" title="Put this camera's picture in place of the webcam's for the takes it recorded, lined up by the sync blip (or the sound); your microphone's sound stays"></button><button class="pk-go" id="pkLbPick"></button></div></div></div>
  <div class="fp hidden" id="pkFp"></div>
</div>`;
}

function pkWire() {
  $('#pkPrev').onclick = () => pkStep(-1);
  $('#pkNext').onclick = () => pkStep(1);
  $('#pkClose').onclick = closePicker;
  $('#pkAll').onclick = () => pkSetAll(true);
  $('#pkNone').onclick = () => pkSetAll(false);
  $('#pkReload').onclick = () => pkReload();
  $('#pkGo').onclick = pkApply;
  $('#pkFpGo').onclick = fpOpen;
  $('#pkLbPick').onclick = () => { if (PK.lb != null) { pkToggle(PK.lb); pkLbShow(PK.lb); } };
  $('#pkLbPair').onclick = () => pkPairLb();
  $$('#pkFilters button').forEach(b => b.onclick = () => { PK.filter = b.dataset.f; pkRender(); });
  $$('#pkMode button').forEach(b => b.onclick = () => pkSetMode(b.dataset.m));
  $('#pkLb').onclick = e => { if (e.target.id === 'pkLb') pkLbClose(); };
}

function pkStep(dir) { return pkWeek() ? pkLoadWeek(pkShift(PK.dates[0], 7 * dir), pkShift(PK.dates[PK.dates.length - 1], 7 * dir)) : pkLoad(pkShift(PK.date, dir)); }
function pkReload() { return pkFetch(true); }
function pkSetMode(m) {
  if (m === PK.mode) return;
  if (m === 'week') { const w = pkWeekOf(P.name); const end = w && w.start <= PK.date && PK.date <= w.end ? w.end : PK.date; return pkLoadWeek(pkShift(end, -6), end); }
  const f = pkEntry(PK.focus);       // the day of the clip in focus (else the first day with videos)
  pkLoad(f ? f.date : (PK.dates.find(dt => PK.days[dt] && PK.days[dt].items.length) || PK.dates[PK.dates.length - 1]));
}

async function pkLoad(date, fresh = false) { PK.mode = 'day'; PK.date = date; PK.dates = [date]; await pkFetch(fresh); }
async function pkLoadWeek(start, end, fresh = false) { PK.mode = 'week'; PK.dates = pkDates(start, end); PK.date = PK.dates[0]; await pkFetch(fresh); }

// every day on screen, fetched in parallel; the grid fills in as each day arrives
async function pkFetch(fresh = false) {
  const gen = ++PK.gen; pkUnhover(); PK.focus = null; PK.anchor = null;
  pkHeader();
  const need = PK.dates.filter(dt => fresh || !PK.days[dt] || PK.days[dt].failed || PK.days[dt].loading);
  if (need.length === PK.dates.length) $('#pkGrid').innerHTML = pkWeek() ? '' : '<div class="pk-empty">Looking for that day’s videos…</div>';
  for (const dt of need) if (PK.days[dt]) PK.days[dt].loading = true;
  pkRender(); $('#pkScroll').scrollTop = 0;
  await Promise.all(need.map(async date => {
    let d;
    try { d = await api('GET', `/api/projects/${P.name}/day?date=${date}${fresh ? '&fresh=1' : ''}`); }
    catch (e) { d = { date, items: [], immich_error: e.message, failed: true }; }
    if (gen !== PK.gen) return;          // the user moved on meanwhile
    const prev = PK.days[date];
    d.picked = prev && !prev.failed ? new Set([...prev.picked].filter(k => d.items.some(it => it.key === k))) : d.failed ? new Set() : pkDefaults(d);
    PK.days[date] = d;
    pkRender();
  }));
}

function pkHeader() {
  const wk = pkWeek();
  $('#picker').classList.toggle('week', wk);
  $('#pkDate').textContent = wk ? pkRangeLabel(PK.dates[0], PK.dates[PK.dates.length - 1]) : pkDayLabel(PK.date);
  $('#pkPrev').title = wk ? 'Previous week  [' : 'Previous day  [';
  $('#pkNext').title = wk ? 'Next week  ]' : 'Next day  ]';
  $$('#pkMode button').forEach(b => b.classList.toggle('on', b.dataset.m === PK.mode));
  $('#pkKeys').textContent = `←→↑↓ move · Space pick · Enter look closer · [ ] ${wk ? 'week' : 'day'} · W ${wk ? 'one day' : 'week'}`;
}

function pkRender() {
  if (!$('#pkGrid')) return;
  pkBuildFlat(); pkHeader();
  const wk = pkWeek(), loading = PK.dates.some(dt => !PK.days[dt] || PK.days[dt].loading);
  $$('#pkFilters button').forEach(b => b.classList.toggle('on', b.dataset.f === PK.filter));
  const all = PK.flat.map(e => e.it), tot = all.reduce((a, it) => a + it.duration, 0), used = all.filter(it => it.used_in.length).length;
  $('#pkSub').textContent = loading && !all.length ? 'looking…'
    : all.length ? `${wk ? (PK.dates.includes(pkToday()) ? 'This week · ' : '7 days · ') : ''}${all.length} video${all.length > 1 ? 's' : ''} · ${pkLong(tot)}${used ? ` · ${used} used before` : ''}${loading ? ' · looking…' : ''}`
      : 'no videos';
  const f = PK_FILTERS[PK.filter] || PK_FILTERS.all;
  let html = '';
  for (const date of PK.dates) {
    const d = PK.days[date];
    if (wk) html += pkDayHead(date, d);
    if (!d || d.loading) { if (wk) html += '<div class="pk-skel"></div><div class="pk-skel"></div><div class="pk-skel"></div>'; continue; }
    if (d.immich_error) html += `<div class="pk-banner">${d.failed ? '' : 'Immich: '}${esc(d.immich_error)}</div>`;
    const ents = PK.flat.filter(e => e.date === date && f(e.it, e.d));
    if (!ents.length) {
      if (!wk) html += `<div class="pk-empty">${d.items.length ? 'Nothing here with this filter' : 'No videos on this day'}</div>`;
      else if (d.items.length) html += '<div class="pk-dayempty">Nothing here with this filter</div>';
      continue;
    }
    let prev = null;
    for (const e of ents) {
      const t = pkLoc(e.it.local);
      const gap = prev && t ? (t - prev) / 1000 : 0;
      if (wk) { if (gap > 3600) html += `<div class="pk-gapcell"><span>${pkLong(gap)} later</span><b>${pkTime(e.it.local)}</b></div>`; }   // a week stays dense: the gap is a cell in the flow
      else if (!prev || gap > 1800) html += `<div class="pk-gap">${gap ? `<span>${pkLong(gap)} later</span>` : ''}<b>${pkTime(e.it.local)}</b></div>`;
      if (t) prev = new Date(t.getTime() + e.it.duration * 1000);
      html += pkCard(e);
    }
  }
  if (wk && !loading && !PK.flat.length) html += '<div class="pk-empty">No videos these days</div>';
  $('#pkGrid').innerHTML = html;
  $$('#pkGrid .pk-card').forEach(c => pkCardEvents(c));
  $$('#pkGrid .pk-dayhead [data-a]').forEach(b => b.onclick = () => pkSetDay(b.closest('.pk-dayhead').dataset.date, b.dataset.a === 'all'));
  const vis = pkVisible();
  if (!vis.some(e => e.u === PK.focus) && vis.length) PK.focus = vis[0].u;
  pkPaint(); pkFoot();
}

function pkDayStats(d) {
  if (!d || d.loading || d.failed) return null;
  const secs = d.items.reduce((a, it) => a + it.duration, 0), n = d.items.filter(it => d.picked.has(it.key)).length;
  return { count: d.items.length, secs, picked: n };
}
function pkDayHead(date, d) {
  const wd = new Date(date + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'long' });
  const s = pkDayStats(d);
  const sub = !s ? (d && d.failed ? 'couldn’t look' : 'looking…') : s.count ? `${s.count} video${s.count > 1 ? 's' : ''} · ${pkLong(s.secs)}` : 'no videos';
  const today = date === pkToday() ? '<i class="pk-today">Today</i>' : '';
  return `<div class="pk-dayhead${s && !s.count ? ' none' : ''}" data-date="${date}" id="pkd-${date}">
    <div class="pk-dh-t"><b>${esc(wd)}</b>, ${esc(pkShort(date))}${today}</div><div class="pk-dh-s">· ${sub}</div><span class="spacer"></span>
    ${s && s.count ? `<div class="pk-dh-p"><span class="${s.picked ? 'on' : ''}">${s.picked === s.count ? 'all picked' : `${s.picked} picked`}</span><button data-a="all" title="Pick every clip of this day">All</button><button data-a="none">None</button></div>` : ''}
  </div>`;
}
function pkStrip() {
  const el = $('#pkStrip'); if (!el) return;
  if (!pkWeek()) { el.innerHTML = ''; return; }
  const stats = PK.dates.map(dt => pkDayStats(PK.days[dt])), max = Math.max(60, ...stats.map(s => s ? s.secs : 0));
  el.innerHTML = PK.dates.map((dt, i) => {
    const s = stats[i], dd = new Date(dt + 'T12:00:00');
    const st = !s ? 'wait' : !s.count ? 'none' : s.picked === s.count ? 'all' : s.picked ? 'some' : 'zero';
    const h = s && s.count ? Math.max(12, Math.round(100 * Math.sqrt(s.secs / max))) : 0;
    const tip = s ? `${pkDayLabel(dt)} · ${s.count ? `${s.picked} of ${s.count} picked · ${pkLong(s.secs)}` : 'no videos'}` : pkDayLabel(dt);
    return `<button class="pk-wd ${st}${dt === pkToday() ? ' today' : ''}" data-date="${dt}" title="${esc(tip)}"><i><u style="height:${h}%"></u></i><span>${dd.toLocaleDateString(undefined, { weekday: 'narrow' })}</span><b>${dd.getDate()}</b></button>`;
  }).join('');
  $$('.pk-wd', el).forEach(b => b.onclick = () => { const h = $(`#pkd-${b.dataset.date}`); if (h) $('#pkScroll').scrollTo({ top: h.offsetTop - 8, behavior: 'smooth' }); });
}

function pkCard(e) {
  const it = e.it, tags = [];
  if (it.on_timeline) tags.push('<b class="t-in">in this vlog</b>');
  if (it.used_in.length) tags.push(`<b class="t-used" title="Used in ${esc(it.used_in.join(', '))}">used ${esc(it.used_in.map(pkVlogName).join(', '))}</b>`);
  if (it.ai && it.ai.empty_total >= 2) tags.push(`<b class="t-ai" title="Nobody in frame and nothing said for ${pkLong(it.ai.empty_total)}: the auto-cut takes it out">✂ ${pkDur(it.ai.empty_total)} empty</b>`);
  else if (it.ai_state === 'running' || it.ai_state === 'queued') tags.push('<b class="t-ai">looking…</b>');
  if (it.device && !/^apple/i.test(it.device)) tags.push(`<b title="Camera">${esc(it.device)}</b>`);
  if (it.how === 'file') tags.push('<b class="t-warn" title="Time from the file date: may be off">time?</b>');
  else if (it.how === 'clock') tags.push('<b class="t-warn" title="The camera\'s clock was not set (it says January 1). Pairing it with a take you made in the app dates it.">clock not set</b>');
  if (it.paired.length) tags.push(it.is_take
    ? `<b class="t-pair" title="This take's sound plays under the picture of ${esc(it.paired.join(', '))}, which recorded it too (lined up by the sync blip or the sound)">⟷ sound · picture from ${esc(it.paired.join(', '))}</b>`
    : `<b class="t-pair" title="This camera's picture stands in for ${esc(it.paired.join(', '))}, a take you made in the app; the sound is still that take's">⟷ picture · sound from ${esc(it.paired.join(', '))}</b>`);
  else if (it.pair) tags.push(`<b class="t-pair" title="This file also recorded ${it.pair.takes === 1 ? 'a take' : it.pair.takes + ' takes'} you made in the app (${pkLong(it.pair.seconds)})${it.pair.blips ? ', found by the sync blip' : ', found by its sound'}. Enter, then “Use its picture”.">⟷ recorded ${it.pair.takes === 1 ? 'a take' : it.pair.takes + ' takes'}${it.pair.blips ? ' · blip' : ''}</b>`);
  const thumb = it.thumb_url ? `<img src="${it.thumb_url}" loading="lazy" draggable="false" alt="">` : '<div class="pk-nothumb">no preview</div>';
  return `<div class="pk-card${it.duration < 1 ? ' tiny' : ''}${it.paired.length ? ' paired' : ''}" data-u="${esc(e.u)}" data-mates="${esc(it.paired.join('|'))}" title="${esc(it.filename)}${it.device ? ' · ' + esc(it.device) : ''}">
    <div class="pk-media">${thumb}<i class="pk-scrub"></i></div>
    <span class="pk-tick"><svg viewBox="0 0 16 16" width="14" height="14"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
    <span class="pk-when">${pkTime(it.local)}</span><span class="pk-len">${pkDur(it.duration)}</span>
    <div class="pk-tags">${tags.join('')}</div></div>`;
}

function pkPaint() {
  $$('#pkGrid .pk-card').forEach(c => { const e = pkEntry(c.dataset.u); if (!e) return; c.classList.toggle('picked', e.d.picked.has(e.it.key)); c.classList.toggle('focus', e.u === PK.focus); });
  if (pkWeek()) for (const date of PK.dates) {      // the day headers' "n picked"
    const h = $(`#pkd-${date} .pk-dh-p span`), s = pkDayStats(PK.days[date]);
    if (h && s) { h.textContent = s.picked === s.count ? 'all picked' : `${s.picked} picked`; h.classList.toggle('on', s.picked > 0); }
  }
  pkStrip();
}

function pkChanges() {
  let add = 0, rm = 0, n = 0, secs = 0, bytes = 0, fresh = 0, fsecs = 0;
  for (const date of pkScope()) for (const it of PK.days[date].items) {
    const d = PK.days[date], p = d.picked.has(it.key);
    if (p) { n++; secs += it.duration; if (!it.downloaded) bytes += it.size || 0; if (!it.ai) { fresh++; fsecs += it.duration; } }
    if (p && !it.on_timeline) add++;
    if (!p && it.on_timeline) rm++;
  }
  return { add, rm, n, secs, bytes, fresh, fsecs };
}

function pkFoot() {
  const c = pkChanges(), has = pkScope().some(dt => PK.days[dt].timeline_has_clips);
  $('#pkStat').innerHTML = `<b>${c.n} picked</b> · ${pkLong(c.secs)} of footage${c.add ? ` · <span class="pk-plus">+${c.add} to add</span>` : ''}${c.rm ? ` · <span class="pk-minus">−${c.rm} to take off</span>` : ''}`;
  $('#pkGo').innerHTML = `${!c.add && !c.rm ? 'Done' : has ? 'Update vlog' : `Add ${c.add} to vlog`} <kbd>⌘⏎</kbd>`;
  $('#pkFpGo').disabled = !c.n;
}

function pkToggle(u, on) {
  const e = pkEntry(u); if (!e) return;
  const want = on == null ? !e.d.picked.has(e.it.key) : on;
  want ? e.d.picked.add(e.it.key) : e.d.picked.delete(e.it.key);
  PK.touched.add(e.date);
}
function pkPickDay(d, on) {
  if (!d || d.loading || d.failed) return;
  PK.touched.add(d.date);
  if (on) d.items.forEach(it => { if (!it.used_in.length && it.duration >= 1) d.picked.add(it.key); });
  else d.picked.clear();
}
function pkAfterPick() { if (PK.filter !== 'all') pkRender(); else { pkPaint(); pkFoot(); } }
function pkSetAll(on) { for (const date of PK.dates) pkPickDay(PK.days[date], on); pkAfterPick(); }
function pkSetDay(date, on) {
  const d = PK.days[date]; if (!d || d.loading || d.failed) return;
  PK.touched.add(date);
  if (on) d.items.forEach(it => d.picked.add(it.key)); else d.picked.clear();     // a day's own "All" means all of them
  pkAfterPick();
}

function pkCardEvents(c) {
  const u = c.dataset.u;
  c.onclick = e => {
    if (e.shiftKey && PK.anchor != null && pkEntry(PK.anchor)) {     // a range takes the state the anchor clip has
      const a0 = pkEntry(PK.anchor), on = a0.d.picked.has(a0.it.key);
      const vis = pkVisible().map(v => v.u), a = vis.indexOf(PK.anchor), b = vis.indexOf(u);
      for (const j of vis.slice(Math.min(a, b), Math.max(a, b) + 1)) pkToggle(j, on);
    } else { pkToggle(u); PK.anchor = u; }
    PK.focus = u;
    if (PK.filter === 'picked' || PK.filter === 'unpicked') pkRender(); else { pkPaint(); pkFoot(); }
  };
  c.ondblclick = e => { e.preventDefault(); pkToggle(u); pkToggle(u); pkLbShow(u); };   // the two clicks cancel out
  c.onmouseenter = () => { PK.focus = u; pkPaint(); pkMates(c, true); clearTimeout(PK.hoverT); PK.hoverT = setTimeout(() => pkHover(c), 90); };
  c.onmousemove = e => pkScrub(e, c);
  c.onmouseleave = () => { clearTimeout(PK.hoverT); pkMates(c, false); if (PK.hv && PK.hv.card === c) pkUnhover(); };
}

// hover: the clip plays muted at 2×; moving the mouse across it scrubs (one seek at a time, the latest wins)
// the other half of a pair (a camera's file and the take whose sound plays under its picture) lights up with it
function pkMates(c, on) {
  const names = (c.dataset.mates || '').split('|').filter(Boolean); if (!names.length) return;
  $$('#pkGrid .pk-card').forEach(o => { const e = pkEntry(o.dataset.u); if (e && names.includes(e.it.filename)) o.classList.toggle('mate', on); });
}

function pkHover(card) {
  if (PK.hv && PK.hv.card === card) return;
  pkUnhover();
  const e = pkEntry(card.dataset.u); if (!e || !e.it.preview_url) return;
  const v = document.createElement('video');
  v.muted = true; v.playsInline = true; v.preload = 'auto'; v.className = 'pk-vid'; v.src = e.it.preview_url;
  card.querySelector('.pk-media').appendChild(v);
  const h = PK.hv = { card, v, want: null, busy: false, scrubbed: false };
  v.addEventListener('loadeddata', () => { v.classList.add('on'); if (!h.scrubbed) { v.playbackRate = 2; v.play().catch(() => { }); } pkSeekNext(); });
  v.addEventListener('seeked', () => { h.busy = false; pkSeekNext(); });
}
function pkUnhover() { const h = PK.hv; PK.hv = null; if (h) { h.v.pause(); h.v.removeAttribute('src'); h.v.load(); h.v.remove(); const s = h.card.querySelector('.pk-scrub'); if (s) s.style.opacity = ''; } }
function pkScrub(e, card) {
  const r = card.getBoundingClientRect(), f = clamp((e.clientX - r.left) / r.width, 0, 1);
  const bar = card.querySelector('.pk-scrub'); bar.style.left = `${f * 100}%`; bar.style.opacity = 1;
  const h = PK.hv; if (!h || h.card !== card) return;
  if (!h.scrubbed) { h.scrubbed = true; h.v.pause(); }
  h.want = f; pkSeekNext();
}
function pkSeekNext() { const h = PK.hv; if (!h || h.busy || h.want == null || !(h.v.duration > 0)) return; h.busy = true; h.v.currentTime = Math.min(h.v.duration - 0.05, h.want * h.v.duration); h.want = null; }

// a closer look, with sound
function pkLbShow(u) {
  const e = pkEntry(u); if (!e) return;
  const it = e.it;
  pkUnhover(); PK.lb = u; PK.focus = u;
  const v = $('#pkLbV');
  if (v.dataset.k !== u) { v.dataset.k = u; v.src = it.preview_url || ''; v.playbackRate = 1; v.play().catch(() => { }); }
  $('#pkLb').classList.remove('hidden');
  const on = e.d.picked.has(it.key);
  $('#pkLbInfo').innerHTML = `<b>${pkWeek() ? esc(pkShort(e.date)) + ' · ' : ''}${pkTime(it.local)}</b> · ${pkDur(it.duration)} · ${esc(it.filename)}${it.used_in.length ? ` · <span class="pk-minus">used ${esc(it.used_in.map(pkVlogName).join(', '))}</span>` : ''}${it.paired.length ? ` · <span class="pk-pairtxt">⟷ ${it.is_take ? 'its sound plays under the picture of' : 'its picture carries the sound of'} ${esc(it.paired.join(', '))}</span>` : ''}`;
  const b = $('#pkLbPick'); b.classList.toggle('on', on); b.innerHTML = on ? '✓ Picked <kbd>X</kbd>' : '+ Pick <kbd>X</kbd>';
  const pb = $('#pkLbPair'); pb.classList.toggle('hidden', !it.pair);
  if (it.pair) pb.textContent = `⟷ Use its picture for ${it.pair.takes === 1 ? 'the take' : it.pair.takes + ' takes'} it recorded`;
  pkPaint(); pkFoot();
}
// The camera's file stands in for the takes it recorded (POST /pair, one undo step), then the day is read again
async function pkPairLb() {
  const e = pkEntry(PK.lb); if (!e || !e.it.pair || !e.it.rel) return;
  const pb = $('#pkLbPair'); pb.disabled = true; pb.textContent = 'Lining up…';
  try {
    const p = await api('POST', `/api/projects/${P.name}/pair`, { src: e.it.rel });
    setProject(p); toast(`Your picture now comes from ${e.it.filename}, lined up ${e.it.pair.blips ? 'by its sync blip' : 'by its sound'}; the sound is still your microphone's · ⌘Z undoes`);
    await pkReload(); if (PK.lb) pkLbShow(PK.lb);
  } catch (err) { toast('Could not pair it: ' + err.message, true); }
  finally { pb.disabled = false; }
}
function pkLbClose() { const v = $('#pkLbV'); v.pause(); v.removeAttribute('src'); v.dataset.k = ''; v.load(); $('#pkLb').classList.add('hidden'); PK.lb = null; pkFocusInView(); }
function pkLbStep(dir) { const vis = pkVisible().map(v => v.u), j = vis.indexOf(PK.lb) + dir; if (j >= 0 && j < vis.length) pkLbShow(vis[j]); }

const pkCardEl = u => u == null ? null : $(`#pkGrid .pk-card[data-u="${CSS.escape(u)}"]`);
function pkFocusInView() { const c = pkCardEl(PK.focus); if (c) c.scrollIntoView({ block: 'nearest' }); }
function pkMove(dx, dy) {
  const cards = $$('#pkGrid .pk-card'); if (!cards.length) return;
  const cur = pkCardEl(PK.focus) || cards[0];
  let next = cur;
  if (dx) { const k = cards.indexOf(cur) + dx; next = cards[clamp(k, 0, cards.length - 1)]; }
  else {
    const r0 = cur.getBoundingClientRect(), cx = r0.left + r0.width / 2;
    const rows = cards.map(c => ({ c, r: c.getBoundingClientRect() })).filter(o => dy > 0 ? o.r.top > r0.top + 4 : o.r.top < r0.top - 4);
    if (rows.length) {
      const rowTop = dy > 0 ? Math.min(...rows.map(o => o.r.top)) : Math.max(...rows.map(o => o.r.top));
      next = rows.filter(o => Math.abs(o.r.top - rowTop) < 4).sort((a, b) => Math.abs(a.r.left + a.r.width / 2 - cx) - Math.abs(b.r.left + b.r.width / 2 - cx))[0].c;
    }
  }
  PK.focus = next.dataset.u; pkPaint(); pkFocusInView();
}

function pkKey(e) {
  const mod = isMac ? e.metaKey : e.ctrlKey, k = e.key;
  if (PK.fp && PK.fp.view) return fpKey(e);
  if (mod && k === 'Enter') { e.preventDefault(); pkApply(); return; }
  if (PK.lb != null) {
    if (k === 'Escape') pkLbClose();
    else if (k === 'ArrowRight') pkLbStep(1);
    else if (k === 'ArrowLeft') pkLbStep(-1);
    else if (k === 'x' || k === 'X' || k === 'Enter') { pkToggle(PK.lb); pkLbShow(PK.lb); }
    else if (k === ' ') { const v = $('#pkLbV'); v.paused ? v.play() : v.pause(); }
    else if (k === 'j') $('#pkLbV').currentTime -= 5;
    else if (k === 'l') $('#pkLbV').currentTime += 5;
    else return;
    e.preventDefault(); return;
  }
  if (mod || e.altKey) return;
  if (k === 'Escape') closePicker();
  else if (k === 'ArrowRight') pkMove(1, 0);
  else if (k === 'ArrowLeft') pkMove(-1, 0);
  else if (k === 'ArrowDown') pkMove(0, 1);
  else if (k === 'ArrowUp') pkMove(0, -1);
  else if (k === ' ' || k === 'x' || k === 'X') { pkToggle(PK.focus); PK.anchor = PK.focus; pkAfterPick(); }
  else if (k === 'Enter') pkLbShow(PK.focus);
  else if (k === 'a') pkSetAll(true);
  else if (k === 'A') pkSetAll(false);
  else if (k === '[') pkStep(-1);
  else if (k === ']') pkStep(1);
  else if (k === 'w' || k === 'W') pkSetMode(pkWeek() ? 'day' : 'week');
  else if (k === 'f' || k === 'F') fpOpen();
  else if (k >= '1' && k <= '4') { PK.filter = ['all', 'picked', 'unpicked', 'used'][+k - 1]; pkRender(); }
  else return;
  e.preventDefault();
}
window.addEventListener('keydown', e => {
  if (!PK.open) return;
  if ((e.target.tagName === 'INPUT' && !['checkbox', 'range'].includes(e.target.type)) || e.target.tagName === 'TEXTAREA') return;
  e.stopPropagation(); pkKey(e);
}, true);

function closePicker() {
  pkUnhover(); if (PK.lb != null) pkLbClose();
  if (PK.fp) { fpStopPoll(); PK.fp.view = null; $('#pkFp') && $('#pkFp').classList.add('hidden'); }
  PK.open = false; $('#picker') && $('#picker').classList.add('hidden'); document.body.classList.remove('pk-on');
}

const pkDaysBody = () => pkScope().map(date => ({ date, picked: [...PK.days[date].picked] }));
async function pkApply() {
  const c = pkChanges();
  if (!c.add && !c.rm) { closePicker(); return; }
  const trim = $('#pkTrim').checked;
  let j;
  try { j = await api('POST', `/api/projects/${P.name}/day/apply`, { days: pkDaysBody(), remove_unpicked: true, trim }); }
  catch (e) { return toast(e.message, true); }
  PK.days = {}; PK.touched.clear();      // the next visit starts from what the vlog then holds
  closePicker();
  watchJob(j, async done => {
    await refresh();
    const rm = (done.removed || []).length;
    if (trim && done.added.length) openTrimmer(done.added);
    else toast(`${done.added.length ? `Added ${done.added.length} clip${done.added.length > 1 ? 's' : ''} in shooting order` : 'Updated'}${rm ? ` · took ${rm} off` : ''}`);
  });
}

// ================================================================== the first pass
/* The panel: how long (3–20 min), anything to focus on or skip, Smart (Claude) or Quick (this machine), Go.
   Then POST /firstpass and the progress view: the stages, the clip being looked at, counts, ETA. Esc / "Keep
   working" minimizes it to the job bar (a click on the bar brings it back); when the job is done the picker
   closes, the vlog reloads, the plan's summary shows and N starts narrating. */
// Quick (this machine) is the default: free, private, no account. Smart uses the Claude subscription this server's
// `claude` CLI is logged in with (never pay-per-use API billing; planner.py strips API keys) and only when chosen.
const FP_ENGINES = { local: { name: 'Quick', sub: 'on this machine', icon: '⚡', desc: 'Free and private: picks the lively moments right here' }, claude: { name: 'Smart', sub: 'Claude plan', icon: '✦', desc: 'Claude reads what was said and seen and plans the story (uses your Claude subscription, never API billing)' } };
const fpEngine = () => (lsGet('kv.fpEngine', 'local') in FP_ENGINES ? lsGet('kv.fpEngine', 'local') : 'local');
const fpMinutes = () => clamp(Math.round(+lsGet('kv.fpMinutes', 10) || 10), 3, 20);
const FP_ANALYZE_X = 18;          // the analysis runs at about this × realtime (ai.py)
const FP_DOWNLOAD_BPS = 60e6;     // Immich → sonic, roughly

function fpEstimate(c) {
  const secs = c.bytes / FP_DOWNLOAD_BPS + c.fsecs / FP_ANALYZE_X + 60;
  const bits = [];
  if (c.bytes > 5e8) bits.push(`${(c.bytes / 1e9).toFixed(c.bytes > 1e10 ? 0 : 1)} GB to bring over`);
  else if (c.bytes) bits.push(`${Math.round(c.bytes / 1e6)} MB to bring over`);
  if (c.fsecs > 30) bits.push(`${pkLong(c.fsecs)} of footage to watch`);
  return `About ${secs < 120 ? 'a minute or two' : pkLong(secs)}${bits.length ? ' · ' + bits.join(', ') : ''}`;
}

async function fpOpen() {
  if (PK.fp && PK.fp.job) {      // one is under way (or ended while minimized): look at it
    try { const j = await api('GET', `/api/jobs/${PK.fp.job.id}`); if (j.status === 'running') { PK.fp.job = j; return fpShowRun(); } } catch { }
    PK.fp = null;
  }
  const c = pkChanges();
  if (!c.n) return toast('Pick some clips first', true);
  pkUnhover(); if (PK.lb != null) pkLbClose();
  PK.fp = {};
  PK.fp.view = 'setup';
  const clipsOnTl = (P.timeline || []).filter(s => s.kind === 'clip').length;
  const range = pkWeek() ? pkRangeLabel(PK.dates[0], PK.dates[PK.dates.length - 1]) : pkDayLabel(PK.date);
  const eng = fpEngine(), mins = fpMinutes();
  const el = $('#pkFp');
  el.innerHTML = `<div class="fp-card fp-setup" role="dialog" aria-label="Make a first pass">
    <div class="fp-kicker">First pass</div>
    <h2>A vlog to narrate over</h2>
    <p class="fp-lede"><b>${c.n} clip${c.n > 1 ? 's' : ''}</b> · ${pkLong(c.secs)} of footage · ${esc(range)}</p>
    <div class="fp-len">
      <div class="fp-lenrow"><label for="fpRange">How long should it be?</label><div class="fp-big"><b id="fpMin">${mins}</b> min</div></div>
      <input type="range" id="fpRange" min="3" max="20" step="1" value="${mins}">
      <div class="fp-ticks"><span>3</span><span>10</span><span>20 min</span></div>
      <div class="fp-ratio"><div class="fp-rbar"><i id="fpKeep"></i></div><span id="fpRatio"></span></div>
    </div>
    <label class="fp-lbl" for="fpPrompt">Anything to focus on or skip? <span>optional</span></label>
    <textarea id="fpPrompt" rows="2" placeholder="e.g. more of Thanksgiving dinner, skip the drive, end on the sunset">${esc(lsGet('kv.fpPrompt', ''))}</textarea>
    <div class="fp-eng" id="fpEng">${Object.entries(FP_ENGINES).map(([k, v]) => `<button data-e="${k}" class="${k === eng ? 'on' : ''}"><b><em>${v.icon}</em> ${v.name} <small>${v.sub}</small></b><span>${v.desc}</span></button>`).join('')}</div>
    ${clipsOnTl ? `<div class="fp-note">Replaces the ${clipsOnTl} clip${clipsOnTl > 1 ? 's' : ''} on the timeline (the intro stays) · ⌘Z undoes it</div>` : ''}
    <div class="fp-foot"><span class="fp-est">${esc(fpEstimate(c))}</span><span class="spacer"></span>
      <button class="pk-btn" id="fpCancel">Cancel <kbd>Esc</kbd></button><button class="pk-go" id="fpGo">Make it <kbd>⏎</kbd></button></div>
  </div>`;
  el.classList.remove('hidden');
  const ratio = () => {
    const m = +$('#fpRange').value, keep = m * 60 / Math.max(1, c.secs);
    $('#fpMin').textContent = m;
    $('#fpRange').style.setProperty('--f', `${(m - 3) / 17 * 100}%`);
    $('#fpKeep').style.width = `${clamp(keep * 100, 1.2, 100)}%`;
    $('#fpRatio').textContent = keep >= 1 ? 'all of it' : `${pkLong(c.secs)} → ${m} min · about 1 minute in ${Math.max(2, Math.round(1 / keep))}`;
  };
  $('#fpRange').oninput = ratio; ratio();
  $$('#fpEng button').forEach(b => b.onclick = () => { $$('#fpEng button').forEach(x => x.classList.toggle('on', x === b)); lsSet('kv.fpEngine', b.dataset.e); });
  $('#fpPrompt').onkeydown = e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); fpGo(); } else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); fpClose(); } };
  $('#fpCancel').onclick = fpClose;
  $('#fpGo').onclick = fpGo;
  el.onclick = e => { if (e.target === el) fpClose(); };
  setTimeout(() => $('#fpRange') && $('#fpRange').focus(), 30);
}
function fpClose() { fpStopPoll(); if (PK.fp) PK.fp.view = null; $('#pkFp').classList.add('hidden'); $('#pkFp').innerHTML = ''; }

async function fpGo() {
  const minutes = +$('#fpRange').value, prompt = $('#fpPrompt').value.trim(), engine = ($('#fpEng button.on') || {}).dataset?.e || fpEngine();
  lsSet('kv.fpMinutes', minutes); lsSet('kv.fpEngine', engine); lsSet('kv.fpPrompt', prompt);
  const c = pkChanges();
  $('#fpGo').disabled = true;
  let j;
  try { j = await api('POST', `/api/projects/${P.name}/firstpass`, { days: pkDaysBody(), minutes, prompt, engine }); }
  catch (e) { $('#fpGo').disabled = false; return toast(e.message, true); }
  fpStart(j, { clips: c.n, secs: c.secs, fsecs: c.fsecs, minutes, engine });
}

// a first pass job: watched by the job bar (minimized) and by the progress view (open)
function fpStart(j, meta = {}) {
  PK.fp = { job: j, meta, reel: [], cur: null, view: null, done: false };
  watchJob(j, fpFinished);
  $('#jobBar').classList.add('fp');
  if (PK.open) fpShowRun();
}
function fpShowRun() {
  const fp = PK.fp; if (!fp || !fp.job) return;
  if (!PK.open) {
    if (!$('#picker')) document.body.insertAdjacentHTML('beforeend', pkShell());
    $('#picker').classList.remove('hidden'); document.body.classList.add('pk-on'); PK.open = true; pkWire();
    if (!PK.dates.length) { PK.dates = [P.date || pkToday()]; PK.mode = 'day'; }
  }
  fp.view = 'run'; fp.cur = null;
  const el = $('#pkFp');
  el.innerHTML = `<div class="fp-card fp-run" role="dialog" aria-label="Making the first pass">
    <div class="fp-kicker">First pass</div>
    <h2 id="fprTitle">Making your vlog</h2>
    <p class="fp-lede" id="fprLede"></p>
    <ol class="fp-steps" id="fprSteps"></ol>
    <div class="fp-now">
      <div class="fp-thumb" id="fprThumb"><img alt=""><img alt=""><span class="fp-scan"></span></div>
      <div class="fp-nowtxt"><div class="fp-nowk" id="fprNowK">Starting</div><div class="fp-nowname" id="fprName">…</div>
        <div class="fp-nowmeta" id="fprMeta"></div><div class="fp-count" id="fprCount"></div></div>
    </div>
    <div class="fp-reel" id="fprReel"></div>
    <div class="fp-bar"><i id="fprFill"></i></div>
    <div class="fp-barrow"><span id="fprPct">0%</span><span class="spacer"></span><span id="fprEta"></span></div>
    <div class="fp-err hidden" id="fprErr"></div>
    <div class="fp-foot"><span class="pk-keys">Keeps going if you close this</span><span class="spacer"></span>
      <button class="pk-btn" id="fprStop">Stop</button><button class="pk-go" id="fprMin">Keep working <kbd>Esc</kbd></button></div>
  </div>`;
  el.classList.remove('hidden'); el.onclick = null;
  $('#fprMin').onclick = fpMinimize;
  $('#fprStop').onclick = () => { if (confirm('Stop making the first pass? (What is downloaded and analyzed so far is kept.)')) api('POST', `/api/jobs/${fp.job.id}/cancel`); };
  fpPaint(fp.job);
  fpStopPoll();
  fp.poll = setInterval(async () => {
    if (PK.fp !== fp || !fp.job) return fpStopPoll();
    let j; try { j = await api('GET', `/api/jobs/${fp.job.id}`); } catch { return; }
    if (PK.fp !== fp || !fp.job) return;
    fp.job = j; fpPaint(j);
    if (j.status === 'done') { fpStopPoll(); fpFinished(j); }
    else if (j.status !== 'running') { fpStopPoll(); fpFailed(j); }
  }, 500);
}
function fpStopPoll() { if (PK.fp && PK.fp.poll) { clearInterval(PK.fp.poll); PK.fp.poll = null; } }
function fpMinimize() { closePicker(); toast('The first pass keeps going — click the bar below to look in'); }

const FP_NOW = { download: 'Bringing over', analyze: 'Looking at', plan: 'Planning the cut', apply: 'Putting it together' };
function fpEtaLeft(j) {
  const fp = PK.fp, i = j.info || {}, st = j.stage, m = fp.meta || {};
  // the stage's own estimate (server) + rough guesses for the stages still to come
  let left = i.eta;
  if (left == null) return null;
  if (st === 'download') left += (m.fsecs || 0) / FP_ANALYZE_X + 45;
  else if (st === 'analyze') left += 45;
  return left;
}
function fpPaint(j) {
  const fp = PK.fp, i = j.info || {}, stages = i.stages || [];
  if (!$('#fprSteps')) return;
  const si = stages.findIndex(s => s.key === j.stage);
  $('#fprLede').innerHTML = `<b>${i.clips || fp.meta.clips || 0} clips</b> · ${pkLong(i.footage || fp.meta.secs || 0)} of footage → about ${i.minutes || fp.meta.minutes} min · ${esc((FP_ENGINES[i.engine] || FP_ENGINES[fp.meta.engine] || { name: 'Auto' }).name)}`;
  $('#fprSteps').innerHTML = stages.map((s, k) => {
    const state = j.status === 'done' || k < si ? 'done' : k === si ? 'on' : '';
    const f = state === 'on' ? clamp((j.progress - s.lo) / Math.max(1e-6, s.hi - s.lo), 0, 1) : state === 'done' ? 1 : 0;
    return `<li class="${state}"><i>${state === 'done' ? '✓' : k + 1}</i><span>${esc(s.label)}</span><u><b style="width:${(f * 100).toFixed(1)}%"></b></u></li>`;
  }).join('');
  const pct = Math.round(j.progress * 100);
  $('#fprFill').style.width = `${(j.progress * 100).toFixed(1)}%`;
  $('#fprPct').textContent = `${pct}%`;
  const left = fpEtaLeft(j);
  $('#fprEta').textContent = left != null && left > 5 ? `about ${pkLong(Math.max(60, left))} left` : j.stage === 'plan' ? 'almost there' : '';
  $('#fprNowK').textContent = FP_NOW[j.stage] || 'Starting';
  const cur = i.current;
  if (j.stage === 'plan' || j.stage === 'apply' || !cur) {
    $('#fprName').textContent = j.stage === 'plan' ? (i.step || 'Reading the footage log') : j.stage === 'apply' ? 'The clips go on the timeline' : '…';
    $('#fprMeta').textContent = j.stage === 'plan' ? (i.engine === 'local' ? 'On this machine' : 'With Claude: the transcript and a log of what is on screen') : '';
    $('#fprCount').innerHTML = '';
    $('#fprThumb').classList.add('think');
  } else {
    $('#fprThumb').classList.remove('think');
    $('#fprName').textContent = (cur.name || '').replace(/\.[^.]+$/, '');
    const day = cur.local ? new Date(cur.local).toLocaleDateString(undefined, { weekday: 'long' }) + ' ' + pkTime(cur.local) : '';
    $('#fprMeta').textContent = [day, cur.duration ? pkDur(cur.duration) : '', j.stage === 'analyze' && i.step ? i.step : ''].filter(Boolean).join(' · ');
    const n = j.stage === 'download' ? Math.min(i.total, (i.done || 0) + 1) : Math.min(i.total, (i.done || 0) + (i.done < i.total ? 1 : 0));
    $('#fprCount').innerHTML = `<b>${n}</b> of ${i.total || 0}${j.stage === 'download' && i.total_bytes > 1 ? ` · ${(i.bytes / 1e9).toFixed(1)} of ${(i.total_bytes / 1e9).toFixed(1)} GB` : ''}`;
    const key = `${j.stage}|${cur.name}`;
    if (fp.cur !== key) {          // a new clip: crossfade the thumbnail, the last one joins the reel
      const imgs = $$('#fprThumb img'), front = imgs.find(x => x.classList.contains('on')), back = imgs.find(x => x !== front);
      if (cur.thumb_url) { back.onload = () => { back.classList.add('on'); if (front) front.classList.remove('on'); }; back.src = cur.thumb_url; }
      if (fp.curThumb && fp.curStage === 'analyze') { fp.reel.push(fp.curThumb); fp.reel = fp.reel.slice(-9); }
      fp.cur = key; fp.curThumb = cur.thumb_url; fp.curStage = j.stage;
      $('#fprReel').innerHTML = fp.reel.map((u, k) => `<img src="${u}" alt="" style="--k:${fp.reel.length - k}">`).join('');
    }
  }
  if (j.status === 'done') { $('#fprTitle').textContent = 'Your first pass is ready'; $('#fprFill').style.width = '100%'; $('#fprPct').textContent = '100%'; }
}
function fpFailed(j) {
  const fp = PK.fp; if (!fp || fp.done) return;
  fp.done = true; $('#jobBar').classList.remove('fp');
  if (j.status === 'cancelled') { fp.job = null; if (fp.view) fpClose(); toast('Stopped the first pass'); return; }
  if (!fp.view || !$('#fprErr')) { fp.job = null; return; }
  $('#fprErr').classList.remove('hidden');
  $('#fprErr').textContent = `It didn't work: ${(j.error || '').split('\n').slice(-2).join(' ')}`;
  $('#fprTitle').textContent = 'The first pass stopped';
  $('#fprMin').innerHTML = 'Back to the clips'; $('#fprMin').onclick = () => { fp.job = null; fpClose(); };
  $('#fprStop').classList.add('hidden');
}
async function fpFinished(j) {
  const fp = PK.fp;
  if (fp && fp.job && fp.job.id === j.id) { if (fp.done) return; fp.done = true; fp.job = null; }
  else if (fp && fp.done) return;
  $('#jobBar').classList.remove('fp');
  if (!j.info || !j.info.plan) { try { j = await api('GET', `/api/jobs/${j.id}`); } catch { } }
  if (fp && fp.view) { fpPaint(j); await new Promise(r => setTimeout(r, 700)); }
  closePicker(); PK.days = {}; PK.touched.clear();
  await refresh();
  const rid = j.info && j.info.render_job;
  if (rid) { try { const rj = await api('GET', `/api/jobs/${rid}`); if (rj.status === 'running') watchJob(rj, jobDone('preview', 0)); } catch { } }
  fpResult(j);
}

// the result: the plan's title and summary, how long it came out, and the invitation to narrate
function fpNarrate() {
  fpResultClose();
  openNarrate();
}
function fpResult(j) {
  const pl = (j.info && j.info.plan) || {}, eng = FP_ENGINES[pl.engine] || FP_ENGINES[(j.info || {}).engine] || null;
  const warns = [...new Set([...(j.warnings || [])])];
  const clips = (P.timeline || []).filter(s => s.kind === 'clip').length;
  document.body.insertAdjacentHTML('beforeend', `<div class="fpr-wrap" id="fpResult"><div class="fpr" role="dialog" aria-label="First pass ready">
    <div class="fp-kicker">First pass ready</div>
    <h2>${esc(pl.title || P.title || 'Your vlog')}</h2>
    ${pl.summary ? `<p class="fpr-sum">${esc(pl.summary)}</p>` : ''}
    <div class="fpr-chips"><span><b>${fmt(pl.total || (P.layout && P.layout.total) || 0, 0)}</b> long</span><span><b>${pl.pieces || clips}</b> moments from ${(j.info || {}).clips || '?'} clips</span>${eng ? `<span>${eng.icon} ${eng.name} <small>${eng.sub}</small></span>` : ''}</div>
    ${warns.length ? `<ul class="fpr-warn">${warns.slice(0, 5).map(w => `<li>${esc(w)}</li>`).join('')}</ul>` : ''}
    <div class="fpr-cta"><button class="pk-go fpr-go" id="fprNarrate">🎙 Start narrating <kbd>N</kbd></button><button class="pk-btn" id="fprLater">Watch it first <kbd>Esc</kbd></button></div>
    <p class="fpr-hint">The beats are on the clips; the preview renders meanwhile, and ⌘Z puts the timeline back.</p>
  </div></div>`);
  $('#fprNarrate').onclick = fpNarrate;
  $('#fprLater').onclick = fpResultClose;
  $('#fpResult').onclick = e => { if (e.target.id === 'fpResult') fpResultClose(); };
}
function fpResultClose() { const r = $('#fpResult'); if (r) r.remove(); }
window.addEventListener('keydown', e => {
  if (!$('#fpResult')) return;
  if (e.key === 'n' || e.key === 'N') { e.preventDefault(); e.stopPropagation(); fpNarrate(); }
  else if (e.key === 'Escape' || e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); e.key === 'Enter' ? fpNarrate() : fpResultClose(); }
}, true);

function fpKey(e) {
  const k = e.key;
  if (PK.fp.view === 'setup') {
    if (k === 'Escape') fpClose();
    else if (k === 'Enter') fpGo();
    else if (k === 'ArrowLeft' || k === 'ArrowRight') { if (e.target.id === 'fpRange') return; const r = $('#fpRange'); r.value = +r.value + (k === 'ArrowRight' ? 1 : -1); r.oninput(); }
    else if (k === 's' || k === 'q') { const b = $(`#fpEng button[data-e="${k === 's' ? 'claude' : 'local'}"]`); if (b) b.click(); }
    else return;
  } else if (k === 'Escape') $('#fprMin').click();
  else return;
  e.preventDefault();
}

// the job bar: a click on a running first pass opens its progress view again
document.addEventListener('click', e => {
  if (!e.target.closest || !e.target.closest('#jobBar .msg')) return;
  if (PK.fp && PK.fp.job && job && job.id === PK.fp.job.id) fpShowRun();
});
// a first pass still running for this vlog after a reload: watch it again (app.js openProject calls this)
async function fpReattach(name) {
  try {
    const run = (await api('GET', '/api/jobs')).find(j => j.status === 'running' && j.project === name && j.kind === 'firstpass');
    if (run && !(PK.fp && PK.fp.job && PK.fp.job.id === run.id)) fpStart(run, { clips: run.info.clips, secs: run.info.footage, minutes: run.info.minutes, engine: run.info.engine });
  } catch { }
}
