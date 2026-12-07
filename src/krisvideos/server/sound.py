"""Routes: music. The song library, a vlog's songs, and the music cues over its clips (project.stings)."""
from __future__ import annotations

from pathlib import Path
import re
import shutil

from fastapi import HTTPException

from .. import edits, library, render
from ..cli import sting_rel
from ..probe import probe
from ..project import CREDIT_POSITIONS, Project
from ..timeutil import parse_time
from .core import app, cfg, commit, file_duration, load, media_url, project_json


# ------------------------------------------------------------------ songs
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


# ------------------------------------------------------------------ music cues (project.stings)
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
    if "volume" in body:
        m.volume = max(0.0, float(body["volume"]))
    for k in ("fade_in", "fade_out"):        # a number forces the fade; null / "" / "auto" hands it back to the automatic rule
        if k in body:
            setattr(m, k, None if body[k] in (None, "", "auto") else max(0.0, float(body[k])))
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
