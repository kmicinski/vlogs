/* Narration mode: a voiceover booth for narrating the whole vlog in one sitting.
   N (or the header's Narrate button) opens a dark full-window booth: the live player large, a teleprompter
   with the current segment's `note` (the next ones dimmed), a strip of the whole vlog showing what is already
   narrated, a mic meter with clipping / quiet / one-sided hints. Space records from the playhead while the
   timeline plays (a take); Space again pauses (the take ends there); Space resumes (a new take). ← → / ↑ ↓
   jump between segments while paused, R redoes the current segment (back to its start, record over it),
   L listens back, Esc leaves (with a summary when something was recorded).
   Takes stream through the crash-safe recorder endpoints (record/start {kind: voiceover, punch: true} →
   record/{id}/chunk → record/{id}/finish). `punch` makes the server replace the narration already under the
   take (edits.punch_in: older narration layers are trimmed / split / removed in the same commit, so one
   take = one undo step; a clip's unlinked sound is never touched). Finishes are serialized, so a take that
   is still being saved never races the next one. Uses app.js globals: P, T, playing, seek, play, stop,
   setProject, api, LIVE (player hooks), micQuality, trustMic, pickMime, startRender. */
'use strict';

const NR = {
  open: false, stream: null, ctx: null, meter: null, raf: 0, state: 'idle',  // idle | count | starting | rec | listen
  take: null, takes: [], finishQ: Promise.resolve(), saving: 0, pendingP: null, home: null, countTimer: 0,
  listenEnd: null, segKey: '', summary: false, stats: null, devs: [],
};
const NR_COUNT_BEAT = 0.7;      // seconds per count-in beat

const nrSegs = () => (P ? P.timeline.filter(s => s.placed) : []);
const nrVoices = () => (P ? (P.voiceovers || []).filter(v => v.kind !== 'clip' && v.duration > 0) : []);
const nrIsIntro = s => s.kind === 'title' && !nrSegs().slice(0, nrSegs().indexOf(s)).some(x => x.kind === 'clip');
function nrCur(t = T) {
  const segs = nrSegs(); if (!segs.length) return { i: -1, s: null, segs };
  let i = segs.findIndex(s => t >= s.placed.start - 1e-6 && t < s.placed.end - 1e-6);
  if (i < 0) i = t >= total() - 1e-3 ? segs.length - 1 : 0;
  return { i, s: segs[i], segs };
}
// the stretch [a, b] of the vlog already narrated (the union of the narration layers), in seconds
function nrCovered(a, b) {
  const iv = nrVoices().map(v => [Math.max(a, v.at), Math.min(b, v.at + v.duration)]).filter(([x, y]) => y > x).sort((p, q) => p[0] - q[0]);
  let sum = 0, end = -Infinity;
  for (const [x, y] of iv) { if (y <= end) continue; sum += y - Math.max(x, end); end = y; }
  return sum;
}
function nrDefaultStart() {
  if (T > 0.05 && T < total() - 0.3) return T;          // Kris put the playhead somewhere: start there
  const first = nrSegs().find(s => s.kind === 'clip');   // else: the first clip after the intro cards
  return first ? first.placed.start : 0;
}
function nrSegText(s) {
  if (!s) return { main: '', sub: '' };
  if (s.kind === 'title') return { main: s.note || s.title || s.subtitle || 'Title card', sub: `Title card${s.kicker ? ` · ${s.kicker}` : ''}${s.note && s.title ? ` · “${s.title}”` : ''}` };
  const spd = s.speed || 1, name = (s.src || '').split('/').pop();
  const kind = spd > 1.5 ? `Timelapse ${fmtSpeed(spd)}` : spd < 0.9 ? `Slow motion ${fmtSpeed(spd)}` : 'Clip';
  return { main: s.note || '', sub: `${kind} · ${fmt(s.placed.duration)}${s.note ? '' : ` · ${name}`}`, empty: !s.note };
}

// ------------------------------------------------------------------ open / close
async function openNarrate() {
  if (!P || NR.open) return;
  if (!P.timeline.length) return toast('Add some clips first');
  if (isRecording()) return toast('Stop the recording first');
  if (!navigator.mediaDevices) return toast('Narrating needs a secure page: open https://videos.kmicinski.com (or localhost)', true);
  if (typeof closePicker === 'function' && typeof PK !== 'undefined' && PK.open) closePicker();
  if (sheetOpen()) closeSheet();
  stop();
  NR.open = true; NR.takes = []; NR.summary = false; NR.state = 'idle'; NR.segKey = '';
  LIVE.forceLive = true;                     // the booth always plays the live timeline (a rendered preview has the old narration baked in)
  if (!$('#narr')) document.body.insertAdjacentHTML('beforeend', nrShell());
  const el = $('#narr'); el.classList.remove('hidden', 'rec', 'count'); document.body.classList.add('nr-on');
  $('#nrSummary').classList.add('hidden');
  // the live player moves into the booth (and back when it closes)
  const box = $('#playerBox'); NR.home = { parent: box.parentNode, next: box.nextSibling };
  $('#nrStage').appendChild(box);
  $('#nrTitle').textContent = P.title || P.name;
  nrWire();
  VP.projectChanged();
  seek(nrDefaultStart(), true);
  requestAnimationFrame(() => VP.fitCanvas());
  nrRenderStrip(); nrPaint(true);
  cancelAnimationFrame(NR.raf); NR.raf = requestAnimationFrame(nrTick);
  await nrOpenMic();
}
function closeNarrate() {
  if (!NR.open) return;
  if (NR.state === 'rec' || NR.state === 'starting') return nrPause();
  nrCancelCount();
  NR.open = false; NR.state = 'idle';
  if (playing) stop();
  cancelAnimationFrame(NR.raf); nrCloseMic();
  LIVE.forceLive = LIVE.noVoice = LIVE.duck = false;
  const box = $('#playerBox');
  if (NR.home) NR.home.parent.insertBefore(box, NR.home.next);
  $('#narr').classList.add('hidden'); document.body.classList.remove('nr-on');
  if (NR.pendingP) { const p = NR.pendingP; NR.pendingP = null; setProject(p); } else if (P) { VP.projectChanged(); renderTimeline(); }
  setTimeout(() => VP.fitCanvas(), 30);
}

function nrShell() {
  return `<div id="narr" class="nr hidden" role="dialog" aria-label="Narrate the vlog">
  <header class="nr-top">
    <div class="nr-brand"><i class="nr-led"></i><b>Narrate</b><span id="nrTitle"></span></div>
    <span class="spacer"></span>
    <label class="nr-field" title="Microphone"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><rect x="5.5" y="1.5" width="5" height="8.5" rx="2.5"/><path d="M3 8a5 5 0 0 0 10 0M8 13v2"/></svg><select id="nrMic"></select></label>
    <label class="nr-check" title="Count 3-2-1 before each take"><input type="checkbox" id="nrCount"> Count-in</label>
    <span class="nr-phones" title="With speakers the clips' sound gets into the microphone"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M2.5 10V8a5.5 5.5 0 0 1 11 0v2"/><rect x="1.8" y="9.5" width="3" height="4.5" rx="1"/><rect x="11.2" y="9.5" width="3" height="4.5" rx="1"/></svg>Headphones on</span>
    <button class="nr-x" id="nrClose" title="Leave the booth  Esc">✕</button>
  </header>
  <div class="nr-main">
    <div class="nr-stage" id="nrStage"><div class="nr-countdown hidden" id="nrCountdown"></div></div>
    <aside class="nr-side">
      <div class="nr-state" id="nrState"></div>
      <div class="nr-prompt" id="nrPrompt"></div>
      <div class="nr-log" id="nrLog"></div>
      <div class="nr-meter" id="nrMeter">
        <div class="nr-mrow"><span>L</span><div class="nr-bar"><i class="lvl"></i><i class="pk"></i></div></div>
        <div class="nr-mrow" id="nrMeterR"><span>R</span><div class="nr-bar"><i class="lvl"></i><i class="pk"></i></div></div>
        <div class="nr-scale">${[-48, -24, -12, -6, 0].map(d => `<span style="left:${nrPct(d)}%">${d}</span>`).join('')}</div>
        <div class="nr-clip" id="nrClipLed">CLIP</div>
      </div>
      <div class="nr-hints" id="nrHints"></div>
    </aside>
  </div>
  <footer class="nr-foot">
    <div class="nr-strip" id="nrStrip"><div class="nr-cells" id="nrCells"></div><div class="nr-cover" id="nrCover"></div><div class="nr-live" id="nrLive"></div><div class="nr-head" id="nrHead"></div></div>
    <div class="nr-footrow"><span class="nr-tc" id="nrTc"></span><span class="nr-done" id="nrDone"></span><span class="spacer"></span>
      <span class="nr-keys"><kbd>Space</kbd> record / pause · <kbd>←</kbd><kbd>→</kbd> segment · <kbd>R</kbd> redo segment · <kbd>L</kbd> listen · <kbd>⌘Z</kbd> undo · <kbd>Esc</kbd> done</span></div>
  </footer>
  <div class="nr-summary hidden" id="nrSummary"><div class="nr-card" id="nrCard"></div></div>
</div>`;
}

function nrWire() {
  $('#nrClose').onclick = () => nrEsc();
  const c = $('#nrCount'); c.checked = lsGet('kv.narrCount', '1') === '1';
  c.onchange = () => { lsSet('kv.narrCount', c.checked ? '1' : '0'); c.blur(); };
  $('#nrMic').onchange = e => { lsSet('kv.mic', e.target.value); e.target.blur(); nrOpenMic(); };
  $('#nrStrip').onpointerdown = e => {
    if (NR.state !== 'idle' && NR.state !== 'listen') return;
    const r = $('#nrStrip').getBoundingClientRect(); nrStopListen();
    seek(clamp((e.clientX - r.left) / r.width, 0, 1) * total(), true); nrPaint(true);
  };
}

// ------------------------------------------------------------------ microphone + meter
async function nrOpenMic() {
  nrCloseMic();
  const saved = lsGet('kv.mic', '');
  const want = $('#nrMic') && $('#nrMic').value || saved;
  const audio = { deviceId: want ? { exact: want } : undefined, echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 2 };
  try { NR.stream = await navigator.mediaDevices.getUserMedia({ audio }); }
  catch (e) {
    try { NR.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false } }); }
    catch (e2) { NR.stream = null; nrHints(); return toast('Microphone: ' + e2.message, true); }
  }
  if (!NR.open) { nrCloseMic(); return; }
  await nrDevices();
  const tr = NR.stream.getAudioTracks()[0];
  tr.onended = () => { if (NR.state === 'rec') { flashWarn('⚠ Microphone disconnected', 'The take so far is saved'); nrPause(); } };
  try {
    NR.ctx = NR.ctx || new AudioContext(); if (NR.ctx.state === 'suspended') NR.ctx.resume().catch(() => { });
    const src = NR.ctx.createMediaStreamSource(NR.stream);
    const ch = (tr.getSettings && tr.getSettings().channelCount) || 1;
    const split = NR.ctx.createChannelSplitter(2); src.connect(split);
    const mk = i => { const a = NR.ctx.createAnalyser(); a.fftSize = 2048; split.connect(a, i); return a; };
    NR.meter = { src, split, an: ch >= 2 ? [mk(0), mk(1)] : [mk(0)], buf: new Float32Array(2048), peak: [-90, -90], hold: [0, 0], clipAt: 0, hist: [], stereo: ch >= 2 };
    $('#nrMeterR').classList.toggle('hidden', ch < 2);
    $('#nrMeter .nr-mrow span').textContent = ch < 2 ? '' : 'L';
  } catch (e) { console.warn('meter', e); NR.meter = null; }
  nrHints();
}
function nrCloseMic() {
  if (NR.meter) { try { NR.meter.src.disconnect(); } catch { } NR.meter = null; }
  if (NR.stream) { NR.stream.getTracks().forEach(t => t.stop()); NR.stream = null; }
}
async function nrDevices() {
  const devs = (await navigator.mediaDevices.enumerateDevices()).filter(d => d.kind === 'audioinput' && d.deviceId !== 'default' && d.deviceId !== 'communications');
  NR.devs = devs;
  const sel = $('#nrMic'); if (!sel) return;
  const cur = NR.stream && NR.stream.getAudioTracks()[0];
  const curId = cur && cur.getSettings ? cur.getSettings().deviceId : '';
  sel.innerHTML = devs.map(d => `<option value="${d.deviceId}">${esc(d.label || 'Microphone')}${micQuality(d.label) === 'good' ? ' ✓' : ''}</option>`).join('') || '<option value="">no microphone</option>';
  const saved = lsGet('kv.mic', '');
  const good = devs.filter(d => micQuality(d.label) === 'good');
  // the remembered choice (shared with the recorder), else a good mic, else what the browser opened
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
  const now = performance.now(), row = [];
  M.an.forEach((a, i) => {
    a.getFloatTimeDomainData(M.buf);
    let pk = 0, s = 0; for (const x of M.buf) { const ax = Math.abs(x); if (ax > pk) pk = ax; s += x * x; }
    const rms = nrDb(Math.sqrt(s / M.buf.length)), pdb = nrDb(pk);
    if (pk >= 0.985) M.clipAt = now;
    if (pdb > M.peak[i] || now - M.hold[i] > 1200) { M.peak[i] = pdb; M.hold[i] = now; }
    const bar = $$('#nrMeter .nr-bar')[i];
    if (bar && bar._w !== bar.clientWidth) { bar._w = bar.clientWidth; bar.style.setProperty('--nr-barw', `${bar._w}px`); }
    if (bar) { $('.lvl', bar).style.width = `${nrPct(pdb * 0.5 + rms * 0.5)}%`; $('.pk', bar).style.left = `${nrPct(M.peak[i])}%`; }
    row.push(rms);
  });
  M.hist.push([now, ...row]); while (M.hist.length && now - M.hist[0][0] > 5000) M.hist.shift();
  $('#nrClipLed').classList.toggle('on', now - M.clipAt < 1500);
  if (!nrMeterTick._h || now - nrMeterTick._h > 500) { nrMeterTick._h = now; nrHints(); }
}
// what to tell Kris about his sound: the mic itself (recorder's micQuality), clipping, too quiet, one side only
function nrHints() {
  const el = $('#nrHints'); if (!el) return;
  const out = [], M = NR.meter, now = performance.now();
  const label = nrMicLabel(), q = micQuality(label);
  if (!NR.stream) out.push(['bad', '<b>No microphone.</b> Plug in your DJI Mic Mini, Yeti or audio interface.']);
  else if (q === 'bad') out.push(['warn', `<b>Not a good mic:</b> “${esc(label)}” is a webcam or computer mic. <button class="nr-link" data-trust>It's fine</button>`]);
  else if (q === 'unknown') out.push(['soft', `“${esc(label)}” — is this a good mic? <button class="nr-link" data-trust>Yes</button>`]);
  if (M && M.hist.length > 30) {
    if (now - M.clipAt < 2500) out.push(['bad', '<b>Clipping.</b> Back off the mic a little or turn its gain down.']);
    const loud = M.hist.map(h => Math.max(...h.slice(1)));
    const top = Math.max(...loud);
    if (top < -62) out.push(['soft', 'No sound from the mic. Is it muted or switched off?']);
    else if (top < -36) out.push(['warn', '<b>Very quiet.</b> Move closer to the mic or raise its gain.']);
    if (M.stereo && top > -50) {
      const talk = M.hist.filter(h => Math.max(h[1], h[2]) > top - 12);
      const d = talk.reduce((a, h) => a + (h[1] - h[2]), 0) / Math.max(1, talk.length);
      if (Math.abs(d) > 18) out.push(['soft', `The mic only feeds the <b>${d > 0 ? 'left' : 'right'}</b> side. That's fine: it is sent to both ears in the mix.`]);
    }
  }
  const html = out.map(([k, h]) => `<div class="nr-hint ${k}">${h}</div>`).join('');
  if (el._html !== html) { el._html = html; el.innerHTML = html; const b = $('[data-trust]', el); if (b) b.onclick = () => { trustMic(label); nrDevices(); el._html = ''; nrHints(); }; }
}

// ------------------------------------------------------------------ takes
const nrCountIn = () => $('#nrCount') && $('#nrCount').checked;
function nrBeep(hi) {
  try {
    const c = NR.ctx || (NR.ctx = new AudioContext()), o = c.createOscillator(), g = c.createGain();
    o.frequency.value = hi ? 1320 : 880; g.gain.setValueAtTime(0.0001, c.currentTime); g.gain.exponentialRampToValueAtTime(0.18, c.currentTime + 0.01); g.gain.exponentialRampToValueAtTime(0.0001, c.currentTime + 0.12);
    o.connect(g).connect(c.destination); o.start(); o.stop(c.currentTime + 0.14);
  } catch { }
}
async function nrRecord(from = T) {
  if (NR.state !== 'idle' && NR.state !== 'listen') return;
  nrStopListen();
  if (!NR.stream) { await nrOpenMic(); if (!NR.stream) return; }
  if (from >= total() - 0.3) { toast('That is the end of the vlog. ← goes back a segment'); return; }
  NR.summary = false; $('#nrSummary').classList.add('hidden');
  seek(from, true);
  const mime = pickMime('voiceover');
  const take = { at: from, mime, seq: 0, bytes: 0, failed: 0, chunks: [], queue: Promise.resolve(), session: null, n: NR.takes.length + 1, cancelled: false };
  NR.take = take;
  // open the session during the count-in so the take starts the moment the count ends
  const started = api('POST', `/api/projects/${P.name}/record/start`, { kind: 'voiceover', at: from, mime, mic: nrMicLabel(), punch: true })
    .then(r => { take.session = r.id; return r.id; });
  if (nrCountIn()) {
    NR.state = 'count'; nrPaint(true);
    const ok = await nrCount();
    if (!ok) { take.cancelled = true; started.then(id => api('DELETE', `/api/projects/${P.name}/recordings/${id}`)).catch(() => { }); NR.take = null; NR.state = 'idle'; nrPaint(true); return; }
  }
  NR.state = 'starting'; nrPaint(true);
  try { await started; } catch (e) { NR.state = 'idle'; NR.take = null; nrPaint(true); return toast('Could not start a take: ' + e.message, true); }
  const rec = new MediaRecorder(new MediaStream(NR.stream.getAudioTracks()), { mimeType: mime || undefined, audioBitsPerSecond: 192_000 });
  take.rec = rec;
  rec.ondataavailable = e => { if (!e.data.size) return; take.chunks.push(e.data); const seq = take.seq++; take.queue = take.queue.then(() => nrChunk(take, seq, e.data)); };
  rec.onstop = () => { take.secs = (performance.now() - take.wall) / 1000; NR.finishQ = NR.finishQ.then(() => nrFinish(take)); };
  rec.onstart = () => {           // the picture starts with the first recorded sample: the layer's `at` is where it started
    take.wall = performance.now();
    LIVE.noVoice = LIVE.duck = true;
    seek(take.at, true); play();
    NR.state = 'rec'; $('#narr').classList.add('rec'); nrPaint(true);
  };
  rec.start(500);
}
function nrCount() {
  return new Promise(resolve => {
    let n = 3; const el = $('#nrCountdown');
    const step = () => {
      if (NR.state !== 'count') { el.classList.add('hidden'); return resolve(false); }
      if (n === 0) { el.classList.add('hidden'); $('#narr').classList.remove('count'); return resolve(true); }
      el.textContent = n; el.classList.remove('hidden', 'beat'); void el.offsetWidth; el.classList.add('beat'); $('#narr').classList.add('count');
      nrBeep(false); n--; NR.countTimer = setTimeout(step, NR_COUNT_BEAT * 1000);
    };
    NR.countResolve = resolve; step();
  });
}
function nrCancelCount() { if (NR.state === 'count') { clearTimeout(NR.countTimer); NR.state = 'idle'; $('#nrCountdown').classList.add('hidden'); $('#narr').classList.remove('count'); NR.countResolve && NR.countResolve(false); } }
async function nrChunk(take, seq, blob, attempt = 0) {
  try { const r = await api('POST', `/api/projects/${P.name}/record/${take.session}/chunk?seq=${seq}&track=main`, blob); take.bytes = r.bytes; take.failed = 0; }
  catch (e) { if (attempt < 5 && e.status !== 409) { await new Promise(r => setTimeout(r, 500 * (attempt + 1))); return nrChunk(take, seq, blob, attempt + 1); } take.failed++; }
}
// Space while recording: the take ends here and the playhead stops where the words stopped
function nrPause() {
  const take = NR.take;
  if (NR.state === 'starting') { setTimeout(nrPause, 60); return; }
  if (NR.state !== 'rec' || !take) return;
  take.end = T;
  if (take.rec.state === 'recording') take.rec.stop();
  stop();
  LIVE.noVoice = LIVE.duck = false;
  NR.take = null; NR.state = 'idle'; $('#narr').classList.remove('rec');
  NR.saving++; NR.takes.push(take);
  nrPaint(true);
}
async function nrFinish(take) {
  try {
    await take.queue;
    if (take.secs < 0.6 || take.bytes < 1000) {
      await api('DELETE', `/api/projects/${P.name}/recordings/${take.session}`).catch(() => { });
      NR.takes = NR.takes.filter(t => t !== take); toast('Too short, discarded');
      return;
    }
    const r = await api('POST', `/api/projects/${P.name}/record/${take.session}/finish`);
    take.id = r.id; take.file = r.added; take.punched = r.punched;
    const lay = (r.project.voiceovers || []).find(v => v.id === r.id); take.dur = lay ? lay.duration : take.secs;
    const rep = r.punched && r.punched.seconds > 0.05 ? ` · replaced ${fmt(r.punched.seconds)} of earlier narration` : '';
    toast(`Take ${take.n} saved (${fmt(take.dur)})${rep}`);
    nrApply(r.project);
  } catch (e) {
    take.failed = true;
    toast(`Take ${take.n} could not be saved: ${e.message}. It is kept on disk: Recover it from the editor`, true);
    if (typeof checkRecoverable === 'function') checkRecoverable();
  } finally { NR.saving = Math.max(0, NR.saving - 1); nrPaint(true); }
}
// a new project from the server: applied at once unless a take is recording (that would make the player stutter)
function nrApply(p) {
  if (NR.state === 'rec' || NR.state === 'starting' || NR.state === 'count') { NR.pendingP = p; return; }
  NR.pendingP = null;
  const t = T; setProject(p); T = t; seek(t, true);
  nrRenderStrip();
}
// a render finishing while the booth is open (e.g. the first pass's preview): never move the playhead under a take
function nrJobDone(kind) {
  if (!NR.open) return false;
  api('GET', `/api/projects/${P.name}`).then(nrApply).catch(() => { });
  toast(kind === 'preview' ? 'Preview rendered (it plays in the editor; the booth plays the live timeline)' : 'Export complete');
  return true;
}
// R: record the current segment again. Just after a segment ended (the playhead in the first moment of the next
// one, where a pause usually leaves it), "this segment" is the one that was just narrated.
function nrRedo() {
  const wasRec = NR.state === 'rec';
  if (wasRec) nrPause();
  if (NR.state !== 'idle' && NR.state !== 'listen') return;
  const { i, s, segs } = nrCur();
  if (!s) return;
  const target = (T - s.placed.start < 0.75 && i > 0) ? segs[i - 1] : s;
  seek(target.placed.start, true);
  nrRecord(target.placed.start);
}
function nrJump(d) {
  if (NR.state !== 'idle' && NR.state !== 'listen') return;
  nrStopListen();
  const { i, s, segs } = nrCur(); if (!s) return;
  let j = i + d;
  if (d < 0 && T - s.placed.start > 0.5) j = i;           // ← inside a segment goes to its start first
  j = clamp(j, 0, segs.length - 1);
  seek(segs[j].placed.start, true); nrPaint(true);
}
// L: listen back to the current segment with its narration (the take you just made: the one before)
function nrListen() {
  if (NR.state === 'listen') return nrStopListen();
  if (NR.state !== 'idle') return;
  const { i, s, segs } = nrCur(); if (!s) return;
  const target = (T - s.placed.start < 0.75 && i > 0) ? segs[i - 1] : s;
  NR.listenEnd = target.placed.end; NR.state = 'listen';
  seek(target.placed.start, true); play(); nrPaint(true);
}
function nrStopListen() { if (NR.state !== 'listen') return; NR.state = 'idle'; NR.listenEnd = null; stop(); nrPaint(true); }

// ------------------------------------------------------------------ painting
function nrTick() {
  if (!NR.open) return;
  if (NR.state === 'rec' && !playing) nrPause();                 // the end of the vlog: the take ends there
  if (NR.state === 'listen' && (!playing || T >= NR.listenEnd - 0.02)) nrStopListen();
  nrMeterTick();
  nrPaint(false);
  NR.raf = requestAnimationFrame(nrTick);
}
function nrPaint(force) {
  if (!NR.open || !P) return;
  const { i, s, segs } = nrCur();
  const key = `${i}|${NR.state}|${P.yaml && P.yaml.length}|${nrVoices().length}|${NR.saving}`;
  if (force || key !== NR.segKey) { NR.segKey = key; nrRenderPrompt(i, segs); nrRenderState(); nrRenderStrip(); nrRenderLog(); }
  // the moving parts: progress through the segment, the playhead, the take growing, the clock
  if (s) {
    const f = clamp((T - s.placed.start) / Math.max(0.01, s.placed.duration), 0, 1);
    const pb = $('#nrPrompt .nr-now .nr-prog i'); if (pb) pb.style.width = `${f * 100}%`;
    const left = $('#nrPrompt .nr-now .nr-left'); if (left) left.textContent = `${fmt(Math.max(0, s.placed.end - T), 0)} left`;
  }
  const tot = Math.max(0.01, total());
  $('#nrHead').style.left = `${T / tot * 100}%`;
  const live = $('#nrLive');
  if (NR.state === 'rec' && NR.take) { live.style.display = 'block'; live.style.left = `${NR.take.at / tot * 100}%`; live.style.width = `${Math.max(0, T - NR.take.at) / tot * 100}%`; }
  else live.style.display = 'none';
  $('#nrTc').innerHTML = `<b>${fmt(T)}</b> / ${fmt(tot)}`;
  const tc = $('#nrState .nr-clock'); if (tc && NR.take && NR.state === 'rec') tc.textContent = fmt((performance.now() - NR.take.wall) / 1000);
}
function nrRenderPrompt(i, segs) {
  const el = $('#nrPrompt'); if (!el) return;
  if (i < 0) { el.innerHTML = ''; return; }
  const s = segs[i], tx = nrSegText(s);
  const cov = nrCovered(s.placed.start, s.placed.end) / Math.max(0.01, s.placed.duration);
  const nexts = segs.slice(i + 1, i + 3);
  el.innerHTML = `<div class="nr-now${tx.empty ? ' empty' : ''}">
      <div class="nr-meta"><span>${esc(tx.sub)}</span><span class="nr-left"></span></div>
      <div class="nr-note">${tx.empty ? 'No note for this clip.<small>Say what is happening.</small>' : esc(tx.main)}</div>
      <div class="nr-prog"><i></i>${nrCoverMarks(s)}</div>
      <div class="nr-cov">${cov > 0.95 ? '<b class="ok">✓ narrated</b>' : cov > 0.05 ? `<b class="part">${Math.round(cov * 100)}% narrated</b>` : 'not narrated yet'}</div>
    </div>` + nexts.map((n, k) => { const t = nrSegText(n); return `<div class="nr-next n${k + 1}"><div class="nr-meta"><span>${k ? 'Then' : 'Next'} · ${esc(t.sub)}</span></div><div class="nr-note">${t.empty ? '<i>no note</i>' : esc(t.main)}</div></div>`; }).join('')
    + (nexts.length ? '' : '<div class="nr-next n1 nr-end"><div class="nr-note">The end of the vlog</div></div>');
}
function nrCoverMarks(s) {      // the narrated parts of this segment, drawn in its progress bar
  const a = s.placed.start, d = Math.max(0.01, s.placed.duration);
  return nrVoices().map(v => [Math.max(a, v.at), Math.min(a + d, v.at + v.duration)]).filter(([x, y]) => y > x)
    .map(([x, y]) => `<b style="left:${(x - a) / d * 100}%;width:${(y - x) / d * 100}%"></b>`).join('');
}
function nrRenderState() {
  const el = $('#nrState'); if (!el) return;
  const saving = NR.saving ? `<span class="nr-saving">saving ${NR.saving > 1 ? NR.saving + ' takes' : 'take'}…</span>` : '';
  const n = NR.takes.length;
  if (NR.state === 'rec') el.innerHTML = `<div class="nr-rec"><i></i>REC<span class="nr-clock">0:00.0</span><span class="nr-tk">take ${NR.take ? NR.take.n : ''}</span></div><div class="nr-sub"><kbd>Space</kbd> pause · <kbd>R</kbd> start this segment again</div>`;
  else if (NR.state === 'count' || NR.state === 'starting') el.innerHTML = `<div class="nr-rec arm"><i></i>Get ready…</div><div class="nr-sub"><kbd>Space</kbd> cancel</div>`;
  else if (NR.state === 'listen') el.innerHTML = `<div class="nr-rec play"><i></i>Listening</div><div class="nr-sub">any key stops</div>`;
  else el.innerHTML = `<div class="nr-rec idle"><i></i>${n ? 'Paused' : 'Ready'}${saving}</div><div class="nr-sub"><kbd>Space</kbd> ${n ? 'carry on' : 'start narrating'} from <b>${fmt(T)}</b>${n ? ` · ${n} take${n > 1 ? 's' : ''}` : ''}</div>`;
}
function nrRenderStrip() {
  const cells = $('#nrCells'); if (!cells || !P) return;
  const tot = Math.max(0.01, total());
  cells.innerHTML = nrSegs().map(s => { const spd = s.speed || 1; return `<i class="${s.kind}${s.kind === 'clip' && spd > 1.5 ? ' lapse' : ''}${s.kind === 'clip' && !s.note ? ' nonote' : ''}" style="left:${s.placed.start / tot * 100}%;width:${s.placed.duration / tot * 100}%" title="${esc((s.note || s.title || s.src || '').slice(0, 80))}"></i>`; }).join('');
  $('#nrCover').innerHTML = nrVoices().map(v => `<b style="left:${v.at / tot * 100}%;width:${v.duration / tot * 100}%"></b>`).join('');
  const clips = nrSegs().filter(s => s.kind === 'clip'), ct = clips.reduce((a, s) => a + s.placed.duration, 0);
  const cv = clips.reduce((a, s) => a + nrCovered(s.placed.start, s.placed.end), 0);
  $('#nrDone').textContent = ct ? `${Math.round(cv / ct * 100)}% of the clips narrated` : '';
}
// the take log: the last few takes of this session, newest first (click = go there)
function nrRenderLog() {
  const el = $('#nrLog'); if (!el) return;
  const list = NR.takes.slice(-4).reverse();
  el.innerHTML = list.length ? `<div class="nr-loghd">Takes</div>` + list.map(t => {
    const end = t.id ? t.at + (t.dur || 0) : t.end;
    const st = t.failed ? '<em class="bad">not saved · Recover in the editor</em>' : !t.id ? '<em>saving…</em>'
      : t.undone ? '<em>undone</em>' : t.file && !(P.voiceovers || []).some(v => v.file === t.file) ? '<em>recorded over</em>' : t.punched && t.punched.seconds > 0.05 ? `<em>replaced ${fmt(t.punched.seconds)}</em>` : '<em class="ok">✓</em>';
    return `<button class="nr-take" data-at="${t.at}"><b>${t.n}</b><span>${fmt(t.at)} – ${fmt(end || t.at)}</span>${st}</button>`;
  }).join('') : '';
  $$('[data-at]', el).forEach(b => b.onclick = () => { if (NR.state === 'idle') { seek(+b.dataset.at, true); nrPaint(true); } b.blur(); });
}
// ⌘Z / ⇧⌘Z in the booth: the editor's undo / redo (a take is one step: the new layer and what it replaced)
async function nrUndo(redo_) {
  const t = T, files = () => new Set((P.voiceovers || []).map(v => v.file)), was = files();
  await (redo_ ? redo() : undo());
  const now = files();
  for (const k of NR.takes) if (k.file && was.has(k.file) !== now.has(k.file)) k.undone = !now.has(k.file);
  seek(t, true); nrPaint(true);
}

// ------------------------------------------------------------------ after narrating
function nrEsc() {
  if (NR.state === 'count') return nrCancelCount();
  if (NR.state === 'rec' || NR.state === 'starting') return nrPause();
  if (NR.state === 'listen') return nrStopListen();
  if (NR.summary || !NR.takes.length) return closeNarrate();
  nrShowSummary();
}
async function nrShowSummary() {
  NR.summary = true;
  const card = $('#nrCard'); $('#nrSummary').classList.remove('hidden');
  card.innerHTML = '<div class="nr-muted">Saving the last take…</div>';
  await NR.finishQ;
  if (NR.pendingP) nrApply(NR.pendingP);
  const takes = NR.takes.filter(t => t.id && !t.undone), vo = nrVoices();
  const total_ = vo.reduce((a, v) => a + v.duration, 0);
  const clips = nrSegs().filter(s => s.kind === 'clip');
  const ct = clips.reduce((a, s) => a + s.placed.duration, 0), cv = clips.reduce((a, s) => a + nrCovered(s.placed.start, s.placed.end), 0);
  const silent = clips.filter(s => nrCovered(s.placed.start, s.placed.end) < 0.2 * s.placed.duration);
  const sess = takes.reduce((a, t) => a + (t.dur || 0), 0), replaced = takes.reduce((a, t) => a + ((t.punched && t.punched.seconds) || 0), 0);
  card.innerHTML = `<h2>Narration</h2>
    <div class="nr-stats">
      <div><b>${takes.length}</b><span>take${takes.length === 1 ? '' : 's'} this time</span></div>
      <div><b>${fmt(sess, 0)}</b><span>recorded${replaced > 0.5 ? `, ${fmt(replaced, 0)} redone` : ""}</span></div>
      <div><b>${fmt(total_, 0)}</b><span>narration on the vlog</span></div>
      <div><b>${ct ? Math.round(cv / ct * 100) : 0}%</b><span>of the clips narrated</span></div>
    </div>
    ${silent.length ? `<div class="nr-silent"><span>Not narrated yet:</span>${silent.slice(0, 8).map(s => `<button class="nr-chip" data-go="${s.id}">${esc((s.note || (s.src || '').split('/').pop()).slice(0, 38))}</button>`).join('')}${silent.length > 8 ? `<span>+${silent.length - 8} more</span>` : ''}</div>` : ''}
    <div class="nr-extra" id="nrExtra"></div>
    <div class="nr-actions">
      <button class="nr-btn" id="nrKeep">Keep narrating</button>
      <span class="spacer"></span>
      <button class="nr-btn" id="nrPrev" title="An accurate preview with the narration mixed in (⌘⏎)">Render preview</button>
      <button class="nr-go" id="nrExport">Export</button>
    </div>
    <div class="nr-muted nr-sm">Every take is one undo step in the editor (⌘Z). Esc goes back to the editor.</div>`;
  $('#nrKeep').onclick = () => { NR.summary = false; $('#nrSummary').classList.add('hidden'); };
  $('#nrPrev').onclick = () => { closeNarrate(); startRender('preview'); };
  $('#nrExport').onclick = () => { closeNarrate(); startRender('render'); };
  $$('[data-go]', card).forEach(b => b.onclick = () => { const s = P.timeline.find(x => x.id === b.dataset.go); NR.summary = false; $('#nrSummary').classList.add('hidden'); if (s && s.placed) { seek(s.placed.start, true); nrPaint(true); } });
  if (typeof nrSummaryExtras === 'function') nrSummaryExtras($('#nrExtra'));
}

// the summary's extras: timelapses that end before the words over them (slow them to fit), and captions
async function nrSummaryExtras(el) {
  let sug = [];
  try { sug = (await api('GET', `/api/projects/${P.name}/narration/fit`)).suggestions || []; } catch { }
  const name = x => esc((x.note || x.id).replace(/\s*\(timelapse\)\s*$/i, '').slice(0, 48));
  el.innerHTML = (sug.length ? `<div class="nr-opt"><div style="flex:1">${sug.length === 1
      ? `The timelapse <b>${name(sug[0])}</b> ends ${sug[0].over.toFixed(1)} s before your words do.`
      : `<b>${sug.length} timelapses</b> end before your words do: ${sug.slice(0, 3).map(name).join(', ')}${sug.length > 3 ? '…' : ''}.`}
      <br><span class="nr-muted">Slowing ${sug.length === 1 ? `it to ${fmtSpeed(sug[0].new_speed)} (${fmt(sug[0].duration, 0)} → ${fmt(sug[0].new_duration, 0)})` : 'them'} lets the picture last as long as the narration${sug.some(x => !x.fits) ? '; one would need to go slower than real time, so it stops at 1×' : ''}.</span></div>
      <button class="nr-btn" id="nrFit">Slow ${sug.length === 1 ? 'it' : 'them'} to fit</button></div>` : '')
    + `<div class="nr-opt"><div style="flex:1"><b>Captions</b> from your narration <span class="nr-muted" id="nrCapMsg">(transcribed here, on this machine)</span></div>
      <button class="nr-btn" id="nrSrt">Make .srt</button><button class="nr-btn" id="nrBurn" title="Put the captions on the video as text over the clips">On the video</button></div>`;
  const fit = $('#nrFit', el);
  if (fit) fit.onclick = () => guard(async () => {
    fit.disabled = true; fit.textContent = 'Slowing…';
    const r = await api('POST', `/api/projects/${P.name}/narration/fit`, {});
    nrApply(r); toast(`Slowed ${r.fitted.length} timelapse${r.fitted.length > 1 ? 's' : ''} to fit the narration (⌘Z undoes)`);
    nrShowSummary();
  });
  const cap = burn => guard(async () => {
    $('#nrSrt', el).disabled = $('#nrBurn', el).disabled = true; $('#nrCapMsg', el).textContent = 'transcribing…';
    try {
      const r = await api('POST', `/api/projects/${P.name}/narration/captions`, { burn });
      if (burn) nrApply(r.project);
      $('#nrCapMsg', el).innerHTML = r.cues.length ? `· ${r.cues.length} caption${r.cues.length > 1 ? "s" : ""}${burn ? " on the video (⌘Z undoes)" : ""} · <a class="nr-link" href="${r.srt_url}" download>download .srt</a>` : 'no words heard in the narration';
      if (!burn && r.cues.length) downloadUrl(r.srt_url);
    } catch (e) { $('#nrCapMsg', el).textContent = 'could not transcribe'; throw e; }
    finally { $('#nrSrt', el).disabled = $('#nrBurn', el).disabled = false; }
  });
  $('#nrSrt', el).onclick = () => cap(false);
  $('#nrBurn', el).onclick = () => cap(true);
}

// ------------------------------------------------------------------ keys
window.addEventListener('keydown', e => {
  if (!NR.open) return;
  const tag = e.target.tagName;
  if (tag === 'SELECT' && !['Escape', ' '].includes(e.key)) return;
  if ((tag === 'INPUT' && e.target.type !== 'checkbox') || tag === 'TEXTAREA') return;
  e.stopPropagation();
  if (e.metaKey || e.ctrlKey || e.altKey) {
    if (e.key.toLowerCase() === "z" && (e.metaKey || e.ctrlKey) && NR.state === "idle" && !NR.saving && !NR.summary) { e.preventDefault(); nrUndo(e.shiftKey); return; }
    if (e.key.toLowerCase() === "z" || e.key === "Enter") e.preventDefault(); return;
  }
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (NR.state === 'listen' && k !== 'l') { e.preventDefault(); nrStopListen(); if (k !== ' ') return; }
  if (NR.summary && k !== 'Escape') { if (k === ' ') { e.preventDefault(); NR.summary = false; $('#nrSummary').classList.add('hidden'); } return; }
  if (e.repeat && k !== 'ArrowLeft' && k !== 'ArrowRight' && k !== 'ArrowUp' && k !== 'ArrowDown') { e.preventDefault(); return; }
  switch (k) {
    case ' ': if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
      if (NR.state === 'rec' || NR.state === 'starting') nrPause(); else if (NR.state === 'count') nrCancelCount(); else nrRecord(T); break;
    case 'Escape': nrEsc(); break;
    case 'ArrowLeft': case 'ArrowUp': nrJump(-1); break;
    case 'ArrowRight': case 'ArrowDown': nrJump(1); break;
    case 'r': nrRedo(); break;
    case 'l': nrListen(); break;
    case 'Home': if (NR.state === 'idle') { seek(0, true); nrPaint(true); } break;
    default: return;
  }
  e.preventDefault();
}, true);
window.addEventListener('keyup', e => { if (NR.open && e.key === ' ') { e.preventDefault(); e.stopPropagation(); } }, true);
window.addEventListener('beforeunload', e => { if (NR.open && (NR.state === 'rec' || NR.saving)) { e.preventDefault(); e.returnValue = ''; } });
window.addEventListener('resize', () => { if (NR.open) VP.fitCanvas(); });
{ const b = $('#narrateBtn'); if (b) b.onclick = () => openNarrate(); }
