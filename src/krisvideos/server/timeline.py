"""Routes: the timeline. Segments and the edits through them (split, cut, keep), the videos over the main track
(V2, project.videos), pictures over the video (project.images), still frames."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
import shutil
import subprocess

from fastapi import File, Form, HTTPException, UploadFile
from fastapi.responses import Response

from .. import edits, media, render
from ..cli import masthead_rel
from ..edits import title_at
from ..probe import probe
from ..project import CHANNELS, Overlay, Pip, Project, Segment, box4, lens_value, polish_value
from ..timeutil import parse_time
from .core import app, autocut_added, cfg, chrono_at, commit, file_duration, load, measure_voice_async, peek, project_json


# ------------------------------------------------------------------ images brought into assets/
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
    """HEIC/HEIF (iPhone photos) -> JPEG next to it, so browsers and Pillow can use it. Pillow with pillow-heif when
    it is installed, else ffmpeg (its heif demuxer + HEVC decoder), else macOS's sips: on sonic (Linux) the sips-only
    version left every picture Kris added as a 500 and "a little red bubble" (2026-12-07)."""
    if path.suffix.lower() not in (".heic", ".heif"):
        return path
    jpg = path.with_suffix(".jpg")
    if not jpg.exists():
        errs = []
        try:
            from PIL import Image, ImageOps
            try:
                import pillow_heif  # noqa: F401  (registers the HEIF opener when installed)
                pillow_heif.register_heif_opener()
            except ImportError:
                pass
            im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
            im.save(jpg, "JPEG", quality=92)
        except Exception as e:
            errs.append(f"Pillow: {str(e)[:120]}")
        if not jpg.exists():
            r = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(path), "-frames:v", "1",
                                "-update", "1", "-q:v", "2", str(jpg)], capture_output=True, text=True)
            if r.returncode != 0 or not jpg.exists():
                jpg.unlink(missing_ok=True)
                errs.append(f"ffmpeg: {r.stderr.strip()[:120]}")
        if not jpg.exists() and shutil.which("sips"):
            r = subprocess.run(["sips", "-s", "format", "jpeg", str(path), "--out", str(jpg)], capture_output=True, text=True)
            if r.returncode != 0 or not jpg.exists():
                errs.append(f"sips: {r.stderr.strip()[:120]}")
        if not jpg.exists():
            raise HTTPException(400, f"could not convert {path.name} to JPEG ({'; '.join(errs)})")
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


def _box(v) -> tuple | None:
    """A box from the API: null/"full" = full screen, else {x, y, w} or [x, y, w] fractions of the frame."""
    if v in (None, "", "full"):
        return None
    if isinstance(v, dict):
        v = (v.get("x", 0.5), v.get("y", 0.5), v.get("w", 0.4))
    x, y, w = (float(t) for t in v)
    return (max(-0.5, min(1.5, x)), max(-0.5, min(1.5, y)), max(0.03, min(2.0, w)))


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


@app.post("/api/projects/{name}/segments/merge")
def merge_segments(name: str, body: dict):
    """Join adjacent pieces of the same clip back into one seamless clip; returns the project and the clip's id."""
    p = load(name)
    try:
        s = edits.merge_segments(p, list(body.get("ids") or []))
    except ValueError as e:
        raise HTTPException(400, str(e))
    commit(p)
    return project_json(p) | {"id": s.id}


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
