/* KrisVideos editor UI — Make clips: the camera / screen recorder page, takes streamed to the server as they are made. See app.js. */
'use strict';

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
        ${field('Options', `<div class="inline"><label class="check" style="margin:0"><input type="checkbox" id="recMirror" checked> mirror</label><label class="check" style="margin:0"><input type="checkbox" id="recCover" ${portrait ? 'checked' : ''}> crop to fill</label><label class="check" style="margin:0" title="A short tone sequence through the speakers as the take starts, carrying a code of its own. A camera recording on its own (its SD card) hears it too: when you import its file later, the app knows which take it is and lines its picture up to the millisecond. Another one plays as the take ends; the clip is cut to between the two."><input type="checkbox" id="recBlip" ${recBlipOn() ? 'checked' : ''}> sync blip for a camera rolling on its own</label></div>`)}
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
  $('#recBlip').onchange = e => lsSet('kv.blip', e.target.checked ? '1' : '0');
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
  let mainStream = REC.stream, pipStream = null, body = { kind: REC.mode, at: REC.playFrom, fit: $('#recCover').checked ? 'cover' : 'contain', mime, mic: selectedMicLabel(), cam, blip: recBlipOn() };
  if (recIsScreen()) {
    if (!REC.screen) return toast('Choose a screen or window first', true);
    const src = recSources(), L = recLayoutBoxes();
    if (!src.main) return toast(src.roles.main === 'cam' ? 'No camera' : 'No screen', true);
    const audio = recAudioTrack();
    mainStream = new MediaStream([src.main, ...(audio ? [audio] : [])]);
    if (src.pip) pipStream = new MediaStream([src.pip, ...(audio ? [audio.clone()] : [])]);
    const boxObj = b => b ? { x: b[0], y: b[1], w: b[2], h: b[3] } : null;
    body = { kind: 'clip', at: REC.playFrom, fit: src.mainIsCam ? 'cover' : 'contain', mime, name: src.roles.main, box: boxObj(L.box), mic: selectedMicLabel(), cam, blip: recBlipOn(),
             pip: pipStream ? { name: src.roles.pip, mime, box: boxObj(L.pip), shape: L.shape, fit: 'cover' } : null };
  }
  try { const r = await api('POST', `/api/projects/${P.name}/record/start`, body); REC.session = r.id; REC.blip = r.blip || null; }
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
  if (REC.blip) REC.recorder.addEventListener('start', () => playBlip(REC.blip), { once: true });   // inside the take from its first samples
  REC.recorder.start(500);
  if (REC.recorder2) REC.recorder2.start(500);
  $('#recGo').classList.add('on');
  const micLabel = selectedMicLabel(), q = micQuality(micLabel);
  if (q !== 'good') { flashWarn('⚠ Not using a good mic', q === 'none' ? 'No microphone is connected' : `Recording with “${micLabel}”`); $('#recMicBadge').classList.remove('hidden'); }
  const audioTrack = REC.stream.getAudioTracks()[0];
  if (audioTrack) audioTrack.onended = () => { if (REC.recorder && REC.recorder.state === 'recording') { flashWarn('⚠ Microphone disconnected', 'Recording stopped; the take so far is saved'); stopRecording(); } };
  REC.timer = setInterval(() => { const el = $('#recTime'); if (!el) return; el.textContent = fmt((performance.now() - REC.start) / 1000); $('#recStatus').textContent = REC.failed ? `⚠ ${REC.failed} chunk(s) not saved yet` : `saved ${(REC.bytes / 1e6).toFixed(1)} MB`; }, 250);
}
// The sync blip (blip.py is the spec and reads it back): seven tones of 80 ms through the speakers the moment the take
// starts recording — a low and a high marker, the take's 16-bit code as four 4-bit tones (1000 + k·150 Hz), a check
// tone; again with the markers reversed as the take ends. The take and a camera rolling in the room both record them;
// the import cuts the camera's file to the takes and lines them up by them (pairing.find).
const recBlipOn = () => lsGet('kv.blip', '1') === '1';
const BLIP = { sym: 0.08, pre: 600, pre2: 3600, f0: 1000, df: 150 };
function blipTones(code, end) { const nib = [12, 8, 4, 0].map(s => (code >> s) & 15); return [...(end ? [BLIP.pre2, BLIP.pre] : [BLIP.pre, BLIP.pre2]), ...nib.map(k => BLIP.f0 + k * BLIP.df), BLIP.f0 + ((nib[0] ^ nib[1] ^ nib[2] ^ nib[3]) ^ 5) * BLIP.df]; }
function playBlip(code, end = false) {         // end: the markers the other way round, as the take ends
  if (!code) return;
  try {
    const c = REC.ctx || (REC.ctx = new AudioContext()); if (c.state === 'suspended') c.resume().catch(() => { });
    const t0 = c.currentTime + 0.05, g = c.createGain(); g.gain.value = 0.6; g.connect(c.destination);
    blipTones(code, end).forEach((f, i) => {
      const o = c.createOscillator(), e = c.createGain(), a = t0 + i * BLIP.sym, b = a + BLIP.sym;
      o.frequency.value = f; e.gain.setValueAtTime(0, a); e.gain.linearRampToValueAtTime(1, a + 0.005); e.gain.setValueAtTime(1, b - 0.005); e.gain.linearRampToValueAtTime(0, b);
      o.connect(e).connect(g); o.start(a); o.stop(b + 0.01);
    });
  } catch { }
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
function stopRecording() {
  if (REC.ending) return;
  if (REC.blip && REC.recorder && REC.recorder.state === 'recording') {   // the end blip first, inside the take; then stop
    REC.ending = true; playBlip(REC.blip, true); $('#recStatus') && ($('#recStatus').textContent = 'end blip…');
    setTimeout(() => { REC.ending = false; REC.blip = null; stopRecording(); }, Math.round(BLIP.sym * 7 * 1000) + 250);
    return;
  }
  clearInterval(REC.timer); if ($('#recMark')) $('#recMark').disabled = true; $('#recGo') && $('#recGo').classList.remove('on'); $('#recMicBadge') && $('#recMicBadge').classList.add('hidden'); if (REC.recorder2 && REC.recorder2.state === 'recording') REC.recorder2.stop(); if (REC.recorder && REC.recorder.state === 'recording') REC.recorder.stop(); }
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
