/* KrisVideos editor UI — Lenses: the recorder preview's correction, and the lens calibration sheet. See app.js. */
'use strict';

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
