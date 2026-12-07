/* KrisVideos editor UI — Render jobs and export; the script, settings, project, rename, new-vlog and help sheets. See app.js. */
'use strict';

// ================================================================== jobs / render / export
function watchJob(j, onDone) {
  job = j; const bar = $('#jobBar'); bar.classList.remove('hidden'); $('#doneBar').classList.add('hidden');
  $('#exportBtn').disabled = true; clearInterval(pollTimer);
  const label = { preview: 'Rendering preview', render: 'Exporting', import: 'Importing', firstpass: 'First pass' }[j.kind] || j.kind;
  const t0 = Date.now();
  pollTimer = setInterval(async () => {
    try { j = await api('GET', `/api/jobs/${j.id}`); } catch { return; }
    const pct = Math.round(j.progress * 100); const el = (Date.now() - t0) / 1000; const eta = j.progress > 0.05 && j.kind !== 'firstpass' ? Math.round(el / j.progress - el) : null;   // a first pass says its own
    $('#jobBar .fill').style.width = `${pct}%`;
    $('#jobBar .msg').textContent = `${label} · ${pct}%${eta != null && eta > 1 ? ` · about ${eta}s left` : ''}${j.message ? ' · ' + j.message : ''}`;
    if (j.status !== 'running') {
      clearInterval(pollTimer); job = null; bar.classList.add('hidden'); $('#exportBtn').disabled = false;
      if (j.status === 'error') toast(`${label} failed: ${j.error.split('\n').slice(-2).join(' ')}`, true);
      else if (j.status === 'cancelled') toast('Cancelled');
      else { if (j.kind !== 'firstpass') (j.warnings || []).forEach(w => toast(w, true)); if (onDone) await onDone(j); }   // a first pass shows its warnings in its result
    }
  }, 400);
}
$('#jobCancel').onclick = () => job && api('POST', `/api/jobs/${job.id}/cancel`);
function startRender(kind) {
  if (!P.timeline.length) return toast('Nothing to render yet');
  stop();
  if (job && job.kind === kind && job.status === 'running') return toast(kind === 'render' ? 'Already exporting — it carries on' : 'Already rendering');
  guard(async () => { const j = await api('POST', `/api/projects/${P.name}/${kind}`); watchJob(j, jobDone(kind, T)); });
}
const PRESETS = [
  { label: 'Share · 1080p H.264', desc: 'iMessage / AirDrop friendly', output: { resolution: 1080, codec: 'h264', quality: 'high', hdr: false } },
  { label: 'Small · 720p H.264', desc: 'smaller file', output: { resolution: 720, codec: 'h264', quality: 'medium', hdr: false } },
  { label: 'High quality · 1080p HEVC', desc: 'better quality per MB', output: { resolution: 1080, codec: 'hevc', quality: 'high', hdr: false } },
  { label: 'HDR · 1080p HEVC', desc: 'iPhone HDR clips keep their look (YouTube, iPhone, Mac)', output: { resolution: 1080, codec: 'hevc', quality: 'high', hdr: true } },
  { label: '4K · HEVC', desc: 'only if the clips are 4K', output: { resolution: 2160, codec: 'hevc', quality: 'high', hdr: false } },
  { label: '4K · HDR HEVC', desc: '4K clips, HDR kept', output: { resolution: 2160, codec: 'hevc', quality: 'high', hdr: true } },
];
$('#exportBtn').onclick = e => {
  const cur = P.output;
  popover(e.currentTarget, [{ label: 'Preview render', k: 'half size, quick · ⌘⏎', fn: () => startRender('preview') }, '-', ...PRESETS.map(pr => ({ label: pr.label, k: pr.desc, sel: pr.output.resolution === cur.resolution && pr.output.codec === cur.codec && pr.output.quality === cur.quality && !!pr.output.hdr === !!cur.hdr, fn: () => guard(async () => { await patchProject({ output: pr.output }); startRender('render'); }) }))]);
};
$('#revealBtn').onclick = async () => { if (!P.final) return; if (await isRemote()) downloadUrl(P.final.url, P.final.path.split('/').pop()); else api('POST', '/api/reveal', { path: P.final.path }); };
$('#openBtn').onclick = async () => { if (!P.final) return; if (await isRemote()) window.open(P.final.url, '_blank'); else api('POST', '/api/open', { path: P.final.path }); };
isRemote().then(r => { if (r) $('#revealBtn').textContent = 'Download'; }).catch(() => { });
$('#doneClose').onclick = () => $('#doneBar').classList.add('hidden');

// ================================================================== script / settings / projects / help
function openScript() {
  sheet(`<h2>Script <span class="muted" style="font-weight:400;font-size:12px">project.yaml · ⌘⏎ to apply</span></h2><textarea id="script" spellcheck="false">${esc(P.yaml)}</textarea>
    <div class="foot"><button class="link muted" id="showCmd">ffmpeg command</button><span class="spacer"></span><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Apply</button></div>`, { wide: true });
  $('#s_ok').onclick = () => guard(async () => { setProject(await api('PUT', `/api/projects/${P.name}/yaml`, { yaml: $('#script').value })); closeSheet(); toast('Applied'); });
  $('#script').onkeydown = e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') { e.preventDefault(); $('#s_ok').click(); } if (e.key === 'Tab') { e.preventDefault(); document.execCommand('insertText', false, '  '); } };
  $('#showCmd').onclick = () => guard(async () => { const r = await api('GET', `/api/projects/${P.name}/command`); sheet(`<h2>ffmpeg command</h2><pre>${esc(r.command)}</pre><div class="foot"><button class="pill" data-close>Close</button></div>`, { wide: true }); });
}
$('#gearBtn').onclick = () => openSettings('vlog');
async function openSettings(tab) {
  const s = await api('GET', '/api/settings');
  const opt = (vals, cur) => vals.map(v => `<option ${String(v) === String(cur) ? 'selected' : ''}>${v}</option>`).join('');
  const o = P ? P.output : {}, st = P ? P.style : {}, a = P ? P.audio : {};
  sheet(`<div class="tabs"><button class="tab ${tab === 'vlog' ? 'active' : ''}" data-t="vlog" ${P ? '' : 'disabled'}>This vlog</button><button class="tab ${tab === 'app' ? 'active' : ''}" data-t="app">App & Immich</button></div>
    <div id="setVlog" class="${tab === 'vlog' ? '' : 'hidden'}">
      ${field('Title', `<div class="inline"><input type="text" id="v_title" value="${esc(P ? P.title : '')}"><button class="link" id="v_rename" title="title, day and folder">Day / folder…</button></div>`)}
      <div class="inline">${field('Orientation', `<select id="v_or">${opt(['auto', 'portrait', 'landscape', 'square'], o.orientation)}</select>`)}${field('Transitions', `<select id="v_tr">${opt(['cut', 'fade', 'dip'], st.transition)}</select>`)}${field('Length (s)', `<input type="number" id="v_trd" step="0.1" min="0.1" value="${st.transition_duration}">`)}</div>
      <div class="inline">${field('Fade in (s)', `<input type="number" id="v_fi" step="0.1" min="0" value="${st.fade_in}">`)}${field('Fade out (s)', `<input type="number" id="v_fo" step="0.1" min="0" value="${st.fade_out}">`)}${field('FPS', `<select id="v_fps">${opt([24, 30, 60], o.fps)}</select>`)}</div>
      ${field('Title cards', `<div class="inline"><input type="color" id="v_bg" value="${st.title_bg}" title="background"><input type="color" id="v_fg" value="${st.title_fg}" title="text"><input type="color" id="v_ac" value="${st.title_accent}" title="subtitle / accent"><input type="text" id="v_font" value="${esc(st.font)}" placeholder="font family"></div>`)}
      <div class="inline">${field('Music credits appear', `<select id="v_cpos">${[['tl', 'top left'], ['tr', 'top right'], ['bl', 'bottom left'], ['br', 'bottom right']].map(([v, l]) => `<option value="${v}" ${(st.credit_position || 'tl') === v ? 'selected' : ''}>${l}</option>`).join('')}</select>`)}${field('for (s)', `<input type="number" id="v_csec" step="0.5" min="1" value="${st.credit_seconds ?? 6}">`)}</div>
      <div class="check"><input type="checkbox" id="v_norm" ${a.normalize ? 'checked' : ''}><label for="v_norm">Normalize final loudness</label></div>
      <div class="check"><input type="checkbox" id="v_match" ${a.match_levels ? 'checked' : ''}><label for="v_match">Match clip & voice levels</label></div>
      <div class="check"><input type="checkbox" id="v_polish" ${a.polish !== false ? 'checked' : ''}><label for="v_polish">Polish voices (denoise, de-ess, EQ, compress every clip and narration; the inspector's <i>Voice</i> overrides it per clip)</label></div>
      ${field('Noise reduction (dB)', `<input type="number" id="v_denoise" step="1" min="0" max="30" value="${a.denoise ?? 10}" style="width:80px">`)}
      ${field('Cameras', `<button class="link" id="v_calib" title="Measure a webcam's barrel distortion with the printed checkerboard; saved per camera, applied to every take from it">⌖ Straighten a camera lens…</button>`)}
      <div class="actions"><button class="link" id="openFolder">Open project folder</button><span class="spacer"></span><button class="link danger" id="delProj">Delete this vlog…</button></div>
    </div>
    <div id="setApp" class="${tab === 'app' ? '' : 'hidden'}">
      ${field('Immich URL', `<input id="s_url" type="text" value="${esc(s.immich_url)}" placeholder="http://immich.local:2283">`)}
      ${field('Immich API key', `<input id="s_key" type="password" value="${esc(s.immich_api_key)}" placeholder="Immich → Account settings → API keys">`)}
      ${field('Vlogs folder', `<input id="s_dir" type="text" value="${esc(s.vlogs_dir)}">`)}
      ${field('Masthead image (shown before the opening card)', `<div class="inline"><input id="s_mast" type="text" value="${esc(s.masthead_image)}" placeholder="optional path to an image"><button class="link" id="s_mastPick">Choose…</button></div>`)}
      <div class="inline">${field('Opening card kicker', `<input id="s_kick" type="text" value="${esc(s.default_title_kicker)}" placeholder="e.g. Daily Vlogs">`)}${field('Masthead (s)', `<input id="s_ms" type="number" step="0.5" min="0.5" value="${s.intro_masthead_seconds}">`)}${field('Date card (s)', `<input id="s_ts" type="number" step="0.5" min="0.5" value="${s.intro_title_seconds}">`)}${field('Black hold (s)', `<input id="s_hold" type="number" step="0.5" min="0" value="${s.intro_black_hold}">`)}</div>
      ${field('Intro music sting (plays over masthead + date card)', `<div class="inline"><input id="s_sting" type="text" value="${esc(s.intro_sting)}" placeholder="optional path to a song"><button class="link" id="s_stingPick">Choose…</button></div>`)}
      <div class="inline">${field('Start in the song', `<input id="s_stingStart" type="text" value="${fmt(s.intro_sting_start || 0, 2)}">`)}${field('Sting volume', `<input id="s_stingVol" type="number" step="0.05" min="0" max="1.5" value="${s.intro_sting_volume}">`)}</div>
      ${field('Opening card subtitle', `<input id="s_sub" type="text" value="${esc(s.default_title_subtitle)}" placeholder="e.g. a daily vlog">`)}
      ${field('Default music', `<input id="s_music" type="text" value="${esc(s.default_music)}" placeholder="optional path">`)}
      <div class="inline">${field('Default orientation', `<select id="s_or">${opt(['auto', 'portrait', 'landscape', 'square'], s.default_orientation)}</select>`)}${field('Default transition', `<select id="s_tr">${opt(['cut', 'fade', 'dip'], s.default_transition)}</select>`)}</div>
      <p class="muted">${esc(s.config_file)}</p>
    </div>
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Save</button></div>`);
  $$('.tabs .tab').forEach(b => b.onclick = () => { $$('.tabs .tab').forEach(x => x.classList.toggle('active', x === b)); $('#setVlog').classList.toggle('hidden', b.dataset.t !== 'vlog'); $('#setApp').classList.toggle('hidden', b.dataset.t !== 'app'); });
  $('#s_mastPick').onclick = () => guard(async () => { const r = await pickPaths('image'); if (r.paths[0]) $('#s_mast').value = r.paths[0]; });
  $('#s_stingPick').onclick = () => guard(async () => { const r = await pickPaths('music'); if (r.paths[0]) $('#s_sting').value = r.paths[0]; });
  if ($('#v_calib')) $('#v_calib').onclick = () => openCalibration('');
  if (P) { $('#v_rename').onclick = () => { closeSheet(); renameSheet(); }; $('#openFolder').onclick = async () => { if (await isRemote()) toast(`On the server: ${P.folder}`); else api('POST', '/api/open', { path: P.folder }); }; $('#delProj').onclick = () => { if (!confirm(`Move “${P.name}” to the Trash?`)) return; guard(async () => { await api('DELETE', `/api/projects/${P.name}`); closeSheet(); localStorage.removeItem('kv.project'); P = null; await loadProjects(); }); }; }
  $('#s_ok').onclick = () => guard(async () => {
    await api('PUT', '/api/settings', { immich_url: $('#s_url').value, immich_api_key: $('#s_key').value, vlogs_dir: $('#s_dir').value, default_title_subtitle: $('#s_sub').value, default_title_kicker: $('#s_kick').value, masthead_image: $('#s_mast').value, intro_black_hold: +$('#s_hold').value || 0, intro_masthead_seconds: +$('#s_ms').value || 2.5, intro_title_seconds: +$('#s_ts').value || 2, intro_sting: $('#s_sting').value, intro_sting_start: parseTime($('#s_stingStart').value), intro_sting_volume: +$('#s_stingVol').value || 0, default_music: $('#s_music').value, default_orientation: $('#s_or').value, default_transition: $('#s_tr').value });
    if (P && $('#v_title').value.trim() && $('#v_title').value.trim() !== P.title) setProject((await api('POST', `/api/projects/${P.name}/rename`, { title: $('#v_title').value.trim() })).project);
    if (P) await api('PATCH', `/api/projects/${P.name}`, { output: { orientation: $('#v_or').value, fps: +$('#v_fps').value }, style: { transition: $('#v_tr').value, transition_duration: +$('#v_trd').value, fade_in: +$('#v_fi').value, fade_out: +$('#v_fo').value, title_bg: $('#v_bg').value, title_fg: $('#v_fg').value, title_accent: $('#v_ac').value, font: $('#v_font').value, credit_position: $('#v_cpos').value, credit_seconds: +$('#v_csec').value || 6 }, audio: { normalize: $('#v_norm').checked, match_levels: $('#v_match').checked, polish: $('#v_polish').checked, denoise: Math.max(0, +$('#v_denoise').value || 0) } });
    closeSheet(); await loadProjects(P && P.name); toast('Saved');
  });
}
$('#projBtn').onclick = async e => {
  const anchor = e.currentTarget;   // currentTarget is null once the await has yielded
  const list = await api('GET', '/api/projects');
  const today = todayIso();
  popover(anchor, [...list.slice(0, 12).map(p => ({ label: `${p.name}${p.title && p.title !== p.name ? ' · ' + p.title : ''}`, k: p.rendered ? 'exported' : `${p.segments} seg`, sel: P && p.name === P.name, fn: () => openProject(p.name) })), '-',
    ...(P ? [{ label: 'Rename this vlog…', k: 'title · date', fn: renameSheet }, { label: 'Move this vlog to today', k: today, disabled: P.date === today && (P.name === today || !isIsoDate(P.name)), fn: moveToToday }, '-'] : []),
    { label: 'New vlog…', k: '⌘N', fn: newProjectSheet }, ...(P ? ['-', { label: 'Edit the script…', k: 'project.yaml', fn: openScript }] : [])]);
};
const todayIso = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const isIsoDate = s => /^\d{4}-\d{2}-\d{2}$/.test(s || '');
const prettyDate = iso => { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || ''); return m ? new Date(+m[1], +m[2] - 1, +m[3]).toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' }) : iso; };
// rename: title, day and folder name; the server moves the opening date card and the title card along
async function renameProject(body) {
  const r = await api('POST', `/api/projects/${P.name}/rename`, body);
  closeSheet();
  if (r.name !== P.name) localStorage.setItem('kv.project', r.name);
  await loadProjects(r.name);
  return r;
}
function moveToToday() { guard(async () => { const r = await renameProject({ today: true }); toast(`Moved to ${r.project.date}${r.name !== r.project.date ? '' : ' (folder renamed too)'}`); }); }
function renameSheet() {
  if (!P) return;
  const follows = isIsoDate(P.name) && (P.name === P.date || !P.date);
  sheet(`<h2>Rename vlog</h2>
    ${field('Title', `<input id="r_title" type="text" value="${esc(P.title || '')}" placeholder="${esc(prettyDate(P.date || P.name))}">`)}
    ${field('Day', `<div class="inline"><input id="r_date" type="date" value="${esc(P.date || (isIsoDate(P.name) ? P.name : ''))}" style="flex:0 0 160px"><button class="link" id="r_today">Today</button><span class="muted" style="font-size:11px">The opening date card follows the day.</span></div>`)}
    ${field('Folder', `<div class="inline"><input id="r_name" type="text" value="${esc(P.name)}" ${follows ? 'disabled' : ''}><label class="check" style="margin:0"><input type="checkbox" id="r_follow" ${follows ? 'checked' : ''}> follows the day</label></div>`)}
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Rename</button></div>`);
  const sync = () => { if ($('#r_follow').checked) { $('#r_name').value = $('#r_date').value || P.name; $('#r_name').disabled = true; } else $('#r_name').disabled = false; };
  $('#r_follow').onchange = sync; $('#r_date').onchange = sync;
  $('#r_today').onclick = () => { $('#r_date').value = todayIso(); sync(); };
  $('#s_ok').onclick = () => guard(async () => {
    const body = {};
    const title = $('#r_title').value.trim(); if (title && title !== P.title) body.title = title;
    const date = $('#r_date').value; if (date && date !== P.date) body.date = date;
    const name = $('#r_name').value.trim(); if (name && name !== P.name) body.name = name;
    if (!Object.keys(body).length) return closeSheet();
    const r = await renameProject(body);
    toast(`Now “${r.project.title}”${r.name !== P.name ? ` in ${r.name}` : ''}`);
  });
}
$('#welcomeNew').onclick = () => newProjectSheet('day');
$('#welcomeWeek').onclick = () => newProjectSheet('week');
/* New vlog: "This week's footage" (a vlog named after the week's first day, "2026-11-21-week", titled "Week of
   Nov 21"; opens the picker on the whole week, where F makes the first pass) or "One day" (the daily vlog).
   The choice is remembered (kv.newKind). */
async function newProjectSheet(kind) {
  kind = kind === 'week' || kind === 'day' ? kind : lsGet('kv.newKind', 'week');
  const today = todayIso();
  const imm = await api('GET', '/api/immich/status').catch(() => ({ ok: false }));
  let wk = pkDefaultWeek();
  const dayTitle = new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
  sheet(`<h2>New vlog</h2>
    <div class="np-kinds">
      <button class="np-kind" data-k="week"><i class="np-ic"><svg viewBox="0 0 22 18" width="22" height="18"><rect x="1" y="1" width="20" height="16" rx="3.5" fill="none" stroke="currentColor" stroke-width="1.6"/>${[3, 5, 2, 6, 7, 4, 5].map((h, k) => `<rect x="${3.6 + k * 2.2}" y="${13 - h}" width="1.4" height="${h}" rx=".7" fill="currentColor"/>`).join('')}</svg></i><b>This week's footage</b><span id="np_wk"></span><em>Everything from the week, cut into one vlog you narrate over</em></button>
      <button class="np-kind" data-k="day"><i class="np-ic"><svg viewBox="0 0 22 18" width="22" height="18"><circle cx="11" cy="9" r="3.6" fill="currentColor"/><g stroke="currentColor" stroke-width="1.6" stroke-linecap="round">${[0, 1, 2, 3, 4, 5, 6, 7].map(k => { const a = k * Math.PI / 4, c = Math.cos(a), s = Math.sin(a); return `<line x1="${(11 + 5.8 * c).toFixed(1)}" y1="${(9 + 5.8 * s).toFixed(1)}" x2="${(11 + 7.6 * c).toFixed(1)}" y2="${(9 + 7.6 * s).toFixed(1)}"/>`; }).join('')}</g></svg></i><b>One day</b><span>${esc(dayTitle)}</span><em>The daily vlog: pick that day's clips</em></button>
    </div>
    <div class="np-week" id="np_wrow"><button class="iconbtn" id="np_prev" title="A week earlier">‹</button><span id="np_wlbl"></span><button class="iconbtn" id="np_next" title="A week later">›</button></div>
    ${field('Folder', `<input id="m_n" type="text" value="${today}">`)}${field('Title', `<input id="m_t" type="text" placeholder="${esc(dayTitle)}">`)}
    <div class="check"><input type="checkbox" id="m_o" checked><label for="m_o">Start with the intro (masthead → black → date card)</label></div>
    <div class="check" id="m_irow"><input type="checkbox" id="m_i" ${imm.ok ? 'checked' : 'disabled'}><label for="m_i"><span id="m_ilbl">Pick that day's clips</span>${imm.ok ? '' : ' <span class="muted">(Immich not connected)</span>'}</label></div>
    <div class="foot"><button class="pill" data-close>Cancel</button><button class="pill primary" id="s_ok">Create</button></div>`);
  let typed = false;
  $('#m_n').oninput = $('#m_t').oninput = () => { typed = true; };
  const paint = () => {
    $$('.np-kind').forEach(b => b.classList.toggle('on', b.dataset.k === kind));
    $('#np_wrow').classList.toggle('hidden', kind !== 'week');
    const lbl = pkRangeLabel(wk.start, wk.end);
    $('#np_wk').textContent = lbl; $('#np_wlbl').textContent = lbl;
    $('#m_ilbl').textContent = kind === 'week' ? "Pick the week's clips (then F makes the first pass)" : "Pick that day's clips";
    $('#s_ok').textContent = kind === 'week' ? 'Create and pick the week' : 'Create';
    if (!typed) {
      $('#m_n').value = kind === 'week' ? pkWeekName(wk.start) : today;
      $('#m_t').value = ''; $('#m_t').placeholder = kind === 'week' ? pkWeekTitle(wk.start) : dayTitle;
    }
  };
  $$('.np-kind').forEach(b => b.onclick = () => { kind = b.dataset.k; lsSet('kv.newKind', kind); typed = false; paint(); });
  $('#np_prev').onclick = () => { wk = { start: pkShift(wk.start, -7), end: pkShift(wk.end, -7) }; typed = false; paint(); };
  $('#np_next').onclick = () => { wk = { start: pkShift(wk.start, 7), end: pkShift(wk.end, 7) }; typed = false; paint(); };
  paint();
  $('#s_ok').onclick = () => guard(async () => {
    const trim = trimOnImport();
    const pick = $('#m_i') && $('#m_i').checked;
    const week = kind === 'week';
    const title = $('#m_t').value.trim() || (week ? pkWeekTitle(wk.start) : null);
    const r = await api('POST', '/api/projects', { name: $('#m_n').value.trim(), title, opening: $('#m_o').checked, pull_immich: false, trim });
    closeSheet(); await loadProjects(r.project.name);
    if (week && pick) openPicker({ start: wk.start, end: wk.end });
    else if (pick) openPicker(/^\d{4}-\d\d-\d\d$/.test(r.project.name) ? r.project.name : r.project.date);
  });
}
$('#helpBtn').onclick = showHelp;
function showHelp() {
  const rows = [['space', 'play / pause'], ['I / O', 'mark in / out at the playhead'], ['X', 'mark the whole clip under the playhead'], ['⌫', 'cut out the marked part (no marks: delete the selected segment)'], ['K', 'keep only the marked part of the clip(s)'], ['S', 'split everything under the playhead: clip, narration, videos over the video (also C, ⌘K; ⛓ All tracks off = just the clip)'], ['B', 'put the selected clip(s) over the video at the playhead (track V2) / a selected V2 video back into the main track'], ['Q / W', 'trim the clip\'s start / end to the playhead'], ['T', 'cut to a title card here'], ['← →', 'step one frame (⇧ for a second)'], ['↑ ↓', 'select previous / next segment (⇧ extends the selection)'], ['⇧-click / ⌘-click', 'select a range of clips / add or take out one (groups come along)'], ['⌘A', 'select every clip'], ['⌘G / ⇧⌘G', 'group the selected clips so they select and move together / ungroup'], ['⌘J', 'merge the selected pieces of a clip back into one seamless clip'], ['⌘L', 'unlink a clip\'s sound from its picture (it gets its own block on A2) / link it back'], ['[ ]', 'move the selected segment(s)'], ['R', 'make clips: record the camera or the screen, clip after clip (R starts and stops one, Space while recording drops a marker, esc goes back to Mix)'], ['N', 'voiceover: opens the recorder under the player, N again records over the marked part / the selected clips / from the playhead (Space ends the take, ⇧N redoes it, L listens, esc closes)'], ['M', 'add / remove a marker at the playhead'], [', .', 'jump to the previous / next marker'], ['⌘V', 'paste a picture over the video at the playhead'], ['⌘Z / ⇧⌘Z', 'undo / redo'], ['⌘+ ⌘− ⌘0', 'zoom the timeline / fit'], ['esc', 'clear the marks / deselect / close'], ['F', 'fullscreen player'], ['⌘⏎', 'render preview'], ['⇧⌘⏎', 'export'], ['⌘N', 'new vlog']];
  sheet(`<h2>Keyboard</h2><div class="kbd-grid">${rows.map(([k, d]) => `<kbd>${k}</kbd><span>${d}</span>`).join('')}</div><p class="muted" style="margin-top:14px">Click the ruler to jump there (the faint red line shows where a click lands); drag the red playhead, or drag on the ruler while paused, to scrub — while playing, the playhead only moves when you let go. Shift-drag the ruler to mark a range and drag its edges to adjust it. Double-click a clip to re-trim it against the whole source. Pictures over the video sit on the pink lane above the clips: drag them to move, drag their ends to change how long they show, and drag them on the video to place them (corners resize). Drag the blue handles on a selected clip to trim, drag blocks to reorder. Music lives on the orange lane, anchored to the clips: splitting a clip keeps the song playing over both halves; select the music and use <b>✂ Split at playhead</b> to make pieces you can fade or delete on their own. <b>Log / Linear</b> switches how wide clips are drawn; ⌘-scroll zooms.</p><div class="foot"><button class="pill" data-close>Close</button></div>`);
}
