/* KrisVideos editor UI — Edits (undo / redo, the toolbar actions), and the inspector panel for whatever is selected. See app.js. */
'use strict';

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
  const canMerge = clips.length > 1 && clips.length === segs.length && clips.every(s => s.clip === clips[0].clip);
  const what = [segs.length ? `${segs.length} clip${segs.length > 1 ? 's' : ''}` : '', vos.length ? `${vos.length} sound${vos.length > 1 ? 's' : ''}` : '', bls.length ? `${bls.length} over the video` : ''].filter(Boolean).join(' + ');
  el.innerHTML = `<h3>${what} ${close}</h3><div class="muted" style="margin:-6px 0 12px">${fmt(dur)} together · ⇧-click a range, ⌘-click to add or take out</div>
    <div class="actions" style="flex-wrap:wrap;gap:4px 12px">${segs.length > 1 ? `<button class="link" id="mGroup" title="${allGrouped ? '⇧⌘G' : '⌘G'}">${allGrouped ? 'Ungroup' : 'Group'}</button>` : ''}${canMerge ? `<button class="link" id="mMerge" title="⌘J · the pieces of one clip become one seamless clip again (they must sit next to each other and follow on in the footage)">Merge</button>` : ''}${clips.length ? `<button class="link" id="mMute">${clips.every(s => s.mute) ? 'Unmute' : 'Mute'}</button>` : ''}${canUnlink.length ? `<button class="link" id="mUnlink" title="⌘L">Unlink sound</button>` : ''}${canLink.length ? `<button class="link" id="mLink" title="⌘L">Link sound back</button>` : ''}${clips.length ? `<button class="link" id="mOver" title="Take them off the main track and play them over the video one after another, starting at the playhead; the main track's sound carries on (B). Or drag them up onto V2.">⬆ Over the video</button>` : ''}<span class="spacer"></span><button class="link danger" id="mDelete" title="⌫">Delete all</button></div>` +
    (clips.length ? `<div class="sep"></div>` + field('Speed (every clip)', speedControl('mSpeed', clips[0].speed || 1) + (clips.some(c => speedZone(c) === 'slow') ? `<span class="speedwarn">⚠ ${clips.filter(c => speedZone(c) === 'slow').length} of these export slowly at their speed (every frame decoded). <button class="link" id="mQuick">Set them to their quick speed (${[...new Set(clips.filter(c => speedZone(c) === 'slow').map(c => fmtSpeed(c.smooth_speed)))].join(', ')})</button> — just as smooth; the vlog gets shorter.</span>` : '')) + (clips.some(s => s.media && s.media.has_audio) ? field('Voice (every clip)', `<select id="mPolish"><option value="">— leave as is —</option>${polishOptions(null)}</select>`) : '') +
      field('Lens (every clip)', `<select id="mLens"><option value="">— leave as is —</option><option value="same">Same as the first one (k1 ${((clips[0].lens_effective || {}).k1 || 0).toFixed(3)}, k2 ${((clips[0].lens_effective || {}).k2 || 0).toFixed(3)})</option><option value="camera">Each camera's own setting</option><option value="off">No correction</option></select>`) : '') +
    (segs.length ? field('Transition in (every segment)', `<select id="mTrans"><option value="">— leave as is —</option><option value="cut">cut</option><option value="fade">fade</option><option value="dip">dip</option><option value="default">default (${P.style.transition})</option></select>`) : '') +
    `<div class="sep"></div><div class="actions"><button class="link" id="mUp" title="[">← Move</button><button class="link" id="mDown" title="]">Move →</button></div>`;
  $('#inspClose').onclick = () => select(null);
  const ids = segs.map(s => s.id), cids = clips.map(s => s.id);
  if ($('#mGroup')) $('#mGroup').onclick = () => allGrouped ? ungroupSel() : groupSel();
  if ($('#mMerge')) $('#mMerge').onclick = mergeSel;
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
    `<div class="inline">${field('Fade in (s)', `<input type="number" id="stFi" step="0.1" min="0" value="${m.fade_in_auto ? '' : m.fade_in}" placeholder="auto · ${m.fade_in}" title="Empty = automatic: ${m.fade_in} s here (none where another cue ends right before this one)">`)}${field('Fade out (s)', `<input type="number" id="stFo" step="0.1" min="0" value="${m.fade_out_auto ? '' : m.fade_out}" placeholder="auto · ${m.fade_out}" title="Empty = automatic: ${m.fade_out} s here (none where another cue starts right after this one)">`)}</div>` +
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
  $('#stFi').onchange = e => patch({ fade_in: e.target.value === '' ? null : +e.target.value }); $('#stFo').onchange = e => patch({ fade_out: e.target.value === '' ? null : +e.target.value });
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
  el.innerHTML = `<h3>Background loop ${close}</h3><p class="muted" style="margin:-6px 0 12px">One song looping under the whole vlog. For music you can split, fade and move with the clips, use <b>+ Add ▸ Other music here…</b> instead (or turn this one into that below).</p>` +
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
