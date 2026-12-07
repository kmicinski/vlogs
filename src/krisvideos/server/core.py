"""What the routes share: the app, the settings, load / commit and the undo history, the project as JSON, jobs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
import uuid

import yaml
from fastapi import FastAPI, HTTPException

from .. import ai, chrono, edits, media, pairing, render, titles
from ..config import Config, lens_for
from ..probe import is_video, probe
from ..project import Pip, Project


WEB = Path(__file__).parent.parent / "web"


# The GUI is served to a browser on another machine (Linux server) unless this is the Mac it runs on.
# KRISVIDEOS_REMOTE=1/0 overrides (e.g. a Mac serving the GUI over the network).
REMOTE = os.environ.get("KRISVIDEOS_REMOTE", "1" if sys.platform != "darwin" else "0") == "1"


app = FastAPI(title="krisvideos")
cfg = Config.load()     # every route's settings; create_app(cfg) copies the caller's over them


# ------------------------------------------------------------------ jobs
class Job:
    def __init__(self, kind: str, project: str):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.project = project
        self.status = "running"
        self.progress = 0.0
        self.secs = 0.0
        self.message = ""
        self.error = ""
        self.output = ""
        self.warnings: list[str] = []
        self.added: list[str] = []          # import jobs: project-relative paths brought in
        self.removed: list[str] = []        # the day picker: clips it took off the timeline
        self.stage = ""                     # a job in stages (the first pass): download | analyze | plan | apply
        self.info: dict = {}                # what a staged job's progress view shows (counts, the clip, ETA, the plan)
        self.cancel = threading.Event()
        self.started = time.time()

    def to_dict(self):
        return {k: getattr(self, k) for k in ("id", "kind", "project", "status", "progress", "secs", "message",
                                                 "error", "output", "warnings", "added", "removed", "stage")} | {"info": dict(self.info), "elapsed": round(time.time() - self.started, 1)}


JOBS: dict[str, Job] = {}


def _eta_text(secs: float | None) -> str:
    """'12 min left' / 'about a minute left' / '40 s left', for a job message."""
    if secs is None:
        return ""
    if secs >= 90:
        m = round(secs / 60)
        return f"{m // 60} h {m % 60} min left" if m >= 60 else f"{m} min left"
    if secs >= 50:
        return "about a minute left"
    return f"{max(5, int(round(secs / 5) * 5))} s left"


def _run_job(job: Job, fn):
    def wrap():
        try:
            fn(job)
            job.status = "done"
            job.progress = 1.0
        except Exception as e:  # noqa
            job.status = "cancelled" if "cancelled" in str(e) else "error"
            job.error = str(e)
    threading.Thread(target=wrap, daemon=True).start()
    JOBS[job.id] = job
    return job


# ------------------------------------------------------------------ undo
class History:
    """Undo/redo stacks of project.yaml text, persisted per project in cache/history.json."""
    LIMIT = 100

    def __init__(self):
        self.mem: dict[str, dict] = {}

    def _file(self, p: Project) -> Path:
        return p.cache_dir / "history.json"

    def get(self, p: Project) -> dict:
        import json
        h = self.mem.get(p.name)
        if h is None:
            h = {"undo": [], "redo": []}
            f = self._file(p)
            if f.exists():
                try:
                    h = json.loads(f.read_text())
                except Exception:
                    pass
            self.mem[p.name] = h
        return h

    def _persist(self, p: Project) -> None:
        import json
        try:
            p.cache_dir.mkdir(parents=True, exist_ok=True)
            self._file(p).write_text(json.dumps(self.mem[p.name]))
        except OSError:
            pass

    def push(self, p: Project, before: str) -> None:
        h = self.get(p)
        if h["undo"] and h["undo"][-1] == before:
            return
        h["undo"].append(before)
        del h["undo"][:-self.LIMIT]
        h["redo"].clear()
        self._persist(p)

    def undo(self, p: Project) -> bool:
        h = self.get(p)
        if not h["undo"]:
            return False
        h["redo"].append(p.path.read_text())
        p.path.write_text(h["undo"].pop())
        self._persist(p)
        return True

    def redo(self, p: Project) -> bool:
        h = self.get(p)
        if not h["redo"]:
            return False
        h["undo"].append(p.path.read_text())
        p.path.write_text(h["redo"].pop())
        self._persist(p)
        return True


HISTORY = History()


# ------------------------------------------------------------------ projects: load, look, commit
def project_dir(name: str) -> Path:
    d = (cfg.vlogs_path / name).resolve()
    if not str(d).startswith(str(cfg.vlogs_path.resolve())) or not (d / "project.yaml").exists():
        raise HTTPException(404, f"no project {name}")
    return d


def load(name: str) -> Project:
    p = Project.load(project_dir(name))
    p.extra["__before"] = p.path.read_text()
    return p


_peeked: dict[str, tuple] = {}


def peek(name: str) -> Project:
    """The project for *looking* only (filmstrips, waveforms, stills, the state poll: ~270 requests when a vlog
    opens): parsed once per version of project.yaml instead of once per request. Never change or commit it."""
    d = project_dir(name)
    st = (d / "project.yaml").stat()
    key = (st.st_mtime_ns, st.st_size)
    hit = _peeked.get(str(d))
    if hit and hit[0] == key:
        return hit[1]
    p = Project.load(d)
    _peeked[str(d)] = (key, p)
    return p


def commit(p: Project, follow: bool = True) -> None:
    """Save the project, recording the previous text for undo. Pictures and videos over the video and
    voiceovers follow the frames they were placed over when the clips under them change (`follow=False`:
    the edit has already put every track where it belongs, e.g. a cut through all of them)."""
    before = p.extra.pop("__before", None)
    if follow and before is not None and (p.images or p.voiceovers or p.videos):
        try:
            edits.follow_content(Project.from_dict(yaml.load(before, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}, p.folder), p)
        except Exception as e:  # never block an edit on this
            print(f"[follow_content] {e}")
    p.save()
    if before is not None and before != p.path.read_text():
        HISTORY.push(p, before)


def immich():
    from ..immich import Immich
    try:
        return Immich(cfg.immich_url, cfg.immich_api_key)
    except Exception as e:
        raise HTTPException(400, str(e))


def media_url(p: Project, rel: str) -> str:
    return f"/media/{p.name}/{rel}"


def proxy_url(p: Project, name: str) -> str:
    """The clip's proxy; its address changes when the file is remade, so the browser never plays a stale copy."""
    f = p.cache_dir / f"{name}.proxy.mp4"
    try:
        v = int(f.stat().st_mtime)
    except OSError:
        v = 0
    return media_url(p, f"cache/{name}.proxy.mp4") + f"?v={v}"


def measure_voice_async(p: Project, rel: str, channel: str) -> None:
    """Measure a file's loudness after the voice polish in the background (seconds per minute of
    audio), so the live player's level is right before the first render."""
    def work():
        try:
            media.voice_filters(p.resolve(rel), p.cache_dir, channel, p.audio.denoise)
        except Exception as e:  # pragma: no cover
            print(f"[media] voice loudness failed for {rel}: {e}")
    media._pool.submit(work)


def file_duration(p: Project, rel: str) -> float | None:
    try:
        return probe(p.resolve(rel), p.cache_dir).duration
    except Exception:
        return None


def chrono_at(p: Project, rel: str) -> int | None:
    """Where a clip goes so the timeline stays in shooting order (None: its time is unknown → the end)."""
    try:
        sh = chrono.clip_shot(p.folder, rel, cfg)
    except Exception:
        sh = None
    return chrono.insert_index(p, chrono.utc_dt(sh["utc"]), cfg) if sh else None


def autocut_added(p: Project, ids: list[str]) -> None:
    """The auto-cut for segments just added (now if their clip is analyzed, else when it is)."""
    for r in ai.autocut_new(p, ids, cfg):
        ai.log_event(p, r)


# ---- a separately recorded camera, paired with the app's takes by sound (pairing.py; the routes are in record.py)
def pairs_file(p: Project) -> Path:
    return p.cache_dir / "pairs.json"


def pairs_read(p: Project) -> dict:
    try:
        return json.loads(pairs_file(p).read_text())
    except (OSError, ValueError):
        return {}


def pairs_write(p: Project, d: dict) -> None:
    p.cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = pairs_file(p).with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    tmp.replace(pairs_file(p))


def pairs_json(p: Project) -> list[dict]:
    """What the editor offers: each camera file found to have recorded takes that are still in use here."""
    used = set(pairing.takes(p, ""))
    out = []
    for src, ms in pairs_read(p).items():
        live = [m for m in ms if m.get("ref") in used]
        if live and p.resolve(src).exists():
            out.append({"src": src, "name": Path(src).name, "takes": len(live), "seconds": round(sum(m.get("common") or 0 for m in live), 1),
                        "blips": sum(1 for m in live if m.get("how") == "blip")})
    return out


# ------------------------------------------------------------------ the project as JSON
_IMG_SIZE: dict[tuple, tuple[int, int]] = {}


def _image_size(path: Path) -> tuple[int, int]:
    key = (str(path), path.stat().st_mtime_ns)
    if key not in _IMG_SIZE:
        try:
            _IMG_SIZE[key] = titles.image_size(path)
        except Exception:
            _IMG_SIZE[key] = (0, 0)
    return _IMG_SIZE[key]


def pip_json(p: Project, pip: Pip) -> dict:
    f = p.resolve(pip.src)
    try:
        info = probe(f, p.cache_dir) if f.exists() else None
    except Exception:
        info = None
    st = media.media_status(p, pip.src)
    return {"src": pip.src, "offset": pip.offset, "speed": pip.speed, "volume": pip.volume, "box": list(pip.box), "fit": pip.fit, "shape": pip.shape,
            "hidden": pip.hidden, "cam": pip.cam, "media": info.to_dict() if info else None, "missing": info is None,
            "lens_effective": (lambda k: {"k1": k[0], "k2": k[1]} if k else None)(render.lens_params(None, pip.cam, cfg.lenses)),
            "proxy_url": proxy_url(p, Path(pip.src).name) if st["proxy"] else (media_url(p, pip.src) if media.browser_playable(info) else None),
            "thumb_url": media_url(p, f"cache/{Path(pip.src).name}.thumb.jpg") if st["thumb"] else None,
            "src_url": media_url(p, pip.src) if f.exists() else None}


def project_json(p: Project) -> dict:
    p.extra.pop("__before", None)
    h = HISTORY.get(p)
    infos = {}
    for s in p.timeline:
        if s.kind == "clip" and s.src not in infos:
            path = p.resolve(s.src)
            infos[s.src] = probe(path, p.cache_dir) if path.exists() else None
    usable = {k: v for k, v in infos.items() if v}
    try:
        layout = render.compute_layout(p, usable) if all(infos.values()) else None
    except Exception:
        layout = None
    placed = {pl.seg.id: pl for pl in layout.placed} if layout else {}
    gaps = media.keyframe_gaps(p, [s.src for s in p.timeline if s.kind == "clip" and infos.get(s.src)])
    segs = []
    for s in p.timeline:
        d = s.to_dict()
        d["kind"] = s.kind
        d["in"] = s.in_
        d["out"] = s.out
        d["title"] = s.text if s.kind == "title" else None
        if s.kind == "title":
            d["kicker"] = s.kicker
            d["image"] = s.image
            img = p.resolve(s.image) if s.image else None
            d["image_url"] = media_url(p, s.image) + f"?v={int(img.stat().st_mtime)}" if img and img.exists() and not Path(s.image).is_absolute() else None
            d["image_missing"] = bool(s.image) and not (img and img.exists())
        d["overlays"] = [o.to_dict() for o in s.overlays]
        d["fit"] = s.fit
        pl = placed.get(s.id)
        if pl:
            d["placed"] = pl.to_dict()
        if s.kind == "clip":
            info = infos.get(s.src)
            f = p.resolve(s.src)
            d["media"] = info.to_dict() if info else None
            d["missing"] = info is None
            st = media.media_status(p, s.src)
            # until the 540p proxy exists, a browser-playable source (e.g. a fresh recording) stands in for it
            d["proxy_url"] = proxy_url(p, Path(s.src).name) if st["proxy"] else (media_url(p, s.src) if media.browser_playable(info) else None)
            d["thumb_url"] = media_url(p, f"cache/{Path(s.src).name}.thumb.jpg") if st["thumb"] else None
            d["prep_failed"] = media.FAILED.get((str(p.folder), s.src))   # why it has no proxy (the editor stops waiting)
            d["src_url"] = media_url(p, s.src)
            # the slowest speed at which this clip exports from its keyframes alone (smooth and quick); a
            # timelapse slower than this decodes every frame (the editor marks it)
            d["smooth_speed"] = media.smooth_speed(gaps.get(s.src), layout.fps if layout else 30)
            d["channel"] = s.channel
            d["one_sided"] = media.one_sided(f, p.cache_dir) if info else None
            d["channel_effective"] = media.effective_channel(f, p.cache_dir, s.channel, compute=False) if info else "stereo"
            d["lufs"] = media.cached_loudness(f, p.cache_dir, s.channel) if info else None
            d["polish"] = s.polish
            d["mic"] = s.mic
            d["good_mic"] = media.good_mic(s.mic, cfg.good_mics)
            d["polished"] = bool(info and info.has_audio and render.polish_on(p, s.polish, s.mic))
            d["pregain"] = 0.0
            if d["polished"]:      # the live player approximates the polish: pre-gain + EQ, level from the polished loudness
                vs = media.voice_state(f, p.cache_dir, s.channel, p.audio.denoise)
                d["pregain"] = vs["pregain"]
                if vs["lufs"] is not None:
                    d["lufs"] = vs["lufs"]
            d["box"] = list(s.box) if s.box else None
            d["pip"] = pip_json(p, s.pip) if s.pip else None
            d["cam"] = s.cam
            # lens: the clip's own setting (null = the camera's configured one); lens_effective: what the export applies
            d["lens"] = "off" if s.lens == "off" else ({"k1": s.lens[0], "k2": s.lens[1]} if isinstance(s.lens, tuple) else None)
            k = render.lens_params(s.lens, s.cam, cfg.lenses)
            d["lens_effective"] = {"k1": k[0], "k2": k[1]} if k else None
            d["lens_source"] = "off" if s.lens == "off" else "clip" if isinstance(s.lens, tuple) else "camera" if k else None
            hit = lens_for(s.cam, cfg.lenses)
            d["lens_match"] = hit["match"] if hit else None     # the config entry this camera falls under
            d["audio_unlinked"] = next((v.id for v in p.voiceovers if v.kind == "clip" and v.from_seg == s.id), None)
        d["group"] = s.group
        segs.append(d)
    vos = []
    for v in p.voiceovers:
        f = p.resolve(v.file)
        vd = v.to_dict() | {"id": v.id, "at": v.at, "volume": v.volume, "duck_clips": v.duck_clips, "kind": v.kind,
                            "polish": v.polish, "polished": render.polish_on(p, v.polish, v.mic),
                            "missing": not f.exists(), "url": media_url(p, v.file) if f.exists() else None}
        try:
            vinfo = probe(f, p.cache_dir) if f.exists() else None
        except Exception:
            vinfo = None
        fdur = vinfo.duration if vinfo else 0
        vd["file_duration"] = fdur
        # which part of the file plays (a split layer is two parts), its speed, where it plays from, and how it
        # is heard (channel like a clip's: a one-sided take's live side to both ears)
        a0 = max(0.0, min(v.src_in, fdur))
        b0 = fdur if v.src_out is None else max(a0, min(v.src_out, fdur))
        vd.update({"in": a0, "out": b0, "speed": v.speed, "channel": v.channel, "mic": v.mic, "file": v.file,
                   "duration": (b0 - a0) / max(0.05, v.speed)})
        if v.kind == "clip":
            vd.update({"from": v.from_seg, "from_present": any(s.id == v.from_seg for s in p.timeline)})
            st = media.media_status(p, v.file)
            if st["audio"]:                      # the sound alone (small, index first); the clip or its proxy until it exists
                vd["url"] = media_url(p, f"cache/{Path(v.file).name}.audio.m4a")
            else:
                if vinfo:
                    media.audio_async(p, v.file)
                vd["url"] = proxy_url(p, Path(v.file).name) if st["proxy"] else (media_url(p, v.file) if media.browser_playable(vinfo) else None)
        vd["one_sided"] = media.one_sided(f, p.cache_dir) if vinfo else None
        vd["channel_effective"] = media.effective_channel(f, p.cache_dir, v.channel, compute=False) if vinfo else "stereo"
        vd["lufs"] = media.cached_loudness(f, p.cache_dir, v.channel) if vinfo else None
        vd["pregain"] = 0.0
        if vd["polished"] and vinfo:
            vs = media.voice_state(f, p.cache_dir, v.channel, p.audio.denoise)
            vd["pregain"] = vs["pregain"]
            if vs["lufs"] is not None:
                vd["lufs"] = vs["lufs"]
        vos.append(vd)
    stings = []
    for m in p.stings:
        f = p.resolve(m.file)
        span = render.sting_span(layout, m) if layout else None
        fades = render.sting_fades(p, layout, m) if layout else (m.fade_in or 0.0, m.fade_out or 0.0)
        md = m.to_dict() | {"id": m.id, "from": m.from_id, "to": m.to_id, "start": m.start, "volume": m.volume,
                            "fade_in": fades[0], "fade_out": fades[1], "fade_in_auto": m.fade_in is None, "fade_out_auto": m.fade_out is None,
                            "duck": m.duck, "loop": m.loop,
                            "credit": m.credit, "credit_pos": m.credit_pos, "credit_for": m.credit_for, "missing": not f.exists(),
                            "url": media_url(p, m.file) if f.exists() and not Path(m.file).is_absolute() else None,
                            "at": span[0] if span else None, "end": span[1] if span else None}
        try:
            md["file_duration"] = probe(f, p.cache_dir).duration if f.exists() else 0
        except Exception:
            md["file_duration"] = 0
        stings.append(md)
    images = []
    for m in p.images:
        f = p.resolve(m.file)
        iw, ih = _image_size(f) if f.exists() else (0, 0)
        images.append(m.to_dict() | {"id": m.id, "file": m.file, "at": m.at, "duration": m.duration, "box": list(m.box) if m.box else None,
                                     "fit": m.fit, "fade": m.fade, "missing": not f.exists(), "iw": iw, "ih": ih,
                                     "url": media_url(p, m.file) + f"?v={int(f.stat().st_mtime)}" if f.exists() and not Path(m.file).is_absolute() else None})
    videos = []
    vgaps = media.keyframe_gaps(p, [b.file for b in p.videos if p.resolve(b.file).exists()])
    for b in p.videos:
        f = p.resolve(b.file)
        try:
            binfo = probe(f, p.cache_dir) if f.exists() else None
        except Exception:
            binfo = None
        fdur = binfo.duration if binfo else 0
        a0 = max(0.0, min(b.src_in, fdur))
        b0 = fdur if b.src_out is None else max(a0, min(b.src_out, fdur))
        st = media.media_status(p, b.file)
        k = render.lens_params(b.lens, b.cam, cfg.lenses)
        dur = (b0 - a0) / max(0.01, b.speed)
        videos.append(b.to_dict() | {
            "id": b.id, "file": b.file, "at": b.at, "in": a0, "out": b0, "speed": b.speed, "volume": b.volume, "fit": b.fit,
            "box": list(b.box) if b.box else None, "shape": b.shape, "take": b.take,
            "fade": b.fade, "duration": dur, "end": b.at + dur, "file_duration": fdur,
            "media": binfo.to_dict() if binfo else None, "missing": binfo is None,
            "proxy_url": proxy_url(p, Path(b.file).name) if st["proxy"] else (media_url(p, b.file) if media.browser_playable(binfo) else None),
            "thumb_url": media_url(p, f"cache/{Path(b.file).name}.thumb.jpg") if st["thumb"] else None,
            "src_url": media_url(p, b.file) if f.exists() else None,
            "prep_failed": media.FAILED.get((str(p.folder), b.file)),
            "smooth_speed": media.smooth_speed(vgaps.get(b.file), layout.fps if layout else 30),
            "lufs": media.cached_loudness(f, p.cache_dir, b.channel) if binfo else None,
            "channel_effective": media.effective_channel(f, p.cache_dir, b.channel, compute=False) if binfo else "stereo",
            "lens_effective": {"k1": k[0], "k2": k[1]} if k else None,
        })
    clips = []
    for f in sorted(p.clips_dir.glob("*")) if p.clips_dir.exists() else []:
        if not is_video(f):
            continue
        rel = f"clips/{f.name}"
        try:
            info = probe(f, p.cache_dir).to_dict()
        except Exception:
            info = None
        st = media.media_status(p, rel)
        clips.append({
            "src": rel, "name": f.name, "media": info,
            "in_timeline": any(s.src == rel or (s.pip is not None and s.pip.src == rel) for s in p.timeline) or any(b.file == rel for b in p.videos),
            "thumb_url": media_url(p, f"cache/{f.name}.thumb.jpg") if st["thumb"] else None,
            "proxy_url": proxy_url(p, f.name) if st["proxy"] else (media_url(p, rel) if info and media.browser_playable(probe(f, p.cache_dir)) else None),
            "src_url": media_url(p, rel),
        })
    preview = p.out_dir / "preview.mp4"
    final = p.out_dir / p.output_filename()
    ymtime = p.path.stat().st_mtime
    return {
        "name": p.name, "title": p.title, "date": p.date, "folder": str(p.folder),
        "output": p.output.__dict__, "style": p.style.__dict__, "music": p.music.__dict__, "audio": p.audio.__dict__,
        "timeline": segs, "clips": clips, "voiceovers": vos, "stings": stings, "images": images, "videos": videos,
        "layout": {"width": layout.width, "height": layout.height, "total": layout.total, "fps": layout.fps,
                   "orientation": layout.orientation} if layout else None,
        "preview": {"url": media_url(p, "out/preview.mp4") + f"?v={int(preview.stat().st_mtime)}",
                    "stale": preview.stat().st_mtime < ymtime} if preview.exists() else None,
        "final": {"url": media_url(p, f"out/{final.name}") + f"?v={int(final.stat().st_mtime)}", "path": str(final),
                  "stale": final.stat().st_mtime < ymtime, "size": final.stat().st_size} if final.exists() else None,
        "yaml": p.path.read_text(),
        "can_undo": bool(h["undo"]), "can_redo": bool(h["redo"]),
        "target_lufs": p.audio.target_lufs, "match_levels": p.audio.match_levels,
        "ai": ai_json(p),
        "pairs": pairs_json(p),
        "sig": state_sig(p),
    }


def ai_json(p: Project) -> dict:
    """The AI's state for this vlog: what the auto-cut did lately, and how many clips it is still looking at."""
    d = p.extra.get("ai") or {}
    here = f"{p.folder.resolve()}|"
    busy = sum(1 for k, v in ai.STATUS.items() if k.startswith(here) and v.get("state") in ("queued", "running"))
    return {"log": list(d.get("log") or [])[-10:], "pending": len(d.get("pending") or []), "busy": busy,
            "enabled": cfg.ai_enabled, "autocut": cfg.ai_autocut}


def state_sig(p: Project) -> str:
    """Changes whenever the editor would draw something different: the project file, a clip's thumbnail or
    proxy arriving (or failing), the AI's queue, a finished render. The page polls this (a millisecond)
    and fetches the whole project only when it changed."""
    import hashlib
    st = p.path.stat()
    parts: list = [st.st_mtime_ns, st.st_size]
    seen = set()
    for s in [*p.timeline, *p.videos]:
        for rel in (getattr(s, "file", None) or (s.src if s.kind == "clip" else None), s.pip.src if getattr(s, "pip", None) else None):
            if rel and rel not in seen:
                seen.add(rel)
                for f in (media.thumb_path(p, rel), media.proxy_path(p, rel), media.gop_path(p, rel)):
                    try:
                        parts.append(f.stat().st_mtime_ns)
                    except OSError:
                        parts.append(0)
                parts.append((str(p.folder), rel) in media.FAILED)
    a = ai_json(p)
    parts += [a["pending"], a["busy"], len(a["log"]), a["log"][-1].get("t") if a["log"] else 0]
    try:
        parts.append(pairs_file(p).stat().st_mtime_ns)      # a camera's file found to be a second recording of a take
    except OSError:
        parts.append(0)
    for f in (p.out_dir / "preview.mp4", p.out_dir / p.output_filename()):
        try:
            parts.append(f.stat().st_mtime_ns)
        except OSError:
            parts.append(0)
    h = HISTORY.get(p)
    parts += [bool(h["undo"]), bool(h["redo"])]
    return hashlib.sha1(repr(parts).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ render
def start_render(name: str, mode: str):
    p = load(name)
    kind = "preview" if mode == "preview" else "render"
    for j in JOBS.values():
        if j.project == name and j.kind == kind and j.status == "running":
            if kind == "render":
                return j.to_dict()            # an export already under way: join it rather than start over
            j.cancel.set()                    # a newer preview replaces the one in progress
    job = Job(kind, name)

    def work(job: Job):
        def prog(frac, secs):
            job.progress, job.secs = frac, secs
        def status(text):
            job.message = text
        plan = render.render(p, mode=mode, progress=prog, cancel=job.cancel, status=status, workers=cfg.render_workers)
        job.warnings = plan.warnings
        job.output = str(plan.output)

    return _run_job(job, work).to_dict()
