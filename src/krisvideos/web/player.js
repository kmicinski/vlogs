/* KrisVideos editor UI — The live player: the timeline played from clip proxies (VP), with music and narration (AUD), and the transport. See app.js. */
'use strict';

// ================================================================== audio layers (music + narration) for live mode
const AUD = (() => {
  let music = null, vos = [], stings = [];
  function reset() { if (music) { music.pause(); music.remove(); music = null; } vos.forEach(v => { v.el.pause(); v.el.remove(); }); vos = []; stings.forEach(x => { x.el.pause(); x.el.remove(); }); stings = []; }
  // Every edit brings a new project: the <audio> elements are kept for the files still in it (keyed by url) instead of
  // being torn down and made again — each remake restarted the browser's fetch of every layer's file, and an unlinked
  // camera take's sound is the take itself (hundreds of MB), so every move of a block hit the disk and the network again.
  function projectChanged() {
    // several layers can play the same file (a take's sound in pieces under the camera's picture): one element each
    const pool = new Map();
    const give = el => { const l = pool.get(el.dataset.url); if (l) l.push(el); else pool.set(el.dataset.url, [el]); };
    if (music) give(music);
    for (const x of vos) give(x.el);
    for (const x of stings) give(x.el);
    const take = (url, loop) => {
      const l = pool.get(url); let el = l && l.length ? l.shift() : null;
      if (!el) { el = document.createElement('audio'); el.dataset.url = url; el.src = url; el.preload = 'auto'; document.body.appendChild(el); }
      else el.pause();
      el.loop = !!loop; return el;
    };
    music = null; vos = []; stings = [];
    if (P.music && P.music.file) music = take(`/api/projects/${P.name}/music`, true);
    for (const v of P.voiceovers || []) { if (!v.url) continue; vos.push({ v, el: take(v.url, false) }); }
    for (const m of P.stings || []) { if (!m.url || m.at == null) continue; stings.push({ m, el: take(m.url, m.loop) }); }
    for (const l of pool.values()) for (const el of l) { el.pause(); el.remove(); }     // elements no layer uses any more
  }
  // fade envelope of a sting at timeline time t (0..1)
  function stingEnv(m, t) {
    const len = m.end - m.at, off = t - m.at; if (off < 0 || off >= len) return 0;
    const fi = Math.min(m.fade_in || 0, len / 2), fo = Math.min(m.fade_out || 0, len / 2);
    let g = 1; if (fi > 0 && off < fi) g = off / fi; if (fo > 0 && off > len - fo) g = Math.min(g, (len - off) / fo); return clamp(g, 0, 1);
  }
  // returns duck factors for the current clip: {clip, music}
  function sync(t, play) {
    let voActive = false, anyVoDuck = false;
    for (const { v, el } of vos) {
      const spd = v.speed || 1;      // narration or a clip's sound unlinked from its picture: the part of its file from `in`, at its speed
      const active = t >= v.at && t < v.at + (v.duration || 0) && spd <= 16 && !(LIVE.noVoice && v.kind !== 'clip');
      if (active) { voActive = true; if (v.duck_clips) anyVoDuck = true; }
      const want = (v.in || 0) + (t - v.at) * spd;
      if (play && active) {
        VP.route(el, v.channel_effective, v.polished ? { pregain: v.pregain } : null); try { el.playbackRate = clamp(spd, 0.0625, 16); } catch { }
        el.volume = clamp(v.volume * gainFactor(v), 0, 1);
        if (el.paused || Math.abs(el.currentTime - want) > 0.35 * Math.max(1, spd)) { try { el.currentTime = Math.max(0, want); } catch { } el.play().catch(() => { }); }
      }
      else {
        if (!el.paused) el.pause();
        // the next piece of sound is cued to its first moment ahead of time, so one piece hands over to the next without a gap
        if (play && v.at > t && v.at - t < 3 && Math.abs(el.currentTime - (v.in || 0)) > 0.05) { try { el.currentTime = v.in || 0; } catch { } }
      }
    }
    const L = locate(t); const speech = L && L.seg.kind === 'clip' && !L.seg.mute && L.seg.media && L.seg.media.has_audio;
    let stingActive = false;
    for (const { m, el } of stings) {
      const env = stingEnv(m, t), active = env > 0;
      if (active) stingActive = true;
      let want = (m.start || 0) + (t - m.at); if (m.loop && el.duration) want = want % el.duration;
      const duck = (m.duck !== false && (speech || voActive)) ? 0.35 : 1;
      if (play && active) { el.volume = clamp(m.volume * env * duck, 0, 1); if (el.paused || Math.abs(el.currentTime - want) > 0.35) { try { el.currentTime = Math.max(0, want); } catch { } el.play().catch(() => { }); } }
      else if (!el.paused) el.pause();
    }
    if (music) {
      const duck = (P.music.duck && (speech || voActive || stingActive)) ? 0.35 : 1;
      music.volume = clamp(P.music.volume * duck, 0, 1);
      if (play) { const want = (t + (P.music.start || 0)); if (music.paused || (music.duration && Math.abs(((music.currentTime - want) % music.duration)) > 0.5)) { try { music.currentTime = music.duration ? want % music.duration : want; } catch { } music.play().catch(() => { }); } }
      else if (!music.paused) music.pause();
    }
    return { clip: anyVoDuck || LIVE.duck ? 0.35 : 1 };
  }
  function pause() { if (music) music.pause(); vos.forEach(x => x.el.pause()); stings.forEach(x => x.el.pause()); }
  return { reset, projectChanged, sync, pause };
})();

// ================================================================== virtual player
const VP = (() => {
  const videos = [$('#vA'), $('#vB')], cards = [$('#cardA'), $('#cardB')];
  cards.forEach(c => c.classList.add('tcard'));
  const owner = new Map();   // element -> segment id it currently shows
  let rendered = false;
  const useRendered = () => !LIVE.forceLive && !!(P && P.preview && !P.preview.stale);
  const setSrc = (v, url) => { if (v.dataset.url !== url) { v.dataset.url = url; v.src = url; v.load(); } };
  // channel routing for one-sided takes (a mic on the right channel only): the element plays through Web
  // Audio and the chosen channel is copied to both ears, like render.py's pan filter. An element is hooked
  // the first time a clip needs it and keeps playing through the context from then on.
  const MIX = { stereo: [[1, 0], [0, 1]], left: [[1, 0], [1, 0]], right: [[0, 1], [0, 1]], mix: [[.5, .5], [.5, .5]] };   // [ear][source channel]
  // Voice polish, approximated live: the pre-gain and the EQ of media.voice_chain (highpass 90 Hz, -2.5 dB
  // at 250 Hz, +2 dB at 3 kHz, +1.5 dB above 9 kHz); the denoiser, de-esser and compressor only exist in
  // the render, and the level comes from the loudness measured after the real chain (s.lufs).
  const EQ = [['highpass', 90, 0.7, 0], ['peaking', 250, 1.2, -2.5], ['peaking', 3000, 1.4, 2], ['highshelf', 9000, 0.7, 1.5]];
  let actx = null; const routes = new Map();
  // ---- live lens correction. A clip whose camera has a `lenses` entry (segment.lens_effective) is drawn
  // through a WebGL twin of its <video>: a canvas laid over the element that samples each frame with ffmpeg's
  // lenscorrection model (same k1/k2, r² = 4(dx²+dy²)/(w²+h²) from the centre), so the player shows what the
  // export will. The <video> keeps playing underneath with visibility: hidden; fades still work because the
  // canvas copies the element's opacity every frame. `lensOverride` lets the inspector's sliders preview live.
  const LENS_VS = 'attribute vec2 p; varying vec2 uv; void main(){ uv = p * 0.5 + 0.5; gl_Position = vec4(p, 0.0, 1.0); }';
  const LENS_FS = `precision highp float; varying vec2 uv; uniform sampler2D tex; uniform vec2 box; uniform vec4 content; uniform vec2 vsize; uniform float k1; uniform float k2; uniform float mirror;
    void main(){
      vec2 bp = vec2(mirror > 0.5 ? 1.0 - uv.x : uv.x, 1.0 - uv.y) * box;
      vec2 vp = (bp - content.xy) / content.zw * vsize;
      if (vp.x < 0.0 || vp.y < 0.0 || vp.x > vsize.x || vp.y > vsize.y) { gl_FragColor = vec4(0.0); return; }
      vec2 c = vsize * 0.5; vec2 off = vp - c;
      float r2 = 4.0 * dot(off, off) / dot(vsize, vsize);
      float m = 1.0 + k1 * r2 + k2 * r2 * r2;
      vec2 sp = c + off * m;
      if (sp.x < 0.0 || sp.y < 0.0 || sp.x > vsize.x || sp.y > vsize.y) { gl_FragColor = vec4(0.0, 0.0, 0.0, 1.0); return; }
      gl_FragColor = texture2D(tex, sp / vsize);
    }`;
  const twins = new Map(); let lensRaf = 0; const lensOverrides = new Map();
  function lensTwin(video) {
    let st = twins.get(video); if (st) return st;
    const cv = document.createElement('canvas'); cv.className = 'lensgl hidden'; video.insertAdjacentElement('afterend', cv);
    const gl = cv.getContext('webgl', { premultipliedAlpha: false, alpha: true, antialias: false, preserveDrawingBuffer: true });
    if (!gl) { st = { cv, gl: null, k: null }; twins.set(video, st); return st; }
    const sh = (type, src) => { const h = gl.createShader(type); gl.shaderSource(h, src); gl.compileShader(h); if (!gl.getShaderParameter(h, gl.COMPILE_STATUS)) console.error(gl.getShaderInfoLog(h)); return h; };
    const prog = gl.createProgram(); gl.attachShader(prog, sh(gl.VERTEX_SHADER, LENS_VS)); gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, LENS_FS)); gl.linkProgram(prog); gl.useProgram(prog);
    const buf = gl.createBuffer(); gl.bindBuffer(gl.ARRAY_BUFFER, buf); gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, 'p'); gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    const tex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    const u = {}; for (const n of ['box', 'content', 'vsize', 'k1', 'k2', 'mirror']) u[n] = gl.getUniformLocation(prog, n);
    st = { cv, gl, u, k: null, fit: 'contain', dirty: true, lastT: -1 };
    for (const ev of ['seeked', 'loadeddata', 'resize']) video.addEventListener(ev, () => { st.dirty = true; });
    twins.set(video, st);
    return st;
  }
  function lensDraw(video, st) {
    const { cv, gl } = st;
    const hidden = video.classList.contains('hidden') || !st.k;
    cv.classList.toggle('hidden', hidden);
    if (hidden) return;
    const cs = getComputedStyle(video);
    if (cs.position === 'absolute') {
      cv.style.left = video.style.left; cv.style.top = video.style.top; cv.style.width = video.style.width; cv.style.height = video.style.height;
      cv.style.right = video.style.right; cv.style.bottom = video.style.bottom; cv.style.transform = video.style.transform.replace(/\s*scaleX\(-1\)/, '');
    } else {   // a video in normal flow (the recorder's preview): the twin covers its box inside the same parent
      const par = video.parentElement; if (par && getComputedStyle(par).position === 'static') par.style.position = 'relative';
      cv.style.position = 'absolute'; cv.style.left = `${video.offsetLeft}px`; cv.style.top = `${video.offsetTop}px`; cv.style.width = `${video.offsetWidth}px`; cv.style.height = `${video.offsetHeight}px`;
      cv.style.right = cv.style.bottom = 'auto'; cv.style.transform = ''; cv.style.borderRadius = cs.borderRadius;
    }
    cv.style.opacity = cs.opacity; cv.style.zIndex = cs.zIndex === 'auto' ? '' : cs.zIndex;
    const mt = cs.transform, mirrored = mt && mt !== 'none' && parseFloat(mt.slice(mt.indexOf('(') + 1)) < 0;
    if (video.readyState < 2 || !video.videoWidth) return;
    const moving = !video.paused && !video.ended;
    if (!moving && !st.dirty && video.currentTime === st.lastT) return;
    st.dirty = false; st.lastT = video.currentTime;
    const r = cv.getBoundingClientRect(); if (!r.width || !r.height) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1), W = Math.min(1920, Math.round(r.width * dpr)), H = Math.round(W * r.height / r.width);
    if (cv.width !== W || cv.height !== H) { cv.width = W; cv.height = H; }
    gl.viewport(0, 0, W, H);
    const vw = video.videoWidth, vh = video.videoHeight, sc = (st.fit === 'cover' ? Math.max : Math.min)(r.width / vw, r.height / vh);
    const cw = vw * sc, ch = vh * sc;
    gl.uniform2f(st.u.box, r.width, r.height); gl.uniform4f(st.u.content, (r.width - cw) / 2, (r.height - ch) / 2, cw, ch); gl.uniform2f(st.u.vsize, vw, vh);
    gl.uniform1f(st.u.k1, st.k.k1 || 0); gl.uniform1f(st.u.k2, st.k.k2 || 0); gl.uniform1f(st.u.mirror, mirrored ? 1 : 0);
    try { gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, video); } catch { return; }
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }
  function lensLoop() {
    lensRaf = 0; let any = false;
    for (const [video, st] of twins) {
      if (!video.isConnected) { st.cv.remove(); twins.delete(video); continue; }   // a sheet's video that went away with it
      if (!st.gl) continue; if (st.k) any = true; lensDraw(video, st);
    }
    if (any) lensRaf = requestAnimationFrame(lensLoop);
  }
  // show `video` corrected with k ({k1, k2}) or plainly (null); `fit` is its object-fit
  function lensApply(video, k, fit = 'contain') {
    const on = !!(k && (Math.abs(k.k1 || 0) > 1e-6 || Math.abs(k.k2 || 0) > 1e-6));
    if (!on && !twins.has(video)) return;
    const st = lensTwin(video);
    if (!st.gl) return;
    st.k = on ? k : null; st.fit = fit; st.dirty = true;
    video.style.visibility = on ? 'hidden' : '';
    if (!on) st.cv.classList.add('hidden');
    else if (!lensRaf) lensRaf = requestAnimationFrame(lensLoop);
  }
  const lensFor = s => lensOverrides.has(s.id) ? lensOverrides.get(s.id) : s.lens_effective;
  function lensOverride(segId, k) { if (k) lensOverrides.set(segId, k); else lensOverrides.delete(segId); for (const st of twins.values()) st.dirty = true; sync(T, true); }
  function route(el, mode, fx) {
    mode = MIX[mode] ? mode : 'stereo';
    const pre = fx ? Math.pow(10, (fx.pregain || 0) / 20) : 1;
    let r = routes.get(el);
    if (!r) {
      if (mode === 'stereo' && !fx) return;
      try {
        actx = actx || new AudioContext();
        const src = actx.createMediaElementSource(el), sp = actx.createChannelSplitter(2), mg = actx.createChannelMerger(2);
        src.connect(sp);
        const gains = [[null, null], [null, null]];
        for (let o = 0; o < 2; o++) for (let i = 0; i < 2; i++) { const g = actx.createGain(); sp.connect(g, i); g.connect(mg, 0, o); gains[o][i] = g; }
        const preG = actx.createGain(); let last = mg.connect(preG);
        const eq = EQ.map(([type, f, q]) => { const b = actx.createBiquadFilter(); b.type = type; b.frequency.value = f; b.Q.value = q; b.gain.value = 0; last = last.connect(b); return b; });
        last.connect(actx.destination);
        r = { gains, preG, eq, mode: '', fx: null }; routes.set(el, r);
      } catch (e) { console.warn('audio routing unavailable', e); routes.set(el, { gains: null, mode }); return; }
    }
    if (actx && actx.state === 'suspended') actx.resume().catch(() => { });
    if (!r.gains) return;
    if (r.mode !== mode) { r.mode = mode; for (let o = 0; o < 2; o++) for (let i = 0; i < 2; i++) r.gains[o][i].gain.value = MIX[mode][o][i]; }
    const on = !!fx;
    if (r.fx !== on || r.preG.gain.value !== pre) {
      r.fx = on; r.preG.gain.value = pre;
      r.eq.forEach((b, i) => { b.gain.value = on ? EQ[i][3] : 0; if (EQ[i][0] === 'highpass') b.frequency.value = on ? EQ[i][1] : 1; });
    }
  }
  function reset() { for (const v of videos) { v.pause(); v.removeAttribute('src'); v.dataset.url = ''; v.load(); v.classList.add('hidden'); } cards.forEach(c => c.classList.add('hidden')); owner.clear(); paintLayers(-1); paintCredits(-1); syncPip(null); syncLayers(-1); }
  // keep a <video> on `want` at `rate`: the browser plays up to 16×, anything faster is stepped frame by frame
  function drive(el, rate, want, key, hold = false) {
    // hold: the footage has run out (or the time is at its very end) — park on the last frame and
    // never call play(): play() on an ended <video> restarts it from the first frame, which then
    // gets seeked back to the end, ends again… two frames flickering back and forth.
    const end = isFinite(el.duration) && el.duration > 0 ? el.duration : null;
    if (end != null && want >= end - 0.08) { hold = true; want = Math.max(0, end - 0.08); }
    const fast = rate > 16 || hold;
    try { el.playbackRate = fast ? 1 : clamp(rate, 0.0625, 16); } catch { }
    const drift = Math.abs(el.currentTime - want);
    if (fast) {
      if (!el.paused) el.pause();
      if (!el.seeking && (drift > 0.04 || el.dataset.seg !== key)) { try { el.currentTime = want; } catch { } el.dataset.seg = key; }
      return true;
    }
    // the drift we tolerate while playing is wall-clock, so it scales with the rate: a 6x inset drifts
    // 0.3 s of its own time in 50 ms of ours, and reseeking at that pace stalls the decoder and skips.
    // Never reseek while a seek is in flight (the stall from the last seek is what causes the drift).
    const tol = playing ? 0.3 * Math.max(1, rate) : 0.04;
    if (el.dataset.seg !== key || (!el.seeking && drift > tol)) { try { el.currentTime = want; } catch { } el.dataset.seg = key; }
    if (playing && el.paused && !el.ended) el.play().catch(() => { });
    if (!playing && !el.paused) el.pause();
    return false;
  }
  // the inset (picture in picture) of the clip on screen, from its proxy, in sync with the clip
  function syncPip(s, t, opacity = 1, z = 1) {
    const box = $('#pipBox'), v = $('#vP');
    const pip = s && s.kind === 'clip' && s.placed && s.pip && !s.pip.hidden && !s.pip.missing ? s.pip : null;
    const url = pip && (pip.proxy_url || pip.src_url);
    if (!url) { box.classList.add('hidden'); box.dataset.seg = ''; if (!v.paused) v.pause(); return; }
    setSrc(v, url);
    // inset time = offset + inset speed × clip source time; it runs at its own speed on top of the clip's
    let want = Math.max(0, (pip.offset || 0) + (pip.speed || 1) * ((s.in || 0) + (t - s.placed.start) * (s.speed || 1)));
    const rate = (s.speed || 1) * (pip.speed || 1), full = pipIsFull(pip);
    // when its footage runs out before the clip does, it dissolves away over PIP_FADE and the clip shows again
    const pd = pip.media && pip.media.duration, pend = pd ? s.placed.start + (pd - ((pip.offset || 0) + (pip.speed || 1) * (s.in || 0))) / rate : Infinity;
    const ends = pend < s.placed.end - 0.05, over = ends && t >= pend - 0.08, gone = ends && t >= pend;
    if (gone) { box.classList.add('hidden'); box.dataset.seg = ''; if (!v.paused) v.pause(); return; }
    const fadeK = ends ? clamp((pend - t) / PIP_FADE, 0, 1) : 1;
    if (over) want = Math.max(0, pd - 0.08);
    v.muted = !(pip.volume > 0) || !playing || rate > MUTE_ABOVE || over;
    v.volume = clamp((pip.volume || 0) * opacity * fadeK, 0, 1);
    drive(v, rate, want, s.id, over);
    opacity *= fadeK;
    const [W, H] = canvasWH(), cr = $('#canvas').getBoundingClientRect();
    box.className = `pipbox ${pip.shape || 'round'}${sel === s.id ? ' sel' : ''}${full ? ' full' : ''}`;
    box.style.borderRadius = pip.shape === 'circle' ? '50%' : pip.shape === 'rect' ? '0' : `${Math.round(Math.min(cr.width, cr.height) * 0.02)}px`;
    boxStyle(box, pip.box, W, H, pipAspect(pip.media), pip.shape);
    v.style.objectFit = pip.fit === 'contain' ? 'contain' : 'cover';
    lensApply(v, pip.lens_effective, pip.fit === 'contain' ? 'contain' : 'cover');
    box.style.opacity = opacity; box.style.zIndex = z; box.dataset.seg = s.id;
  }
  // videos over the video (V2): the one on top at time t plays in a <video> above the main picture (two
  // elements, so the next one is loaded before it comes in and back-to-back pieces cut cleanly)
  const lyrVids = [$('#vL0'), $('#vL1')], lyrOwner = new Map();
  function syncLayers(t) {
    const list = (!P || rendered || t < 0) ? [] : (P.videos || []).filter(b => !b.missing && (b.proxy_url || b.src_url));
    const act = list.filter(b => t >= b.at - 1e-3 && t < b.end);
    const top = act.length ? act[act.length - 1] : null;
    const next = list.find(b => b !== top && b.at > t && b.at - t < 2.5);
    const elFor = (b, avoid) => { let el = lyrVids.find(e => lyrOwner.get(e) === b.id && e !== avoid); if (!el) { el = lyrVids.find(e => e !== avoid) || lyrVids[0]; lyrOwner.set(el, b.id); } return el; };
    let shown = null;
    if (top) {
      const el = shown = elFor(top, null), spd = top.speed || 1;
      setSrc(el, top.proxy_url || top.src_url);
      const f = Math.min(top.fade || 0, top.duration / 3), off = t - top.at;
      el.classList.remove('hidden'); el.style.opacity = f > 0.02 ? clamp(Math.min(off / f, (top.end - t) / f), 0, 1) : 1;
      el.classList.toggle('boxed', !!top.box);
      if (top.box) { const [W, H] = canvasWH(), cr = $('#canvas').getBoundingClientRect(); boxStyle(el, top.box, W, H, pipAspect(top.media), top.shape); el.style.borderRadius = top.shape === 'circle' ? '50%' : top.shape === 'rect' ? '0' : `${Math.round(Math.min(cr.width, cr.height) * 0.02)}px`; }
      else { el.style.left = el.style.top = el.style.width = el.style.height = el.style.borderRadius = ''; }
      el.style.objectFit = top.fit === 'cover' || top.box ? 'cover' : 'contain';
      el.muted = !(top.volume > 0) || !playing || spd > MUTE_ABOVE;
      el.volume = clamp((top.volume || 0) * gainFactor(top), 0, 1);
      lensApply(el, top.lens_effective, top.fit === 'cover' ? 'cover' : 'contain');
      drive(el, spd, (top.in || 0) + off * spd, top.id);
    }
    if (next) {            // warm the other element up on the next one's first frame
      const el = elFor(next, shown);
      if (el !== shown && el.dataset.url !== (next.proxy_url || next.src_url)) { setSrc(el, next.proxy_url || next.src_url); el.muted = true; el.dataset.seg = ''; el.addEventListener('loadedmetadata', () => { try { el.currentTime = next.in || 0; } catch { } }, { once: true }); }
    }
    for (const el of lyrVids) if (el !== shown) { el.classList.add('hidden'); if (!el.paused) el.pause(); lensApply(el, null); }
  }
  // music credits: small attribution text in a corner while a song comes in (like render.py's credit overlay)
  let creditKey = '';
  function paintCredits(t) {
    const host = $('#creditLayer'); if (!host) return;
    const list = [];
    if (P && !rendered && t >= 0) {
      const def = CORNERS[P.style.credit_position] ? P.style.credit_position : 'tl', hold = P.style.credit_seconds || 6;
      for (const m of P.stings || []) if (m.credit && m.at != null) list.push({ text: m.credit, at: m.at, d: m.credit_for || hold, pos: CORNERS[m.credit_pos] ? m.credit_pos : def });
      if (P.music && P.music.file && P.music.credit) list.push({ text: P.music.credit, at: 0, d: hold, pos: def });
    }
    const live = list.filter(c => t >= c.at && t < c.at + c.d);
    const cr = $('#canvas').getBoundingClientRect(); host.style.fontSize = `${Math.max(9, Math.min(cr.width, cr.height) * 0.024)}px`;
    const key = live.map(c => c.pos + c.text).join('|');
    if (key !== creditKey) { creditKey = key; host.innerHTML = live.map(c => `<div class="credit ${c.pos}">${esc(c.text).replace(/\n/g, '<br>')}</div>`).join(''); }
    $$('.credit', host).forEach((el, i) => { const c = live[i], f = Math.min(0.4, c.d / 3), off = t - c.at; el.style.opacity = clamp(Math.min(off / f, (c.d - off) / f), 0, 1); });
  }
  // pictures over the video: one element per visible picture, positioned like the render does
  const lyrEls = new Map();
  function paintLayers(t) {
    const host = $('#layerLayer'); if (!host) return;
    const live = (!P || rendered || t < 0) ? [] : (P.images || []).filter(L => L.url && t >= L.at - 1e-3 && t < L.at + L.duration);
    const keep = new Set(live.map(L => L.id));
    for (const [id, el] of lyrEls) if (!keep.has(id)) { el.remove(); lyrEls.delete(id); }
    if (!live.length) return;
    const cr = $('#canvas').getBoundingClientRect(); host.style.setProperty('--lyr-rad', `${Math.round(Math.min(cr.width, cr.height) * 0.02)}px`);
    for (const L of live) {
      const kind = L.box ? 'box' : 'full'; let el = lyrEls.get(L.id);
      if (!el || el.dataset.kind !== kind || el.dataset.url !== L.url) {
        if (el) el.remove();
        el = document.createElement('div'); el.className = `lyr ${kind}`; el.dataset.kind = kind; el.dataset.url = L.url;
        el.innerHTML = (kind === 'full' ? `<div class="bg" style="background-image:url('${L.url}')"></div>` : '') + `<img src="${L.url}" draggable="false">` +
          (kind === 'box' ? '<i class="rz tl" data-c="tl"></i><i class="rz tr" data-c="tr"></i><i class="rz bl" data-c="bl"></i><i class="rz br" data-c="br"></i>' : '');
        const id = L.id; el.addEventListener('pointerdown', e => layerPointer(e, id));
        host.appendChild(el); lyrEls.set(L.id, el);
      }
      el.style.zIndex = String(1 + P.images.indexOf(L));
      el.classList.toggle('cover', L.fit === 'cover'); el.classList.toggle('sel', L.id === selImg);
      if (L.box) { el.style.left = `${L.box[0] * 100}%`; el.style.top = `${L.box[1] * 100}%`; el.style.width = `${L.box[2] * 100}%`; }
      const f = Math.min(L.fade || 0, L.duration / 3), off = t - L.at;
      el.style.opacity = (L.id === selImg && !playing) || f <= 0 ? 1 : clamp(Math.min(off / f, (L.duration - off) / f), 0, 1);
    }
  }
  function projectChanged() {
    const r = useRendered();
    if (r !== rendered) { rendered = r; owner.clear(); }
    const pending = P.timeline.filter(s => s.kind === 'clip' && !s.missing && !s.proxy_url && !s.prep_failed).length;
    $('#modeChip').textContent = !P.timeline.length ? '' : rendered ? 'Rendered preview' : pending ? `Preparing ${pending} clip${pending > 1 ? 's' : ''}…` : 'Live';
    $('#stageEmpty').classList.toggle('hidden', !!P.timeline.length);
    $('#stageEmpty').innerHTML = 'Nothing here yet.<br><small>Use <b>+ Add</b>, or press <b>R</b> to record.</small>';
    fitCanvas();
    sync(T, true);
  }
  function fitCanvas() {
    const L = P && P.layout; const ar = L ? L.width / L.height : 16 / 9; const box = $('#playerBox'), c = $('#canvas');
    c.style.aspectRatio = `${ar}`; const boxAr = box.clientWidth / Math.max(1, box.clientHeight);
    c.style.height = boxAr > ar ? '100%' : 'auto'; c.style.width = boxAr > ar ? 'auto' : '100%';
  }
  // ---- layer assignment: a segment gets a video or card element; two active at once during a fade
  function layerFor(s, other) {
    const pool = s.kind === 'title' ? cards : videos;
    let el = pool.find(e => owner.get(e) === s.id);
    if (!el) el = pool.find(e => owner.get(e) !== (other && other.id)) || pool[0];
    owner.set(el, s.id);
    return el;
  }
  function paintCard(el, s) {
    const bg = s.bg || P.style.title_bg, hasText = !!(s.title || s.subtitle || s.kicker);
    el.style.background = bg; el.style.color = s.fg || P.style.title_fg; el.style.setProperty('--cardbg', bg);
    el.classList.toggle('lower', s.layout === 'lower' && !s.image_url);
    el.classList.toggle('img', !!s.image_url); el.classList.toggle('cover', s.fit === 'cover'); el.classList.toggle('text', hasText);
    const url = s.image_url ? `url("${s.image_url}")` : '';
    $('.bg', el).style.backgroundImage = url; $('.pic', el).style.backgroundImage = url;
    $('.k', el).textContent = s.kicker || ''; $('.k', el).style.display = s.kicker ? '' : 'none'; $('.k', el).style.color = P.style.title_accent;
    $('.rule', el).style.display = hasText ? '' : 'none';
    $('.t', el).textContent = s.title; $('.s', el).textContent = s.subtitle || ''; $('.s', el).style.color = P.style.title_accent; $('.rule', el).style.background = P.style.title_accent;
    $('.t', el).style.fontFamily = $('.k', el).style.fontFamily = `"${P.style.font}", -apple-system, sans-serif`;
  }
  function captions(s, off) {
    const L = $('#capLayer'); L.innerHTML = '';
    if (!s || s.kind !== 'clip') return;
    const items = [];
    if (s.caption) items.push({ text: s.caption, position: 'bottom', style: 'caption' });
    for (const o of s.overlays || []) { const a = o.at || 0, b = o.for == null ? Infinity : a + o.for; if (off >= a && off < b) items.push(o); }
    for (const o of items) { const d = document.createElement('div'); d.className = (o.style === 'big' ? 'capBig ' : 'capPill ') + (o.position || 'bottom'); d.textContent = o.text; L.appendChild(d); }
  }
  // show one segment on its layer at timeline time t with the given opacity / audio weight
  function present(s, t, opacity, weight, other, duck) {
    const el = layerFor(s, other);
    el.classList.remove('hidden'); el.style.opacity = opacity;
    if (s.kind === 'title') { paintCard(el, s); return el; }
    const url = s.proxy_url || s.src_url;
    if (!url || s.missing) { el.classList.add('hidden'); return el; }
    setSrc(el, url);
    const want = (s.in || 0) + (t - s.placed.start) * (s.speed || 1);
    el.style.objectFit = s.fit === 'cover' ? 'cover' : 'contain';
    mainBoxStyle(el, s.box);
    el.muted = !!s.mute || !playing || (s.speed || 1) > MUTE_ABOVE;
    el.volume = clamp((s.volume ?? 1) * gainFactor(s) * weight * duck, 0, 1);
    lensApply(el, lensFor(s), s.fit === 'cover' ? 'cover' : 'contain');
    route(el, s.channel_effective, s.polished ? { pregain: s.pregain } : null);
    drive(el, s.speed || 1, want, s.id);
    return el;
  }
  function sync(t, hard = false) {
    if (!P || !P.timeline.length) { reset(); captions(null); return; }
    paintLayers(t); paintCredits(t);
    if (rendered) {
      cards.forEach(c => c.classList.add('hidden')); captions(null); videos[1].classList.add('hidden');
      syncPip(null); syncLayers(-1);
      const v = videos[0]; setSrc(v, P.preview.url); v.classList.remove('hidden'); v.style.opacity = 1; v.style.objectFit = 'contain'; mainBoxStyle(v, null); v.muted = false; v.volume = 1; v.playbackRate = 1; route(v, 'stereo', null);
      videos.forEach(x => lensApply(x, null));
      if (hard || Math.abs(v.currentTime - t) > 0.25) { try { v.currentTime = t; } catch { } }
      return;
    }
    const L = locate(t); if (!L) return;
    const s = L.seg, n = nextSeg(s);
    const duck = AUD.sync(t, playing).clip;
    syncLayers(t);
    const overlap = n && n.placed && n.placed.transition !== 'cut' && t >= n.placed.start;
    const active = [];
    if (overlap) {
      const d = n.placed.transition_duration || 0.5, frac = clamp((t - n.placed.start) / d, 0, 1);
      let oA = 1, oB = frac;
      if (n.placed.transition === 'dip') { oA = 1 - clamp(frac * 2, 0, 1); oB = clamp(frac * 2 - 1, 0, 1); }
      const a = present(s, t, oA, 1 - frac, n, duck), b = present(n, t, oB, frac, s, duck);
      b.classList.add('top'); a.classList.remove('top'); active.push(a, b);
      captions(frac < 0.5 ? s : n, frac < 0.5 ? L.off : t - n.placed.start);
      if (frac < 0.5) syncPip(s, t, oA, 1); else syncPip(n, t, oB, 3);
    } else {
      const a = present(s, t, 1, 1, null, duck); a.classList.remove('top'); active.push(a);
      captions(s, L.off);
      syncPip(s, t, 1, 1);
      // preload the next clip into the spare video element
      if (n && n.kind === 'clip' && (n.proxy_url || n.src_url) && s.placed.end - t < 2.5) {
        const spare = videos.find(v => v !== a); const nu = n.proxy_url || n.src_url;
        if (spare && owner.get(spare) !== n.id) { owner.set(spare, n.id); setSrc(spare, nu); spare.muted = true; spare.dataset.seg = ''; spare.addEventListener('loadedmetadata', () => { try { spare.currentTime = n.in || 0; } catch { } }, { once: true }); }
      }
    }
    for (const el of [...videos, ...cards]) if (!active.includes(el)) { el.classList.add('hidden'); if (el.tagName === 'VIDEO' && !el.paused) el.pause(); }
  }
  function showSource(s, srcTime) {   // trim-handle drag: show an arbitrary source frame
    const el = layerFor(s, null); const url = s.proxy_url || s.src_url; if (!url) return;
    cards.forEach(c => c.classList.add('hidden')); videos.forEach(v => v.classList.toggle('hidden', v !== el)); paintLayers(-1); paintCredits(-1); syncPip(null); syncLayers(-1);
    setSrc(el, url); el.pause(); el.muted = true; el.style.opacity = 1; el.style.objectFit = s.fit === 'cover' ? 'cover' : 'contain'; mainBoxStyle(el, s.box);
    try { el.currentTime = srcTime; } catch { } el.dataset.seg = '';
  }
  function pauseAll() { videos.forEach(v => v.pause()); lyrVids.forEach(v => v.pause()); $('#vP').pause(); AUD.pause(); }
  const mainVideo = () => videos[0];
  return { sync, showSource, pauseAll, reset, projectChanged, fitCanvas, route, lensApply, lensOverride, isRendered: () => rendered, mainVideo, channelRoutes: () => [...routes].map(([el, r]) => el.id + ":" + (r.gains ? r.mode : "unavailable")) };
})();

function play() {
  if (!P || !P.timeline.length) return;
  if (T >= total() - 0.05) T = 0;
  playing = true; clock.t0 = T; clock.wall = performance.now();
  if (VP.isRendered()) { VP.sync(T, true); VP.mainVideo().play().catch(() => { }); }
  $('#playIcon').setAttribute('d', PAUSE_D);
  requestAnimationFrame(tick);
}
function stop() { playing = false; VP.pauseAll(); $('#playIcon').setAttribute('d', PLAY_D); if (P) VP.sync(T); }
function togglePlay() { playing ? stop() : play(); }
function tick() {
  if (!playing) return;
  T = VP.isRendered() ? VP.mainVideo().currentTime : clock.t0 + (performance.now() - clock.wall) / 1000;
  if (T >= total()) { T = total(); stop(); }
  else VP.sync(T);
  updatePlayhead();
  if (playing) requestAnimationFrame(tick);
}
function seek(t, hard = false) { T = clamp(t, 0, total()); if (playing) { clock.t0 = T; clock.wall = performance.now(); if (VP.isRendered()) VP.mainVideo().currentTime = T; } VP.sync(T, hard); updatePlayhead(); }
$('#playBtn').onclick = togglePlay;
$('#vA').addEventListener('ended', () => { if (playing && VP.isRendered()) { T = total(); stop(); updatePlayhead(); } });
