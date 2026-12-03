/* KrisVideos editor UI — The timeline: blocks, lanes, the V2 track, the playhead, marks, scrubbing, zoom, trim and reorder drags. See app.js. */
'use strict';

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
