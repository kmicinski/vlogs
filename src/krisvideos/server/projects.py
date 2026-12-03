"""Routes: the page and its media, settings, projects (list, new, rename, the whole-project edits), undo, renders
and jobs, files picked on the machine the server runs on."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
import shutil
import subprocess
import sys
import time

import yaml
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import edits, media, render
from ..cli import new_project as make_project, move_project
from ..config import clean_lenses
from ..project import Project
from .core import (
    app, cfg, commit, HISTORY, immich, JOBS, load, measure_voice_async, peek, project_dir, project_json, REMOTE, start_render, state_sig, WEB,
)
from .footage import import_immich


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


UPLOAD_KINDS = ("files", "folder", "music", "image", "images")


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
    cfg.vlogs_path.mkdir(parents=True, exist_ok=True)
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
    for d in sorted(cfg.vlogs_path.iterdir(), reverse=True) if cfg.vlogs_path.exists() else []:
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
    folder = cfg.vlogs_path / name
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
            p = move_project(p, cfg.vlogs_path, new)
        except FileExistsError as e:
            raise HTTPException(409, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
    return {"project": project_json(p), "name": p.name}


@app.delete("/api/projects/{name}")
def delete_project(name: str):
    d = project_dir(name)
    trash = (Path.home() / ".Trash" if sys.platform == "darwin" else cfg.vlogs_path / ".trash") / f"{name}-{int(time.time())}"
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


# ------------------------------------------------------------------ render, jobs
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
