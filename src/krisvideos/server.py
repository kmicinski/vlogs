"""Local web GUI: FastAPI backend + static single-page frontend in web/."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path

import yaml
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile, File
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ai, calib, chrono, edits, library, media, pairing, render, titles
from .cli import new_project as make_project, masthead_rel, move_project, sting_rel
from .edits import title_at
from .config import Config, clean_lenses, lens_for
from .probe import is_video, probe
from .project import CHANNELS, CREDIT_POSITIONS, Overlay, Pip, Project, Segment, Voiceover, box4, lens_value, polish_value
from .timeutil import parse_time

WEB = Path(__file__).parent / "web"


# --------------------------------------------------------------------------- jobs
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



class SettingsIn(BaseModel):
    vlogs_dir: str | None = None
    good_mics: list[str] | None = None
    render_workers: int | None = None
    immich_url: str | None = None
    immich_api_key: str | None = None
    default_orientation: str | None = None
    default_title_subtitle: str | None = None
    default_music: str | None = None
    music_dir: str | None = None
    default_transition: str | None = None
    default_title_kicker: str | None = None
    masthead_image: str | None = None
    intro_black_hold: float | None = None
    intro_masthead_seconds: float | None = None
    intro_title_seconds: float | None = None
    intro_sting: str | None = None
    intro_sting_start: float | None = None
    intro_sting_volume: float | None = None
    font: str | None = None
    title_bg: str | None = None
    title_fg: str | None = None
    title_accent: str | None = None
    lenses: list | None = None      # [{match, k1, k2}]: lens corrections per camera label (see Config.lenses)


class RenameIn(BaseModel):
    title: str | None = None
    date: str | None = None     # YYYY-MM-DD
    name: str | None = None     # new folder name
    today: bool = False         # move it to today (name follows when the vlog is named after its day)


class NewProject(BaseModel):
    name: str | None = None
    title: str | None = None
    opening: bool = True
    trim: bool = False          # leave pulled clips off the timeline (the GUI opens them in the trimmer)
    pull_immich: bool = False


class YamlIn(BaseModel):
    yaml: str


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


def _cached_lufs(p: Project, rel: str):
    import json
    f = p.cache_dir / (Path(rel).name + ".loud.json")
    if f.exists():
        try:
            return json.loads(f.read_text()).get("lufs")
        except Exception:
            return None
    return None


# --------------------------------------------------------------------------- app
def _asset_dest(p: Project, name: str, size: int | None = None) -> Path:
    """A free path in assets/ for `name` (reusing an existing file only when it is the same size)."""
    d = p.folder / "assets"
    d.mkdir(parents=True, exist_ok=True)
    dst, stem, suf, n = d / name, Path(name).stem, Path(name).suffix, 2
    while dst.exists() and (size is None or dst.stat().st_size != size):
        dst = d / f"{stem}_{n}{suf}"
        n += 1
    return dst


def _browser_image(path: Path) -> Path:
    """HEIC/HEIF (iPhone photos) -> JPEG next to it, so browsers and Pillow can use it."""
    if path.suffix.lower() not in (".heic", ".heif"):
        return path
    jpg = path.with_suffix(".jpg")
    if not jpg.exists():
        r = subprocess.run(["sips", "-s", "format", "jpeg", str(path), "--out", str(jpg)], capture_output=True, text=True)
        if r.returncode != 0 or not jpg.exists():
            raise HTTPException(400, f"could not convert {path.name}: {r.stderr.strip()[:200]}")
    path.unlink(missing_ok=True)
    return jpg


def _import_asset(p: Project, path: str) -> str:
    """An image for a card or for the images track: project-relative paths are kept; absolute paths
    are copied into assets/ (HEIC photos become JPEG)."""
    src = Path(path).expanduser()
    if not src.is_absolute():
        if not p.resolve(path).exists():
            raise HTTPException(400, f"missing {path}")
        return path
    if not src.exists():
        raise HTTPException(400, f"missing {path}")
    dst = _asset_dest(p, src.name, src.stat().st_size)
    if not dst.exists():
        shutil.copy2(src, dst)
    return f"assets/{_browser_image(dst).name}"


_IMG_SIZE: dict[tuple, tuple[int, int]] = {}


def _image_size(path: Path) -> tuple[int, int]:
    key = (str(path), path.stat().st_mtime_ns)
    if key not in _IMG_SIZE:
        try:
            _IMG_SIZE[key] = titles.image_size(path)
        except Exception:
            _IMG_SIZE[key] = (0, 0)
    return _IMG_SIZE[key]


def _box(v) -> tuple | None:
    """A box from the API: null/"full" = full screen, else {x, y, w} or [x, y, w] fractions of the frame."""
    if v in (None, "", "full"):
        return None
    if isinstance(v, dict):
        v = (v.get("x", 0.5), v.get("y", 0.5), v.get("w", 0.4))
    x, y, w = (float(t) for t in v)
    return (max(-0.5, min(1.5, x)), max(-0.5, min(1.5, y)), max(0.03, min(2.0, w)))


# The GUI is served to a browser on another machine (Linux server) unless this is the Mac it runs on.
# KRISVIDEOS_REMOTE=1/0 overrides (e.g. a Mac serving the GUI over the network).
REMOTE = os.environ.get("KRISVIDEOS_REMOTE", "1" if sys.platform != "darwin" else "0") == "1"
UPLOAD_KINDS = ("files", "folder", "music", "image", "images")
TAIL_MIN = 0.3      # seconds a narration take must run past the end of the vlog to make the vlog longer


def create_app(cfg: Config) -> FastAPI:
    app = FastAPI(title="krisvideos")
    root = cfg.vlogs_path
    root.mkdir(parents=True, exist_ok=True)
    immich_cache: dict[str, tuple[float, list]] = {}

    def project_dir(name: str) -> Path:
        d = (root / name).resolve()
        if not str(d).startswith(str(root.resolve())) or not (d / "project.yaml").exists():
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

    # ---- a separately recorded camera, paired with the app's takes by sound (pairing.py)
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
                out.append({"src": src, "name": Path(src).name, "takes": len(live), "seconds": round(sum(m.get("common") or 0 for m in live), 1)})
        return out

    def pair_check(folder: Path, rel: str) -> None:
        """A clip landed: did it also record takes made in the app? (Runs in the slow lane; a camera's hour of
        sound takes seconds to read.)"""
        try:
            p = Project.load(folder)
            if Path(rel).name.startswith("REC_"):       # a take made here: nothing to pair it with yet
                return
            cams = [rel]
            found = pairs_read(p)
            changed = False
            for cam in cams:
                if not pairing.takes(p, cam) or not p.resolve(cam).exists():
                    continue
                ms = pairing.to_json(pairing.find(p, cam))
                if ms or cam in found:
                    found[cam] = ms
                    changed = True
            if changed:
                pairs_write(p, {k: v for k, v in found.items() if v})
        except Exception as e:      # never in the way of an import
            print(f"[pairing] {rel}: {e}")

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
        from .immich import Immich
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
            md = m.to_dict() | {"id": m.id, "from": m.from_id, "to": m.to_id, "start": m.start, "volume": m.volume,
                                "fade_in": m.fade_in, "fade_out": m.fade_out, "duck": m.duck, "loop": m.loop,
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

    # ------------------------------------------------------------------ static
    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.middleware("http")
    async def no_stale_static(request: Request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/media/{name}/{path:path}")
    def media_file(name: str, path: str, request: Request):
        d = project_dir(name)
        f = (d / path).resolve()
        if not str(f).startswith(str(d)) or not f.exists():
            raise HTTPException(404)
        return FileResponse(f, headers={"Accept-Ranges": "bytes", "Cache-Control": "no-cache"})

    @app.get("/api/projects/{name}/strip")
    def filmstrip(name: str, src: str, n: int = 8, start: float = 0.0, end: float | None = None, h: int = 72):
        """A horizontal strip of n frames from src between start and end (source seconds)."""
        p = peek(name)
        f = media.filmstrip(p, src, n=max(1, min(n, 60)), start=start, end=end, height=h)
        return FileResponse(f, headers={"Cache-Control": "max-age=3600"})

    @app.get("/api/projects/{name}/music")
    def music_file(name: str):
        p = load(name)
        f = p.resolve(p.music.file) if p.music.file else None
        if not f or not f.exists():
            raise HTTPException(404, "no music")
        return FileResponse(f, headers={"Accept-Ranges": "bytes"})

    @app.get("/api/projects/{name}/wave")
    def wave(name: str, src: str, start: float = 0.0, end: float | None = None, w: int = 800, h: int = 40, color: str = "ffffff"):
        p = peek(name)
        if src == "music":
            if not p.music.file:
                raise HTTPException(404, "no music")
            src = str(p.resolve(p.music.file))
        f = media.waveform(p, src, start=start, end=end, width=max(8, min(w, 4000)), height=max(4, min(h, 200)), color=color)
        return FileResponse(f, headers={"Cache-Control": "max-age=3600"})

    @app.post("/api/projects/{name}/undo")
    def undo(name: str):
        p = load(name)
        if not HISTORY.undo(p):
            raise HTTPException(400, "nothing to undo")
        return project_json(Project.load(p.folder))

    @app.post("/api/projects/{name}/redo")
    def redo(name: str):
        p = load(name)
        if not HISTORY.redo(p):
            raise HTTPException(400, "nothing to redo")
        return project_json(Project.load(p.folder))

    # ------------------------------------------------------------------ settings
    @app.get("/api/settings")
    def get_settings():
        # remote: the GUI runs in a browser on another machine (the sonic server), so files are picked
        # and saved by the browser (uploads / downloads) instead of the macOS dialogs and Finder.
        return {**cfg.public(), "remote": REMOTE}

    @app.put("/api/settings")
    def put_settings(s: SettingsIn):
        for k, v in s.model_dump().items():
            if v is None:
                continue
            if k == "immich_api_key" and v.startswith("••••"):
                continue
            if k == "lenses":
                v = clean_lenses(v)
            setattr(cfg, k, v)
        cfg.save()
        nonlocal root
        root = cfg.vlogs_path
        root.mkdir(parents=True, exist_ok=True)
        return cfg.public()

    @app.get("/api/immich/status")
    def immich_status():
        if not (cfg.immich_url and cfg.immich_api_key):
            return {"configured": False, "ok": False, "error": "not configured"}
        try:
            im = immich()
            me = im.me()
            return {"configured": True, "ok": True, "user": me.get("name") or me.get("email")}
        except Exception as e:
            return {"configured": True, "ok": False, "error": str(e)[:300]}

    # ------------------------------------------------------------------ projects
    @app.get("/api/projects")
    def list_projects():
        out = []
        for d in sorted(root.iterdir(), reverse=True) if root.exists() else []:
            if (d / "project.yaml").exists():
                try:
                    p = Project.load(d)
                    out.append({"name": d.name, "title": p.title, "date": p.date, "segments": len(p.timeline),
                                "rendered": (p.out_dir / p.output_filename()).exists()})
                except Exception as e:
                    out.append({"name": d.name, "title": d.name, "date": "", "segments": 0, "error": str(e)})
        return out

    @app.post("/api/projects")
    def new_project(body: NewProject):
        name = (body.name or dt.date.today().isoformat()).strip()
        folder = root / name
        if (folder / "project.yaml").exists():
            raise HTTPException(409, f"project {name} already exists")
        p = make_project(cfg, folder, body.title, body.opening)
        p.save()
        out = {"project": project_json(p), "job": None}
        if body.pull_immich and cfg.immich_url and cfg.immich_api_key:
            try:
                day = dt.date.fromisoformat(name)
            except ValueError:
                day = dt.date.today()
            vids = immich().videos_on(day)
            if vids:
                out["job"] = import_immich(name, {"assets": [{"id": v["id"], "filename": v["filename"]} for v in vids],
                                                  "add": not body.trim})
        return out

    @app.get("/api/projects/{name}")
    def get_project(name: str):
        p = load(name)
        media.prepare_missing(p)      # clips a restart left without a thumbnail / proxy are picked up again
        return project_json(p)

    @app.get("/api/projects/{name}/state")
    def get_state(name: str):
        return {"sig": state_sig(peek(name))}

    @app.post("/api/projects/{name}/rename")
    def rename_project(name: str, body: RenameIn):
        """Retitle, move to another day and/or rename the folder; the opening date card follows the date and
        cards showing the title follow the title. Returns {"project", "name"} (the name may have changed)."""
        p = load(name)
        date, new = body.date, (body.name or "").strip() or None
        if body.today:
            date = dt.date.today().isoformat()
        if date:
            try:
                dt.date.fromisoformat(date)
            except ValueError:
                raise HTTPException(400, f"date must be YYYY-MM-DD, not {date!r}")
            if new is None and body.today:
                try:
                    dt.date.fromisoformat(p.name)
                    new = date            # a vlog named after its day keeps that convention
                except ValueError:
                    pass
            edits.redate(p, date, new)
        if body.title is not None and body.title.strip():
            edits.retitle(p, body.title.strip())
        commit(p)
        if new and new != p.name:
            try:
                p = move_project(p, root, new)
            except FileExistsError as e:
                raise HTTPException(409, str(e))
            except ValueError as e:
                raise HTTPException(400, str(e))
        return {"project": project_json(p), "name": p.name}

    @app.delete("/api/projects/{name}")
    def delete_project(name: str):
        d = project_dir(name)
        trash = (Path.home() / ".Trash" if sys.platform == "darwin" else root / ".trash") / f"{name}-{int(time.time())}"
        trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(d), str(trash))
        return {"ok": True, "moved_to": str(trash)}

    @app.put("/api/projects/{name}/yaml")
    def put_yaml(name: str, body: YamlIn):
        d = project_dir(name)
        try:
            data = yaml.safe_load(body.yaml) or {}
            p = Project.from_dict(data, d)
            render.compute_layout(p)  # validates clips exist
        except Exception as e:
            raise HTTPException(400, f"invalid project: {e}")
        commit(p)
        return project_json(p)

    @app.patch("/api/projects/{name}")
    def patch_project(name: str, body: dict):
        p = load(name)
        if "title" in body:
            p.title = str(body["title"])
        before = (p.audio.polish, p.audio.denoise)
        for section in ("output", "style", "music", "audio"):
            for k, v in (body.get(section) or {}).items():
                obj = getattr(p, section)
                if hasattr(obj, k):
                    cur = getattr(obj, k)
                    if isinstance(cur, bool):
                        v = bool(v)
                    elif isinstance(cur, float):
                        v = float(v)
                    elif isinstance(cur, int):
                        v = int(v) if v not in (None, "") else None
                    setattr(obj, k, v)
        if p.audio.polish and (p.audio.polish, p.audio.denoise) != before:
            for seg in p.timeline:
                if seg.kind == "clip" and render.polish_on(p, seg.polish, seg.mic) and p.resolve(seg.src).exists():
                    measure_voice_async(p, seg.src, seg.channel)
            for v in p.voiceovers:
                if render.polish_on(p, v.polish) and p.resolve(v.file).exists():
                    measure_voice_async(p, v.file, v.channel)
        commit(p)
        return project_json(p)

    # ------------------------------------------------------------------ segments
    @app.post("/api/projects/{name}/segments")
    def add_segment(name: str, body: dict):
        p = load(name)
        at = body.get("at")
        if body.get("kind") == "masthead":
            rel = masthead_rel(p, cfg)
            if not rel:
                raise HTTPException(400, "no masthead image configured (Settings → App)")
            p.add_title("", "", float(body.get("duration") or 3), at=at, image=rel)
        elif body.get("kind") == "title":
            image = body.get("image") or None
            if image:
                image = _import_asset(p, image)
            p.add_title(body.get("text") or ("" if image else "Title"), body.get("subtitle") or "",
                        float(body.get("duration") or 3), at=at, kicker=body.get("kicker") or "", image=image,
                        bg=body.get("bg") or None, fg=body.get("fg") or None)
        elif body.get("kind") == "pip":
            # a video in a frame over the clip at `at_time` (default: the selected segment's start), for the
            # length of its in→out part at `speed`; the clip is split so the frame comes and goes with it
            src = body["src"]
            if Path(src).expanduser().is_absolute():
                src = media.import_file(p, Path(src))
                media.prepare_async(p, src)
            elif not p.resolve(src).exists():
                raise HTTPException(400, f"missing {src}")
            t = body.get("at_time")
            if t is None:
                sid = body.get("over")
                layout = render.compute_layout(p)
                pl = next((q for q in layout.placed if q.seg.id == sid), None) if sid else None
                t = pl.start if pl else 0.0
            try:
                pinfo = probe(p.resolve(src), p.cache_dir)
                aspect = pinfo.height / pinfo.width if pinfo.width and pinfo.height else 9 / 16
            except Exception:
                aspect = 9 / 16
            lay, _, pos = str(body.get("layout") or "corner:br").partition(":")
            try:
                seg = edits.insert_pip(p, float(t), src, parse_time(body.get("in") or 0),
                                       None if body.get("out") in (None, "") else parse_time(body["out"]),
                                       float(body.get("speed") or 1.0), lay, pos or None, aspect)
                if body.get("volume") not in (None, "") and seg.pip:
                    seg.pip.volume = max(0.0, float(body["volume"]))
            except ValueError as e:
                raise HTTPException(400, str(e))
            commit(p)
            return project_json(p) | {"new_id": seg.id}
        else:
            src = body["src"]
            if not p.resolve(src).exists():
                raise HTTPException(400, f"missing {src}")
            if body.get("at_time") is not None:          # insert at a timeline time (splits a clip there)
                at = edits.insert_index_at(p, float(body["at_time"]))
            elif at is None:                              # nowhere in particular: in shooting order
                at = chrono_at(p, src)
            seg = p.add_clip(src, at=at)
            if body.get("in") not in (None, ""):
                seg.in_ = max(0.0, parse_time(body["in"]))
            if body.get("out") not in (None, ""):
                seg.out = parse_time(body["out"])
            if body.get("speed"):
                seg.speed = max(0.01, float(body["speed"]))
            commit(p)
            return project_json(p) | {"new_id": seg.id}
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/segments/batch")
    def add_segments_batch(name: str, body: dict):
        """Several trimmed clips at once (the trimmer's queue), in order, as one undo step:
        {items: [{src, in?, out?, speed?}], at_time?} → project + new_ids. at_time inserts the run at a
        timeline time (splitting the clip there); otherwise they go at the end."""
        p = load(name)
        items = [it for it in (body.get("items") or []) if it.get("src")]
        if not items:
            raise HTTPException(400, "nothing to add")
        for it in items:
            if not p.resolve(it["src"]).exists():
                raise HTTPException(400, f"missing {it['src']}")
        at = edits.insert_index_at(p, float(body["at_time"])) if body.get("at_time") is not None else None
        ids = []
        for it in items:
            seg = p.add_clip(it["src"], at=at if at is not None else chrono_at(p, it["src"]))
            if it.get("in") not in (None, ""):
                seg.in_ = max(0.0, parse_time(it["in"]))
            if it.get("out") not in (None, ""):
                seg.out = parse_time(it["out"])
            if it.get("speed"):
                seg.speed = max(0.01, float(it["speed"]))
            ids.append(seg.id)
            if at is not None:
                at += 1
        autocut_added(p, ids)
        commit(p)
        return project_json(p) | {"new_ids": ids, "new_id": ids[-1]}

    def apply_patch(p: Project, s: Segment, body: dict) -> None:
        """One segment's PATCH body: every key is a field or an edit on the segment (see the branches)."""
        for k, v in body.items():
            if k == "in":
                edits.set_in(s, parse_time(v))
            elif k == "out":
                s.out = None if v in (None, "", "end") else parse_time(v)
            elif k in ("text", "title"):
                s.text = str(v)
            elif k == "overlays":
                s.overlays = [Overlay.from_dict(o) for o in v]
            elif k == "markers":
                s.markers = sorted({round(max(0.0, float(parse_time(x))), 3) for x in (v or [])})
            elif k in ("duration", "transition_duration"):
                setattr(s, k, None if v in (None, "") else float(v))
            elif k in ("speed", "volume"):
                setattr(s, k, float(v))
            elif k == "mute":
                s.mute = bool(v)
            elif k == "channel":
                s.channel = v if v in CHANNELS else "auto"
                if p.resolve(s.src).exists():      # measure the loudness of what will be heard (fast, audio only)
                    media.measure_loudness(p.resolve(s.src), p.cache_dir, s.channel)
                    if render.polish_on(p, s.polish, s.mic):
                        measure_voice_async(p, s.src, s.channel)
            elif k == "force":
                pass                              # a flag for the polish rule below, not a field
            elif k == "polish":
                if polish_value(v) == "on" and media.good_mic(s.mic, cfg.good_mics) and not body.get("force"):
                    raise HTTPException(409, f"This take was recorded with {s.mic}, a good mic, and is kept as recorded. "
                                             "Send force: true to clean it up anyway.")
                s.polish = polish_value(v)
                if render.polish_on(p, s.polish, s.mic) and p.resolve(s.src).exists():
                    measure_voice_async(p, s.src, s.channel)
            elif k == "fit":
                s.fit = "cover" if v == "cover" else "contain"
            elif k == "lens":
                # null/"auto" = the camera's configured correction, "off" = none, {k1, k2} = this clip's own
                try:
                    s.lens = lens_value(v)
                except (TypeError, ValueError) as e:
                    raise HTTPException(400, str(e))
            elif k == "cam":
                s.cam = str(v or "")
            elif k == "box":
                s.box = box4(v) if v else None
            elif k == "pip":
                # a dict merges into the inset (clip/src, offset, box, fit, shape, hidden); null removes it.
                # A new clip given as an absolute path is imported into clips/ first.
                if not v:
                    s.pip = None
                else:
                    base = s.pip.to_dict() if s.pip else {}
                    base.update(v if isinstance(v, dict) else {"clip": str(v)})
                    src = base.get("clip") or base.get("src")
                    if not src:
                        raise HTTPException(400, "an inset needs a clip")
                    if Path(src).expanduser().is_absolute():
                        src = media.import_file(p, Path(src))
                        media.prepare_async(p, src)
                    elif not p.resolve(src).exists():
                        raise HTTPException(400, f"missing {src}")
                    base["clip"] = src
                    base.pop("src", None)
                    s.pip = Pip.from_dict(base)
            elif k == "pip_in":
                # where in its own file the inset is at this clip's in point
                if s.pip is not None:
                    s.pip.offset = round(parse_time(v) - (s.pip.speed or 1.0) * s.in_, 3) + 0.0
            elif k == "pip_swap":
                if v:
                    edits.swap_pip(s)
            elif k == "pip_layout":
                # one of edits.PIP_LAYOUTS, optionally "corner:br" to pick the corner
                if s.pip is not None:
                    name, _, pos = str(v).partition(":")
                    pf = p.resolve(s.pip.src)
                    try:
                        pinfo = probe(pf, p.cache_dir)
                        aspect = pinfo.height / pinfo.width if pinfo.width and pinfo.height else 9 / 16
                    except Exception:
                        aspect = 9 / 16
                    layout = render.compute_layout(p)
                    try:
                        edits.pip_layout(s, name, (layout.width, layout.height), aspect, pos or None)
                    except ValueError as e:
                        raise HTTPException(400, str(e))
            elif k in ("bg", "fg"):
                setattr(s, k, v or None)
            elif k == "kicker":
                s.kicker = str(v or "")
            elif k == "image":
                s.image = _import_asset(p, str(v)) if v else None
            elif k == "layout":
                s.layout = "lower" if v == "lower" else "center"
            elif k in ("caption", "subtitle", "transition", "note"):
                setattr(s, k, v if v != "" else ("" if k in ("subtitle", "note") else None))
            elif k == "group":
                s.group = str(v or "")

    @app.patch("/api/projects/{name}/segments/{sid}")
    def patch_segment(name: str, sid: str, body: dict):
        p = load(name)
        apply_patch(p, p.timeline[p.index_of(sid)], body)
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/segments/patch")
    def patch_segments(name: str, body: dict):
        """The same patch on several segments (a multi-selection), one undo step: {ids, patch}."""
        p = load(name)
        ids = set(body.get("ids") or [])
        for s in p.timeline:
            if s.id in ids:
                apply_patch(p, s, dict(body.get("patch") or {}))
        commit(p)
        return project_json(p)

    @app.delete("/api/projects/{name}/segments/{sid}")
    def delete_segment(name: str, sid: str, linked: bool = False):
        p = load(name)
        p.index_of(sid)
        edits.remove_many(p, [sid], linked=linked)
        commit(p, follow=not linked)
        return project_json(p)

    @app.post("/api/projects/{name}/segments/remove")
    def remove_segments(name: str, body: dict):
        """Delete several segments, audio layers and videos over the video (sN / vN / bN ids) in one undo step.
        `linked: true`: what lies over a deleted segment on the other tracks goes with it and everything after
        stays in step (edits.ripple_layers)."""
        p = load(name)
        linked = bool(body.get("linked"))
        n0 = len(p.voiceovers) + len(p.videos) + len(p.images)
        ids = list(body.get("ids") or [])
        n = edits.remove_many(p, ids, linked=linked)
        commit(p, follow=not linked)
        segs = sum(1 for i in ids if i.startswith("s"))
        also = max(0, n0 - (len(p.voiceovers) + len(p.videos) + len(p.images)) - (n - segs)) if linked else 0
        return project_json(p) | {"removed": n, "also": also}

    @app.post("/api/projects/{name}/segments/lift")
    def lift_segments(name: str, body: dict):
        """Move clips from the main track to the track above (V2): they play over the video one after another
        from timeline time `at`, the main track closes up. {ids, at} → project + new_ids."""
        p = load(name)
        try:
            made = edits.lift_segments(p, list(body.get("ids") or []), float(parse_time(body.get("at") or 0)))
        except ValueError as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"new_ids": [b.id for b in made]}

    @app.get("/api/projects/{name}/pair")
    def pair_find(name: str, src: str):
        """Which takes made in the app the file `src` also recorded, and where (pairing.find)."""
        p = peek(name)
        if not p.resolve(src).exists():
            raise HTTPException(404, f"missing {src}")
        return {"src": src, "matches": pairing.to_json(pairing.find(p, src))}

    @app.post("/api/projects/{name}/pair")
    def pair_apply(name: str, body: dict):
        """Use the picture of the camera's file `src` wherever a take it also recorded is used (one undo step);
        `dismiss: true` only stops offering it."""
        p = load(name)
        src = str(body.get("src") or "")
        found = pairs_read(p)
        if body.get("dismiss"):
            found.pop(src, None)
            pairs_write(p, found)
            return project_json(p)
        if not p.resolve(src).exists():
            raise HTTPException(404, f"missing {src}")
        ms = pairing.apply(p, src)
        if not ms:
            raise HTTPException(400, "that file does not seem to have recorded any of the takes made here (no sound in common)")
        found.pop(src, None)
        pairs_write(p, found)
        commit(p)
        return project_json(p) | {"paired": pairing.to_json(ms)}

    # ---- V2: videos over the main track (project.videos)
    @app.post("/api/projects/{name}/videos")
    def add_videos(name: str, body: dict):
        """Put one or more videos over the video from timeline time `at`, one after another:
        {src, in?, out?, speed?, volume?} or {items: [{src, in?, out?, speed?}]}, at → project + new_ids."""
        p = load(name)
        items = [it for it in (body.get("items") or [body]) if it.get("src")]
        if not items:
            raise HTTPException(400, "nothing to add")
        layout = render.compute_layout(p)
        if not layout.placed:
            raise HTTPException(400, "put something on the main track first: these play over it")
        t = max(0.0, float(parse_time(body.get("at") or 0)))
        made = []
        for it in items:
            src = it["src"]
            if Path(src).expanduser().is_absolute():
                src = media.import_file(p, Path(src))
                media.prepare_async(p, src)
            elif not p.resolve(src).exists():
                raise HTTPException(400, f"missing {src}")
            fdur = file_duration(p, src) or 0.0
            a = max(0.0, parse_time(it.get("in") or 0))
            o = None if it.get("out") in (None, "") else max(a, parse_time(it["out"]))
            spd = max(0.01, float(it.get("speed") or 1.0))
            b = p.add_video(src, t, src_in=round(a, 3), src_out=None if o is None else round(o, 3), speed=spd,
                            volume=max(0.0, float(it.get("volume") or body.get("volume") or 0.0)))
            made.append(b)
            t = round(t + max(0.0, (o if o is not None else fdur) - a) / spd, 3)
        commit(p)
        return project_json(p) | {"new_ids": [b.id for b in made], "end": t}

    @app.patch("/api/projects/{name}/videos/{bid}")
    def patch_video(name: str, bid: str, body: dict):
        p = load(name)
        try:
            b = p.video(bid)
        except KeyError:
            raise HTTPException(404, f"no video {bid}")
        if "at" in body:
            b.at = round(max(0.0, parse_time(body["at"])), 3)
        if "in" in body:
            b.src_in = round(max(0.0, parse_time(body["in"])), 3)
        if "out" in body:
            b.src_out = None if body["out"] in (None, "", "end") else round(max(b.src_in + 0.05, parse_time(body["out"])), 3)
        if body.get("speed"):
            b.speed = max(0.01, float(body["speed"]))
        if "volume" in body:
            b.volume = max(0.0, float(body["volume"] or 0.0))
            if b.volume > 0 and p.resolve(b.file).exists():
                media._pool.submit(lambda: media.measure_loudness(p.resolve(b.file), p.cache_dir, b.channel))
        if "fit" in body:
            b.fit = "cover" if body["fit"] == "cover" else "contain"
        if "layout" in body:              # "full" = the whole frame, "corner:br" = in a frame in that corner
            lay_, _, pos = str(body["layout"] or "full").partition(":")
            if lay_ == "full":
                b.box = None
            else:
                try:
                    binfo = probe(p.resolve(b.file), p.cache_dir)
                    aspect = binfo.height / binfo.width if binfo.width and binfo.height else 9 / 16
                    L = render.compute_layout(p)
                    b.box = edits.pip_anchor_box(0.42 if lay_ == "corner-large" else 0.3, pos or "br", aspect, (L.width, L.height))
                except Exception as e:
                    raise HTTPException(400, str(e))
        if "box" in body:
            b.box = box4(body["box"]) if body["box"] else None
        if "fade" in body:
            b.fade = max(0.0, min(5.0, float(body["fade"] or 0.0)))
        if "note" in body:
            b.note = str(body["note"])
        p.videos.sort(key=lambda x: x.at)
        commit(p)
        return project_json(p)

    @app.delete("/api/projects/{name}/videos/{bid}")
    def delete_video(name: str, bid: str):
        p = load(name)
        p.videos = [x for x in p.videos if x.id != bid]
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/videos/{bid}/split")
    def split_video_api(name: str, bid: str, body: dict):
        p = load(name)
        try:
            b2 = edits.split_video(p, p.video(bid), float(parse_time(body.get("at", 0))))
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"new_id": b2.id}

    @app.post("/api/projects/{name}/videos/{bid}/drop")
    def drop_video_api(name: str, bid: str):
        """A video over the video goes into the main track instead, at the time it starts."""
        p = load(name)
        try:
            seg = edits.drop_video(p, bid)
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"new_id": seg.id}

    @app.post("/api/projects/{name}/segments/group")
    def group_segments(name: str, body: dict):
        p = load(name)
        try:
            tag = edits.group(p, list(body.get("ids") or []))
        except ValueError as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"group": tag}

    @app.post("/api/projects/{name}/segments/ungroup")
    def ungroup_segments(name: str, body: dict):
        p = load(name)
        edits.ungroup(p, list(body.get("ids") or []))
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/segments/{sid}/unlink")
    def unlink_audio(name: str, sid: str):
        """Unlink a clip's sound from its picture: it becomes an audio layer (kind clip) on the A2 track."""
        p = load(name)
        try:
            v = edits.detach_audio(p, sid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"new_id": v.id}

    @app.post("/api/projects/{name}/voiceovers/{vid}/link")
    def link_audio(name: str, vid: str):
        """Link an unlinked clip sound back to its picture."""
        p = load(name)
        try:
            s = edits.relink_audio(p, vid)
        except (ValueError, KeyError) as e:
            raise HTTPException(400, str(e))
        if s is None:
            raise HTTPException(400, "the clip this sound came from is gone; the layer stays as it is")
        commit(p)
        return project_json(p) | {"seg_id": s.id}

    @app.post("/api/projects/{name}/reorder")
    def reorder(name: str, body: dict):
        p = load(name)
        by_id = {s.id: s for s in p.timeline}
        ids = [i for i in body["ids"] if i in by_id]
        p.timeline = [by_id[i] for i in ids] + [s for s in p.timeline if s.id not in ids]
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/title-at")
    def title_at_api(name: str, body: dict):
        p = load(name)
        title_at(p, float(body["time"]), body.get("text") or "Title", body.get("subtitle") or "",
                 float(body.get("duration") or 3))
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/split")
    def split_api(name: str, body: dict):
        """Split at timeline time `time`: the clip there, or with `all: true` everything the time is inside
        on every track (clip, narration, unlinked sound, videos over the video)."""
        p = load(name)
        if body.get("all"):
            did = edits.split_all(p, float(body["time"]))
            n = (1 if did["clip"] else 0) + len(did["sounds"]) + len(did["videos"])
            if not n:
                raise HTTPException(400, "nothing to split here")
            commit(p)
            return project_json(p) | {"split": did, "pieces": n}
        layout = render.compute_layout(p)
        pl, off = render.locate(layout, float(body["time"]))
        if pl is None or pl.seg.kind != "clip" or off < 0.25 or pl.duration - off < 0.25:
            raise HTTPException(400, "nothing to split here")
        edits.split_segment(p, pl, off)
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/cut")
    def cut_api(name: str, body: dict):
        """Remove output-timeline [start, end) and close the gap (ripple delete)."""
        p = load(name)
        linked = bool(body.get("linked"))
        removed = edits.cut_range(p, float(body["start"]), float(body["end"]), linked=linked)
        if removed <= 0:
            raise HTTPException(400, "nothing to cut there")
        commit(p, follow=not linked)
        return project_json(p) | {"removed": removed}

    @app.post("/api/projects/{name}/keep")
    def keep_api(name: str, body: dict):
        """Trim the clip(s) under [start, end) to just that part."""
        p = load(name)
        removed, at = edits.keep_range(p, float(body["start"]), float(body["end"]))
        if removed <= 0:
            raise HTTPException(400, "nothing to trim there (mark a part inside a clip)")
        commit(p)
        return project_json(p) | {"removed": removed, "at": at}

    # ------------------------------------------------------------------ import
    @app.post("/api/projects/{name}/import")
    def import_local(name: str, body: dict):
        p = load(name)
        added = []
        for path in body.get("paths", []):
            src = Path(path).expanduser()
            if src.is_dir():
                files = sorted(f for f in src.iterdir() if is_video(f))
            else:
                files = [src]
            rels = []
            for f in files:
                if not f.exists():
                    raise HTTPException(400, f"not found: {f}")
                rels.append(media.import_file(p, f))
            for rel in media.sort_by_capture_time(p, rels):
                media.prepare_async(p, rel)
                if body.get("add", True) and not any(s.src == rel for s in p.timeline):
                    autocut_added(p, [p.add_clip(rel, at=chrono_at(p, rel)).id])
                added.append(rel)
        commit(p)
        return {"added": added, "project": project_json(p)}

    @app.post("/api/projects/{name}/upload")
    async def upload(name: str, files: list[UploadFile] = File(...), add: bool = True):
        p = load(name)
        added = []
        for uf in files:
            fname = Path(uf.filename or "upload.mov").name
            if not is_video(fname):
                continue
            tmp = p.cache_dir / (fname + ".upload")
            p.ensure_dirs()
            with open(tmp, "wb") as out:
                while chunk := await uf.read(1 << 20):
                    out.write(chunk)
            dst = p.clips_dir / fname
            n = 2
            while dst.exists() and dst.stat().st_size != tmp.stat().st_size:
                dst = p.clips_dir / f"{Path(fname).stem}_{n}{Path(fname).suffix}"
                n += 1
            if not dst.exists():
                tmp.rename(dst)
            else:
                tmp.unlink()
            rel = f"clips/{dst.name}"
            media.prepare_async(p, rel)
            if add and not any(s.src == rel for s in p.timeline):
                autocut_added(p, [p.add_clip(rel, at=chrono_at(p, rel)).id])
            added.append(rel)
        commit(p)
        return {"added": added, "project": project_json(p)}

    @app.post("/api/projects/{name}/prepare")
    def prepare_all(name: str):
        p = load(name)
        for f in p.clips_dir.glob("*"):
            if is_video(f):
                media.prepare_async(p, f"clips/{f.name}")
        return {"ok": True}

    # ------------------------------------------------------------------ recording / voiceovers
    # Recordings stream in as chunks and are appended to disk immediately, so a crash mid-take
    # loses at most the last chunk. cache/recordings/<id>.json is the manifest, <id>.part the data.
    def rec_dir(p: Project) -> Path:
        d = p.cache_dir / "recordings"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def rec_manifest(p: Project, rid: str) -> dict:
        f = rec_dir(p) / f"{rid}.json"
        if not f.exists():
            raise HTTPException(404, "no such recording session")
        import json
        return json.loads(f.read_text())

    def rec_save_manifest(p: Project, m: dict) -> None:
        import json
        (rec_dir(p) / f"{m['id']}.json").write_text(json.dumps(m))

    def finalize_recording(p: Project, m: dict) -> dict:
        part = rec_dir(p) / f"{m['id']}.part"
        if not part.exists() or part.stat().st_size < 1000:
            raise HTTPException(400, "recording is empty")
        stamp = m["id"] + (f"-{m['name']}" if m.get("name") else "")
        try:
            rel = media.ingest_recording(p, part, m["kind"], stamp, container=m.get("ext", "webm"))
        except Exception as e:
            raise HTTPException(500, f"could not convert recording: {e}")
        # a screen + camera take: the second stream becomes the clip's inset (picture in picture)
        pm, pip_rel = m.get("pip"), None
        ppart = rec_dir(p) / f"{m['id']}.pip.part"
        if pm and m["kind"] != "voiceover" and ppart.exists() and ppart.stat().st_size >= 1000:
            try:
                pip_rel = media.ingest_recording(p, ppart, "clip", f"{m['id']}-{pm.get('name') or 'pip'}", container=pm.get("ext", "webm"))
            except Exception as e:
                print(f"[record] inset stream of {m['id']} could not be converted: {e}")
        # a narration take with the camera running (the voice recorder's scenes): the camera's stream is kept when
        # he switched to a scene that shows him, or talked on past the end of the vlog
        scenes = sorted(([max(0.0, float(t)), str(sc)] for t, sc in (m.get("scenes") or [])), key=lambda e: e[0])
        cam_rel = None
        if pm and m["kind"] == "voiceover" and ppart.exists() and ppart.stat().st_size >= 1000:
            wanted = any(sc != "footage" for _, sc in scenes)
            if not wanted and m.get("until") is None:       # ... or it may have run past the end (as the vlog is without the take it redoes)
                try:
                    q = load(p.name)
                    edits.drop_take(q, str(m.get("replaces") or ""))
                    end = render.compute_layout(q).total if q.timeline else 0.0
                    wanted = max(0.0, float(m.get("at") or 0)) + (file_duration(q, rel) or 0.0) - end >= TAIL_MIN
                except Exception:
                    wanted = True
        if pm and m["kind"] == "voiceover" and ppart.exists() and ppart.stat().st_size >= 1000 and wanted:
            try:
                cam_rel = media.ingest_recording(p, ppart, "clip", f"{m['id']}-cam", container=pm.get("ext", "webm"))
            except Exception as e:
                print(f"[record] camera stream of {m['id']} could not be converted: {e}")
        p = load(p.name)
        marks = sorted(max(0.0, float(t)) for t in m.get("markers") or [])
        punched, span, grew, made = None, None, 0.0, "voice"
        if m["kind"] == "voiceover":
            at0 = max(0.0, float(m.get("at") or 0))
            fd = file_duration(p, rel)
            # a redo throws the take it redoes away first (same commit = one undo step): what that take added to
            # the end of the vlog goes too, so this one starts from the same end
            redone = edits.drop_take(p, str(m.get("replaces") or "")) if m.get("punch") else []
            # A take that runs past the end of the vlog makes the vlog longer (TAIL_MIN: less is the recorder's lag).
            # head = how much of it lies within the vlog as it was.
            head = tail = 0.0
            if m.get("until") is None and fd:
                try:
                    end0 = render.compute_layout(p).total if p.timeline else 0.0
                    at0 = min(at0, end0)
                    head = end0 - at0
                    tail = fd - head if fd - head >= TAIL_MIN else 0.0
                except Exception:
                    tail = 0.0
            # the camera's file against the narration's: the camera started `d` seconds after the microphone
            # (before it when negative), measured from their sound, else as the page reported it
            d = cdur = 0.0
            if cam_rel and fd:
                d = float(pm.get("offset") or 0.0)
                lag = media.audio_offset(p.resolve(rel), p.resolve(cam_rel), expect=-d)
                if lag is not None:
                    d = -lag
                try:
                    cinfo = probe(p.resolve(cam_rel), p.cache_dir)
                    cdur = cinfo.duration or 0.0
                    aspect = cinfo.height / cinfo.width if cinfo.width and cinfo.height else 9 / 16
                    lay = render.compute_layout(p)
                    canvas = (lay.width, lay.height)
                except Exception:
                    aspect, canvas = 9 / 16, (1920, 1080)
            c0 = max(head, d)                                   # where in the take his picture can take over
            cam_tail = bool(tail and cam_rel and (d + cdur) - c0 >= TAIL_MIN)
            mic, cam = str(m.get("mic") or ""), str(m.get("cam") or "")

            def more_card(seconds: float) -> None:              # no picture of him for this stretch: black
                p.add_title("", duration=round(seconds, 3), bg="#000000", transition="cut", take=rel)

            def more_cam(a: float, b: float, own_sound: bool) -> Segment:     # take time a..b: his camera on the main track
                seg = p.add_clip(cam_rel, fit="cover", transition="cut", take=rel, cam=cam, mute=not own_sound)
                seg.in_ = round(max(0.0, a - d), 3)
                if d + cdur > b + 0.02:
                    seg.out = round(b - d, 3)
                if own_sound:
                    seg.mic = mic
                    if media.good_mic(mic, cfg.good_mics):
                        seg.polish = "off"
                return seg

            if cam_tail and c0 < TAIL_MIN:
                # The take began at the end of the vlog with the camera on: it is simply a clip of him on the main
                # track, with its own sound (one thing to trim, split and move). No narration layer.
                seg = more_cam(0.0, fd, True)
                new_id, made = seg.id, "clip"
                p.resolve(rel).unlink(missing_ok=True)
            else:
                vo = p.add_voiceover(rel, at0, mic=mic)
                new_id = vo.id
                if m.get("until") is not None and fd and at0 + fd > float(m["until"]) + 0.02:
                    vo.src_out = round(max(edits.MIN_PIECE, float(m["until"]) - at0), 3)   # a take over a marked stretch ends where the stretch does
                length = vo.src_out if vo.src_out is not None else fd
                if m.get("punch") and fd:   # the voice recorder: the take replaces what was narrated under it
                    punched = edits.punch_in(p, at0, at0 + length, keep=new_id, file_duration=lambda r: file_duration(p, r))
                    punched["redone"] = redone
                    edits.punch_videos(p, at0, at0 + length)    # his picture goes with his words
                if tail:
                    # Past the end his voice stays one piece (this narration) and the main track goes on under it:
                    # his camera, silent, from the moment the vlog ended; black where there is no camera picture.
                    if cam_tail:
                        if c0 - head >= 0.05:
                            more_card(c0 - head)
                        more_cam(c0, fd, False)
                        if fd - (d + cdur) >= TAIL_MIN:
                            more_card(fd - (d + cdur))
                    else:
                        more_card(tail)
                if cam_rel and fd:
                    # scenes → videos over the video: where he switched to himself, the camera covers the picture (or
                    # sits in a corner) for exactly that stretch, in step with the words
                    upto = min(length, head) if tail else length
                    evs = scenes if scenes and scenes[0][0] <= 0.05 else [[0.0, "footage"]] + scenes
                    for i, (t, sc) in enumerate(evs):
                        a, b = min(t, upto), min(evs[i + 1][0] if i + 1 < len(evs) else upto, upto)
                        if sc == "footage" or b - a < 0.3:
                            continue
                        layer = p.add_video(cam_rel, round(at0 + a, 3), src_in=round(max(0.0, a - d), 3), src_out=round(max(0.1, b - d), 3),
                                            fit="cover", cam=cam, take=rel)
                        if sc == "corner":
                            layer.box = edits.pip_anchor_box(0.3, str(pm.get("pos") or "br"), aspect, canvas)
            if cam_rel and not any(b.file == cam_rel for b in p.videos) and not any(s.kind == "clip" and s.src == cam_rel for s in p.timeline):
                p.resolve(cam_rel).unlink(missing_ok=True)      # he never showed himself: nothing uses the camera's file
                cam_rel = None
            if tail:
                try:
                    grew = round(render.compute_layout(p).total - (at0 + head), 3)
                except Exception:
                    grew = round(tail, 3)
            span = [round(at0 + head, 3), round(at0 + head + grew, 3)] if made == "clip" else [round(at0, 3), round(at0 + (length if not tail else fd), 3)]
            if marks:   # markers dropped while narrating go on the clips that were playing at the time
                try:
                    layout = render.compute_layout(p)
                    for t in marks:
                        pl, off = render.locate(layout, at0 + t)
                        if pl is not None and pl.seg.kind == "clip":
                            pl.seg.markers = sorted(pl.seg.markers + [round(pl.src_in + off * (pl.seg.speed or 1.0), 3)])
                except Exception:
                    pass
        else:
            at = None
            try:   # a take recorded with the playhead at a segment's start goes in front of that segment
                layout = render.compute_layout(p)
                pl, off = render.locate(layout, float(m.get("at") or 0))
                if pl is not None and off < 0.25:
                    at = pl.index
            except Exception:
                at = None
            seg = p.add_clip(rel, at=at) if m.get("add", True) else None
            if seg is not None and m.get("fit") in ("cover", "contain"):
                seg.fit = m["fit"]
            if seg is not None and marks:
                seg.markers = [round(t, 3) for t in marks]
            if seg is not None and m.get("mic"):
                seg.mic = str(m["mic"])
                if media.good_mic(seg.mic, cfg.good_mics):
                    seg.polish = "off"            # remembered on the clip: a good mic's take is never cleaned up unless forced
            if seg is not None:
                seg.box = box4(m.get("box")) if m.get("box") else None
                if pip_rel:
                    seg.pip = Pip(src=pip_rel, offset=round(float(pm.get("offset") or 0), 3), box=box4(pm.get("box")) or (0.82, 0.84, 0.3, None),
                                  fit=pm.get("fit") or "cover", shape=pm.get("shape") or "round")
                elif seg.box and not pm:
                    seg.box = None
                # the camera's label goes on the picture that came from the camera (a screen take's main or inset)
                cam = str(m.get("cam") or "")
                if cam and not pm:
                    seg.cam = cam
                elif cam and pm:
                    if m.get("name") == "cam":
                        seg.cam = cam
                    if seg.pip is not None and pm.get("name") == "cam":
                        seg.pip.cam = cam
            new_id = seg.id if seg else None
        commit(p)
        part.unlink(missing_ok=True)
        ppart.unlink(missing_ok=True)
        (rec_dir(p) / f"{m['id']}.json").unlink(missing_ok=True)
        out = {"added": rel, "id": new_id, "markers": len(marks), "project": project_json(p)}
        if m["kind"] == "voiceover" and m.get("punch"):
            out["punched"] = punched
        if m["kind"] == "voiceover":
            out.update(take=rel, made=made, span=span, grew=grew)     # grew: seconds this take added to the end of the vlog
            out["cuts"] = sum(1 for b in p.videos if b.take == rel)
        return out

    @app.post("/api/projects/{name}/record/start")
    def record_start(name: str, body: dict):
        p = load(name)
        rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        mime = str(body.get("mime") or "video/webm")
        m = {"id": rid, "kind": body.get("kind", "clip"), "at": float(body.get("at") or 0), "fit": body.get("fit", ""),
             "add": bool(body.get("add", True)), "mime": mime, "ext": "mp4" if "mp4" in mime else "webm",
             "started": dt.datetime.now().isoformat(timespec="seconds"), "bytes": 0, "seq": 0, "markers": [],
             "name": str(body.get("name") or ""), "box": body.get("box") or None, "mic": str(body.get("mic") or "")[:80],
             "cam": str(body.get("cam") or "")[:80],     # the camera's device label, kept on the clip like a mic name
             "punch": bool(body.get("punch")),           # the voice recorder: the take replaces the narration under it
             "until": float(body["until"]) if body.get("until") is not None else None,   # ... and is cut to end here (a marked stretch)
             "replaces": str(body.get("replaces") or "")[:200]}   # ... and this earlier take's file goes (a redo)
        (rec_dir(p) / f"{rid}.part").write_bytes(b"")
        pb = body.get("pip")
        if isinstance(pb, dict):      # a second stream (the camera over a screen recording, or the other way round)
            pmime = str(pb.get("mime") or mime)
            m["pip"] = {"name": str(pb.get("name") or "pip"), "mime": pmime, "ext": "mp4" if "mp4" in pmime else "webm",
                        "box": pb.get("box") or None, "fit": pb.get("fit") or "cover", "shape": pb.get("shape") or "round",
                        "offset": 0.0, "bytes": 0, "seq": 0, "pos": str(pb.get("pos") or "br")}
            (rec_dir(p) / f"{rid}.pip.part").write_bytes(b"")
        rec_save_manifest(p, m)
        return {"id": rid}

    @app.post("/api/projects/{name}/record/{rid}/chunk")
    async def record_chunk(name: str, rid: str, request: Request, seq: int = 0, track: str = "main"):
        """Append a chunk of the take (`track=pip` for the second stream of a screen + camera take).
        The body is read first: from here on there is no await, so a main chunk and an inset chunk
        arriving together cannot interleave their read-modify-write of the shared manifest."""
        data = await request.body()
        p = load(name)
        m = rec_manifest(p, rid)
        t = m if track != "pip" else m.get("pip")
        if t is None:
            raise HTTPException(404, "this session has no inset stream")
        if seq != t["seq"]:
            if seq < t["seq"]:
                return {"bytes": t["bytes"], "seq": t["seq"], "dup": True}
            raise HTTPException(409, f"expected chunk {t['seq']}, got {seq}")
        with open(rec_dir(p) / (f"{rid}.pip.part" if track == "pip" else f"{rid}.part"), "ab") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        t["bytes"] += len(data)
        t["seq"] = seq + 1
        rec_save_manifest(p, m)
        return {"bytes": t["bytes"], "seq": t["seq"]}

    @app.post("/api/projects/{name}/record/{rid}/sync")
    def record_sync(name: str, rid: str, body: dict):
        """How far the inset stream started after the main one (seconds): stored as the inset's
        offset so the two play in sync."""
        p = load(name)
        m = rec_manifest(p, rid)
        if m.get("pip") is None:
            raise HTTPException(404, "this session has no inset stream")
        m["pip"]["offset"] = round(float(body.get("offset") or 0), 3)
        rec_save_manifest(p, m)
        return {"ok": True}

    @app.post("/api/projects/{name}/record/{rid}/finish")
    def record_finish(name: str, rid: str):
        p = load(name)
        return finalize_recording(p, rec_manifest(p, rid))

    @app.post("/api/projects/{name}/record/{rid}/marker")
    def record_marker(name: str, rid: str, body: dict):
        """A marker dropped while recording (seconds into the take). Saved right away so a take
        recovered after a crash keeps its markers."""
        p = load(name)
        m = rec_manifest(p, rid)
        m["markers"] = sorted(set((m.get("markers") or []) + [round(max(0.0, float(body["t"])), 3)]))
        rec_save_manifest(p, m)
        return {"n": len(m["markers"])}

    @app.post("/api/projects/{name}/record/{rid}/scene")
    def record_scene(name: str, rid: str, body: dict):
        """The scene switched while narrating with the camera on ({t: seconds into the take, scene: footage | me |
        corner}). Saved right away, like markers, so a recovered take keeps its cuts to the camera."""
        p = load(name)
        m = rec_manifest(p, rid)
        sc = str(body.get("scene") or "footage")
        m["scenes"] = (m.get("scenes") or []) + [[round(max(0.0, float(body.get("t") or 0)), 3), sc if sc in ("footage", "me", "corner") else "footage"]]
        rec_save_manifest(p, m)
        return {"n": len(m["scenes"])}

    @app.get("/api/projects/{name}/recordings")
    def recordings_pending(name: str):
        """Unfinished recording sessions (e.g. after a crash) that can be recovered."""
        import json
        p = load(name)
        out = []
        for f in sorted(rec_dir(p).glob("*.json")):
            try:
                m = json.loads(f.read_text())
            except Exception:
                continue
            part = rec_dir(p) / f"{m['id']}.part"
            size = part.stat().st_size if part.exists() else 0
            ppart = rec_dir(p) / f"{m['id']}.pip.part"
            m["bytes"] = size + (ppart.stat().st_size if ppart.exists() else 0)
            m["recoverable"] = size >= 1000
            out.append(m)
        return out

    @app.delete("/api/projects/{name}/recordings/{rid}")
    def recordings_discard(name: str, rid: str):
        p = load(name)
        (rec_dir(p) / f"{rid}.part").unlink(missing_ok=True)
        (rec_dir(p) / f"{rid}.pip.part").unlink(missing_ok=True)
        (rec_dir(p) / f"{rid}.json").unlink(missing_ok=True)
        return {"ok": True}

    @app.post("/api/projects/{name}/record")
    async def record(name: str, file: UploadFile = File(...), kind: str = Form("clip"), at: float = Form(0.0),
                     add: str = Form("true"), fit: str = Form(""), markers: str = Form("[]")):
        """One-shot upload of a whole recording (fallback / CLI use)."""
        p = load(name)
        rid = dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        mime = file.content_type or "video/webm"
        m = {"id": rid, "kind": kind, "at": at, "fit": fit, "add": str(add).lower() in ("1", "true", "yes", "on"),
             "mime": mime, "ext": "mp4" if "mp4" in mime else "webm", "started": dt.datetime.now().isoformat(timespec="seconds"),
             "punch": kind == "voiceover"}           # narration never lands on top of other narration
        try:
            import json
            m["markers"] = [float(t) for t in json.loads(markers or "[]")]
        except Exception:
            m["markers"] = []
        with open(rec_dir(p) / f"{rid}.part", "wb") as out:
            while chunk := await file.read(1 << 20):
                out.write(chunk)
        rec_save_manifest(p, m)
        return finalize_recording(p, m)

    @app.post("/api/projects/{name}/voiceovers")
    def add_voiceover(name: str, body: dict):
        p = load(name)
        src = Path(body["file"]).expanduser()
        if not src.exists():
            raise HTTPException(400, f"not found: {src}")
        p.ensure_dirs()
        dst = p.audio_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
        media.measure_loudness(dst, p.cache_dir)
        p.add_voiceover(f"audio/{dst.name}", float(body.get("at", 0)))
        commit(p)
        return project_json(p)

    @app.patch("/api/projects/{name}/voiceovers/{vid}")
    def patch_voiceover(name: str, vid: str, body: dict):
        p = load(name)
        v = p.voiceover(vid)
        if "at" in body:
            v.at = max(0.0, parse_time(body["at"]))
        if "volume" in body:
            v.volume = float(body["volume"])
        if "duck_clips" in body:
            v.duck_clips = bool(body["duck_clips"])
        if "polish" in body:
            v.polish = polish_value(body["polish"])
            if render.polish_on(p, v.polish, v.mic) and p.resolve(v.file).exists():
                measure_voice_async(p, v.file, v.channel)
        if "in" in body:
            v.src_in = max(0.0, parse_time(body["in"]))
        if "out" in body:
            v.src_out = None if body["out"] in (None, "", "end") else max(v.src_in, parse_time(body["out"]))
        if "channel" in body:
            v.channel = body["channel"] if body["channel"] in CHANNELS else "auto"
            if p.resolve(v.file).exists():      # the level is measured on what will be heard
                media.measure_loudness(p.resolve(v.file), p.cache_dir, v.channel)
                if render.polish_on(p, v.polish, v.mic):
                    measure_voice_async(p, v.file, v.channel)
        if v.kind == "clip" and "speed" in body:
            v.speed = max(0.05, float(body["speed"]))
        if "note" in body:
            v.note = str(body["note"])
        p.voiceovers.sort(key=lambda x: x.at)
        commit(p)
        return project_json(p)

    @app.delete("/api/projects/{name}/voiceovers/{vid}")
    def delete_voiceover(name: str, vid: str, remove_file: bool = False):
        p = load(name)
        v = p.voiceover(vid)
        p.voiceovers = [x for x in p.voiceovers if x.id != vid]
        if remove_file and not any(x.file == v.file for x in p.voiceovers):     # another piece of a split layer may still need it
            p.resolve(v.file).unlink(missing_ok=True)
        commit(p)
        return project_json(p)

    @app.post("/api/projects/{name}/voiceovers/{vid}/split")
    def split_voiceover_api(name: str, vid: str, body: dict):
        """Split an audio layer (narration or unlinked clip sound) at timeline time `at` into two pieces that
        play on from each other; returns the project and the new second piece's id."""
        p = load(name)
        v = p.voiceover(vid)
        try:
            v2 = edits.split_voiceover(p, v, float(parse_time(body.get("at", 0))), file_duration(p, v.file))
        except ValueError as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"new_id": v2.id}

    # ---- narration extras (web/narrate.js, the recorder's ⋯ menu): fit timelapses to the words over them, captions
    @app.get("/api/projects/{name}/narration/fit")
    def narration_fit_get(name: str):
        from . import narration
        p = load(name)
        return {"suggestions": narration.fit_suggestions(p, lambda r: file_duration(p, r))}

    @app.post("/api/projects/{name}/narration/fit")
    def narration_fit(name: str, body: dict):
        """Slow the timelapses whose narration runs past their end (all suggested, or `ids`): one undo step."""
        from . import narration
        p = load(name)
        ids = body.get("ids")
        done = narration.apply_fit(p, list(ids) if ids else None, lambda r: file_duration(p, r))
        if done and p.extra.get("narration_captions"):
            # burned-in captions follow the words: move the layers with their frames now, then lay the captions again
            # (the words are cached, so no transcription) — all in this one commit
            try:
                edits.follow_content(Project.from_dict(yaml.safe_load(p.extra["__before"]) or {}, p.folder), p)
                narration.burn_captions(p, narration.cues(narration.timeline_words(p, cfg, lambda r: file_duration(p, r))))
            except Exception as e:
                print(f"[narration] captions not moved: {e}")
        commit(p)
        return project_json(p) | {"fitted": done}

    def captions_srt_path(p: Project) -> Path:
        return p.out_dir / (Path(p.output_filename()).stem + ".srt")

    @app.post("/api/projects/{name}/narration/captions")
    def narration_captions(name: str, body: dict):
        """Transcribe the narration (local Whisper, cached per take) into caption cues: an .srt beside the export,
        and with `burn: true` caption overlays on the clips (replacing the ones made last time)."""
        from . import narration
        p = load(name)
        try:
            words = narration.timeline_words(p, cfg, lambda r: file_duration(p, r))
        except Exception as e:
            raise HTTPException(500, f"transcription failed: {e}")
        cs = narration.cues(words)
        p.out_dir.mkdir(parents=True, exist_ok=True)
        captions_srt_path(p).write_text(narration.srt(cs))
        burned = 0
        if body.get("burn"):
            burned = narration.burn_captions(p, cs)
            commit(p)
        return {"cues": cs, "words": len(words), "burned": burned, "srt_url": f"/api/projects/{p.name}/narration/captions.srt",
                "project": project_json(p)}

    @app.get("/api/projects/{name}/narration/captions.srt")
    def narration_captions_srt(name: str):
        p = load(name)
        f = captions_srt_path(p)
        if not f.exists():
            raise HTTPException(404, "no captions yet")
        return FileResponse(f, media_type="application/x-subrip", filename=f.name)

    @app.delete("/api/projects/{name}/narration/captions")
    def narration_captions_off(name: str):
        from . import narration
        p = load(name)
        n = narration.unburn_captions(p)
        commit(p)
        return project_json(p) | {"removed": n}

    def music_rel(p: Project, file: str) -> str:
        """A song as a project-relative path: 'intro' is the configured intro song, a path inside the
        project is used as is, anything else is copied into audio/."""
        if file == "intro":
            rel = sting_rel(p, cfg)
            if not rel:
                raise HTTPException(400, "no intro sting configured (Settings → App)")
            return rel
        if not Path(file).expanduser().is_absolute() and p.resolve(file).exists():
            return file
        src = Path(file).expanduser()
        if not src.exists():
            raise HTTPException(400, f"not found: {src}")
        p.ensure_dirs()
        fname = src.name
        if src.parent.parent == cfg.vlogs_path / ".uploads":
            fname = re.sub(r"^\d{8}-\d{6}-(\d+-)?", "", fname) or fname     # /api/uploads' "<stamp>-" prefix
        dst = p.audio_dir / fname
        if not dst.exists():
            shutil.copy2(src, dst)
        return f"audio/{dst.name}"

    def file_duration(p: Project, rel: str) -> float | None:
        try:
            return probe(p.resolve(rel), p.cache_dir).duration
        except Exception:
            return None

    AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".flac", ".ogg", ".opus"}

    def song_json(p: Project, rel: str) -> dict:
        f = p.resolve(rel)
        try:
            dur = probe(f, p.cache_dir).duration
        except Exception:
            dur = 0.0
        intro = bool(re.match(r"sting\.[a-z0-9]+$", f.name, re.I))
        name = "the intro song" if intro else re.sub(r"[_-]+", " ", f.stem).strip()
        return {"file": rel, "name": name, "duration": dur, "intro": intro, "url": media_url(p, rel),
                "used": any(m.file == rel for m in p.stings)}

    @app.get("/api/projects/{name}/songs")
    def list_songs(name: str):
        """Songs in the project's audio/ folder (not voiceovers), the intro song first."""
        p = load(name)
        songs = []
        for f in sorted(p.audio_dir.glob("*")) if p.audio_dir.exists() else []:
            if f.suffix.lower() in AUDIO_EXT and not f.name.startswith("VO_"):
                songs.append(song_json(p, f"audio/{f.name}"))
        songs.sort(key=lambda d: (not d["intro"], d["name"].lower()))
        # the library (library.py): songs kept on the server for every vlog; the ones already here are left out
        have = {(f.name, f.stat().st_size) for f in p.audio_dir.glob("*")} if p.audio_dir.exists() else set()
        lib = [s for s in library.songs(cfg) if (s["file"], s["size"]) not in have]
        meta = library.load_meta(cfg)
        for s in songs:
            m = meta.get(Path(s["file"]).name) or {}
            s["credit"], s["volume"] = m.get("credit") or "", m.get("volume")
        return {"songs": songs, "library": lib,
                "intro_available": bool(cfg.intro_sting and Path(cfg.intro_sting).expanduser().exists())}

    @app.post("/api/projects/{name}/songs")
    def add_song(name: str, body: dict):
        """Bring a song into the project (copy into audio/): 'intro', an absolute path, or a project-relative one."""
        p = load(name)
        path = str(body.get("path") or "intro")
        rel = music_rel(p, path)
        src = Path(path).expanduser()
        if path != "intro" and src.is_absolute() and src.is_file() and src.parent != cfg.music_path:
            # a song chosen from a file (an upload) joins the library, so the next vlog can just pick it
            library.add(cfg, src, Path(rel).name)
        return song_json(p, rel)

    @app.post("/api/projects/{name}/stings")
    def add_sting(name: str, body: dict):
        """A music cue over segments. Where it goes: `from`/`to` segment ids; `range: [a, b]` timeline
        times (the clips are split at both ends so the music comes and goes exactly there); or
        `whole: true` for the whole vlog. `continue: true` starts in the song where the last cue with
        the same song left off (the rest of the track comes in later)."""
        p = load(name)
        if not p.timeline:
            raise HTTPException(400, "timeline is empty")
        rel = music_rel(p, body.get("file") or "intro")
        if body.get("range"):
            a, b = sorted(float(parse_time(x)) for x in body["range"][:2])
            layout = render.compute_layout(p)
            b = min(b, layout.total)
            if b - a < 0.2:
                raise HTTPException(400, "mark a longer range")
            ia = edits.insert_index_at(p, a)
            ib = edits.insert_index_at(p, b)
            if ib <= ia:
                ib = ia + 1
            frm, to = p.timeline[ia].id, p.timeline[min(ib, len(p.timeline)) - 1].id
        elif body.get("whole"):
            frm, to = p.timeline[0].id, p.timeline[-1].id
        else:
            frm = body.get("from") or p.timeline[0].id
            to = body.get("to") or frm
        kw = {}
        for k in ("start", "volume", "fade_in", "fade_out", "credit_for"):
            if body.get(k) not in (None, ""):
                kw[k] = parse_time(body[k]) if k == "start" else float(body[k])
        for k in ("duck", "loop"):
            if body.get(k) is not None:
                kw[k] = bool(body[k])
        if body.get("credit") is not None:
            kw["credit"] = str(body["credit"])
        if body.get("credit_pos") in CREDIT_POSITIONS:
            kw["credit_pos"] = body["credit_pos"]
        if body.get("continue") and "start" not in kw:
            prev = edits.last_cue_with(p, rel, frm)
            if prev is not None:
                m = edits.continue_sting(p, prev, frm, to, file_duration(p, rel), kw.pop("fade_in", None), kw.pop("fade_out", None))
                for k, v in kw.items():
                    setattr(m, k, v)
                commit(p)
                return project_json(p) | {"new_id": m.id}
        m = p.add_sting(rel, frm, to, **kw)
        commit(p)
        # the library remembers a song's credit line and level for the next vlog
        library.remember(cfg, Path(rel).name, credit=kw.get("credit"), volume=kw.get("volume"))
        return project_json(p) | {"new_id": m.id}

    @app.post("/api/projects/{name}/stings/{mid}/split")
    def split_sting_api(name: str, mid: str, body: dict):
        """Split a cue at timeline time `at` into two that play on seamlessly (splitting the clip there)."""
        p = load(name)
        m = p.sting(mid)
        try:
            m2 = edits.split_sting(p, m, float(parse_time(body.get("at", 0))), file_duration(p, m.file))
        except ValueError as e:
            raise HTTPException(400, str(e))
        commit(p)
        return project_json(p) | {"new_id": m2.id}

    @app.post("/api/projects/{name}/stings/{mid}/continue")
    def continue_sting_api(name: str, mid: str, body: dict):
        """A new cue with the same song over `from`..`to` (default: the segment after this cue), picking
        up in the song where this cue stops."""
        p = load(name)
        m = p.sting(mid)
        frm = body.get("from")
        if not frm:
            layout = render.compute_layout(p)
            span = render.sting_span(layout, m)
            nxt = next((pl for pl in layout.placed if span and pl.start >= span[1] - 1e-3), None)
            if nxt is None:
                raise HTTPException(400, "nothing after this music to continue over")
            frm = nxt.seg.id
        m2 = edits.continue_sting(p, m, frm, body.get("to") or frm, file_duration(p, m.file))
        commit(p)
        return project_json(p) | {"new_id": m2.id}

    @app.patch("/api/projects/{name}/stings/{mid}")
    def patch_sting(name: str, mid: str, body: dict):
        p = load(name)
        m = p.sting(mid)
        if "from" in body:
            m.from_id = str(body["from"])
        if "to" in body:
            m.to_id = str(body["to"] or m.from_id)
        if "start" in body:
            m.start = max(0.0, parse_time(body["start"]))
        for k in ("volume", "fade_in", "fade_out"):
            if k in body:
                setattr(m, k, max(0.0, float(body[k])))
        if "duck" in body:
            m.duck = bool(body["duck"])
        if "loop" in body:
            m.loop = bool(body["loop"])
        if "credit" in body:
            m.credit = str(body["credit"] or "")
        if "credit_pos" in body:
            m.credit_pos = body["credit_pos"] if body["credit_pos"] in CREDIT_POSITIONS else ""
        if "credit_for" in body:
            m.credit_for = None if body["credit_for"] in (None, "") else max(0.5, float(body["credit_for"]))
        if "note" in body:
            m.note = str(body["note"])
        commit(p)
        return project_json(p)

    @app.delete("/api/projects/{name}/stings/{mid}")
    def delete_sting(name: str, mid: str):
        p = load(name)
        p.stings = [x for x in p.stings if x.id != mid]
        commit(p)
        return project_json(p)

    # ------------------------------------------------------------------ pictures over the video
    @app.post("/api/projects/{name}/images")
    def add_image(name: str, body: dict):
        """Add pictures (paths) to the images track, one after another from `at`."""
        p = load(name)
        files = body.get("files") or ([body["file"]] if body.get("file") else [])
        if not files:
            raise HTTPException(400, "no image")
        at, dur, ids = float(body.get("at") or 0), float(body.get("for") or 3), []
        for path in files:
            rel = _import_asset(p, path)
            ids.append(p.add_image(rel, at, dur, box=_box(body.get("box")), fit=str(body.get("fit") or "contain")).id)
            at += dur
        commit(p)
        return project_json(p) | {"new_ids": ids}

    @app.post("/api/projects/{name}/images/upload")
    async def upload_images(name: str, files: list[UploadFile] = File(...), at: float = Form(0.0), dur: float = Form(3.0)):
        """Dropped or pasted pictures: saved into assets/ and placed one after another from `at`."""
        p = load(name)
        ids = []
        for uf in files:
            fname = Path(uf.filename or "image.png").name
            suf = Path(fname).suffix.lower()
            if suf not in (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif"):
                continue
            if Path(fname).stem.lower() in ("image", "blob", "") or fname.lower().startswith("pasted"):
                fname = f"pasted-{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}{suf}"
            data = await uf.read()
            dst = _asset_dest(p, fname, len(data))
            if not dst.exists():
                dst.write_bytes(data)
            rel = f"assets/{_browser_image(dst).name}"
            ids.append(p.add_image(rel, at, dur).id)
            at += dur
        if not ids:
            raise HTTPException(400, "no pictures in that drop (JPEG, PNG, HEIC or WebP)")
        commit(p)
        return project_json(p) | {"new_ids": ids}

    @app.patch("/api/projects/{name}/images/{iid}")
    def patch_image(name: str, iid: str, body: dict):
        p = load(name)
        m = p.image(iid)
        if "at" in body:
            m.at = max(0.0, parse_time(body["at"]))
        if "for" in body or "duration" in body:
            m.duration = max(0.2, float(parse_time(body.get("for", body.get("duration")))))
        if "box" in body:
            m.box = _box(body["box"])
        if "fit" in body:
            m.fit = "cover" if body["fit"] == "cover" else "contain"
        if "fade" in body:
            m.fade = max(0.0, min(3.0, float(body["fade"])))
        if body.get("file"):
            m.file = _import_asset(p, str(body["file"]))
        if "note" in body:
            m.note = str(body["note"])
        if body.get("front"):                      # draw it above the others
            p.images = [x for x in p.images if x.id != iid] + [m]
        commit(p)
        return project_json(p)

    @app.delete("/api/projects/{name}/images/{iid}")
    def delete_image(name: str, iid: str):
        p = load(name)
        p.image(iid)
        p.images = [x for x in p.images if x.id != iid]
        commit(p)
        return project_json(p)

    # ------------------------------------------------------------------ still frames (lens preview)
    # ---- automatic lens calibration (calib.py): the GUI streams webcam frames of the printed checkerboard,
    # every detected board adds straight lines, `solve` fits k1/k2 for ffmpeg's lenscorrection, `save`
    # writes them into config `lenses` for that camera label. Sessions live in memory.
    CALIB: dict[str, dict] = {}

    @app.get("/calibration", response_class=HTMLResponse)
    def calibration_page():
        return """<!doctype html><html><head><meta charset="utf-8"><title>Lens calibration pattern</title>
<style>@page{size:landscape;margin:0}html,body{margin:0;height:100%;background:#fff}img{display:block;width:100vw;height:100vh;object-fit:contain}
@media screen{body{background:#111}p{position:fixed;left:0;right:0;bottom:12px;text-align:center;color:#ccc;font:14px -apple-system,sans-serif}}@media print{p{display:none}}</style></head>
<body><img src="/api/calibration/pattern.png" alt="checkerboard"><p>Print this page (⌘P, landscape, 100 %) and tape it to something flat — or hold this screen in front of the camera.</p></body></html>"""

    @app.get("/api/calibration/pattern.png")
    def calibration_pattern(paper: str = "letter"):
        return Response(calib.pattern_png(paper="a4" if paper.lower() == "a4" else "letter"), media_type="image/png",
                        headers={"Cache-Control": "max-age=86400"})

    @app.post("/api/calibration/start")
    def calibration_start(body: dict):
        cid = uuid.uuid4().hex[:10]
        for k in [k for k, v in CALIB.items() if time.time() - v["t"] > 3600]:
            CALIB.pop(k, None)
        CALIB[cid] = {"cam": str(body.get("cam") or ""), "boards": [], "frames": 0, "last": b"", "t": time.time(), "fit": None}
        return {"id": cid, "board": list(calib.BOARD)}

    def _cal(cid: str) -> dict:
        c = CALIB.get(cid)
        if c is None:
            raise HTTPException(404, "no such calibration session")
        c["t"] = time.time()
        return c

    def _cal_status(c: dict, **extra) -> dict:
        cov = [any(x) for x in zip(*[b.coverage() for b in c["boards"]])] if c["boards"] else [False] * 9
        return {"boards": len(c["boards"]), "frames": c["frames"], "coverage": cov, "hint": calib.coverage_hint(cov) if c["boards"] else "show the whole checkerboard to the camera",
                "ready": len(c["boards"]) >= 3, "fit": c["fit"]} | extra

    @app.post("/api/calibration/{cid}/frame")
    async def calibration_frame(cid: str, request: Request):
        """One JPEG of the camera. A board is kept when it is fully visible and has moved since the last one
        (holding still adds nothing), so 'boards' counts distinct views."""
        c = _cal(cid)
        data = await request.body()
        if not data:
            raise HTTPException(400, "empty frame")
        c["frames"] += 1
        try:
            if calib.decodable(data):
                c["last"] = data
            b = calib.find_board(data)
        except RuntimeError as e:
            raise HTTPException(500, str(e))
        if b is None:
            return _cal_status(c, found=False, accepted=False)
        if c["boards"] and (c["boards"][0].width, c["boards"][0].height) != (b.width, b.height):
            c["boards"] = []     # the camera changed resolution: start over
        cen = b.corners.reshape(-1, 2).mean(axis=0)
        near = any(float(((x.corners.reshape(-1, 2).mean(axis=0) - cen) ** 2).sum()) ** 0.5 < 0.03 * b.width for x in c["boards"])
        if not near and len(c["boards"]) < 40:
            c["boards"].append(b)
            if len(c["boards"]) >= 3:
                # the running estimate: refined from the last one (a full search the first time), so the sheet
                # can show the straightened picture while the board is still being moved around
                prev = c["fit"]
                est = calib.fit(c["boards"], start=(prev["k1"], prev["k2"]) if prev else None).to_dict()
                est["provisional"] = not all(est["coverage"])
                c["fit"] = est
        return _cal_status(c, found=True, accepted=not near, corners=b.corners.reshape(-1, 2).round(1).tolist(), width=b.width, height=b.height)

    @app.post("/api/calibration/{cid}/solve")
    def calibration_solve(cid: str):
        c = _cal(cid)
        if len(c["boards"]) < 3:
            raise HTTPException(400, "show the board in at least three places first")
        c["fit"] = calib.fit(c["boards"]).to_dict() | {"provisional": False}
        return _cal_status(c)

    @app.get("/api/calibration/{cid}/preview.jpg")
    def calibration_preview(cid: str, k1: float = 0.0, k2: float = 0.0):
        c = _cal(cid)
        if not c["last"]:
            raise HTTPException(404, "no frame yet")
        return Response(calib.corrected_jpeg(c["last"], k1, k2), media_type="image/jpeg")

    @app.post("/api/calibration/{cid}/save")
    def calibration_save(cid: str, body: dict):
        """Keep the fit (or the k1/k2 in the body) for this session's camera label in config `lenses`."""
        c = _cal(cid)
        cam = str(body.get("cam") or c["cam"]).strip()
        if not cam:
            raise HTTPException(400, "no camera label to save under")
        fitd = c["fit"] or {}
        try:
            k1 = float(body["k1"]) if "k1" in body else float(fitd["k1"])
            k2 = float(body["k2"]) if "k2" in body else float(fitd["k2"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "solve first, or send k1 and k2")
        entry = calib.save_lens(cfg, cam, k1, k2)
        return {"saved": entry, "lenses": cfg.lenses}

    @app.get("/api/projects/{name}/frame")
    def frame(name: str, src: str, t: float = 0.0, k1: float = 0.0, k2: float = 0.0, w: int = 480):
        """One JPEG frame of a clip at source time `t`, run through `lenscorrection=k1:k2` (none when both are 0),
        `w` pixels wide. Cached per parameter set in cache/, so dragging a slider back and forth stays fast."""
        p = peek(name)
        f = p.resolve(src)
        try:
            f.resolve().relative_to(p.folder.resolve())
        except ValueError:
            raise HTTPException(400, "src must be inside the project")
        if not f.exists():
            raise HTTPException(404, f"missing {src}")
        w = max(64, min(1920, int(w) // 2 * 2))
        t = max(0.0, float(t))
        k1, k2 = max(-1.0, min(1.0, float(k1))), max(-1.0, min(1.0, float(k2)))
        out = p.cache_dir / f"{f.name}.frame.{t:.2f}.{k1:+.4f}.{k2:+.4f}.{w}.jpg"
        if not out.exists():
            try:
                info = probe(f, p.cache_dir)
            except Exception as e:
                raise HTTPException(400, f"cannot read {src}: {e}")
            vf = [render.lens_filter((k1, k2)) if (abs(k1) > 1e-6 or abs(k2) > 1e-6) else ""]
            if info.hdr:
                vf.append(f"scale={w}:-2:out_transfer=bt709:out_primaries=bt709:out_color_matrix=bt709:intent=perceptual")
            else:
                vf.append(f"scale={w}:-2:flags=bicubic")
            vf.append("format=yuv420p")
            t_in = min(t, max(0.0, (info.duration or 0) - 0.05)) if info.duration else t
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t_in:.3f}", "-i", str(f), "-vf", ",".join(x for x in vf if x),
                   "-frames:v", "1", "-f", "image2", "-c:v", "mjpeg", "-q:v", "4", "pipe:1"]
            r = subprocess.run(cmd, capture_output=True)
            if r.returncode != 0 or not r.stdout:
                raise HTTPException(500, f"ffmpeg: {r.stderr.decode(errors='replace')[-400:]}")
            p.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".tmp")
            tmp.write_bytes(r.stdout)
            tmp.replace(out)
        return Response(content=out.read_bytes(), media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})

    # ------------------------------------------------------------------ immich
    @app.get("/api/immich/videos")
    def immich_videos(date: str | None = None, days: int = 1):
        key = f"{date}:{days}"
        hit = immich_cache.get(key)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        im = immich()
        try:
            if date:
                vids = im.videos_on(dt.date.fromisoformat(date), days=days)
            else:
                vids = im.recent_videos()
        except Exception as e:
            raise HTTPException(502, f"Immich error: {e}")
        for v in vids:
            v["thumb_url"] = f"/api/immich/thumb/{v['id']}"
        immich_cache[key] = (time.time(), vids)
        return vids

    @app.get("/api/immich/thumb/{asset_id}")
    def immich_thumb(asset_id: str):
        im = immich()
        try:
            data, ctype = im.thumbnail(asset_id)
        except Exception as e:
            raise HTTPException(502, str(e))
        return Response(content=data, media_type=ctype, headers={"Cache-Control": "max-age=86400"})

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

    def on_analyzed(folder: Path, rel: str, a: dict) -> None:
        """A clip's analysis is done: cut the segments of it that were waiting (one undo step)."""
        if folder.resolve().parent != root.resolve() or not (folder / "project.yaml").exists():
            return
        pp = load(folder.name)
        had = ai.pending(pp)
        reports = ai.autocut_ready(pp, rel, a, cfg)
        for r in reports:
            ai.log_event(pp, r)
        if reports:
            commit(pp)
        elif ai.pending(pp) != had:
            pp.save()                         # only the waiting list changed: not an undo step

    if not getattr(pairing, "_server_hooked", False):
        media.ON_LAND.append(lambda p, rel: media._later.submit(pair_check, p.folder, rel))
        pairing._server_hooked = True
    if not getattr(ai, "_server_hooked", False):
        media.ON_LAND.append(lambda p, rel: ai.analyze_async(p.folder, rel, cfg))   # not after prepare: no proxy wait
        ai.AFTER.append(on_analyzed)
        ai._server_hooked = True

    # ------------------------------------------------------------------ the day's clips (the picker)
    def _dur(v) -> float:
        d = v.get("duration")
        if isinstance(d, (int, float)):
            return float(d)
        try:
            return parse_time(str(d or 0))
        except Exception:
            return 0.0

    def day_candidates(p: Project, day: dt.date) -> dict:
        """Every clip that could go in this vlog: the day's Immich videos and the files already in the
        vlog, each with its shot time (chrono.shot_at), the other vlogs that used it, and whether it is on
        the timeline. Sorted by when it was shot."""
        used = chrono.used_index(root, exclude=p.name)
        srcs = chrono.read_sources(p.folder)
        on_tl = {s.src for s in p.timeline if s.kind == "clip"} | {b.file for b in p.videos}     # (a clip over the video counts)
        pip_only = {s.pip.src for s in p.timeline if s.kind == "clip" and s.pip} - on_tl
        by_immich = {v.get("immich"): rel for rel, v in srcs.items() if v.get("immich")}
        zone = chrono.tz(cfg)
        items, err = [], None
        if cfg.immich_url and cfg.immich_api_key:
            try:
                ck = f"{day.isoformat()}:1"
                hit = immich_cache.get(ck)
                vids = hit[1] if hit and time.time() - hit[0] < 60 else immich().videos_on(day)
                immich_cache[ck] = (time.time(), vids)
            except Exception as e:
                vids, err = [], str(e)
        else:
            vids, err = [], "Immich is not connected (Settings)"
        for v in vids:
            rel = by_immich.get(v["id"])
            f = p.clips_dir / (v.get("filename") or "")
            if not rel and v.get("filename") and f.exists() and (not v.get("size") or f.stat().st_size == v["size"]):
                rel = f"clips/{f.name}"
            sh = chrono._corrected({"utc": v.get("created_utc") or v.get("taken_at"), "how": "immich",
                                    "device": v.get("device") or ""}, cfg)
            items.append({"key": f"immich:{v['id']}", "source": "immich", "id": v["id"], "filename": v.get("filename"),
                          "rel": rel, "shot": sh["utc"], "how": sh["how"], "device": sh.get("device", ""),
                          "duration": _dur(v), "size": v.get("size"), "thumb_url": f"/api/immich/thumb/{v['id']}",
                          "preview_url": f"/api/immich/video/{v['id']}",
                          "used_in": sorted({n for k in chrono.clip_keys(v.get("filename"), v.get("size"), v["id"]) for n in used.get(k, [])})})
        seen = {it["rel"] for it in items if it["rel"]}
        if p.clips_dir.exists():
            for f in sorted(p.clips_dir.iterdir()):
                rel = f"clips/{f.name}"
                if not is_video(f) or rel in seen or rel in pip_only or f.name.endswith(".part"):
                    continue
                try:
                    info = probe(f, p.cache_dir)
                    sh = chrono.clip_shot(p.folder, rel, cfg, srcs) or {}
                except Exception:
                    continue
                if sh.get("utc") and chrono.utc_dt(sh["utc"]).astimezone(zone).date() != day:
                    continue          # listed under the day it was shot
                st = media.media_status(p, rel)
                known = srcs.get(rel) or {}
                items.append({"key": f"file:{rel}", "source": "file", "id": known.get("immich"), "filename": f.name,
                              "rel": rel, "shot": sh.get("utc"), "how": sh.get("how"), "device": sh.get("device", ""),
                              "duration": info.duration, "size": f.stat().st_size,
                              "thumb_url": media_url(p, f"cache/{f.name}.thumb.jpg") if st["thumb"] else None,
                              "preview_url": proxy_url(p, f.name) if st["proxy"] else media_url(p, rel),
                              "used_in": sorted({n for k in chrono.clip_keys(f.name, f.stat().st_size, known.get("immich")) for n in used.get(k, [])})})
        for it in items:
            it["on_timeline"] = bool(it["rel"] and it["rel"] in on_tl)
            it["downloaded"] = bool(it["rel"])
            t = chrono.utc_dt(it["shot"]) if it.get("shot") else None
            it["local"] = t.astimezone(zone).isoformat(timespec="seconds")[:19] if t else None
            a = ai.load(p.cache_dir, p.resolve(it["rel"])) if it["rel"] else None
            it["ai"] = ai.summary(a, cfg.ai_min_gap) if a else None
            it["ai_state"] = (ai.STATUS.get(ai.status_key(p.folder, it["rel"])) or {}).get("state") if it["rel"] else None
        items.sort(key=lambda it: (it.get("shot") or "9", it["filename"] or ""))
        return {"date": day.isoformat(), "items": items, "immich_error": err,
                "timeline_has_clips": any(s.kind == "clip" for s in p.timeline)}

    @app.get("/api/projects/{name}/day")
    def get_day(name: str, date: str | None = None, fresh: bool = False):
        p = load(name)
        try:
            day = dt.date.fromisoformat(date or p.date)
        except ValueError:
            day = dt.date.today()
        if fresh:
            immich_cache.pop(f"{day.isoformat()}:1", None)
        return day_candidates(p, day)

    def fetch_picked(p: Project, items: list[dict], job: Job, lo: float = 0.0, hi: float = 1.0,
                     thumbs: bool = True) -> None:
        """Download the picked Immich clips that aren't in the vlog yet (each item gets its `rel`), note where
        each came from (chrono.note_source: its shot time) and start preparing it (prepare_async). Progress
        runs from `lo` to `hi` by bytes; job.info gets {done, total, bytes, total_bytes, current, eta}."""
        todo = [it for it in items if not it["rel"]]
        if not todo:
            return
        im = immich()
        total = sum(int(it.get("size") or 0) or 1 for it in todo)
        got, t0 = 0, time.time()
        info = job.info
        info.update(done=0, total=len(todo), bytes=0, total_bytes=total)
        for i, it in enumerate(todo):
            if job.cancel.is_set():
                raise RuntimeError("cancelled")
            size = int(it.get("size") or 0) or 1
            info["current"] = {"name": it["filename"], "thumb_url": it.get("thumb_url"), "duration": it.get("duration"),
                               "local": it.get("local")}
            job.message = f"Downloading clip {i + 1} of {len(todo)} ({it['filename']})"

            def tick(n, base=got, size=size, k=i + 1, fname=it["filename"]):
                now = base + min(size, n)
                el = time.time() - t0
                eta = (total - now) / (now / el) if now > 0 and el > 2 else None
                info.update(bytes=now, eta=eta)
                job.progress = lo + (hi - lo) * now / total
                job.message = f"Downloading clip {k} of {len(todo)} ({fname})" + (f" — {_eta_text(eta)}" if eta else "")
            path = im.download(it["id"], p.clips_dir, it["filename"], progress=tick, cancel=job.cancel)
            got += size
            info.update(done=i + 1, bytes=got)
            job.progress = lo + (hi - lo) * got / total
            it["rel"] = f"clips/{path.name}"
            chrono.note_source(p.folder, it["rel"], immich=it["id"], shot=it["shot"], device=it["device"],
                               size=path.stat().st_size)
            if thumbs:
                try:
                    media.make_thumbnail(p, it["rel"])
                except Exception as e:
                    print(f"[day] thumbnail failed for {it['rel']}: {e}")
            media.prepare_async(p, it["rel"])

    @app.post("/api/projects/{name}/day/apply")
    def apply_day(name: str, body: dict):
        """The picker's decision: {date, picked: [keys], remove_unpicked: true, trim?: false}. Downloads the
        picked Immich clips that aren't here yet, puts every picked clip on the timeline in shooting order
        (chrono.insert_index) and takes the unpicked ones off it, as one undo step."""
        p = load(name)
        days = body.get("days") or [{"date": body.get("date") or p.date, "picked": body.get("picked") or []}]
        picked, unpicked, keys = [], [], set()
        for dd in days:      # several days: a clip just after midnight belongs to yesterday's vlog
            cands = {it["key"]: it for it in day_candidates(p, dt.date.fromisoformat(dd["date"]))["items"]}
            pk = set(dd.get("picked") or [])
            keys |= pk
            picked += [cands[k] for k in pk if k in cands]
            unpicked += [it for k, it in cands.items() if k not in pk]
        unpicked = [it for it in unpicked if it["key"] not in keys]
        remove = bool(body.get("remove_unpicked", True))
        add = not body.get("trim")
        job = Job("import", name)

        def work(job: Job):
            fetch_picked(p, picked, job)
            job.message = "putting them in order"
            pp = load(name)
            on_tl = {s.src for s in pp.timeline if s.kind == "clip"} | {b.file for b in pp.videos}
            gone = {it["rel"] for it in unpicked if it["rel"] in on_tl} if remove else set()
            if gone:
                pp.timeline = [s for s in pp.timeline if not (s.kind == "clip" and s.src in gone)]
                pp.videos = [b for b in pp.videos if b.file not in gone]
            srcs = chrono.read_sources(pp.folder)
            new_ids: list[str] = []
            for it in sorted(picked, key=lambda x: x.get("shot") or ""):
                if it["rel"] in on_tl:
                    continue
                job.added.append(it["rel"])
                if add:
                    when = chrono.utc_dt(it["shot"]) if it.get("shot") else dt.datetime.max.replace(tzinfo=dt.timezone.utc)
                    new_ids.append(pp.add_clip(it["rel"], at=chrono.insert_index(pp, when, cfg, srcs)).id)
            autocut_added(pp, new_ids)
            commit(pp)
            job.removed = sorted(gone)
            job.message = "done"

        return _run_job(job, work).to_dict()

    # ------------------------------------------------------------------ the first pass: a week of footage → a vlog
    def picked_items(p: Project, days: list[dict]) -> list[dict]:
        """The picker's picks over several days ({date, picked: [keys]}), as candidate items in shooting order
        (each day looked up in parallel; the Immich searches are cached)."""
        from concurrent.futures import ThreadPoolExecutor
        dates = []
        for dd in days:
            try:
                dates.append((dt.date.fromisoformat(dd["date"]), set(dd.get("picked") or [])))
            except (KeyError, TypeError, ValueError):
                raise HTTPException(400, f"not a day: {dd!r}")
        with ThreadPoolExecutor(max_workers=min(8, max(1, len(dates)))) as ex:
            found = list(ex.map(lambda d: day_candidates(p, d[0]), dates))
        out, seen = [], set()
        for (_, keys), cands in zip(dates, found):
            for it in cands["items"]:
                ident = it["rel"] or it["key"]
                if it["key"] in keys and it["key"] not in seen and ident not in seen:
                    seen |= {it["key"], ident}
                    out.append(it)
        out.sort(key=lambda it: (it.get("shot") or "9", it["filename"] or ""))
        return out

    def analyze_picked(p: Project, items: list[dict], job: Job, lo: float, hi: float) -> dict:
        """Analyze every picked clip (ai.analyze_many when there is one, else one at a time on the AI worker),
        with progress from `lo` to `hi`, a message like "Looking at clip 34 of 118 (IMG_7855) — 12 min left"
        and job.info {done, total, current, eta}. Returns {rel: analysis}."""
        av = ai.available(cfg)
        if not av["ok"]:
            job.warnings.append(f"The footage wasn't analyzed ({av['why']}): the plan only knows lengths and times")
            return {}
        rels = [it["rel"] for it in items]
        by_rel = {it["rel"]: it for it in items}
        dur = {r: float(by_rel[r].get("duration") or 0) or 1.0 for r in rels}
        cached = {r for r in rels if ai.load(p.cache_dir, p.resolve(r)) is not None}
        todo_secs = sum(dur[r] for r in rels if r not in cached) or 1.0
        info, t0 = job.info, time.time()
        info.update(done=0, total=len(rels), cached=len(cached), eta=None, bytes=None, total_bytes=None)

        def prog(done, total, cur=None, step=""):
            done = max(0, min(int(done), len(rels)))
            # clips are reported in the order given: the work so far is the uncached footage before `done`
            secs = sum(dur[r] for r in rels[:done] if r not in cached)
            el = time.time() - t0
            eta = (todo_secs - secs) / (secs / el) if secs > 0 and el > 3 else None
            frac = secs / todo_secs if todo_secs > 1 else done / max(1, len(rels))
            job.progress = lo + (hi - lo) * min(1.0, frac)
            it = by_rel.get(cur) or (by_rel.get(rels[done]) if done < len(rels) else None)
            n = min(len(rels), done + (0 if done >= len(rels) else 1))
            info.update(done=done, total=total or len(rels), eta=eta, step=step or "",
                        current={"name": it["filename"], "thumb_url": it.get("thumb_url"), "duration": it.get("duration"),
                                 "local": it.get("local")} if it else None)
            name = f" ({Path(it['filename']).stem})" if it and it.get("filename") else ""
            job.message = f"Looking at clip {n} of {len(rels)}{name}" + (f" — {_eta_text(eta)}" if eta else "")

        prog(0, len(rels))
        many = getattr(ai, "analyze_many", None)
        if many:
            return many(p.folder, rels, cfg=cfg, progress=prog, cancel=job.cancel) or {}
        # fallback until analyze_many exists: one clip at a time on ai.py's single worker, so a clip the
        # background analysis (prepare → analyze_async) is already on is never done twice at once
        out, failed = {}, []
        for i, r in enumerate(rels):
            if job.cancel.is_set():
                raise RuntimeError("cancelled")
            prog(i, len(rels), r, "")
            try:
                out[r] = ai._pool.submit(ai.analyze, p.folder, r, None, cfg, False,
                                         lambda s, i=i, r=r: prog(i, len(rels), r, s)).result()
            except Exception as e:
                why = (str(e).strip().splitlines() or [type(e).__name__])[-1][:160]
                failed.append((Path(r).name, why))
        prog(len(rels), len(rels))
        if failed:
            names = ", ".join(n for n, _ in failed[:3]) + (f" and {len(failed) - 3} more" if len(failed) > 3 else "")
            job.warnings.append(f"{len(failed)} clip{'s' if len(failed) > 1 else ''} couldn't be analyzed ({names}): {failed[0][1]}")
        return out

    def creep(job: Job, lo: float, hi: float, expect: float) -> threading.Event:
        """Move the progress bar from `lo` toward `hi` while a step that can't report progress runs."""
        stop, t0 = threading.Event(), time.time()

        def run():
            import math
            while not stop.wait(0.5):
                job.progress = max(job.progress, lo + (hi - lo) * (1 - math.exp(-(time.time() - t0) / expect)) * 0.97)
        threading.Thread(target=run, daemon=True).start()
        return stop

    @app.post("/api/projects/{name}/firstpass")
    def first_pass(name: str, body: dict):
        """Make the vlog's first cut from the picked footage, for Kris to narrate over.
        Body {days: [{date, picked: [keys]}], minutes: 10, prompt: "", engine: "claude" | "local" | "auto"}.
        A job of kind `firstpass` in stages (job.stage, job.info.stages): download the missing picked clips →
        analyze them all → planner.make_plan → planner.apply_plan + commit (one undo step) → a preview render
        (job.info.render_job). job.info.plan = the plan's title, summary, length, engine and warnings."""
        for j in JOBS.values():
            if j.project == name and j.kind == "firstpass" and j.status == "running":
                return j.to_dict()            # already making one: join it
        p = load(name)
        items = picked_items(p, body.get("days") or [])
        if not items:
            raise HTTPException(400, "nothing picked")
        minutes = min(60.0, max(1.0, float(body.get("minutes") or 10)))
        prompt = str(body.get("prompt") or "").strip()[:2000]
        engine = body.get("engine") if body.get("engine") in ("claude", "local") else "local"   # Claude only when asked
        job = Job("firstpass", name)
        todo = [it for it in items if not it["rel"]]
        # how much of the bar each stage gets: downloads by bytes, analysis by footage; no downloads → none
        weights = {"download": 0.30 if todo else 0.0, "analyze": 0.50, "plan": 0.15, "apply": 0.05}
        tot, acc, stages = sum(weights.values()), 0.0, []
        labels = {"download": "Bringing the clips over", "analyze": "Watching the footage", "plan": "Planning the cut",
                  "apply": "Onto the timeline"}
        for k, w in weights.items():
            if w or k != "download":
                stages.append({"key": k, "label": labels[k], "lo": round(acc / tot, 4), "hi": round((acc + w) / tot, 4)})
            acc += w
        rng = {s["key"]: (s["lo"], s["hi"]) for s in stages}
        job.info.update(stages=stages, clips=len(items), footage=round(sum(float(it.get("duration") or 0) for it in items), 1),
                        to_download=len(todo), minutes=minutes, engine=engine, prompt=prompt)

        def stage(k: str):
            if job.cancel.is_set():
                raise RuntimeError("cancelled")
            job.stage = k
            job.info.update(stage_started=time.time(), current=None, done=0, eta=None, step="")
            job.progress = rng[k][0]

        def work(job: Job):
            if todo:
                stage("download")
                fetch_picked(p, items, job, *rng["download"], thumbs=False)
                job.added = [it["rel"] for it in todo]
            stage("analyze")
            analyze_picked(p, items, job, *rng["analyze"])
            stage("plan")
            from . import planner             # the edit planner (planner.py)
            rels = [it["rel"] for it in items]
            job.info.update(current=None, eta=None)

            def say(text):
                job.message = str(text)
                job.info["step"] = str(text)
            say("Planning the cut" + (" with Claude" if engine == "claude" else ""))
            stop = creep(job, *rng["plan"], expect=40.0 if engine != "local" else 8.0)
            try:
                try:
                    plan = planner.make_plan(p.folder, rels, minutes * 60.0, prompt=prompt, engine=engine, cfg=cfg,
                                             progress=say, cancel=job.cancel)
                except Exception as e:
                    if job.cancel.is_set() or engine == "local":
                        raise
                    job.warnings.append(f"Claude couldn't plan it ({str(e)[-160:]}): the quick planner made this one")
                    say("Planning the cut on this machine")
                    plan = planner.make_plan(p.folder, rels, minutes * 60.0, prompt=prompt, engine="local", cfg=cfg,
                                             progress=say, cancel=job.cancel)
            finally:
                stop.set()
            stage("apply")
            job.message = "Putting it on the timeline"
            pp = load(name)
            planner.apply_plan(pp, plan, keep_intro=True)
            commit(pp)                        # the whole first pass is one undo step
            d = plan.to_dict()
            job.info["plan"] = {k: v for k, v in d.items() if k != "pieces"} | {"pieces": len(d.get("pieces") or [])}
            job.warnings += [w for w in (d.get("warnings") or []) if w not in job.warnings]
            job.progress = rng["apply"][1]
            try:
                job.info["render_job"] = start_render(name, "preview")["id"]
            except Exception as e:            # the cut is made; the preview can be rendered by hand
                job.warnings.append(f"The preview didn't start: {e}")
            job.message = "done"

        return _run_job(job, work).to_dict()

    @app.post("/api/projects/{name}/sort")
    def sort_by_time(name: str):
        """Put the clips in shooting order (each keeps the cards leading into it)."""
        p = load(name)
        moved = chrono.sort_timeline(p, cfg)
        commit(p)
        return project_json(p) | {"moved": moved}

    @app.get("/api/immich/video/{asset_id}")
    def immich_video(asset_id: str, request: Request):
        """Immich's browser-playable version of a video, streamed with Range support (hover scrubbing)."""
        from fastapi.responses import StreamingResponse
        im = immich()
        headers = {k: v for k, v in (("Range", request.headers.get("range")),) if v}
        req = im.client.build_request("GET", f"/assets/{asset_id}/video/playback", headers=headers)
        r = im.client.send(req, stream=True)
        if r.status_code >= 400:
            r.close()
            raise HTTPException(r.status_code, "Immich could not play that video")
        out = {k: r.headers[k] for k in ("content-type", "content-length", "content-range", "accept-ranges", "etag")
               if k in r.headers}
        out["Cache-Control"] = "max-age=3600"

        def body():
            try:
                yield from r.iter_bytes(1 << 16)
            finally:
                r.close()
        return StreamingResponse(body(), status_code=r.status_code, headers=out)

    @app.post("/api/projects/{name}/import-immich")
    def import_immich(name: str, body: dict):
        p = load(name)
        im = immich()
        assets = body.get("assets", [])   # [{id, filename}]
        add = body.get("add", True)
        job = Job("import", name)

        def work(job: Job):
            for i, a in enumerate(assets):
                if job.cancel.is_set():
                    raise RuntimeError("cancelled")
                job.message = f"downloading {a.get('filename') or a['id']} ({i + 1}/{len(assets)})"
                job.progress = i / max(1, len(assets))
                path = im.download(a["id"], p.clips_dir, a.get("filename"))
                rel = f"clips/{path.name}"
                job.added.append(rel)
                chrono.note_source(p.folder, rel, immich=a["id"], shot=a.get("created_utc"), device=a.get("device"),
                                   size=path.stat().st_size)
                try:
                    media.make_thumbnail(p, rel)       # one frame: the library card and the trimmer's queue
                except Exception as e:
                    print(f"[import] thumbnail failed for {rel}: {e}")
                media.prepare_async(p, rel)            # loudness, and a proxy only if the browser needs one
                pp = Project.load(p.folder)   # reload: UI may have changed things meanwhile
                if add and not any(s.src == rel for s in pp.timeline):
                    autocut_added(pp, [pp.add_clip(rel, at=chrono_at(pp, rel)).id])
                    pp.save()  # background import: not an undo step
            job.message = "done"

        return _run_job(job, work).to_dict()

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

    @app.post("/api/projects/{name}/preview")
    def do_preview(name: str):
        return start_render(name, "preview")

    @app.post("/api/projects/{name}/render")
    def do_render(name: str):
        return start_render(name, "final")

    @app.get("/api/projects/{name}/command")
    def show_command(name: str, mode: str = "final"):
        return {"command": render.cmd_string(render.build_plan(load(name), mode=mode))}

    @app.get("/api/jobs")
    def jobs():
        return [j.to_dict() for j in sorted(JOBS.values(), key=lambda j: j.started, reverse=True)[:20]]

    @app.get("/api/jobs/{jid}")
    def job(jid: str):
        if jid not in JOBS:
            raise HTTPException(404)
        return JOBS[jid].to_dict()

    @app.post("/api/jobs/{jid}/cancel")
    def cancel_job(jid: str):
        if jid in JOBS:
            JOBS[jid].cancel.set()
        return {"ok": True}

    # ------------------------------------------------------------------ mac glue
    @app.post("/api/reveal")
    def reveal(body: dict):
        if REMOTE:
            raise HTTPException(400, "the server is not this computer: download the file instead")
        subprocess.Popen(["open", "-R", body["path"]])
        return {"ok": True}

    @app.post("/api/open")
    def open_path(body: dict):
        if REMOTE:
            raise HTTPException(400, "the server is not this computer: download the file instead")
        subprocess.Popen(["open", body["path"]])
        return {"ok": True}

    @app.post("/api/uploads")
    async def upload_for_pick(files: list[UploadFile] = File(...), kind: str = Form("files")):
        """The browser's stand-in for /api/pick on a server: the chosen files are saved under
        <vlogs>/.uploads/<kind>/ and their server paths returned, so every caller of a picked path works."""
        if kind not in UPLOAD_KINDS:
            raise HTTPException(400, f"unknown kind {kind!r}")
        d = cfg.vlogs_path / ".uploads" / ("music" if kind == "music" else "images" if kind in ("image", "images") else "clips")
        d.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        paths = []
        for uf in files:
            fname = Path(uf.filename or "upload").name.replace("/", "_") or "upload"
            dst = d / f"{stamp}-{fname}"
            n = 2
            while dst.exists():
                dst = d / f"{stamp}-{n}-{fname}"
                n += 1
            tmp = dst.with_name(dst.name + ".part")
            with open(tmp, "wb") as out:
                while chunk := await uf.read(1 << 20):
                    out.write(chunk)
            tmp.rename(dst)
            paths.append(str(dst))
        return {"paths": paths}

    @app.post("/api/pick")
    def pick_files(body: dict):
        """Native macOS file picker (returns paths)."""
        if REMOTE:
            raise HTTPException(400, "no file dialog on the server: the browser uploads files (POST /api/uploads)")
        kind = body.get("kind", "files")
        script = {
            "files": 'set fs to choose file with prompt "Choose video clips" of type {"public.movie"} with multiple selections allowed\n'
                     'set out to ""\nrepeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\nreturn out',
            "folder": 'return POSIX path of (choose folder with prompt "Choose a folder of clips")',
            "music": 'return POSIX path of (choose file with prompt "Choose music" of type {"public.audio"})',
            "image": 'return POSIX path of (choose file with prompt "Choose an image" of type {"public.image"})',
            "images": 'set fs to choose file with prompt "Choose pictures to show over the video" of type {"public.image"} with multiple selections allowed\n'
                      'set out to ""\nrepeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\nreturn out',
        }[kind]
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        if r.returncode != 0:
            return {"paths": []}
        return {"paths": [l.strip() for l in r.stdout.splitlines() if l.strip()]}

    return app


PID_DIR = (Path.home() / "Library" / "Application Support" / "krisvideos" if sys.platform == "darwin"
           else Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "krisvideos")


def serve(cfg: Config, port: int = 8765, open_browser: bool = False, host: str | None = None):
    import os
    import uvicorn
    app = create_app(cfg)
    try:  # the .app launcher uses this to restart a server running stale code
        PID_DIR.mkdir(parents=True, exist_ok=True)
        (PID_DIR / f"server-{port}.pid").write_text(f"{os.getpid()}\n")
    except OSError:
        pass
    host = host or os.environ.get("KRISVIDEOS_HOST") or "127.0.0.1"
    url = f"http://127.0.0.1:{port}"
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"krisvideos GUI at {url}  (vlogs in {cfg.vlogs_path})")
    uvicorn.run(app, host=host, port=port, log_level="warning")
