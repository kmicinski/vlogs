/* KrisVideos editor UI — Pictures over the video (V3) and markers; picture-in-picture layout math and dragging on the player. See app.js. */
'use strict';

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
