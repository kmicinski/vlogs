/* KrisVideos editor UI — The + Add menu: music over the clips and the music sheet, the clip library, files dropped on the window. See app.js. */
'use strict';

// ================================================================== add menu / library
// One menu for everything that goes *into* the vlog, music included (its items are the last group: Kris looks
// for "Continue the intro song here" in this menu). Recording has its own homes (● Voiceover, Make clips);
// nothing is offered in two places.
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
  '-',
  ...musicItems(),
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
async function addMusic(file, cont = false, extra = {}) {
  const tgt = musicTarget(); if (!tgt && !extra.whole) return toast('Select a clip or mark a range first');
  await guard(async () => {
    const body = { file, continue: !!cont, ...(extra.whole ? { whole: true } : tgt.body), ...extra };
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
    <div class="inline">${field('Fade in (s)', '<input type="number" id="ms_fi" step="0.1" min="0" value="" placeholder="auto" title="Empty = automatic (none where it meets another cue)">')}${field('Fade out (s)', '<input type="number" id="ms_fo" step="0.1" min="0" value="" placeholder="auto" title="Empty = automatic (none where it meets another cue)">')}${field('Volume', '<input type="number" id="ms_vol" step="0.05" min="0" max="1.5" value="0.7">')}</div>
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
    const where = $('#ms_where').value, body = { volume: +$('#ms_vol').value, loop: $('#ms_loop').checked, credit: $('#ms_credit').value };
    if ($('#ms_fi').value !== '') body.fade_in = +$('#ms_fi').value; if ($('#ms_fo').value !== '') body.fade_out = +$('#ms_fo').value;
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
