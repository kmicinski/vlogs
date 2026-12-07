/* KrisVideos editor UI — Keyboard shortcuts, and boot. See app.js. */
'use strict';

// ================================================================== keyboard
document.addEventListener('keydown', e => {
  if (!P) return;
  const tag = e.target.tagName; const mod = isMac ? e.metaKey : e.ctrlKey;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') { if (e.key === 'Escape') e.target.blur(); return; }
  if ($('#trimBox')) { trimKey(e); return; }
  if (e.key === 'Escape') { if (sheetOpen() && !$('#recBox')) closeSheet(); else if (MK.in != null || MK.out != null) clearMarks(); else if (sel || selB || selVo || selSting || selImg || selMusic) select(null); return; }
  if (sheetOpen()) return;
  if (mod && e.key === 'Enter') { e.preventDefault(); startRender(e.shiftKey ? 'render' : 'preview'); return; }
  if (mod && e.key.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
  if (mod && e.key === 'n') { e.preventDefault(); newProjectSheet(); return; }
  if (mod && (e.key === '=' || e.key === '+')) { e.preventDefault(); $('#zoomIn').click(); return; }
  if (mod && e.key === '-') { e.preventDefault(); $('#zoomOut').click(); return; }
  if (mod && e.key === '0') { e.preventDefault(); $('#zoomFit').click(); return; }
  if (mod && e.key.toLowerCase() === 'k') { e.preventDefault(); ctxActions.split(); return; }   // Premiere's "add edit"
  if (mod && e.key.toLowerCase() === 'a') { e.preventDefault(); selectAll(); return; }
  if (mod && e.key.toLowerCase() === 'g') { e.preventDefault(); e.shiftKey ? ungroupSel() : groupSel(); return; }
  if (mod && e.key.toLowerCase() === 'j') { e.preventDefault(); mergeSel(); return; }
  if (mod && e.key.toLowerCase() === 'l') { e.preventDefault(); toggleLinkSel(); return; }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const s = seg(); const fr = 1 / ((P.layout && P.layout.fps) || 30);
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  switch (k) {
    case ' ': e.preventDefault(); togglePlay(); break;
    case 'i': setMark('in', T); break;
    case 'o': setMark('out', T); break;
    case 'x': markClip(); break;
    case 'k': keepRange(); break;
    case 'm': toggleMarker(); break;
    case ',': jumpMarker(-1); break;
    case '.': jumpMarker(1); break;
    case 's': case 'c': ctxActions.split(); break;
    case 'b': overKey(); break;
    case 'q': ctxActions.trimStart(); break;
    case 'w': ctxActions.trimEnd(); break;
    case 't': ctxActions.title(); break;
    case 'r': openRecorder('clip'); break;
    case 'p': openPicker(); break;
    case 'n': openNarrate(); break;      // the voice recorder (narrate.js; while it is open it takes N itself: record)
    case 'f': { const c = $('#canvas'); document.fullscreenElement ? document.exitFullscreen() : c.requestFullscreen && c.requestFullscreen(); break; }
    case '?': showHelp(); break;
    case 'Backspace': case 'Delete': e.preventDefault(); if (markRange()) cutRange(); else if (SELS.size > 1) removeSel(); else if (s) $('#segDelete').click(); else if (selImg) deleteImage(selImg); else if (selB && $('#bDel')) $('#bDel').click(); else if (selVo) $('#voDel').click(); else if (selSting) $('#stDel').click(); break;
    case 'ArrowLeft': e.preventDefault(); stop(); seek(T - (e.shiftKey ? 1 : fr), true); break;
    case 'ArrowRight': e.preventDefault(); stop(); seek(T + (e.shiftKey ? 1 : fr), true); break;
    case 'Home': seek(0, true); break;
    case 'End': seek(total(), true); break;
    case 'ArrowUp': case 'ArrowDown': { if (!P.timeline.length) break; e.preventDefault(); const i = P.timeline.findIndex(x => x.id === sel); const n = clamp(i + (e.key === 'ArrowUp' ? -1 : 1), 0, P.timeline.length - 1); select(P.timeline[n].id, { range: e.shiftKey, toggle: e.shiftKey }); seek(P.timeline[n].placed.start, true); break; }
    case '[': if (SELS.size > 1) moveSelection(-1); else if (s) $('#segUp').click(); break;
    case ']': if (SELS.size > 1) moveSelection(1); else if (s) $('#segDown').click(); break;
  }
});
document.addEventListener('fullscreenchange', () => VP.fitCanvas());
window.addEventListener('resize', () => { if (P) { renderTimeline(); VP.fitCanvas(); } });

// ================================================================== boot
// `?record` (or `?record=screen` / `?record=voiceover`) is the quick-capture launch: open today's vlog
// (made with the intro if it doesn't exist yet), put the playhead at the end so takes pile up in order,
// and open the recorder with the camera live. The Mac's "Record vlog" launcher opens this URL.
// `?record=voiceover` opens the voice recorder instead (the same strip as N; the playhead goes to the first clip).
async function quickRecord(mode) {
  const d = new Date(), today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const list = await api('GET', '/api/projects');
  if (!list.some(p => p.name === today)) await api('POST', '/api/projects', { name: today, opening: true });
  await loadProjects(today);
  if (mode === 'voiceover') return openNarrate();
  seek(total(), true);
  await openRecorder(mode === 'screen' ? 'screen' : 'clip');
}
(async () => {
  const q = new URLSearchParams(location.search);
  if (!q.has('record')) return guard(loadProjects);
  history.replaceState(null, '', location.pathname);   // a reload is then an ordinary launch
  await guard(() => quickRecord(q.get('record')));
})();
