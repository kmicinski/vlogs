/* The day picker: decide which of a day's clips go in the vlog, fast.
   A dark full-window grid of the day's videos in shooting order (server: GET /day, chrono.shot_at), with gaps
   in the day shown as dividers. Hover plays a clip muted at 2×, moving across it scrubs. Click / Space picks,
   Enter looks closer (with sound), A picks every clip no earlier vlog used, [ ] change day, ⌘⏎ applies
   (POST /day/apply: downloads, places the picked clips in shooting order, takes unpicked ones off the
   timeline, one undo step). Clips an earlier vlog used start unpicked and say where they went; picking one
   anyway is fine. Picks survive switching days until they are applied. */
'use strict';

const PK = { open: false, date: null, days: {}, project: null, focus: 0, filter: 'all', anchor: null, hv: null, lb: null };

const pkTime = local => { if (!local) return ''; const [h, m] = local.slice(11, 16).split(':').map(Number); return `${(h % 12) || 12}:${String(m).padStart(2, '0')} ${h < 12 ? 'AM' : 'PM'}`; };
const pkDur = s => { s = Math.round(+s || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), x = s % 60; return h ? `${h}:${String(m).padStart(2, '0')}:${String(x).padStart(2, '0')}` : `${m}:${String(x).padStart(2, '0')}`; };
const pkLong = s => { s = Math.round(+s || 0); const h = Math.floor(s / 3600), m = Math.round(s % 3600 / 60); return h ? `${h} h ${m} min` : s >= 60 ? `${m} min` : `${s} s`; };
const pkDayLabel = iso => new Date(iso + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
const pkShift = (iso, n) => { const d = new Date(iso + 'T12:00:00'); d.setDate(d.getDate() + n); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const pkVlogName = n => /^\d{4}-\d\d-\d\d/.test(n) ? new Date(n.slice(0, 10) + 'T12:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : n;
const pkDay = () => PK.days[PK.date];
const PK_FILTERS = {
  all: () => true,
  picked: (it, d) => d.picked.has(it.key),
  unpicked: (it, d) => !d.picked.has(it.key),
  used: it => it.used_in.length > 0,
};
const pkVisible = () => { const d = pkDay(); if (!d) return []; const f = PK_FILTERS[PK.filter] || PK_FILTERS.all; return d.items.map((it, i) => ({ it, i })).filter(({ it }) => f(it, d)); };
const pkLoc = local => local ? new Date(local) : null;   // the clip's local wall time (the server put it in the shooting zone)

function pkDefaults(d) {
  // first visit: every clip no earlier vlog used (and not a pocket-tap under a second); once the vlog has clips: what is on it
  return new Set(d.items.filter(it => d.timeline_has_clips ? it.on_timeline : (!it.used_in.length && it.duration >= 1)).map(it => it.key));
}

async function openPicker(date) {
  if (!P) return;
  if (PK.project !== P.name) { PK.days = {}; PK.project = P.name; }
  PK.open = true; PK.filter = 'all';
  if (!$('#picker')) document.body.insertAdjacentHTML('beforeend', pkShell());
  const el = $('#picker'); el.classList.remove('hidden'); document.body.classList.add('pk-on');
  pkWire();
  await pkLoad(date || P.date || new Date().toISOString().slice(0, 10));
}

function pkShell() {
  return `<div id="picker" class="pk hidden" role="dialog" aria-label="Pick the day's clips">
  <header class="pk-top">
    <div class="pk-day"><button class="pk-nav" id="pkPrev" title="Previous day  [">‹</button>
      <div class="pk-dtxt"><div class="pk-date" id="pkDate">…</div><div class="pk-sub" id="pkSub"></div></div>
      <button class="pk-nav" id="pkNext" title="Next day  ]">›</button></div>
    <div class="pk-seg" id="pkFilters">
      <button data-f="all">All</button><button data-f="picked">Picked</button><button data-f="unpicked">Not picked</button><button data-f="used">Used before</button>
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
    <span class="pk-keys">←→↑↓ move · Space pick · Enter look closer · [ ] day</span>
    <label class="pk-trim" title="Open the picked clips in the trimmer first instead of putting them straight on the timeline"><input type="checkbox" id="pkTrim"> Trim first</label>
    <button class="pk-go" id="pkGo">Add to vlog <kbd>⌘⏎</kbd></button>
  </footer>
  <div class="pk-lb hidden" id="pkLb"><div class="pk-lbin"><video id="pkLbV" controls playsinline></video>
    <div class="pk-lbbar"><div class="pk-lbinfo" id="pkLbInfo"></div><span class="spacer"></span>
      <span class="pk-keys">← → previous / next · X pick · Esc back</span><button class="pk-go" id="pkLbPick"></button></div></div></div>
</div>`;
}

function pkWire() {
  $('#pkPrev').onclick = () => pkLoad(pkShift(PK.date, -1));
  $('#pkNext').onclick = () => pkLoad(pkShift(PK.date, 1));
  $('#pkClose').onclick = closePicker;
  $('#pkAll').onclick = () => pkSetAll(true);
  $('#pkNone').onclick = () => pkSetAll(false);
  $('#pkReload').onclick = () => pkLoad(PK.date, true);
  $('#pkGo').onclick = pkApply;
  $('#pkLbPick').onclick = () => { if (PK.lb != null) { pkToggle(PK.lb); pkLbShow(PK.lb); } };
  $$('#pkFilters button').forEach(b => b.onclick = () => { PK.filter = b.dataset.f; pkRender(); });
  $('#pkLb').onclick = e => { if (e.target.id === 'pkLb') pkLbClose(); };
}

async function pkLoad(date, fresh = false) {
  PK.date = date; pkUnhover();
  $('#pkDate').textContent = pkDayLabel(date); $('#pkSub').textContent = 'looking…';
  if (!PK.days[date] || fresh) {
    $('#pkGrid').innerHTML = '<div class="pk-empty">Looking for that day’s videos…</div>';
    let d;
    try { d = await api('GET', `/api/projects/${P.name}/day?date=${date}${fresh ? '&fresh=1' : ''}`); }
    catch (e) { $('#pkGrid').innerHTML = `<div class="pk-empty err">${esc(e.message)}</div>`; return; }
    if (PK.date !== date) return;          // the user moved on to another day meanwhile
    const prev = PK.days[date];
    d.picked = prev ? new Set([...prev.picked].filter(k => d.items.some(it => it.key === k))) : pkDefaults(d);
    PK.days[date] = d;
  }
  PK.focus = 0; PK.anchor = null; pkRender();
  $('#pkScroll').scrollTop = 0;
}

function pkRender() {
  const d = pkDay(); if (!d) return;
  $$('#pkFilters button').forEach(b => b.classList.toggle('on', b.dataset.f === PK.filter));
  const tot = d.items.reduce((a, it) => a + it.duration, 0), used = d.items.filter(it => it.used_in.length).length;
  $('#pkSub').textContent = d.items.length ? `${d.items.length} video${d.items.length > 1 ? 's' : ''} · ${pkLong(tot)}${used ? ` · ${used} used before` : ''}` : 'no videos';
  const vis = pkVisible();
  let html = '', prev = null;
  if (d.immich_error) html += `<div class="pk-banner">Immich: ${esc(d.immich_error)}</div>`;
  if (!vis.length) html += `<div class="pk-empty">${d.items.length ? 'Nothing here with this filter' : 'No videos on this day'}</div>`;
  for (const { it, i } of vis) {
    const t = pkLoc(it.local);
    if (!prev || (t && prev && (t - prev) / 60000 > 30)) {
      const gap = prev && t ? (t - prev) / 1000 : 0;
      html += `<div class="pk-gap">${gap ? `<span>${pkLong(gap)} later</span>` : ''}<b>${pkTime(it.local)}</b></div>`;
    }
    if (t) prev = new Date(t.getTime() + it.duration * 1000);
    html += pkCard(it, i, d);
  }
  $('#pkGrid').innerHTML = html;
  $$('#pkGrid .pk-card').forEach(c => pkCardEvents(c));
  if (!vis.some(v => v.i === PK.focus) && vis.length) PK.focus = vis[0].i;
  pkPaint(); pkFoot();
}

function pkCard(it, i, d) {
  const tags = [];
  if (it.on_timeline) tags.push('<b class="t-in">in this vlog</b>');
  if (it.used_in.length) tags.push(`<b class="t-used" title="Used in ${esc(it.used_in.join(', '))}">used ${esc(it.used_in.map(pkVlogName).join(', '))}</b>`);
  if (it.ai && it.ai.empty_total >= 2) tags.push(`<b class="t-ai" title="Nobody in frame and nothing said for ${pkLong(it.ai.empty_total)}: the auto-cut takes it out">✂ ${pkDur(it.ai.empty_total)} empty</b>`);
  else if (it.ai_state === 'running' || it.ai_state === 'queued') tags.push('<b class="t-ai">looking…</b>');
  if (it.device && !/^apple/i.test(it.device)) tags.push(`<b title="Camera">${esc(it.device)}</b>`);
  if (it.how === 'file') tags.push('<b class="t-warn" title="Time from the file date: may be off">time?</b>');
  const thumb = it.thumb_url ? `<img src="${it.thumb_url}" loading="lazy" draggable="false" alt="">` : '<div class="pk-nothumb">no preview</div>';
  return `<div class="pk-card${it.duration < 1 ? ' tiny' : ''}" data-i="${i}" title="${esc(it.filename)}${it.device ? ' · ' + esc(it.device) : ''}">
    <div class="pk-media">${thumb}<i class="pk-scrub"></i></div>
    <span class="pk-tick"><svg viewBox="0 0 16 16" width="14" height="14"><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
    <span class="pk-when">${pkTime(it.local)}</span><span class="pk-len">${pkDur(it.duration)}</span>
    <div class="pk-tags">${tags.join('')}</div></div>`;
}

function pkPaint() {
  const d = pkDay(); if (!d) return;
  $$('#pkGrid .pk-card').forEach(c => { const it = d.items[+c.dataset.i]; c.classList.toggle('picked', d.picked.has(it.key)); c.classList.toggle('focus', +c.dataset.i === PK.focus); });
}

function pkChanges() {
  let add = 0, rm = 0, n = 0, secs = 0;
  for (const d of Object.values(PK.days)) for (const it of d.items) {
    const p = d.picked.has(it.key);
    if (p) { n++; secs += it.duration; }
    if (p && !it.on_timeline) add++;
    if (!p && it.on_timeline) rm++;
  }
  return { add, rm, n, secs };
}

function pkFoot() {
  const c = pkChanges(), d = pkDay();
  const has = d && d.timeline_has_clips;
  $('#pkStat').innerHTML = `<b>${c.n} picked</b> · ${pkLong(c.secs)} of footage${c.add ? ` · <span class="pk-plus">+${c.add} to add</span>` : ''}${c.rm ? ` · <span class="pk-minus">−${c.rm} to take off</span>` : ''}`;
  const go = $('#pkGo');
  go.innerHTML = `${!c.add && !c.rm ? 'Done' : has ? 'Update vlog' : `Add ${c.add} to vlog`} <kbd>⌘⏎</kbd>`;
}

function pkToggle(i, on) {
  const d = pkDay(), it = d.items[i]; if (!it) return;
  const want = on == null ? !d.picked.has(it.key) : on;
  want ? d.picked.add(it.key) : d.picked.delete(it.key);
}
function pkSetAll(on) {
  const d = pkDay(); if (!d) return;
  if (on) d.items.forEach(it => { if (!it.used_in.length && it.duration >= 1) d.picked.add(it.key); });
  else d.picked.clear();
  if (PK.filter !== 'all') pkRender(); else { pkPaint(); pkFoot(); }
}

function pkCardEvents(c) {
  const i = +c.dataset.i;
  c.onclick = e => {
    if (e.shiftKey && PK.anchor != null) {     // a range takes the state the anchor clip has
      const d = pkDay(), on = d.picked.has(d.items[PK.anchor].key);
      const vis = pkVisible().map(v => v.i), a = vis.indexOf(PK.anchor), b = vis.indexOf(i);
      for (const j of vis.slice(Math.min(a, b), Math.max(a, b) + 1)) pkToggle(j, on);
    } else { pkToggle(i); PK.anchor = i; }
    PK.focus = i;
    if (PK.filter === 'picked' || PK.filter === 'unpicked') pkRender(); else { pkPaint(); pkFoot(); }
  };
  c.ondblclick = e => { e.preventDefault(); pkToggle(i); pkToggle(i); pkLbShow(i); };   // the two clicks cancel out
  c.onmouseenter = () => { PK.focus = i; pkPaint(); clearTimeout(PK.hoverT); PK.hoverT = setTimeout(() => pkHover(c), 90); };
  c.onmousemove = e => pkScrub(e, c);
  c.onmouseleave = () => { clearTimeout(PK.hoverT); if (PK.hv && PK.hv.card === c) pkUnhover(); };
}

// hover: the clip plays muted at 2×; moving the mouse across it scrubs (one seek at a time, the latest wins)
function pkHover(card) {
  if (PK.hv && PK.hv.card === card) return;
  pkUnhover();
  const it = pkDay().items[+card.dataset.i]; if (!it.preview_url) return;
  const v = document.createElement('video');
  v.muted = true; v.playsInline = true; v.preload = 'auto'; v.className = 'pk-vid'; v.src = it.preview_url;
  card.querySelector('.pk-media').appendChild(v);
  const h = PK.hv = { card, v, want: null, busy: false, scrubbed: false };
  v.addEventListener('loadeddata', () => { v.classList.add('on'); if (!h.scrubbed) { v.playbackRate = 2; v.play().catch(() => { }); } pkSeekNext(); });
  v.addEventListener('seeked', () => { h.busy = false; pkSeekNext(); });
}
function pkUnhover() { const h = PK.hv; PK.hv = null; if (h) { h.v.pause(); h.v.removeAttribute('src'); h.v.load(); h.v.remove(); h.card.querySelector('.pk-scrub').style.opacity = ''; } }
function pkScrub(e, card) {
  const r = card.getBoundingClientRect(), f = clamp((e.clientX - r.left) / r.width, 0, 1);
  const bar = card.querySelector('.pk-scrub'); bar.style.left = `${f * 100}%`; bar.style.opacity = 1;
  const h = PK.hv; if (!h || h.card !== card) return;
  if (!h.scrubbed) { h.scrubbed = true; h.v.pause(); }
  h.want = f; pkSeekNext();
}
function pkSeekNext() { const h = PK.hv; if (!h || h.busy || h.want == null || !(h.v.duration > 0)) return; h.busy = true; h.v.currentTime = Math.min(h.v.duration - 0.05, h.want * h.v.duration); h.want = null; }

// a closer look, with sound
function pkLbShow(i) {
  const d = pkDay(), it = d.items[i]; if (!it) return;
  pkUnhover(); PK.lb = i; PK.focus = i;
  const v = $('#pkLbV');
  if (v.dataset.k !== it.key) { v.dataset.k = it.key; v.src = it.preview_url || ''; v.playbackRate = 1; v.play().catch(() => { }); }
  $('#pkLb').classList.remove('hidden');
  const on = d.picked.has(it.key);
  $('#pkLbInfo').innerHTML = `<b>${pkTime(it.local)}</b> · ${pkDur(it.duration)} · ${esc(it.filename)}${it.used_in.length ? ` · <span class="pk-minus">used ${esc(it.used_in.map(pkVlogName).join(', '))}</span>` : ''}`;
  const b = $('#pkLbPick'); b.classList.toggle('on', on); b.innerHTML = on ? '✓ Picked <kbd>X</kbd>' : '+ Pick <kbd>X</kbd>';
  pkPaint(); pkFoot();
}
function pkLbClose() { const v = $('#pkLbV'); v.pause(); v.removeAttribute('src'); v.dataset.k = ''; v.load(); $('#pkLb').classList.add('hidden'); PK.lb = null; pkFocusInView(); }
function pkLbStep(dir) { const vis = pkVisible().map(v => v.i), j = vis.indexOf(PK.lb) + dir; if (j >= 0 && j < vis.length) pkLbShow(vis[j]); }

function pkFocusInView() { const c = $(`#pkGrid .pk-card[data-i="${PK.focus}"]`); if (c) c.scrollIntoView({ block: 'nearest' }); }
function pkMove(dx, dy) {
  const cards = $$('#pkGrid .pk-card'); if (!cards.length) return;
  const cur = cards.find(c => +c.dataset.i === PK.focus) || cards[0];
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
  PK.focus = +next.dataset.i; pkPaint(); pkFocusInView();
}

function pkKey(e) {
  const mod = isMac ? e.metaKey : e.ctrlKey, k = e.key;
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
  if (k === 'Escape') closePicker();
  else if (k === 'ArrowRight') pkMove(1, 0);
  else if (k === 'ArrowLeft') pkMove(-1, 0);
  else if (k === 'ArrowDown') pkMove(0, 1);
  else if (k === 'ArrowUp') pkMove(0, -1);
  else if (k === ' ' || k === 'x' || k === 'X') { pkToggle(PK.focus); PK.anchor = PK.focus; pkPaint(); pkFoot(); }
  else if (k === 'Enter') pkLbShow(PK.focus);
  else if (k === 'a') pkSetAll(true);
  else if (k === 'A') pkSetAll(false);
  else if (k === '[') pkLoad(pkShift(PK.date, -1));
  else if (k === ']') pkLoad(pkShift(PK.date, 1));
  else if (k >= '1' && k <= '4') { PK.filter = ['all', 'picked', 'unpicked', 'used'][+k - 1]; pkRender(); }
  else return;
  e.preventDefault();
}
window.addEventListener('keydown', e => {
  if (!PK.open) return;
  if ((e.target.tagName === 'INPUT' && e.target.type !== 'checkbox') || e.target.tagName === 'TEXTAREA') return;
  e.stopPropagation(); pkKey(e);
}, true);

function closePicker() {
  pkUnhover(); if (PK.lb != null) pkLbClose();
  PK.open = false; $('#picker') && $('#picker').classList.add('hidden'); document.body.classList.remove('pk-on');
}

async function pkApply() {
  const c = pkChanges();
  if (!c.add && !c.rm) { closePicker(); return; }
  const days = Object.entries(PK.days).map(([date, d]) => ({ date, picked: [...d.picked] }));
  const trim = $('#pkTrim').checked;
  let j;
  try { j = await api('POST', `/api/projects/${P.name}/day/apply`, { days, remove_unpicked: true, trim }); }
  catch (e) { return toast(e.message, true); }
  PK.days = {};            // the next visit starts from what the vlog then holds
  closePicker();
  watchJob(j, async done => {
    await refresh();
    const rm = (done.removed || []).length;
    if (trim && done.added.length) openTrimmer(done.added);
    else toast(`${done.added.length ? `Added ${done.added.length} clip${done.added.length > 1 ? 's' : ''} in shooting order` : 'Updated'}${rm ? ` · took ${rm} off` : ''}`);
  });
}
