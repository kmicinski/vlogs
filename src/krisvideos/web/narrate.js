/* The voice recorder: the one way to record narration. N (or the header's Voiceover button, or Add ▸ Record
   voiceover…, or ?record=voiceover) docks a strip (#voBar) between the player and the timeline. The editor
   stays as it is: the timeline, the marks, the selection and every edit keep working while the strip is open.
   Where the take goes is spelled out in the strip (nrTargets): the marked part (I / O), else the selected clips
   or narration (first to last), else from the playhead; a take over a stretch stops by itself at its end.
   N (or the red button) records: the timeline plays live from the take's start while the mic is recorded;
   Space / N / Esc end the take, ⇧N starts it over (or, after it, redoes it: the old take is thrown away),
   L listens to it, M drops a marker on the clip playing, ⌘Z undoes it (the editor's undo: a take is one step),
   Esc closes the strip at once. ⋯ holds the count-in / note switches and what comes after narrating (next clip
   without narration, slow the timelapses that end before the words, captions).
   Only while a take is counted in or recorded do the keys and the timeline belong to it (body.vo-rec).
   Takes stream through the crash-safe recorder endpoints (record/start {kind: voiceover, punch: true, until?,
   replaces?} → record/{id}/chunk → record/{id}/finish). `punch` makes the server replace the narration already
   under the take (edits.punch_in: older narration layers are trimmed / split / removed in the same commit; a
   clip's unlinked sound is never touched), so narration never lies over narration. Finishes are serialized, so
   a take that is still being saved never races the next one. Uses app.js globals: P, T, playing, seek, play,
   stop, setProject, api, LIVE (player hooks), MK / markRange, selSegs / selVos, tToX, micQuality, trustMic,
   pickMime, popover, flashWarn. */
'use strict';

const NR = {
  open: false, stream: null, ctx: null, meter: null, raf: 0, state: 'idle',  // idle | count | starting | rec | listen
  take: null, last: null, n: 0, finishQ: Promise.resolve(), saving: 0, pendingP: null, countTimer: 0, countResolve: null,
  listenEnd: null, pick: null, pickSig: '', key: '', proj: '',
  cam: null, scene: 'footage', camOpening: null,       // scenes: the camera's stream and what the vlog shows while he talks
};
const NR_COUNT_BEAT = 0.7;      // seconds per count-in beat
const NR_MIN_TAKE = 0.6;        // seconds: anything shorter is a slip of the finger
const NR_TAIL = 0.25;           // seconds the mic runs on past the end of a marked stretch (the server trims it off)

const nrBusy = () => NR.state === 'count' || NR.state === 'starting' || NR.state === 'rec';
const nrSegs = () => (P ? P.timeline.filter(s => s.placed) : []);
const nrVoices = () => (P ? (P.voiceovers || []).filter(v => v.kind !== 'clip' && v.duration > 0) : []);
// how much of [a, b] is already narrated (the union of the narration layers), in seconds
function nrCovered(a, b) {
  const iv = nrVoices().map(v => [Math.max(a, v.at), Math.min(b, v.at + v.duration)]).filter(([x, y]) => y > x).sort((p, q) => p[0] - q[0]);
  let sum = 0, end = -Infinity;
  for (const [x, y] of iv) { if (y <= end) continue; sum += y - Math.max(x, end); end = y; }
  return sum;
}

// ------------------------------------------------------------------ where the take goes
// Every place a take could go right now, most deliberate first: the marked part, the selection, the playhead.
function nrTargets() {
  const out = [], r = markRange();
  if (r) out.push({ key: 'mark', a: r[0], b: r[1], label: 'Marked part' });
  const segs = selSegs().filter(s => s.placed), vos = selVos().filter(v => v.kind !== 'clip' && v.duration > 0);
  if (segs.length) out.push({ key: 'sel', meant: segs.length > 1, a: segs[0].placed.start, b: segs[segs.length - 1].placed.end, label: segs.length > 1 ? `${segs.length} selected clips` : segs[0].kind === 'title' ? 'Selected card' : 'Selected clip' });
  else if (vos.length) out.push({ key: 'sel', meant: true, a: Math.min(...vos.map(v => v.at)), b: Math.max(...vos.map(v => v.at + v.duration)), label: vos.length > 1 ? `${vos.length} selected takes` : 'Selected narration' });
  out.push({ key: 'head', a: T, b: null, label: 'From the playhead' });
  for (const t of out) if (t.b != null) t.b = Math.min(t.b, total());
  return out;
}
// The one in force: what Kris clicked in the strip (until the marks / selection change), else the marked part,
// else a selection he clearly made for this (several clips, or a narration take to redo), else the playhead.
// One selected clip is just where he last clicked — every click selects — so it does not move the take off
// the playhead unless he chose "Selected clip" in the strip before (the choice sticks, `kv.narrTarget`).
function nrTarget(list = nrTargets()) {
  const sig = list.map(t => t.key + (t.b == null ? '' : `:${t.a.toFixed(2)}-${t.b.toFixed(2)}`)).join('|');
  if (sig !== NR.pickSig) { NR.pickSig = sig; NR.pick = null; }
  const by = k => list.find(t => t.key === k);
  const pref = lsGet('kv.narrTarget', ''), sel = by('sel');
  return by(NR.pick) || by('mark') || (sel && (pref === 'sel' || (pref === '' && sel.meant)) ? sel : null) || by('head');
}
function nrPick(key) {
  NR.pick = key;
  if (key !== 'mark') lsSet('kv.narrTarget', key);     // playhead vs selection is a habit; a marked part always wins by default
  nrPaint(true);
}

// ------------------------------------------------------------------ open / close
async function openNarrate() {
  if (!P) return;
  if (NR.open) return;
  if (isRecording()) return toast('Stop the recording first');
  if (!navigator.mediaDevices) return toast('Recording needs a secure page: open https://videos.kmicinski.com (or localhost)', true);
  if (typeof closePicker === 'function' && typeof PK !== 'undefined' && PK.open) closePicker();
  if ($('#recBox')) closeRecorder(); else if (sheetOpen()) closeSheet();
  if (NR.proj !== P.name) NR.last = null;    // the last take stays redoable across a close / reopen in the same vlog
  NR.open = true; NR.proj = P.name; NR.state = 'idle'; NR.key = ''; NR.pick = null; NR.pickSig = '';
  LIVE.forceLive = true;                     // takes are recorded against the live timeline (a rendered preview has the old narration baked in)
  $('#voBar').classList.remove('hidden'); $('#narrateBtn').classList.add('on');
  VP.projectChanged();
  if (T < 0.05) {                            // nowhere yet: the first clip after the intro cards (no clips: the end, where the vlog goes on)
    const first = nrSegs().find(s => s.kind === 'clip');
    seek(first ? first.placed.start : total(), true);
  }
  requestAnimationFrame(() => VP.fitCanvas());
  NR.scene = 'footage'; nrPaintScenes();
  nrPaint(true);
  cancelAnimationFrame(NR.raf); NR.raf = requestAnimationFrame(nrTick);
  await nrOpenMic();
  if (NR.open && lsGet('kv.narrCam', '0') === '1') nrOpenCam().then(nrPaintScenes);     // he uses scenes: have the camera ready
}
// Leaving is instant. A take in progress ends here and is kept (it finishes saving in the background).
function closeNarrate() {
  if (!NR.open) return;
  if (NR.state === 'rec') nrStop(); else if (NR.state === 'count' || NR.state === 'starting') nrCancel();
  nrStopListen();
  NR.open = false;
  cancelAnimationFrame(NR.raf); nrCloseMic(); nrCloseCam(); NR.scene = 'footage';
  LIVE.forceLive = false;
  $('#voBar').classList.add('hidden'); $('#narrateBtn').classList.remove('on');
  $('#voSpan').classList.add('hidden'); $('#voLive').classList.add('hidden');
  if (P) { VP.projectChanged(); requestAnimationFrame(() => VP.fitCanvas()); }
}
function nrWire() {
  $('#narrateBtn').onclick = e => { e.currentTarget.blur(); NR.open ? closeNarrate() : openNarrate(); };
  $('#voClose').onclick = closeNarrate;
  $('#voGo').onclick = e => { e.currentTarget.blur(); nrBusy() ? nrEnd() : nrRecord(); };
  $('#voRedo').onclick = e => { e.currentTarget.blur(); nrRedo(); };
  $('#voListen').onclick = e => { e.currentTarget.blur(); nrListen(); };
  $('#voMore').onclick = e => { e.currentTarget.blur(); nrMore(); };
  $('#voMic').onchange = e => { lsSet('kv.mic', e.target.value); e.target.blur(); nrOpenMic(); };
  $('#voLast').onclick = () => { if (NR.last && !nrBusy()) { nrStopListen(); seek(NR.last.at, true); } };
  $('#voScenes').onclick = e => { const b = e.target.closest('[data-sc]'); if (b) { b.blur(); nrScene(b.dataset.sc); } };
}

// ------------------------------------------------------------------ scenes: what the vlog shows while he talks
// Footage (the timeline as it is: the status quo), Me (the camera fills the picture), Me in the corner (the
// camera in a frame over the footage). Switch any time with the buttons or 1 / 2 / 3, also in the middle of a
// take: the camera is recorded along with the voice, every switch is logged (record/{id}/scene), and when the
// take is saved each stretch that showed him becomes a video over the video (V2) in step with his words.
const NR_SCENES = [['footage', 'Footage', 'The vlog as it is: your voice over the clips'], ['me', 'Me', 'Cut to the camera: you fill the picture while you talk'], ['corner', 'Me in the corner', 'The camera in a frame over the footage']];
async function nrOpenCam() {
  if (NR.cam) return NR.cam;
  if (NR.camOpening) return NR.camOpening;
  const want = lsGet('kv.cam', '');
  const video = { deviceId: want ? { exact: want } : undefined, width: { ideal: 1920 }, height: { ideal: 1080 }, frameRate: { ideal: 30 } };
  NR.camOpening = (async () => {
    let st = null;
    try { st = await navigator.mediaDevices.getUserMedia({ video }); }
    catch (e) { try { st = await navigator.mediaDevices.getUserMedia({ video: true }); } catch (e2) { toast('Camera: ' + e2.message, true); } }
    NR.camOpening = null;
    if (st && !NR.open) { st.getTracks().forEach(t => t.stop()); return null; }
    NR.cam = st;
    if (st) {
      lsSet('kv.narrCam', '1');
      const v = $('#voCam'); v.srcObject = st; v.play().catch(() => { });
      st.getVideoTracks()[0].onended = () => { nrCloseCam(); if (NR.scene !== 'footage') nrScene('footage'); flashWarn('⚠ Camera disconnected', 'Back to the footage'); };
    }
    return st;
  })();
  return NR.camOpening;
}
function nrCloseCam() {
  if (NR.cam) { NR.cam.getTracks().forEach(t => t.stop()); NR.cam = null; }
  const v = $('#voCam'); if (v) { v.srcObject = null; v.classList.add('hidden'); }
}
const nrCamLabel = () => { const t = NR.cam && NR.cam.getVideoTracks()[0]; return (t && t.label) || ''; };
async function nrScene(sc) {
  if (!NR.open || NR.state === 'listen') return;
  if (sc !== 'footage' && !NR.cam) { await nrOpenCam(); if (!NR.cam || !NR.open) return nrPaintScenes(); }
  if (nrAtEnd()) {                                       // past the end the camera is the picture: 2 turns it on, nothing else to choose
    if (NR.state === 'rec' && NR.take && NR.take.wall) nrCamRecord(NR.take);
    nrPaintScenes(); return nrPaint(true);
  }
  if (sc === NR.scene) return nrPaintScenes();
  NR.scene = sc;
  const take = NR.take;
  if (NR.state === 'rec' && take && take.wall) {
    nrCamRecord(take);                                   // (the camera may only just have been opened)
    const t = +((performance.now() - take.wall) / 1000).toFixed(3);
    take.scenes.push([t, sc]); if (sc !== 'footage') take.shown = true;
    take.queue = take.queue.then(() => api('POST', `/api/projects/${take.proj}/record/${take.session}/scene`, { t, scene: sc }).catch(() => { }));
  }
  nrPaintScenes();
}
// Past the end of the vlog there is no footage: what he says there makes the vlog longer, and the picture is
// his camera (black without one), whatever the scene. True once a take has run past the end, and before one
// while the playhead waits at the end.
const nrAtEnd = () => NR.open && !!P && NR.state !== 'listen' && (NR.take ? !!NR.take.past : T >= total() - 0.3 && nrTarget().b == null);
function nrPaintScenes() {
  const host = $('#voScenes'); if (!host) return;
  const end = nrAtEnd(), on = end ? (NR.cam ? 'me' : '') : NR.scene;
  host.innerHTML = NR_SCENES.map(([k, label, tip], i) => `<button data-sc="${k}" class="${on === k ? 'on' : ''}" ${end && k !== 'me' ? 'disabled' : ''} title="${end && k !== 'me' ? 'Past the end of the vlog there is no footage' : tip} (${i + 1})"><kbd>${i + 1}</kbd>${label}</button>`).join('');
  const v = $('#voCam'), show = NR.open && NR.state !== 'listen' && (end || (!!NR.cam && NR.scene !== 'footage'));
  v.classList.toggle('hidden', !show); v.classList.toggle('corner', !end && NR.scene === 'corner');
}
// the camera's own recorder for a take: picture + the same microphone (the server lines the two files up by their sound)
function nrCamRecord(take) {
  if (take.camRec || !NR.cam || !NR.stream || take.cancelled) return;
  let rec;
  try { rec = new MediaRecorder(new MediaStream([...NR.cam.getVideoTracks(), ...NR.stream.getAudioTracks()]), { mimeType: take.camMime || undefined, videoBitsPerSecond: 12_000_000, audioBitsPerSecond: 192_000 }); }
  catch (e) { console.warn('camera recorder', e); return; }
  take.camRec = rec; take.cseq = 0;
  take.camDone = new Promise(res => { rec.onstop = res; });
  take.camUp = new Promise(res => { rec.onstart = () => { take.camWall = performance.now(); nrCamSync(take); res(); }; });
  rec.ondataavailable = e => { if (!e.data.size || take.cancelled) return; const seq = take.cseq++; take.queue = take.queue.then(() => nrChunk(take, seq, e.data, 0, 'pip')); };
  rec.start(500);
}
// how long after the microphone's recorder the camera's started (negative: before it), once both run
function nrCamSync(take) {
  if (take.synced || !take.wall || !take.camWall) return;
  take.synced = true;
  const d = +((take.camWall - take.wall) / 1000).toFixed(3);
  take.queue = take.queue.then(() => api('POST', `/api/projects/${take.proj}/record/${take.session}/sync`, { offset: d }).catch(() => { }));
}

// ------------------------------------------------------------------ microphone + meter
async function nrOpenMic() {
  nrCloseMic();
  const saved = lsGet('kv.mic', '');
  const want = $('#voMic').value || saved;
  const audio = { deviceId: want ? { exact: want } : undefined, echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 2 };
  try { NR.stream = await navigator.mediaDevices.getUserMedia({ audio }); }
  catch (e) {
    try { NR.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } }); }
    catch (e2) { NR.stream = null; nrHints(); return toast('Microphone: ' + e2.message, true); }
  }
  if (!NR.open) { nrCloseMic(); return; }
  await nrDevices();
  if (!NR.stream) return;
  const tr = NR.stream.getAudioTracks()[0];
  tr.onended = () => { if (NR.state === 'rec') { flashWarn('⚠ Microphone disconnected', 'The take so far is saved'); nrStop(); } };
  try {
    NR.ctx = NR.ctx || new AudioContext(); if (NR.ctx.state === 'suspended') NR.ctx.resume().catch(() => { });
    const src = NR.ctx.createMediaStreamSource(NR.stream);
    const ch = (tr.getSettings && tr.getSettings().channelCount) || 1;
    const split = NR.ctx.createChannelSplitter(2); src.connect(split);
    const mk = i => { const a = NR.ctx.createAnalyser(); a.fftSize = 2048; split.connect(a, i); return a; };
    NR.meter = { src, split, an: ch >= 2 ? [mk(0), mk(1)] : [mk(0)], buf: new Float32Array(2048), peak: [-90, -90], hold: [0, 0], clipAt: 0, hist: [], stereo: ch >= 2 };
    $('#voMeterR').classList.toggle('hidden', ch < 2);
    $('#voMeter .vo-mrow span').textContent = ch < 2 ? '' : 'L';
  } catch (e) { console.warn('meter', e); NR.meter = null; }
  nrHints();
}
function nrCloseMic() {
  if (NR.meter) { try { NR.meter.src.disconnect(); } catch { } NR.meter = null; }
  if (NR.stream) { NR.stream.getTracks().forEach(t => t.stop()); NR.stream = null; }
}
async function nrDevices() {
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'audioinput' && d.deviceId !== 'default' && d.deviceId !== 'communications');
  const sel = $('#voMic');
  const cur = NR.stream && NR.stream.getAudioTracks()[0];
  const curId = cur && cur.getSettings ? cur.getSettings().deviceId : '';
  sel.innerHTML = devs.map(d => `<option value="${d.deviceId}">${esc(d.label || 'Microphone')}${micQuality(d.label) === 'good' ? ' ✓' : ''}</option>`).join('') || '<option value="">no microphone</option>';
  const saved = lsGet('kv.mic', '');
  const good = devs.filter(d => micQuality(d.label) === 'good');
  // the remembered choice (shared with the camera recorder), else a good mic, else what the browser opened
  const pick = devs.find(d => d.deviceId === saved) || good[0] || devs.find(d => d.deviceId === curId) || devs.find(d => micQuality(d.label) !== 'bad') || devs[0];
  if (pick) sel.value = pick.deviceId;
  if (pick && curId && pick.deviceId !== curId && !nrDevices._switched) { nrDevices._switched = true; return nrOpenMic(); }
  nrDevices._switched = false;
}
if (navigator.mediaDevices) navigator.mediaDevices.addEventListener('devicechange', () => { if (NR.open && NR.state === 'idle') nrDevices().catch(() => { }); });
const nrMicLabel = () => { const t = NR.stream && NR.stream.getAudioTracks()[0]; return (t && t.label) || ''; };
const nrDb = x => 20 * Math.log10(Math.max(1e-6, x));
const nrPct = db => clamp((db + 54) / 54 * 100, 0, 100);   // -54 dB … 0 dB across the bar
function nrMeterTick() {
  const M = NR.meter; if (!M) return;
  const now = performance.now(), row = [], bars = $$('#voMeter .vo-lvl');
  M.an.forEach((a, i) => {
    a.getFloatTimeDomainData(M.buf);
    let pk = 0, s = 0; for (const x of M.buf) { const ax = Math.abs(x); if (ax > pk) pk = ax; s += x * x; }
    const rms = nrDb(Math.sqrt(s / M.buf.length)), pdb = nrDb(pk);
    if (pk >= 0.985) M.clipAt = now;
    if (pdb > M.peak[i] || now - M.hold[i] > 1200) { M.peak[i] = pdb; M.hold[i] = now; }
    const bar = bars[i];
    if (bar) { $('.cov', bar).style.width = `${100 - nrPct(pdb * 0.5 + rms * 0.5)}%`; $('.pk', bar).style.left = `${nrPct(M.peak[i])}%`; }
    row.push(rms);
  });
  M.hist.push([now, ...row]); while (M.hist.length && now - M.hist[0][0] > 5000) M.hist.shift();
  $('#voClip').classList.toggle('on', now - M.clipAt < 1500);
  if (!nrMeterTick._h || now - nrMeterTick._h > 500) { nrMeterTick._h = now; nrHints(); }
}
// what to tell Kris about his sound: the mic itself (micQuality), clipping, too quiet, one side only
function nrHints() {
  const el = $('#voHints');
  const out = [], M = NR.meter, now = performance.now();
  const label = nrMicLabel(), q = micQuality(label);
  const trust = t => `<button class="vo-link" data-trust>${t}</button>`;
  if (!NR.stream) out.push(['bad', '<b>No microphone.</b> Plug in your DJI Mic Mini, Yeti or audio interface.']);
  if (M && M.hist.length > 30) {
    const loud = M.hist.map(h => Math.max(...h.slice(1)));
    const top = Math.max(...loud);
    if (now - M.clipAt < 2500) out.push(['bad', '<b>Clipping.</b> Back off the mic a little or turn its gain down.']);
    else if (top < -62) out.push(['soft', 'No sound from the mic. Is it muted or switched off?']);
    else if (top < -36) out.push(['warn', '<b>Very quiet.</b> Move closer to the mic or raise its gain.']);
    if (M.stereo && top > -50) {
      const talk = M.hist.filter(h => Math.max(h[1], h[2]) > top - 12);
      const d = talk.reduce((a, h) => a + (h[1] - h[2]), 0) / Math.max(1, talk.length);
      if (Math.abs(d) > 18) out.push(['soft', `The mic only feeds the <b>${d > 0 ? 'left' : 'right'}</b> side. That's fine: it is sent to both ears in the mix.`]);
    }
  }
  // the level first (it matters now), then the mic itself; each on one line, its button always in reach
  if (NR.stream && q === 'bad') out.push(['warn', `<b>Not a good mic:</b> “${esc(label)}” is a webcam or computer mic.`, trust("It's fine")]);
  else if (NR.stream && q === 'unknown') out.push(['soft', `“${esc(label)}” — is this a good mic?`, trust('Yes')]);
  const html = out.map(([k, h, btn]) => `<span class="vo-hint ${k}"><span>${h}</span>${btn || ''}</span>`).join('');
  if (el._html !== html) { el._html = html; el.innerHTML = html; const b = $('[data-trust]', el); if (b) b.onclick = () => { trustMic(label); nrDevices(); el._html = ''; nrHints(); }; }
}

// ------------------------------------------------------------------ takes
const nrCountIn = () => lsGet('kv.narrCount', '1') === '1';
function nrBeep() {
  try {
    const c = NR.ctx || (NR.ctx = new AudioContext()), o = c.createOscillator(), g = c.createGain();
    o.frequency.value = 880; g.gain.setValueAtTime(0.0001, c.currentTime); g.gain.exponentialRampToValueAtTime(0.18, c.currentTime + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, c.currentTime + 0.12);
    o.connect(g).connect(c.destination); o.start(); o.stop(c.currentTime + 0.14);
  } catch { }
}
// Record a take over `tgt` ({a, b | null}: from a, to b or until stopped). `replaces` = the file of the take
// this one redoes (the server removes it in the same commit).
async function nrRecord(tgt = null, replaces = '') {
  if (!NR.open || NR.wait || (NR.state !== 'idle' && NR.state !== 'listen')) return;
  nrStopListen();
  if (!NR.stream) { await nrOpenMic(); if (!NR.stream) return; }
  const prev = NR.last;
  if (prev && prev.past && prev.saved && !prev.settled) {      // the last take is still making the vlog longer: this one starts from the new end
    NR.wait = true; nrPaint(true);
    await prev.saved;
    NR.wait = false; nrPaint(true);
    if (!NR.open || NR.state !== 'idle') return;
  }
  tgt = tgt || nrTarget();
  const ms = t => Math.round(t * 1000) / 1000, until = tgt.b == null ? null : ms(tgt.b);
  // where the vlog ends for this take (a redo: where it ended before the take being redone made it longer)
  const endAt = tgt.end != null ? Math.min(tgt.end, total()) : total();
  const past = until == null && tgt.a >= endAt - 0.3;          // at the end of the vlog: the take makes it longer
  const from = past ? endAt : ms(tgt.a);
  if (until != null && until - from < NR_MIN_TAKE) return toast('That stretch is too short to record over');
  stop(); seek(from, true);
  const mime = pickMime('voiceover');
  const take = { proj: P.name, at: from, until, key: tgt.key, replaces, mime, seq: 0, bytes: 0, failed: 0, queue: Promise.resolve(), session: null, n: ++NR.n, cancelled: false, marks: 0, scenes: [], shown: false, camMime: pickMime('clip'), past, endAt };
  NR.take = take;
  // open the session during the count-in so the take starts the moment the count ends
  const started = api('POST', `/api/projects/${take.proj}/record/start`, { kind: 'voiceover', at: from, mime, mic: nrMicLabel(), punch: true, until, replaces, cam: nrCamLabel(), pip: { name: 'cam', mime: take.camMime, pos: lsGet('kv.recPos', 'br') } })
    .then(r => { take.session = r.id; return r.id; });
  const drop = () => started.then(id => take.queue.then(() => api('DELETE', `/api/projects/${take.proj}/recordings/${id}`))).catch(() => { });
  if (nrCountIn()) {
    NR.state = 'count'; nrPaint(true);
    await nrCount();
  }
  if (take.cancelled) return drop();
  NR.state = 'starting'; nrPaint(true);
  try { await started; } catch (e) { if (NR.take === take) { NR.take = null; NR.state = 'idle'; nrPaint(true); } return toast('Could not start a take: ' + e.message, true); }
  if (!take.cancelled && !NR.stream) nrCancel();        // the microphone went away meanwhile
  if (take.cancelled) return drop();
  if (NR.cam) {       // the camera's recorder first, so his picture is there from the take's first word
    nrCamRecord(take);
    if (take.camUp) await Promise.race([take.camUp, new Promise(r => setTimeout(r, 1500))]);
    if (take.cancelled) return drop();
  }
  const rec = new MediaRecorder(new MediaStream(NR.stream.getAudioTracks()), { mimeType: mime || undefined, audioBitsPerSecond: 192_000 });
  take.rec = rec;
  rec.ondataavailable = e => { if (!e.data.size || take.cancelled) return; const seq = take.seq++; take.queue = take.queue.then(() => nrChunk(take, seq, e.data)); };
  rec.onstop = () => { if (take.cancelled) return drop(); take.secs = (performance.now() - take.wall) / 1000; NR.finishQ = NR.finishQ.then(() => nrFinish(take)); };
  rec.onstart = () => {           // the picture starts with the first recorded sample: the layer's `at` is where it started
    if (take.cancelled) { if (rec.state === 'recording') rec.stop(); return; }
    take.wall = performance.now();
    take.scenes = [[0, NR.scene]]; take.shown = NR.scene !== 'footage';
    if (take.shown) take.queue = take.queue.then(() => api('POST', `/api/projects/${take.proj}/record/${take.session}/scene`, { t: 0, scene: NR.scene }).catch(() => { }));
    nrCamRecord(take); nrCamSync(take);
    LIVE.noVoice = LIVE.duck = true;      // the narration already there stays silent, clip sound ducks as it will in the mix
    seek(take.at, true); if (!take.past) play();          // (at the end there is nothing to play: the clock is the take's own)
    NR.state = 'rec'; nrPaintScenes(); nrPaint(true);
  };
  rec.start(500);
}
function nrCount() {
  return new Promise(resolve => {
    let n = 3; const el = $('#voCount');
    const done = ok => { el.classList.add('hidden'); NR.countResolve = null; resolve(ok); };
    const step = () => {
      if (NR.state !== 'count') return done(false);
      if (n === 0) return done(true);
      el.textContent = n; el.classList.remove('hidden', 'beat'); void el.offsetWidth; el.classList.add('beat');
      nrBeep(); n--; NR.countTimer = setTimeout(step, NR_COUNT_BEAT * 1000);
    };
    NR.countResolve = done; step();
  });
}
async function nrChunk(take, seq, blob, attempt = 0, track = 'main') {
  try { const r = await api('POST', `/api/projects/${take.proj}/record/${take.session}/chunk?seq=${seq}&track=${track}`, blob); if (track === 'main') { take.bytes = r.bytes; take.failed = 0; } }
  catch (e) { if (attempt < 5 && e.status !== 409 && !take.cancelled) { await new Promise(r => setTimeout(r, 500 * (attempt + 1))); return nrChunk(take, seq, blob, attempt + 1, track); } if (track === 'main') take.failed++; }
}
// The take ends here and is kept; the playhead stays where the words stopped. `atEnd`: it reached the end of
// its stretch — the microphone runs on a moment (the recorder's file lags the clock by a few hundredths) and
// the server cuts the layer at the stretch's end exactly (`until`).
function nrStop(atEnd = false) {
  const take = NR.take;
  if (NR.state !== 'rec' || !take) return;
  const rec = take.rec, halt = () => { if (take.camRec && take.camRec.state === 'recording') take.camRec.stop(); if (rec.state === 'recording') rec.stop(); };
  if (atEnd) setTimeout(halt, NR_TAIL * 1000); else halt();
  stop();
  if (atEnd) seek(take.until, true);
  take.end = take.past ? take.at + (performance.now() - take.wall) / 1000 : T;
  LIVE.noVoice = LIVE.duck = false;
  NR.take = null; NR.state = 'idle';
  NR.saving++; NR.last = take;
  take.saved = new Promise(res => { take.settle = res; });       // settles when the take is on the server (or failed)
  nrPaint(true);
}
// The take is thrown away: during the count-in, or to start it over.
function nrCancel() {
  const take = NR.take; if (!take || !nrBusy()) return;
  take.cancelled = true;
  clearTimeout(NR.countTimer);
  const was = NR.state; NR.take = null; NR.state = 'idle';
  if (NR.countResolve) NR.countResolve(false);
  if (take.camRec && take.camRec.state === 'recording') take.camRec.stop();
  if (take.rec && take.rec.state === 'recording') take.rec.stop();
  if (was === 'rec') { stop(); LIVE.noVoice = LIVE.duck = false; seek(take.at, true); }
  nrPaint(true);
}
const nrEnd = () => (NR.state === 'rec' ? nrStop() : nrCancel());     // Space / N / Esc / the button during a take
async function nrFinish(take) {
  try {
    if (take.camDone) await Promise.race([take.camDone, new Promise(r => setTimeout(r, 3000))]);     // the camera's last chunk is in the queue
    await take.queue;
    if (take.secs < NR_MIN_TAKE || take.bytes < 1000) {
      await api('DELETE', `/api/projects/${take.proj}/recordings/${take.session}`).catch(() => { });
      if (NR.last === take) NR.last = null;
      toast('Too short, discarded');
      return;
    }
    const r = await api('POST', `/api/projects/${take.proj}/record/${take.session}/finish`);
    take.id = r.id; take.file = r.take || r.added; take.punched = r.punched; take.grew = r.grew || 0;
    const lay = (r.project.voiceovers || []).find(v => v.id === r.id);
    if (r.span) { take.at = r.span[0]; take.dur = r.span[1] - r.span[0]; } else take.dur = lay ? lay.duration : take.secs;
    const rep = (r.punched && r.punched.seconds > 0.05 ? ` · replaced ${fmt(r.punched.seconds)} of earlier narration` : '') + (r.cuts ? ` · ${r.cuts} cut${r.cuts > 1 ? 's' : ''} to you` : '') + (take.grew ? ` · the vlog is ${fmt(take.grew)} longer` : '');
    take.cuts = r.cuts || 0;
    if (!NR.open) toast(`${take.replaces ? 'Take redone' : 'Take saved'} · ${fmt(take.dur)} at ${fmt(take.at)}${rep}`);   // open: the strip says it (#voLast)
    nrApply(r.project);
    if (take.grew && NR.open && !nrBusy() && P && P.name === take.proj) seek(take.at + take.dur, true);   // the playhead waits at the new end
  } catch (e) {
    take.failed = true;
    toast(`The take could not be saved: ${e.message}. It is kept on disk: use Recover`, true);
    if (typeof checkRecoverable === 'function') checkRecoverable();
  } finally { NR.saving = Math.max(0, NR.saving - 1); take.settled = true; take.settle(); nrPaint(true); }
}
// a new project from the server: applied at once unless a take is in progress (that would make the player stutter)
function nrApply(p) {
  if (!P || p.name !== P.name) return;
  if (nrBusy()) { NR.pendingP = p; return; }
  NR.pendingP = null;
  const t = T; setProject(p); T = t; seek(t, true);
  nrPaint(true);
}
// a render finishing while the recorder is open (e.g. the first pass's preview): never move the playhead under a take
function nrJobDone(kind) {
  if (!NR.open) return false;
  api('GET', `/api/projects/${P.name}`).then(nrApply).catch(() => { });
  toast(kind === 'preview' ? 'Preview rendered: close the recorder to watch it' : 'Export complete');
  return true;
}
// ⇧N. While a take records: start it over (this one is thrown away). After it: redo it — the same stretch is
// recorded again and the old take goes (one undo step brings it back).
async function nrRedo() {
  if (!NR.open) return;
  if (nrBusy()) {
    const k = NR.take; if (!k) return;
    nrCancel();
    return nrRecord({ key: k.key, a: k.at, b: k.until, end: k.endAt }, k.replaces);
  }
  const k = NR.last; if (!k) return toast('No take to redo yet: N records one');
  nrStopListen();
  await k.saved;                                       // its file name comes with the save
  if (NR.last !== k || k.failed || nrBusy()) return;
  const alive = nrAlive(k);
  nrRecord({ key: k.key, a: k.at, b: k.until, end: alive && k.grew ? k.at + k.dur - k.grew : null }, alive ? k.file : '');
}
// what a take made is still in the vlog: its narration, or the stretch it added to the end
const nrAlive = k => !!(k && k.file && P && ((P.voiceovers || []).some(v => v.file === k.file) || (P.videos || []).some(b => b.take === k.file) || P.timeline.some(s => s.take === k.file)));
// L: listen back to the last take (its stretch of the vlog, with the narration)
async function nrListen() {
  if (NR.state === 'listen') return nrStopListen();
  if (NR.state !== 'idle') return;
  const k = NR.last; if (!k) return toast('No take to listen to yet');
  await k.saved;
  if (NR.state !== 'idle' || NR.last !== k || !k.id) return;
  NR.listenEnd = Math.min(total(), k.at + (k.dur || 0)); NR.state = 'listen';
  seek(k.at, true); play(); nrPaint(true);
}
function nrStopListen() { if (NR.state !== 'listen') return; NR.state = 'idle'; NR.listenEnd = null; stop(); nrPaint(true); }
// M during a take: a marker on the clip that is playing (where a picture should go later)
function nrMarker() {
  const k = NR.take; if (NR.state !== 'rec' || !k || !k.session) return;
  k.marks++;
  api('POST', `/api/projects/${k.proj}/record/${k.session}/marker`, { t: (performance.now() - k.wall) / 1000 }).catch(() => { });
  nrPaint(true);
}

// ------------------------------------------------------------------ painting
function nrTick() {
  if (!NR.open) return;
  if (!P || P.name !== NR.proj) return closeNarrate();          // another vlog was opened
  if (NR.state === 'rec' && NR.take.until != null && T >= NR.take.until - 0.005) nrStop(true);      // the end of its stretch
  else if (NR.state === 'rec' && !playing && !NR.take.past) {
    if (NR.take.until == null && T >= total() - 0.05) nrPast(NR.take);      // the end of the vlog: he talks on, the vlog gets longer
    else nrStop();
  } else if (NR.state === 'rec' && playing && !NR.take.past && NR.take.until == null && T >= NR.take.endAt - 0.01) nrPast(NR.take);   // (a redo: the old take's end)
  if (NR.state === 'listen' && (!playing || T >= NR.listenEnd - 0.02)) nrStopListen();
  if (NR.pendingP && !nrBusy()) nrApply(NR.pendingP);
  nrMeterTick();
  nrPaint(false);
  NR.raf = requestAnimationFrame(nrTick);
}
function nrPast(take) { take.past = true; stop(); nrPaintScenes(); nrPaint(true); }
const nrSpan = t => `${fmt(t.a)} → ${fmt(t.b)}`;
function nrPaint(force) {
  if (!NR.open || !P) return;
  const list = nrTargets(), tgt = nrTarget(list), busy = nrBusy(), take = NR.take, L = locate(T);
  const end = nrAtEnd();
  const key = [NR.state, NR.saving, NR.wait, end, !!NR.cam, NR.pickSig, tgt.key, NR.state === 'idle' && tgt.b == null ? Math.round(T * 10) : '', P.yaml && P.yaml.length, nrVoices().length,
    L && L.seg.id, NR.last && [NR.last.id, NR.last.failed, NR.last.dur].join(), take && take.marks, lsGet('kv.narrNote', '1')].join('|');
  if (force || key !== NR.key) {
    NR.key = key;
    document.body.classList.toggle('vo-rec', busy);
    $('#voBar').dataset.state = NR.state;
    if (end !== NR.wasEnd) { NR.wasEnd = end; nrPaintScenes(); }
    const pic = NR.cam ? 'the picture is you' : 'voice only, on black · <kbd>2</kbd> shows you';
    // what is going on
    const st = $('#voState'), sub = $('#voSub');
    if (NR.state === 'rec') {
      st.innerHTML = `REC <span id="voClock">0:00.0</span>`;
      sub.innerHTML = (take.until != null ? `stops by itself at <b>${fmt(take.until)}</b>` : (take.past ? `past the end: the vlog gets longer · ${pic} · ` : '') + '<kbd>Space</kbd> stops') + ` · <kbd>⇧N</kbd> starts over${take.marks ? ` · ◆ ${take.marks}` : ''}`;
    } else if (NR.state === 'count' || NR.state === 'starting') {
      st.textContent = 'Get ready…'; sub.innerHTML = `from <b>${fmt(take.at)}</b> · <kbd>Space</kbd> cancels`;
    } else if (NR.state === 'listen') { st.textContent = 'Listening'; sub.textContent = 'any key stops'; }
    else {
      st.textContent = NR.wait ? 'Saving…' : 'Record';
      const over = tgt.b != null ? nrCovered(tgt.a, tgt.b) : 0;
      const on = tgt.b == null && nrVoices().some(v => T >= v.at - 1e-3 && T < v.at + v.duration - 0.05);
      sub.innerHTML = (tgt.b != null ? `from <b>${fmt(tgt.a)}</b>, stops by itself at <b>${fmt(tgt.b)}</b>${over > 0.05 ? ` · replaces ${fmt(over)} of narration` : ''}`
        : end ? `from the end of the vlog: it gets longer as you talk · ${pic}`
        : `from <b>${fmt(T)}</b> until you stop${on ? ' · replaces the narration here as you go' : ''}`) + (NR.saving ? ' · <i>saving…</i>' : '');
    }
    $('#voGo').title = busy ? 'End the take (Space)' : 'Record (N)';
    // where the take goes: one chip per possibility, the one in force lit (rebuilt only when they change: a
    // rebuild under the mouse would eat the click)
    const tg = $('#voTargets'), tk = `${NR.pickSig}|${tgt.key}|${busy}`;
    if (tg._k !== tk) {
      tg._k = tk;
      tg.innerHTML = list.map(t => `<button class="vo-tgt${t.key === tgt.key ? ' on' : ''}" data-k="${t.key}" ${busy ? 'disabled' : ''} title="${t.b != null ? `Record over ${nrSpan(t)} and stop at its end` : 'Record from the playhead until you stop'}">${esc(t.label)}${t.b != null ? `<small>${nrSpan(t)}</small>` : ''}</button>`).join('');
      $$('[data-k]', tg).forEach(b => b.onclick = () => { b.blur(); nrPick(b.dataset.k); });
    }
    // the last take
    const k = NR.last, lt = $('#voLast');
    const gone = k && k.file && !nrAlive(k);
    lt.innerHTML = !k ? '' : `Take ${k.n} · ${fmt(k.at)} – ${fmt(k.id ? k.at + (k.dur || 0) : k.end || k.at)} ` + (k.failed ? '<em class="bad">not saved · Recover</em>' : !k.id ? '<em>saving…</em>'
      : gone ? '<em>undone</em>' : k.grew ? `<em class="ok">✓ the vlog is ${fmt(k.grew)} longer</em>` : k.punched && k.punched.seconds > 0.05 ? `<em class="ok">✓ replaced ${fmt(k.punched.seconds)}</em>` : '<em class="ok">✓</em>');
    lt.classList.toggle('hidden', !k);
    $('#voRedo').disabled = busy ? NR.state !== 'rec' : !k || !!k.failed;
    $('#voRedo').textContent = busy ? '↺ Start over' : '↺ Redo';
    $('#voRedo').title = busy ? 'Throw this take away and start it again (⇧N)' : 'Record the last take again; the old one goes (⇧N)';
    $('#voListen').disabled = busy || !k || !k.id;
    $('#voListen').textContent = NR.state === 'listen' ? '■ Stop' : '▶ Listen';
    $('#voMore').disabled = $('#voMic').disabled = busy;
    // the teleprompter: the note of the clip under the playhead (small; ⋯ turns it off)
    const s = L && L.seg, note = lsGet('kv.narrNote', '1') === '1' && s ? (s.note || '') : '', ne = $('#voNote');
    ne.textContent = note; ne.title = note; ne.classList.toggle('hidden', !note);
  }
  // the moving parts: the clock, the stretch on the timeline
  if (NR.state === 'rec' && take && take.wall) { const c = $('#voClock'); if (c) c.textContent = fmt((performance.now() - take.wall) / 1000); }
  const span = $('#voSpan'), live = $('#voLive'), cur = take || (NR.state === 'idle' && tgt.b != null ? { at: tgt.a, until: tgt.b } : null);
  const put = (el, a, b) => { const x0 = tToX(a), css = `${x0}px|${Math.max(2, tToX(b) - x0)}px`; if (el._css !== css) { el._css = css; el.style.left = `${x0}px`; el.style.width = `${Math.max(2, tToX(b) - x0)}px`; } el.classList.remove('hidden'); };
  if (cur && cur.until != null) put(span, cur.at, cur.until); else span.classList.add('hidden');
  if (NR.state === 'rec' && take) put(live, take.at, Math.max(take.at, T)); else live.classList.add('hidden');
}

// ------------------------------------------------------------------ ⋯ : the settings and what comes after narrating
async function nrMore() {
  let sug = [];
  try { sug = (await api('GET', `/api/projects/${P.name}/narration/fit`)).suggestions || []; } catch { }
  if (!NR.open || nrBusy()) return;
  const on = k => lsGet(k, '1') === '1';
  const flip = k => () => { lsSet(k, on(k) ? '0' : '1'); nrPaint(true); };
  const silent = nrSilent(), burned = /^narration_captions:/m.test(P.yaml || '');
  const anchor = $('#voMore');
  popover(anchor, [
    { label: 'Count in 3-2-1 before a take', k: on('kv.narrCount') ? 'on' : 'off', sel: on('kv.narrCount'), fn: flip('kv.narrCount') },
    { label: 'Show the note of the clip under the playhead', k: on('kv.narrNote') ? 'on' : 'off', sel: on('kv.narrNote'), fn: flip('kv.narrNote') },
    ...(NR.cam ? [{ label: 'Turn the camera off', k: 'scenes', fn: () => { nrCloseCam(); NR.scene = 'footage'; lsSet('kv.narrCam', '0'); nrPaintScenes(); } }] : []),
    '-',
    { label: silent.length ? 'Go to the next clip without narration' : 'Every clip has narration', k: silent.length ? `${silent.length} left` : '', disabled: !silent.length, fn: nrNextSilent },
    { label: sug.length ? `Slow ${sug.length === 1 ? 'the timelapse that ends' : `the ${sug.length} timelapses that end`} before your words do` : 'Fit pictures to the voice', k: sug.length ? '' : 'nothing runs over', disabled: !sug.length, fn: () => nrFit() },
    '-',
    { label: 'Captions file (.srt) from the narration', fn: () => nrCaptions(false) },
    { label: burned ? 'Redo the captions on the video' : 'Put captions on the video', fn: () => nrCaptions(true) },
    ...(burned ? [{ label: 'Take the captions off the video', fn: nrCaptionsOff }] : []),
  ]);
  const el = $('#popover'), r = anchor.getBoundingClientRect();        // the strip sits low on the page: open the menu upwards when it would run off
  if (r.bottom + 6 + el.offsetHeight > innerHeight - 8) el.style.top = `${Math.max(8, r.top - 6 - el.offsetHeight)}px`;
}
// clips with (nearly) no narration over them, in timeline order
const nrSilent = () => nrSegs().filter(s => s.kind === 'clip' && nrCovered(s.placed.start, s.placed.end) < 0.2 * s.placed.duration);
function nrNextSilent() {
  const list = nrSilent(); if (!list.length) return;
  const s = list.find(x => x.placed.start > T + 0.05) || list[0];
  select(s.id); seek(s.placed.start, true); nrPaint(true);
}
// a timelapse (speed > 1.5) whose narration runs past its end is slowed — never below 1× — so the words fit
const nrFit = () => guard(async () => {
  const r = await api('POST', `/api/projects/${P.name}/narration/fit`, {});
  nrApply(r); toast(`Slowed ${r.fitted.length} timelapse${r.fitted.length === 1 ? '' : 's'} to fit the narration (⌘Z undoes)`);
});
const nrCaptions = burn => guard(async () => {
  toast('Transcribing the narration (here, on this machine)…');
  const r = await api('POST', `/api/projects/${P.name}/narration/captions`, { burn });
  if (burn) nrApply(r.project);
  if (!r.cues.length) return toast('No words heard in the narration');
  if (!burn) downloadUrl(r.srt_url);
  toast(`${r.cues.length} caption${r.cues.length > 1 ? 's' : ''}${burn ? ' on the video (⌘Z undoes)' : ' in the .srt file'}`);
});
const nrCaptionsOff = () => guard(async () => { nrApply(await api('DELETE', `/api/projects/${P.name}/narration/captions`)); toast('Captions taken off the video (⌘Z undoes)'); });

// ------------------------------------------------------------------ keys
// The strip adds three keys to the editor's (N record, ⇧N redo, L listen; Esc closes it). Only while a take is
// counted in or recorded does the whole keyboard belong to the take.
window.addEventListener('keydown', e => {
  if (!NR.open) return;
  const tag = e.target.tagName, k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (nrBusy()) {
    e.stopPropagation();
    if (e.metaKey || e.ctrlKey || e.altKey) { if (k === 'z' || k === 'Enter') e.preventDefault(); return; }
    e.preventDefault();
    if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
    if (e.repeat) return;
    if (k === 'n' && e.shiftKey) nrRedo();
    else if (k === ' ' || k === 'n' || k === 'Escape' || k === 'Enter') nrEnd();
    else if (k === 'm') nrMarker();
    else if (k === '1' || k === '2' || k === '3') nrScene(NR_SCENES[+k - 1][0]);
    return;
  }
  if (sheetOpen() || $('#trimBox') || $('#fpResult') || (typeof PK !== 'undefined' && PK.open)) return;     // another surface has the keys
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (NR.state === 'listen') { nrStopListen(); if (k === ' ' || k === 'l' || k === 'Escape') { e.preventDefault(); e.stopPropagation(); } return; }
  if (k === 'n') { if (!e.repeat) e.shiftKey ? nrRedo() : nrRecord(); }
  else if (k === 'l') nrListen();
  else if (k === '1' || k === '2' || k === '3') nrScene(NR_SCENES[+k - 1][0]);
  else if (k === 'Escape') { if (!$('#popover').classList.contains('hidden')) closePopover(); else closeNarrate(); }
  else return;                                         // everything else is the editor's
  e.preventDefault(); e.stopPropagation();
}, true);
window.addEventListener('keyup', e => { if (NR.open && nrBusy() && e.key === ' ') { e.preventDefault(); e.stopPropagation(); } }, true);
window.addEventListener('beforeunload', e => { if (NR.state === 'rec' || NR.saving) { e.preventDefault(); e.returnValue = ''; } });
nrWire();
