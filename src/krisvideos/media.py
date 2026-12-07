"""Ingest: copy media into a project, make browser-friendly proxies and thumbnails."""
from __future__ import annotations

import math
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import hw
from .probe import MediaInfo, probe
from .project import CHANNELS, Project

PROXY_H = 540
# Proxies are what the editor scrubs and steps through (a 20x timelapse is shown by seeking, 30 times a second),
# so they carry a keyframe every PROXY_GOP frames: with NVENC's default (250 frames, 8 s) each of those seeks
# decoded ~125 frames and fast clips stuttered. A proxy made before PROXY_VERSION (no `<proxy>.json` beside it
# saying so) keeps being used until `make_proxy` has replaced it.
PROXY_GOP = 15
PROXY_BITRATE = "3M"
PROXY_VERSION = 2
# Background preparation runs in three lanes so the cheap, visible things never wait behind the slow ones:
# every clip's thumbnail first (one frame, 0.2 s), then what the editor needs to play it (loudness + proxy,
# ~5x realtime per clip), and the polished sound for renders last (the denoiser is ~9x realtime, one thread).
_thumbs = ThreadPoolExecutor(max_workers=4, thread_name_prefix="thumb")
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="prepare")
_later = ThreadPoolExecutor(max_workers=1, thread_name_prefix="polish")
_prep_lock = __import__("threading").Lock()
_inflight: set = set()        # (folder, src_rel) being prepared right now
_seen: set = set()            # (folder, src_rel) queued at least once by this process (prepare_missing)
FAILED: dict = {}             # (folder, src_rel) -> why its preparation failed (the editor stops waiting for it)
_bg = __import__("threading").local()       # set in the pool's workers: run ffmpeg at low priority there


def _nice(cmd: list[str]) -> list[str]:
    """Background preparation must never make the editor stutter: its ffmpeg runs at low CPU priority."""
    return (["nice", "-n", "12"] + cmd) if getattr(_bg, "low", False) else cmd


def proxy_path(p: Project, src_rel: str) -> Path:
    return p.cache_dir / (Path(src_rel).name + ".proxy.mp4")


def proxy_current(path: Path) -> bool:
    """Is this proxy file there, and made the way proxies are made now (PROXY_VERSION)?"""
    import json
    try:
        return path.exists() and json.loads(path.with_name(path.name + ".json").read_text()).get("v") == PROXY_VERSION
    except (OSError, ValueError):
        return False


def thumb_path(p: Project, src_rel: str) -> Path:
    return p.cache_dir / (Path(src_rel).name + ".thumb.jpg")


# ---- keyframe gap: where a timelapse becomes cheap to export. A clip sped up so far that the output wants a
# frame no more often than the file has keyframes (an iPhone: one every 0.933 s, so 28x at 30 fps) is exported
# from its keyframes alone, one per output frame: as smooth as decoding everything, several times faster.
# Slower timelapses decode every frame (20x: twenty frames read for each one shown).
def gop_path(p: Project, src_rel: str) -> Path:
    return p.cache_dir / (Path(src_rel).name + ".gop.json")


def _gap_cached(p: Project, src_rel: str) -> tuple[bool, float | None]:
    """(measured?, gap) from the cache file, which is good for one version of the clip."""
    import json
    try:
        st = p.resolve(src_rel).stat()
        d = json.loads(gop_path(p, src_rel).read_text())
        if d.get("size") == st.st_size and d.get("mtime") == int(st.st_mtime):
            return True, d.get("gop")
    except (OSError, ValueError):
        pass
    return False, None


def keyframe_gap(p: Project, src_rel: str) -> float | None:
    """Seconds between a clip's keyframes (None: unknown), measured once per version of the clip."""
    import json
    known, gop = _gap_cached(p, src_rel)
    if known:
        return gop
    src, f = p.resolve(src_rel), gop_path(p, src_rel)
    try:
        st = src.stat()
    except OSError:
        return None
    gop = hw.keyframe_interval(src)
    try:
        p.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps({"size": st.st_size, "mtime": int(st.st_mtime), "gop": gop}))
        tmp.replace(f)
    except OSError:
        pass
    return gop


_gap_inflight: set = set()


def keyframe_gaps(p: Project, rels) -> dict:
    """{clip: keyframe gap} for the clips already measured; the others are measured in the background (the
    editor's poll sees their cache files arrive)."""
    out = {}
    for rel in dict.fromkeys(rels):
        known, gop = _gap_cached(p, rel)
        if known:
            out[rel] = gop
            continue
        key = (str(p.folder), rel)
        if key in _gap_inflight:
            continue
        _gap_inflight.add(key)

        def job(rel=rel, key=key):
            try:
                keyframe_gap(p, rel)
            finally:
                _gap_inflight.discard(key)
        _thumbs.submit(job)
    return out


def smooth_speed(gop: float | None, fps: float) -> float | None:
    """The slowest speed at which a clip exports from its keyframes alone (one per output frame)."""
    return round(gop * fps, 2) if gop and fps else None


def _hdr_vf(info: MediaInfo, w: int, h: int) -> list[str]:
    return hw.hdr_chain(hw.DEFAULT_HDR_MODE, w, h) if info.hdr else []


def make_thumbnail(p: Project, src_rel: str, t: float | None = None, force: bool = False) -> Path:
    src = p.resolve(src_rel)
    dst = thumb_path(p, src_rel)
    if dst.exists() and not force:
        return dst
    info = probe(src, p.cache_dir)
    if t is None:
        t = min(1.0, info.duration / 2)
    fw, fh = _fit_dims(info, 480, 480)
    vf = ",".join(_hdr_vf(info, fw, fh) + [f"scale={fw}:{fh}", "format=yuv420p"])
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if info.hdr:
        cmd += hw.hw_device_args(hw.DEFAULT_HDR_MODE)
    # written under another name and moved into place: the editor shows the file the moment it exists, and
    # two lanes of the background queue may make the same thumbnail at once
    tmp = dst.with_name(f"{dst.stem}.{__import__('threading').get_ident()}.tmp.jpg")
    cmd += ["-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", "-vf", vf, "-q:v", "4", str(tmp)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 and info.hdr:  # software fallback
            vf = f"scale={fw}:{fh}:out_transfer=bt709:out_primaries=bt709:out_color_matrix=bt709,format=yuv420p"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", str(src),
                            "-frames:v", "1", "-vf", vf, "-q:v", "4", str(tmp)], check=True)
        elif r.returncode != 0:
            raise RuntimeError(r.stderr)
        if not tmp.exists() or tmp.stat().st_size == 0:
            raise RuntimeError(f"no frame at {t:.2f}s in {src.name}")
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
    return dst


def _fit_dims(info: MediaInfo, max_w: int, max_h: int) -> tuple[int, int]:
    if info.width <= 0 or info.height <= 0:
        return max_w, max_h
    r = min(max_w / info.width, max_h / info.height, 1.0)
    w, h = int(info.width * r), int(info.height * r)
    return w - w % 2, h - h % 2


def make_proxy(p: Project, src_rel: str, force: bool = False) -> Path:
    """H.264 540p proxy that any browser can scrub. Keeps the source's duration/timing."""
    src = p.resolve(src_rel)
    dst = proxy_path(p, src_rel)
    if proxy_current(dst) and not force:
        return dst
    info = probe(src, p.cache_dir)
    fw, fh = _fit_dims(info, 960, PROXY_H) if not info.portrait else _fit_dims(info, PROXY_H, 960)
    vf = ",".join(_hdr_vf(info, fw, fh) + [f"scale={fw}:{fh}", "fps=30", "format=yuv420p"])
    tmp = dst.with_suffix(".tmp.mp4")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if info.hdr:
        cmd += hw.hw_device_args(hw.DEFAULT_HDR_MODE)
    # the streams are named: left to itself ffmpeg takes the audio stream with the most channels, and on an
    # iPhone clip that can be the spatial-audio one (`apac`, 4 channels, no decoder) → "Decoding requested, but no
    # decoder found", no proxy, and the editor waited for it forever
    cmd += ["-i", str(src), "-map", "0:v:0", *(["-map", f"0:a:{info.audio_index}"] if info.has_audio else []),
            "-vf", vf, *hw.h264(PROXY_BITRATE, "main", realtime=True, gop=PROXY_GOP),
            "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
    cmd += (["-c:a", "aac", "-b:a", "96k", "-ac", "2"] if info.has_audio else ["-an"])
    cmd += ["-movflags", "+faststart", str(tmp)]
    r = hw.run(_nice(cmd))
    if r.returncode != 0 and info.hdr:
        vf = f"scale={fw}:{fh}:out_transfer=bt709:out_primaries=bt709:out_color_matrix=bt709,fps=30,format=yuv420p"
        dev = hw.hw_device_args(hw.DEFAULT_HDR_MODE)
        cmd = [c for c in cmd if c not in dev]
        cmd[cmd.index("-vf") + 1] = vf
        r = hw.run(_nice(cmd))
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    tmp.replace(dst)
    dst.with_name(dst.name + ".json").write_text('{"v": %d}' % PROXY_VERSION)
    return dst


def import_file(p: Project, src: Path, copy: bool = True) -> str:
    """Bring a media file into clips/. Returns the project-relative path."""
    src = Path(src).expanduser().resolve()
    p.ensure_dirs()
    dst = p.clips_dir / src.name
    if dst.exists() and dst.stat().st_size == src.stat().st_size:
        return f"clips/{dst.name}"
    if dst.exists():
        stem, suf = src.stem, src.suffix
        n = 2
        while (p.clips_dir / f"{stem}_{n}{suf}").exists():
            n += 1
        dst = p.clips_dir / f"{stem}_{n}{suf}"
    if copy:
        shutil.copy2(src, dst)
    else:
        dst.symlink_to(src)
    return f"clips/{dst.name}"


AFTER_PREPARE: list = []      # callbacks(project, src_rel) once a clip is prepared
ON_LAND: list = []            # callbacks(project, src_rel) the moment a clip lands, before it is prepared (the
                              # server queues the AI look here: it needs the file, not the proxy or loudness)


def prepare_async(p: Project, src_rel: str, land: bool = True) -> None:
    """Kick off thumbnail + (if needed) proxy + loudness in the background, at low CPU priority. A clip
    already being prepared is not queued twice. `land=False`: not a new clip (prepare_missing), so the
    ON_LAND hooks (the AI look) are not run again."""
    if land:
        for cb in list(ON_LAND):
            try:
                cb(p, src_rel)
            except Exception as e:  # pragma: no cover
                print(f"[media] on-land hook failed for {src_rel}: {e}")
    key = (str(p.folder), src_rel)
    with _prep_lock:
        _seen.add(key)
        if key in _inflight:
            return
        _inflight.add(key)

    def thumb():
        try:
            make_thumbnail(p, src_rel)
        except Exception as e:
            print(f"[media] thumbnail failed for {src_rel}: {e}")

    def work():
        _bg.low = True
        try:
            prepare(p, src_rel, polish=False)
            FAILED.pop(key, None)
        except Exception as e:  # pragma: no cover
            FAILED[key] = str(e)[-300:]
            print(f"[media] prepare failed for {src_rel}: {e}", flush=True)
        finally:
            with _prep_lock:
                _inflight.discard(key)
        for cb in list(AFTER_PREPARE):
            try:
                cb(p, src_rel)
            except Exception as e:  # pragma: no cover
                print(f"[media] after-prepare hook failed for {src_rel}: {e}")
        _later.submit(polish)

    def polish():
        _bg.low = True
        try:
            prepare_polish(p, src_rel)
        except Exception as e:  # pragma: no cover
            print(f"[media] voice polish failed for {src_rel}: {e}")

    _thumbs.submit(thumb)
    _pool.submit(work)


def prepare_missing(p: Project) -> int:
    """Queue the preparation of every clip in the project this process has not queued yet (the timeline's
    clips first, in order). The queue lives in memory, so a server restart used to strand whatever was still
    waiting: those clips never got a thumbnail or a proxy. Called when a project is opened; every step of
    `prepare` is cached, so an already prepared clip costs a few file checks. Returns how many were queued."""
    from .probe import is_video
    rels: list[str] = []
    for s in p.timeline:
        for rel in (getattr(s, "src", None), getattr(getattr(s, "pip", None), "src", None)):
            if rel and rel not in rels:
                rels.append(rel)
    for b in getattr(p, "videos", []):
        if b.file not in rels:
            rels.append(b.file)
    if p.clips_dir.exists():
        for f in sorted(p.clips_dir.iterdir()):
            if is_video(f) and f"clips/{f.name}" not in rels:
                rels.append(f"clips/{f.name}")
    n = 0
    for rel in rels:
        with _prep_lock:
            if (str(p.folder), rel) in _seen:
                continue
        try:
            if not p.resolve(rel).is_file():
                continue
        except Exception:
            continue
        prepare_async(p, rel, land=False)
        n += 1
    return n


def needs_proxy(info: MediaInfo | None) -> bool:
    """Only sources the browser cannot play as they are get a 540p proxy: HDR, HEVC/ProRes/..., above
    1080p. A camera take (H.264 1080p) or a phone's SDR H.264 clip is used directly, like Premiere plays
    its sources, so a new clip is ready the moment it lands."""
    return not browser_playable(info)


def prepare(p: Project, src_rel: str, polish: bool = True) -> None:
    """Everything a clip needs to be edited, cheapest first: thumbnail (one frame), a proxy when the browser
    cannot play the source itself (the editor shows nothing of the clip until it has one), loudness (one audio
    pass), the loudness after the voice polish (a second audio pass), and — unless `polish` is False (the
    background queue does it in its own lane, `prepare_polish`) — the polished sound for renders."""
    make_thumbnail(p, src_rel)
    src = p.resolve(src_rel)
    info = probe(src, p.cache_dir)
    keyframe_gap(p, src_rel)
    if needs_proxy(info):
        make_proxy(p, src_rel)
    try:
        make_track(p, src_rel)                    # every filmstrip of the clip from here on is a few crops
    except Exception as e:
        print(f"[media] thumbnail track failed for {src_rel}: {e}")
    try:
        make_audio(p, src_rel)                    # its sound alone, for the live player when the sound is unlinked
    except Exception as e:
        print(f"[media] sound extract failed for {src_rel}: {e}")
    measure_loudness(src, p.cache_dir, "auto")    # + one-sided detection
    if p.audio.polish and info.has_audio:
        voice_filters(src, p.cache_dir, "auto", p.audio.denoise)   # loudness after the voice polish
    if polish:
        prepare_polish(p, src_rel)


def prepare_polish(p: Project, src_rel: str) -> None:
    """The polished sound itself (cached flac), for renders: the slow part of preparing a clip."""
    src = p.resolve(src_rel)
    info = probe(src, p.cache_dir)
    if p.audio.polish and info.has_audio:
        polished_audio(src, p.cache_dir, "auto", p.audio.denoise)


def media_status(p: Project, src_rel: str) -> dict:
    return {"proxy": proxy_path(p, src_rel).exists(), "thumb": thumb_path(p, src_rel).exists(),
            "track": track_path(p, src_rel).exists(), "audio": audio_path(p, src_rel).exists()}


# --------------------------------------------------------------------------- the sound alone
_audio_inflight: set = set()


def audio_path(p: Project, src_rel: str) -> Path:
    return p.cache_dir / (Path(src_rel).name + ".audio.m4a")


def make_audio(p: Project, src_rel: str) -> Path | None:
    """The clip's sound alone, as a small AAC file with its index up front (`<name>.audio.m4a`; the sound copied when
    it is AAC already, otherwise encoded): what the live player plays for a clip's sound unlinked from its picture.
    Those layers used to play the clip itself — a 9-minute take is an 848 MB video file, and every piece of its sound
    under the camera's picture was another <audio> element pulling at it (2026-12-07); the sound alone is 11 MB."""
    src = p.resolve(src_rel)
    out = audio_path(p, src_rel)
    try:
        if out.exists() and out.stat().st_mtime >= src.stat().st_mtime and out.stat().st_size > 0:
            return out
    except OSError:
        return None
    info = probe(src, p.cache_dir)
    if not info.has_audio:
        return None
    p.cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{threading.get_ident()}.tmp.m4a")
    head = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-map", f"0:a:{info.audio_index}"]
    r = subprocess.run(_nice(head + ["-c:a", "copy", "-movflags", "+faststart", str(tmp)]), capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:          # not AAC (a camera's PCM, Opus in a webm…)
        tmp.unlink(missing_ok=True)
        r = subprocess.run(_nice(head + ["-c:a", "aac", "-b:a", "160k", "-ac", "2", "-movflags", "+faststart", str(tmp)]), capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"sound extract failed: {r.stderr[-300:]}")
    tmp.replace(out)
    return out


def audio_async(p: Project, src_rel: str) -> None:
    """Make the clip's sound-alone file in the background (once)."""
    key = (str(p.folder), src_rel)
    with _prep_lock:
        if key in _audio_inflight:
            return
        _audio_inflight.add(key)

    def work():
        try:
            make_audio(p, src_rel)
        except Exception as e:
            print(f"[media] sound extract failed for {src_rel}: {e}")
        finally:
            with _prep_lock:
                _audio_inflight.discard(key)
    _pool.submit(work)


# --------------------------------------------------------------------------- thumbnail track
TRACK_H = 96            # px: the frames kept in a clip's thumbnail track (the timeline's strips are 40 tall, the trimmer's 58)
TRACK_MAX = 600         # frames per track at most: a 10-minute clip has one a second, a 2-hour one every 12 s
TRACK_COLS = 20
TRACK_VERSION = 1
_track_inflight: set = set()
_track_images: dict = {}        # path -> (mtime, Image): the tracks opened lately, decoded once


def track_path(p: Project, src_rel: str) -> Path:
    return p.cache_dir / (Path(src_rel).name + ".track.jpg")


def _track_meta(p: Project, src_rel: str) -> dict | None:
    """The track's description when it exists and belongs to the file as it is now."""
    import json
    f = track_path(p, src_rel)
    try:
        d = json.loads(f.with_suffix(".json").read_text())
        st = p.resolve(src_rel).stat()
        if d.get("v") == TRACK_VERSION and d.get("size") == st.st_size and d.get("mtime") == int(st.st_mtime) and f.exists():
            return d
    except (OSError, ValueError):
        pass
    return None


def make_track(p: Project, src_rel: str, force: bool = False) -> Path | None:
    """One small frame every `step` seconds of the clip, tiled into a single JPEG (`<name>.track.jpg` + `.json`),
    made once in the background — from the proxy when there is one (8-bit, small, a keyframe every half second) —
    so a filmstrip of any part of the clip at any width is a few crops instead of a decode. Kris's Sony file
    (9.5 min of 10-bit 4:2:2 H.264, 3.8 GB) took 34 s to strip across, once per block width, so every move of the
    block on the timeline ran another one and the box was pegged; from the track a strip takes ~30 ms."""
    import json
    src = p.resolve(src_rel)
    if not force and _track_meta(p, src_rel):
        return track_path(p, src_rel)
    info = probe(src, p.cache_dir)
    if not info.has_video or info.duration <= 0:
        return None
    pr = proxy_path(p, src_rel)
    use = pr if pr.exists() else src
    step = max(0.5, math.ceil(info.duration / TRACK_MAX * 2) / 2)
    count = max(1, int(math.ceil(info.duration / step)))
    cols = min(TRACK_COLS, count)
    rows = int(math.ceil(count / cols))
    fw = int(round(TRACK_H * info.width / max(1, info.height))) if info.width and info.height else TRACK_H
    fw += fw % 2
    out = track_path(p, src_rel)
    p.cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f"{out.name}.{threading.get_ident()}.tmp.jpg")
    tail = ["-an", "-vf", f"fps=1/{step:g},scale={fw}:{TRACK_H},tile={cols}x{rows}", "-frames:v", "1", "-q:v", "4", str(tmp)]
    # keyframes only when they come at least as often as the track's frames (the proxy: every half second)
    gop = PROXY_GOP / 30 if use is pr else keyframe_gap(p, src_rel)
    skip = ["-skip_frame", "nokey"] if gop and gop <= step else []
    head = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y"]
    tries = ([head + hw.keyframe_decode_args() + skip + ["-i", str(use)] + tail] if hw.keyframe_decode_args() else [])
    tries.append(head + skip + ["-i", str(use)] + tail)
    r = None
    for cmd in tries:
        r = subprocess.run(_nice(cmd), capture_output=True, text=True)
        if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            break
        tmp.unlink(missing_ok=True)
    else:
        raise RuntimeError(f"thumbnail track failed: {(r.stderr if r else '')[-300:]}")
    tmp.replace(out)
    st = src.stat()
    out.with_suffix(".json").write_text(json.dumps({"v": TRACK_VERSION, "size": st.st_size, "mtime": int(st.st_mtime), "step": step,
                                                    "count": count, "cols": cols, "rows": rows, "fw": fw, "fh": TRACK_H,
                                                    "from": "proxy" if use is pr else "source"}))
    with _prep_lock:
        _track_images.pop(str(out), None)
    return out


def track_async(p: Project, src_rel: str) -> None:
    """Build the clip's thumbnail track in the background (once; a clip that is being prepared gets it there)."""
    key = (str(p.folder), src_rel)
    with _prep_lock:
        if key in _track_inflight:
            return
        _track_inflight.add(key)

    def work():
        try:
            make_track(p, src_rel)
        except Exception as e:
            print(f"[media] thumbnail track failed for {src_rel}: {e}")
        finally:
            with _prep_lock:
                _track_inflight.discard(key)
    _pool.submit(work)


def _track_image(path: Path):
    from PIL import Image
    st = path.stat().st_mtime
    with _prep_lock:
        hit = _track_images.get(str(path))
    if hit and hit[0] == st:
        return hit[1]
    im = Image.open(path)
    im.load()
    im = im.convert("RGB")
    with _prep_lock:
        if len(_track_images) >= 8:
            _track_images.clear()
        _track_images[str(path)] = (st, im)
    return im


def _strip_from_track(p: Project, src_rel: str, tr: dict, n: int, start: float, dur: float, fw: int, height: int, out: Path) -> Path:
    """The strip's frames cropped out of the track: frame i shows the track's frame nearest start + (i + ½)·dur/n."""
    from PIL import Image
    sheet = _track_image(track_path(p, src_rel))
    cw, ch, cols, step, count = tr["fw"], tr["fh"], tr["cols"], tr["step"], tr["count"]
    strip = Image.new("RGB", (fw * n, height))
    for i in range(n):
        k = min(count - 1, max(0, int(round((start + (i + 0.5) * dur / n) / step))))
        cell = sheet.crop(((k % cols) * cw, (k // cols) * ch, (k % cols + 1) * cw, (k // cols + 1) * ch))
        strip.paste(cell.resize((fw, height), Image.BILINEAR), (i * fw, 0))
    tmp = out.with_name(f"{out.stem}.{threading.get_ident()}.tmp.jpg")
    strip.save(tmp, "JPEG", quality=82)
    tmp.replace(out)
    return out


def _strip_by_seeks(src: Path, info: MediaInfo, n: int, start: float, dur: float, fw: int, height: int, out: Path) -> bool:
    """Many frames far apart and no track yet: seek to each one in its own ffmpeg, eight at a time, and paste them
    (24 frames of the Sony file: 2 s; decoding every keyframe between them took 34 s)."""
    from PIL import Image
    last = max(0.0, (info.video_end or info.duration) - 0.2)
    parts_dir = out.parent / f"{out.stem}.{threading.get_ident()}.parts"
    parts_dir.mkdir(parents=True, exist_ok=True)

    def grab(i: int):
        f = parts_dir / f"{i}.jpg"
        t = min(last, start + (i + 0.5) * dur / n)
        r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.3f}", "-i", str(src),
                            "-frames:v", "1", "-vf", f"scale={fw}:{height}", "-q:v", "5", str(f)], capture_output=True)
        return f if r.returncode == 0 and f.exists() and f.stat().st_size > 0 else None
    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="strip") as ex:
        parts = list(ex.map(grab, range(n)))
    ok = all(parts)
    if ok:
        strip = Image.new("RGB", (fw * n, height))
        for i, f in enumerate(parts):
            strip.paste(Image.open(f).convert("RGB"), (i * fw, 0))
        tmp = out.with_name(f"{out.stem}.{threading.get_ident()}.tmp.jpg")
        strip.save(tmp, "JPEG", quality=82)
        tmp.replace(out)
    shutil.rmtree(parts_dir, ignore_errors=True)
    return ok


BROWSER_PIX_FMTS = ("", "yuv420p", "yuvj420p", "nv12")     # 8-bit 4:2:0 ("" = not known): 10-bit or 4:2:2 H.264 is not decoded by any browser


def browser_playable(info: MediaInfo | None) -> bool:
    """Can a browser <video> play the source file as-is (so it can stand in for the proxy)? Kris's Sony writes
    10-bit 4:2:2 H.264 at 1080p: a plain H.264 file by every other measure, and the browser showed nothing."""
    return bool(info and info.has_video and not info.hdr and info.codec in ("h264", "vp8", "vp9", "av1")
                and max(info.width, info.height) <= 1920 and info.pix_fmt in BROWSER_PIX_FMTS)


# --------------------------------------------------------------------------- loudness

# pan filters that copy one channel to both ears / sum both to mono (segment.channel)
CHANNEL_PAN = {
    "left": "pan=stereo|c0=c0|c1=c0",
    "right": "pan=stereo|c0=c1|c1=c1",
    "mix": "pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1",
}
ONE_SIDED_DB = 20.0     # a channel this far below the other (and the other above -45 dB RMS) is "dead"

# "Voice polish": the chain that makes a small-mic recording of Kris sound like a produced voice while
# still sounding like him. Every stage is gentle; together they do what a mix engineer does by hand:
#   pre-gain    the take is brought to -23 LUFS first so the compressor always sees the same level
#   highpass    rumble, desk thumps, breath pops below the voice (12 dB/oct from 90 Hz)
#   denoise     room/fan noise and hiss: non-local means (anlmdn, `denoise` dB off the floor — 10 by default —
#               with speech untouched within 0.3 dB) — or RNNoise if a model file is installed
#   deesser     tames the sibilant "s" sounds a close lavalier/USB mic exaggerates
#   EQ          -2.5 dB of mud at 250 Hz, +2 dB presence at 3 kHz, +1.5 dB of air above 9 kHz
#   compressor  2.5:1 above -22 dB, 10 ms attack / 150 ms release, so quiet asides and emphatic bits both read
# No make-up gain here: the usual LUFS matching (measured on the polished signal) sets the level, and
# VOICE_LIMITER after it catches the peaks. Tuned on an Anker USB mic take (noise floor -44 dB RMS).
RNNOISE_MODEL = "rnnoise.rnnn"      # drop a model (e.g. rnnoise-models' bd.rnnn) under the config dir to use it
# microphones that already sound produced (a DJI / Rode wireless, a real USB condenser or interface): a take
# recorded with one keeps its sound as recorded unless the clip says `polish: on`. Mirrors app.js GOOD_MIC.
GOOD_MIC_RE = re.compile(r"\bdji\b|wireless mic|mic mini|\bmic 2\b|\brx\b|\br[øo]de\b|yeti|snowball|shure|\bsm7|\bmv7|audio-?technica|\bat20\d\d|elgato wave|\bwave[: ]?[13]\b|wave link|focusrite|scarlett|clarett|\bmotu\b|apollo|universal audio|\bvolt \d|audient|\bevo \d|presonus|behringer|\bumc\d|tascam|\bzoom [hfp]\d|sennheiser|hollyland|\blark\b|saramonic|\bboya\b|samson|fifine|maono|quadcast|seiren|\bssl ?\d|steinberg|\bur\d\d|apogee|\brme\b|babyface|minifuse|\bm-?audio\b|komplete audio|audio interface", re.I)


def good_mic(label: str | None, extra=()) -> bool:
    """A microphone whose takes are kept as recorded: on the built-in list, or one Kris marked as good."""
    if not label:
        return False
    return bool(GOOD_MIC_RE.search(label)) or any(x and x.lower() == label.lower() for x in extra or ())


VOICE_PRE_LUFS = -23.0


def rnnoise_model() -> Path | None:
    from .config import CONFIG_DIR
    f = CONFIG_DIR / RNNOISE_MODEL
    return f if f.exists() else None


def voice_chain(denoise: float = 10.0, model: Path | None = None, pregain_db: float = 0.0, measure: bool = False) -> str:
    """The voice-polish filter chain (see above). `denoise` is roughly the dB taken off the noise floor
    (0 = none); `pregain_db` brings the take to VOICE_PRE_LUFS before the chain (level_gain_db).
    measure=True leaves the denoiser out: it changes the integrated loudness by under 0.2 LU (measured)
    but costs seconds per minute, so the level is measured without it."""
    parts = []
    if abs(pregain_db) > 0.05:
        parts.append(f"volume={pregain_db:.2f}dB")
    parts.append("highpass=f=90:p=2")
    if denoise > 0 and not measure:
        if model:
            parts.append(f"arnndn=m={_fpath(model)}:mix={min(1.0, denoise / 15):.2f}")
        else:
            # anlmdn's strength is relative to the signal's amplitude, hence the pre-gain first; at -23 LUFS
            # the floor drops by about 4.3·ln(s) - 1.5 dB (measured), so s = e^((dB + 1.5) / 4.3): 10 dB → 14.5
            parts.append(f"anlmdn=s={max(1.0, min(200.0, math.exp((denoise + 1.5) / 4.3))):.3g}:p=0.002:r=0.006:m=11")
    parts += ["deesser=i=0.3:m=0.5:f=0.5",
              "equalizer=f=250:t=q:w=1.2:g=-2.5", "equalizer=f=3000:t=q:w=1.4:g=2", "highshelf=f=9000:g=1.5",
              "acompressor=threshold=-22dB:ratio=2.5:attack=10:release=150:knee=4:makeup=1"]
    return ",".join(parts)


VOICE_LIMITER = "alimiter=limit=0.891:attack=3:release=80:level=0"     # -1 dBFS ceiling after the gain stage
VOICE_HEADROOM = 0.25     # the cached polished sound is written 12 dB down (16-bit flac) and brought back up on read
_voice_pool = ThreadPoolExecutor(max_workers=max(2, ((__import__("os").cpu_count() or 4) + 1) // 2))


def voice_cache_path(path: Path, cache_dir: Path, channel: str, af: str) -> Path:
    import hashlib
    return cache_dir / f"{path.name}.voice.{channel}.{hashlib.sha1(af.encode()).hexdigest()[:10]}.flac"


def polished_audio(path: Path, cache_dir: Path | None, channel: str, denoise: float, build: bool = True) -> Path | None:
    """The file's whole sound after the voice polish (channel pan, pre-gain, the chain — not the level gain
    or the limiter), as a flac in the cache, written VOICE_HEADROOM down. The denoiser runs single-threaded
    at ~9× realtime and ffmpeg runs a whole filter graph in one thread, so polishing inside a render made
    a 15-minute vlog take 25 minutes; built once (in the background after import, or in parallel ahead
    of a render) it is reused by every render. None when there is no cache dir or `build` is False and it
    is not there yet."""
    if not cache_dir:
        return None
    ch = effective_channel(path, cache_dir, channel)
    chain, _ = voice_filters(path, cache_dir, ch, denoise)        # also caches the polished loudness
    pan = CHANNEL_PAN.get(ch, "")
    af = (pan + "," if pan else "") + chain + f",volume={VOICE_HEADROOM:g}"
    out = voice_cache_path(path, cache_dir, ch, af)
    if out.exists() and out.stat().st_size > 0:
        return out
    if not build:
        return None
    tmp = out.with_name(out.name + ".part")
    r = subprocess.run(_nice(["ffmpeg", "-hide_banner", "-y", "-loglevel", "error", "-vn", "-i", str(path),
                              "-map", f"0:a:{probe(path, cache_dir).audio_index}", "-af", af,
                              "-c:a", "flac", "-sample_fmt", "s16", "-compression_level", "3", "-f", "flac", str(tmp)]),
                       capture_output=True, text=True)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"voice polish of {path.name} failed: {r.stderr.strip()[-300:]}")
    for old in cache_dir.glob(f"{path.name}.voice.{ch}.*.flac"):     # an earlier chain's version
        if old != out:
            old.unlink(missing_ok=True)
    tmp.replace(out)
    return out


def polish_many(jobs: list[tuple[Path, Path, str, float]], cancel=None, status=None) -> list[Path | None]:
    """Build the polished sound of several files in parallel (one single-threaded ffmpeg each)."""
    todo = [(i, j) for i, j in enumerate(jobs) if polished_audio(*j, build=False) is None]
    out: list[Path | None] = [polished_audio(*j, build=False) for j in jobs]
    if not todo:
        return out
    done = 0
    if status:
        status(f"polishing {len(todo)} voice track{'s' if len(todo) > 1 else ''}…")
    futs = {_voice_pool.submit(polished_audio, *j): i for i, j in todo}
    for f in futs:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("cancelled")
        try:
            out[futs[f]] = f.result()
        except Exception as e:      # noqa: the render falls back to polishing inline
            out[futs[f]] = None
            if status:
                status(str(e)[:120])
        done += 1
        if status and done < len(todo):
            status(f"polishing voice tracks… {done}/{len(todo)}")
    return out


def voice_state(path: Path, cache_dir: Path | None, channel: str, denoise: float) -> dict:
    """For the GUI, from the cache only: {"pregain": dB before the polish chain, "lufs": loudness after it
    (None if not measured yet)}."""
    raw = cached_loudness(path, cache_dir, channel)
    pre = level_gain_db(raw, VOICE_PRE_LUFS)
    ch = effective_channel(path, cache_dir, channel, compute=False)
    return {"pregain": round(pre, 2), "lufs": cached_loudness(path, cache_dir, ch, voice_chain(denoise, rnnoise_model(), pre, measure=True))}


def voice_filters(path: Path, cache_dir: Path | None, channel: str, denoise: float) -> tuple[str, float | None]:
    """(polish chain for this file, loudness after it) — the chain includes the pre-gain from the file's
    own loudness; both cached."""
    pre = level_gain_db(measure_loudness(path, cache_dir, channel), VOICE_PRE_LUFS)
    lufs = measure_loudness(path, cache_dir, channel, voice_chain(denoise, rnnoise_model(), pre, measure=True))
    return voice_chain(denoise, rnnoise_model(), pre), lufs


def _fpath(f: Path) -> str:
    """A path quoted for use inside a filter option."""
    return str(f).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _loud_cache(path: Path, cache_dir: Path | None, channel: str = "stereo", voice: str = "") -> Path | None:
    if not cache_dir:
        return None
    tag = ("" if channel == "stereo" else f".{channel}") + (".voice" if voice else "")
    return cache_dir / (path.name + f".loud{tag}.json")


def _read_cache(f: Path | None, path: Path) -> dict | None:
    import json
    if f and f.exists():
        try:
            d = json.loads(f.read_text())
            if d.get("size") == path.stat().st_size:
                return d
        except Exception:
            pass
    return None


def _audio_stats(path: Path, af: str) -> tuple[float | None, list[float]]:
    """One ffmpeg pass over the audio: (integrated LUFS or None if silent, per-channel RMS dB).
    Measured with ebur128 — loudnorm's measuring mode resamples to 192 kHz and is ten times slower for
    the same integrated loudness."""
    import re
    r = subprocess.run(_nice(["ffmpeg", "-hide_banner", "-nostats", "-vn", "-i", str(path), "-af",
                              af + "astats=measure_overall=none:measure_perchannel=RMS_level,ebur128=framelog=quiet",
                              "-f", "null", "-"]), capture_output=True, text=True)
    lufs: float | None = None
    m = re.search(r"Integrated loudness:\s*I:\s*(-?[0-9.]+|-inf)\s*LUFS", r.stderr)
    if m and m.group(1) != "-inf":
        try:
            v = float(m.group(1))
            lufs = v if v > -60 else None
        except ValueError:
            lufs = None
    rms = []
    for v in re.findall(r"Channel: \d+\s*\n.*?RMS level dB: (\S+)", r.stderr, re.S):
        try:
            rms.append(max(-120.0, float(v)))
        except ValueError:
            rms.append(-120.0)
    return lufs, rms


def audio_analysis(path: Path, cache_dir: Path | None = None) -> dict:
    """Loudness (LUFS) and per-channel RMS (dB) of a file's audio as recorded; cached in
    cache/<name>.loud.json. `one_sided` is "left"/"right" when only that channel carries sound (a mic
    plugged into one channel), else None. lufs is None for no/silent audio."""
    import json
    path = Path(path)
    cache = _loud_cache(path, cache_dir)
    d = _read_cache(cache, path)
    if d and "rms" in d:
        return d
    lufs, rms = _audio_stats(path, "")
    side = None
    if len(rms) == 2:
        l, r = rms
        if l > -45 and r < l - ONE_SIDED_DB:
            side = "left"
        elif r > -45 and l < r - ONE_SIDED_DB:
            side = "right"
    d = {"size": path.stat().st_size, "lufs": lufs, "rms": [round(x, 1) for x in rms], "one_sided": side}
    if cache:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(d))
    return d


def effective_channel(path: Path, cache_dir: Path | None, channel: str = "auto", compute: bool = True) -> str:
    """What a segment's `channel` setting means for this file: stereo | left | right | mix.
    auto → the live channel of a one-sided take, else stereo; left/right/mix on a mono file → stereo.
    compute=False only looks at the cache (unknown → stereo)."""
    path = Path(path)
    d = (audio_analysis(path, cache_dir) if compute else _read_cache(_loud_cache(path, cache_dir), path)) or {}
    if channel in CHANNEL_PAN:
        return channel if len(d.get("rms") or [0, 0]) >= 2 else "stereo"
    if channel == "stereo":
        return "stereo"
    return d.get("one_sided") or "stereo"


def measure_loudness(path: Path, cache_dir: Path | None = None, channel: str = "stereo", voice: str = "") -> float | None:
    """Integrated loudness (LUFS) of a file's audio *as it will be heard* for `channel` (see
    effective_channel) and, when `voice` is a filter chain (voice_chain), after that polish; cached.
    None if no/silent audio."""
    import json
    path = Path(path)
    ch = effective_channel(path, cache_dir, channel)
    if ch == "stereo" and not voice:
        return audio_analysis(path, cache_dir).get("lufs")
    cache = _loud_cache(path, cache_dir, ch, voice)
    d = _read_cache(cache, path)
    if d and d.get("af", "") == voice:
        return d.get("lufs")
    af = (CHANNEL_PAN[ch] + "," if ch != "stereo" else "") + (voice + "," if voice else "")
    lufs, _ = _audio_stats(path, af)
    if cache:
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"size": path.stat().st_size, "lufs": lufs, "af": voice}))
    return lufs


def cached_loudness(path: Path, cache_dir: Path | None, channel: str = "auto", voice: str = "") -> float | None:
    """measure_loudness from the cache only (None when not measured yet)."""
    path = Path(path)
    ch = effective_channel(path, cache_dir, channel, compute=False)
    d = _read_cache(_loud_cache(path, cache_dir, ch, voice), path)
    return d.get("lufs") if d and d.get("af", "") == voice else None


def one_sided(path: Path, cache_dir: Path | None) -> str | None:
    """The only live channel of a file ("left"/"right") from the cache; None if stereo or not measured."""
    d = _read_cache(_loud_cache(Path(path), cache_dir), Path(path))
    return d.get("one_sided") if d else None


def level_gain_db(lufs: float | None, target: float, limit: float = 12.0) -> float:
    """Gain (dB) that moves `lufs` to `target`, clamped to ±limit."""
    if lufs is None:
        return 0.0
    return max(-limit, min(limit, target - lufs))


# --------------------------------------------------------------------------- recordings

# Input flags that let ffmpeg read a recording whose last chunk was cut off by a crash.
_TOLERANT = ["-fflags", "+genpts+discardcorrupt+igndts", "-err_detect", "ignore_err"]


def ingest_recording(p: Project, blob: Path, kind: str, stamp: str, container: str = "webm") -> str:
    """Transcode a browser MediaRecorder stream (webm/mp4, possibly truncated) into a project asset.
    kind='clip' -> clips/REC_<stamp>.mp4 (H.264 + AAC); kind='voiceover' -> audio/VO_<stamp>.m4a.
    Returns the project-relative path."""
    p.ensure_dirs()
    fmt = ["-f", "matroska" if container == "webm" else "mp4"]
    if kind == "voiceover":
        dst = p.audio_dir / f"VO_{stamp}.m4a"
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_TOLERANT, *fmt, "-i", str(blob), "-vn",
               "-af", "aresample=48000,highpass=f=70", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(dst)]
        # the channels stay as recorded (no mono downmix): a receiver that feeds one side only is detected
        # like a clip's (audio_analysis one_sided) and that side goes to both ears
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-500:])
        rel = f"audio/{dst.name}"
        measure_loudness(dst, p.cache_dir)
        return rel
    # Fast path: the browser already encoded H.264/AAC (or VP8/VP9/Opus); just rewrite the container so the
    # file has a proper header/duration. Takes milliseconds, and the result plays in the browser as-is.
    try:
        binfo = probe(blob)
        has_audio = binfo.has_audio
    except Exception:
        binfo, has_audio = None, True
    if browser_playable(binfo):
        ext = ".mp4" if binfo.codec == "h264" else ".webm"
        dst = p.clips_dir / f"REC_{stamp}{ext}"
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_TOLERANT, *fmt, "-i", str(blob), "-c", "copy",
               "-metadata", f"creation_time={stamp}"]
        cmd += ["-movflags", "+faststart"] if ext == ".mp4" else ["-cues_to_front", "1"]
        r = subprocess.run(cmd + [str(dst)], capture_output=True, text=True)
        if r.returncode == 0 and dst.exists() and dst.stat().st_size > 1000:
            try:
                info = probe(dst, p.cache_dir)
                if info.duration > 0 and browser_playable(info):
                    rel = f"clips/{dst.name}"
                    try:
                        make_thumbnail(p, rel)
                    except Exception:
                        pass
                    prepare_async(p, rel)      # proxy + loudness in the background
                    return rel
            except Exception:
                pass
        dst.unlink(missing_ok=True)
    dst = p.clips_dir / f"REC_{stamp}.mp4"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_TOLERANT, *fmt, "-i", str(blob),
           "-vf", "scale='min(1920,iw)':-2,fps=30,format=yuv420p", *hw.h264("12M", "high"),
           "-color_primaries:v", "bt709", "-color_trc:v", "bt709", "-colorspace:v", "bt709"]
    cmd += (["-af", "aresample=48000", "-c:a", "aac", "-b:a", "192k", "-ac", "2"] if has_audio else ["-an"])
    cmd += ["-movflags", "+faststart", "-metadata", f"creation_time={stamp}", str(dst)]
    r = hw.run(cmd)
    if r.returncode != 0 and has_audio:  # audio track may be unusable in a truncated file; keep the video
        cmd[cmd.index("-af"):cmd.index("-af") + 8] = ["-an"]
        r = hw.run(cmd)
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 1000:
        dst.unlink(missing_ok=True)
        raise RuntimeError(r.stderr[-500:] or "empty output")
    rel = f"clips/{dst.name}"
    probe(dst, p.cache_dir)
    try:
        make_thumbnail(p, rel)
    except Exception:
        pass
    prepare_async(p, rel)
    return rel


# --------------------------------------------------------------------------- filmstrips

SEEK_STRIP_MAX = 16             # filmstrips of up to this many frames are made by seeking to each frame
KEYFRAME_STRIP_SPACING = 4.0    # seconds between filmstrip frames above which keyframe-only decoding is used


def filmstrip(p: Project, src_rel: str, n: int = 8, start: float = 0.0, end: float | None = None, height: int = 72) -> Path:
    """n evenly spaced frames between start and end tiled into one JPEG (from the proxy when available)."""
    import hashlib
    src = proxy_path(p, src_rel) if proxy_path(p, src_rel).exists() else p.resolve(src_rel)
    info = probe(p.resolve(src_rel), p.cache_dir)
    end = info.duration if end is None else min(end, info.duration)
    start = max(0.0, min(start, end))
    dur = max(0.05, end - start)
    key = hashlib.sha1(f"v4|{src_rel}|{n}|{start:.2f}|{end:.2f}|{height}|{src.stat().st_mtime}".encode()).hexdigest()[:16]
    out = p.cache_dir / "strips" / f"{key}.jpg"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    fw = int(height * info.width / max(1, info.height)) if info.width and info.height else height
    fw += fw % 2
    tr = _track_meta(p, src_rel)
    if tr and dur / n >= tr["step"] / 2:              # the track has a frame for (nearly) every one the strip shows
        return _strip_from_track(p, src_rel, tr, n, start, dur, fw, height, out)
    if tr is None:
        track_async(p, src_rel)                       # the next strip of this clip is a few crops
    if n > SEEK_STRIP_MAX and dur / n >= 1.0 and _strip_by_seeks(src, info, n, start, dur, fw, height, out):
        return out
    if n <= SEEK_STRIP_MAX:
        # a few frames (a timeline block shows 1-3): seek straight to each one instead of decoding everything
        # between them. With a keyframe every half second in the proxy that is ~0.1 s whatever the clip's
        # length (an 11-minute clip took 1.5 s the old way).
        last = max(0.0, (info.video_end or info.duration) - 0.2)
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
        for i in range(n):
            cmd += ["-ss", f"{min(last, start + (i + 0.5) * dur / n):.3f}", "-i", str(src)]
        fc = ";".join(f"[{i}:v:0]scale={fw}:{height},setsar=1[v{i}]" for i in range(n))
        fc += (";" + "".join(f"[v{i}]" for i in range(n)) + f"hstack=inputs={n}[o]") if n > 1 else ";[v0]null[o]"
        tmp = out.with_name(f"{key}.{__import__('threading').get_ident()}.tmp.jpg")
        r = subprocess.run(cmd + ["-filter_complex", fc, "-map", "[o]", "-frames:v", "1", "-q:v", "5", str(tmp)],
                           capture_output=True, text=True)
        if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            tmp.replace(out)
            return out
        tmp.unlink(missing_ok=True)
    # pick frame i at start + (i + 0.5) * dur / n. Input seeking resets timestamps to 0 at the seek
    # point, so the thresholds are measured from there, not from the start of the file.
    seek = max(0.0, start - 0.5)
    sel = "+".join(f"lt(prev_pts*TB,{start - seek + (i + 0.5) * dur / n:.3f})*gte(pts*TB,{start - seek + (i + 0.5) * dur / n:.3f})" for i in range(n))
    vf = f"select='{sel}',scale={fw}:{height},tile={n}x1"
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{seek:.3f}", "-t", f"{dur + 1.5:.3f}",
           "-i", str(src), "-vf", vf, "-frames:v", "1", "-fps_mode", "passthrough", "-q:v", "5", str(out)]
    r = None
    if dur / n >= KEYFRAME_STRIP_SPACING:
        # frames far apart: decode keyframes only, in hardware (a 1080p take: ~1 s instead of ~10 s for the
        # whole clip). Cameras put a keyframe every 1–3 s, so the strip is still on the frame it should be.
        fast = cmd[:1] + hw.keyframe_decode_args() + ["-skip_frame", "nokey"] + cmd[1:]
        r = subprocess.run(fast, capture_output=True, text=True)
        if r.returncode != 0 or not out.exists():
            r = subprocess.run(cmd[:1] + ["-skip_frame", "nokey"] + cmd[1:], capture_output=True, text=True)
    if r is None or r.returncode != 0 or not out.exists():
        r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        # fallback: evenly sampled by fps
        vf = f"fps={n / dur:.6f},scale={fw}:{height},tile={n}x1"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                        "-i", str(src), "-vf", vf, "-frames:v", "1", "-q:v", "5", str(out)], capture_output=True)
    if not out.exists():
        raise RuntimeError("filmstrip failed")
    return out


# --------------------------------------------------------------------------- waveforms

def waveform(p: Project, src_rel: str, start: float = 0.0, end: float | None = None, width: int = 800, height: int = 40,
             color: str = "ffffff") -> Path:
    """Transparent PNG of the audio envelope between start and end (seconds)."""
    import hashlib
    src = p.resolve(src_rel)
    pr, au = proxy_path(p, src_rel), audio_path(p, src_rel)
    use = au if au.exists() else pr if pr.exists() else src
    info = probe(src, p.cache_dir)
    end = info.duration if end is None else min(end, info.duration)
    start = max(0.0, min(start, end))
    dur = max(0.05, end - start)
    key = hashlib.sha1(f"{src_rel}|{start:.2f}|{end:.2f}|{width}|{height}|{color}".encode()).hexdigest()[:16]
    out = p.cache_dir / "waves" / f"{key}.png"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    if not info.has_audio:
        from PIL import Image
        Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(out)
        return out
    fc = f"aformat=channel_layouts=mono,showwavespic=s={width}x{height}:colors=#{color}:scale=sqrt:filter=peak"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                        "-i", str(use), "-vn", "-filter_complex", f"[0:a:{0 if use in (pr, au) else info.audio_index}]{fc}",
                        "-frames:v", "1", str(out)], capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        from PIL import Image
        Image.new("RGBA", (width, height), (0, 0, 0, 0)).save(out)
    return out


def sort_by_capture_time(p: Project, rels: list[str]) -> list[str]:
    def key(rel):
        try:
            info = probe(p.resolve(rel), p.cache_dir)
            return (info.created or "", rel)
        except Exception:
            return ("", rel)
    return sorted(rels, key=key)


def audio_offset(a: Path, b: Path, expect: float = 0.0, slack: float = 0.4, window: float = 30.0) -> float | None:
    """`lag` such that time t of file `a` is time t + lag of file `b`, found by cross-correlating their sound:
    two recorders running on the same microphone (the narration, and the camera with its own copy of the sound),
    started a moment apart. `expect` is the rough answer (what the page measured); the search stays within
    `slack` of it, so a steady beat cannot lock onto the wrong period. None when either has no sound or the match
    is weak (silence): the caller keeps its own estimate."""
    import numpy as np
    sr = 8000

    def pcm(f: Path, start: float):
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{window + slack:.2f}", "-i", str(f), "-vn",
                            "-map", "0:a:0", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"], capture_output=True)
        return np.frombuffer(r.stdout, dtype=np.float32) if r.returncode == 0 else np.zeros(0, dtype=np.float32)
    try:
        x, y = pcm(a, max(0.0, -expect)), pcm(b, max(0.0, expect))       # both from the same moment, as far as `expect` knows
        n = min(len(x), len(y))
        if n < sr:                                   # under a second of sound in common
            return None
        x, y = x[:n] - x[:n].mean(), y[:n] - y[:n].mean()
        ex, ey = float(np.dot(x, x)), float(np.dot(y, y))
        if ex < 1e-6 or ey < 1e-6:
            return None
        size = 1 << int(np.ceil(np.log2(2 * n)))
        cc = np.fft.irfft(np.fft.rfft(y, size) * np.conj(np.fft.rfft(x, size)), size)      # cc[k] = sum x[t] * y[t + k]
        m = int(slack * sr)
        lags = np.concatenate([np.arange(0, m + 1), np.arange(-m, 0)])
        vals = np.concatenate([cc[:m + 1], cc[-m:]])
        k = int(np.argmax(vals))
        if vals[k] / (ex * ey) ** 0.5 < 0.3:
            return None
        return expect + float(lags[k]) / sr
    except Exception:
        return None
