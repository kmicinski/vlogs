/* KrisVideos editor UI — The selection, and what the selected things can do together (delete, group, link sound, move); the All tracks switch. See app.js. */
'use strict';

// ---- selection. A click selects one clip (and its group); ⌘-click adds it to / takes it out of the selection;
// ⇧-click selects every clip between the last one clicked and this one. SELS holds the ids, `sel` is the
// clip the inspector and the keyboard act on, `selVo` the sound (A2 / narration) they act on.
let selAnchor = null;
const groupOf = id => { const s = P.timeline.find(x => x.id === id); return s && s.group ? P.timeline.filter(x => x.group === s.group).map(x => x.id) : [id]; };
const selSegs = () => P ? P.timeline.filter(s => SELS.has(s.id)) : [];
const selVos = () => P ? (P.voiceovers || []).filter(v => SELS.has(v.id)) : [];
const selBs = () => P ? (P.videos || []).filter(b => SELS.has(b.id)) : [];
const bOf = id => P ? (P.videos || []).find(b => b.id === id) : null;
const mods = e => ({ toggle: e.metaKey || e.ctrlKey, range: e.shiftKey });
const groupColor = tag => `hsl(${(parseInt(String(tag).replace(/\D/g, '') || '1', 10) * 67) % 360} 70% 55%)`;
function paintSelection() {
  $$('#track .block, #atrack .ablk, #lanes .vo, #lanes .snd, #v2Lane .bblk').forEach(b => b.classList.toggle('selected', SELS.has(b.dataset.id)));
  $$('#lanes .st, #lanes .mu, #imgLane .imgblk').forEach(x => x.classList.remove('selected'));
}
function selectionChanged() { if (sel && !SELS.has(sel)) sel = (selSegs()[0] || {}).id || null; if (selVo && !SELS.has(selVo)) selVo = (selVos()[0] || {}).id || null; if (selB && !SELS.has(selB)) selB = (selBs()[0] || {}).id || null; if (P) setTimeout(() => VP.sync(T), 0); paintSelection(); renderInspector(); updateCtx(); }
function select(id, { toggle = false, range = false } = {}) {
  selSting = selImg = null; selMusic = false;
  if (id == null) { SELS.clear(); sel = selB = selVo = selAnchor = null; }
  else if (range && selAnchor && P.timeline.some(x => x.id === selAnchor)) {
    const ids = P.timeline.map(x => x.id), a = ids.indexOf(selAnchor), b = ids.indexOf(id);
    if (!toggle) { SELS.clear(); selVo = selB = null; }
    ids.slice(Math.min(a, b), Math.max(a, b) + 1).forEach(x => groupOf(x).forEach(y => SELS.add(y)));
    sel = id;
  } else if (toggle) {
    if (SELS.has(id)) groupOf(id).forEach(x => SELS.delete(x));
    else { groupOf(id).forEach(x => SELS.add(x)); sel = id; selAnchor = id; }
  } else { SELS.clear(); selVo = selB = null; groupOf(id).forEach(x => SELS.add(x)); sel = id; selAnchor = id; }
  selectionChanged();
}
function selectVo(id, { toggle = false } = {}) {
  selSting = selImg = null; selMusic = false;
  if (toggle && SELS.has(id)) SELS.delete(id);
  else { if (!toggle) { SELS.clear(); sel = selB = null; } SELS.add(id); selVo = id; }
  selectionChanged();
}
// a video on the track above (V2): selected like a sound
function selectB(id, { toggle = false } = {}) {
  selSting = selImg = null; selMusic = false;
  if (toggle && SELS.has(id)) SELS.delete(id);
  else { if (!toggle) { SELS.clear(); sel = selVo = null; } SELS.add(id); selB = id; }
  selectionChanged();
}
function selectAll() { if (!P) return; SELS.clear(); P.timeline.forEach(s => SELS.add(s.id)); sel = P.timeline.length ? P.timeline[P.timeline.length - 1].id : null; selVo = selB = null; selectionChanged(); }
// ---- what the selection can do together (one undo step each)
const patchSegs = (ids, patch) => guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/segments/patch`, { ids, patch })); });
const patchB = (id, body) => guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/videos/${id}`, body)); });
// "All tracks" (on unless switched off): Split, Cut out and Delete go through every track at once — the clip,
// the narration and sounds over it, the videos over the video — so everything stays in step, as with a
// razor and a ripple delete across all tracks. Off: an edit touches only the clip (or the selected sound).
const LINKED = () => lsGet('kv.linked', '1') !== '0';
function paintLinked() {
  const b = $('#linkedBtn'); if (!b) return; const on = LINKED();
  b.classList.toggle('on', on); b.textContent = on ? '⛓ All tracks' : '⛓ One track';
  b.title = on ? 'Split, Cut out and Delete go through every track: the clip, the narration and sounds over it, and the videos over the video, so they stay in step. Click to edit one track at a time.'
    : 'Split, Cut out and Delete touch only the clip (or the selected sound / video); what is over it stays as it is. Click to edit every track together.';
}
const patchVo = (id, body) => guard(async () => { setProject(await api('PATCH', `/api/projects/${P.name}/voiceovers/${id}`, body)); });
async function removeSel() {
  const ids = [...SELS]; if (!ids.length) return;
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/remove`, { ids, linked: LINKED() }); SELS.clear(); sel = selB = selVo = null; setProject(p); toast(`Deleted ${p.removed}${p.also ? ` and what was over ${p.removed > 1 ? 'them' : 'it'} (${p.also})` : ''} · ⌘Z undoes`); });
}
async function groupSel() {
  const ids = selSegs().map(s => s.id); if (ids.length < 2) return toast('Select two or more clips first (⇧-click a range, ⌘-click to add)');
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/group`, { ids }); setProject(p); toast(`Grouped: they now select and move together · ⇧⌘G ungroups`); });
}
// adjacent pieces of the same clip (a split, or takes cut from one file) become one seamless clip again
async function mergeSel() {
  const ids = selSegs().map(s => s.id); if (ids.length < 2) return toast('Select the pieces to join first (⇧-click a range, ⌘-click to add)');
  await guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/merge`, { ids }); setProject(p); select(p.id); toast(`Merged into one clip`); });
}
async function ungroupSel() {
  const ids = selSegs().filter(s => s.group).map(s => s.id); if (!ids.length) return toast('Nothing grouped is selected');
  await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/segments/ungroup`, { ids })); toast('Ungrouped'); });
}
const unlinkSeg = id => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/segments/${id}/unlink`); setProject(p); toast('Sound unlinked: it is its own block on A2 now — drag it, or ⌘L on it to link it back'); });
const linkVo = id => guard(async () => { const p = await api('POST', `/api/projects/${P.name}/voiceovers/${id}/link`); if (SELS.has(id)) { SELS.delete(id); SELS.add(p.seg_id); sel = p.seg_id; selVo = null; } setProject(p); toast('Sound linked back to its clip'); });
async function toggleLinkSel() {
  const segs = selSegs().filter(s => s.kind === 'clip' && s.media && s.media.has_audio), vos = selVos().filter(v => (v.kind || 'voice') === 'clip' && v.from_present);
  const toUnlink = segs.filter(s => !s.audio_unlinked), toLink = [...vos, ...segs.filter(s => s.audio_unlinked && !vos.some(v => v.id === s.audio_unlinked)).map(s => ({ id: s.audio_unlinked }))];
  if (!toUnlink.length && !toLink.length) return toast('Select a clip with sound (⌘L unlinks it) or an unlinked sound on A2 (⌘L links it back)');
  if (toUnlink.length) { for (const s of toUnlink) await unlinkSeg(s.id); }
  else for (const v of toLink) await linkVo(v.id);
}
async function moveSelection(d) {
  const moving = P.timeline.filter(s => SELS.has(s.id)).map(s => s.id); if (!moving.length) return;
  const ids = P.timeline.map(s => s.id), rest = ids.filter(i => !moving.includes(i));
  const first = ids.indexOf(moving[0]), last = ids.indexOf(moving[moving.length - 1]);
  const at = d < 0 ? rest.indexOf(ids[first - 1]) : rest.indexOf(ids[last + 1]) + 1;   // hop over the neighbour
  if ((d < 0 && first === 0) || (d > 0 && last === ids.length - 1)) return;
  rest.splice(Math.max(0, at), 0, ...moving);
  await guard(async () => { setProject(await api('POST', `/api/projects/${P.name}/reorder`, { ids: rest })); const ns = seg(); if (ns && ns.placed) seek(ns.placed.start, true); });
}
