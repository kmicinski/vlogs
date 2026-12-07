"""Routes: takes recorded in the app (chunks appended to disk as they arrive), the audio layers they become
(voiceovers), narration extras (fit, captions), and a separately recorded camera paired with the takes by sound."""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
import shutil
import uuid

import yaml
from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .. import blip, chrono, edits, media, pairing, render
from ..probe import probe
from ..project import CHANNELS, Pip, Project, Segment, box4, polish_value
from ..timeutil import parse_time
from .core import app, cfg, commit, file_duration, immich, load, measure_voice_async, pairs_read, pairs_write, peek, project_json


TAIL_MIN = 0.3      # seconds a narration take must run past the end of the vlog to make the vlog longer


# ------------------------------------------------------------------ recording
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
    punched, span, grew, made, blipped = None, None, 0.0, "voice", False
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
        if seg is not None and m.get("blip"):
            # the sync blips the speakers played as the take started and ended: the clip begins just after the first
            # and ends just before the last (a camera's file is lined up to them by pairing.find, which hears them in both)
            try:
                heard = [b for b in blip.decode(p.resolve(rel), p.cache_dir) if b["code"] == m["blip"]]
            except Exception:
                heard = []
            blipped = bool(heard)
            starts = [b for b in heard if b.get("kind") == "start"]
            ends = [b for b in heard if b.get("kind") == "end"]
            if starts:
                seg.in_ = round(starts[0]["at"] + blip.BLIP_LEN + 0.05, 3)
            if ends and ends[-1]["at"] - 0.05 > seg.in_ + 0.5:
                seg.out = round(ends[-1]["at"] - 0.05, 3)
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
    if m.get("blip"):
        out["blip"] = {"code": blip.code_str(m["blip"]), "heard": blipped}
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
         "replaces": str(body.get("replaces") or "")[:200],   # ... and this earlier take's file goes (a redo)
         "blip": blip.new_code() if body.get("blip") else None}   # the sync blip the page plays as it starts (blip.py): a camera rolling on its own records it too
    (rec_dir(p) / f"{rid}.part").write_bytes(b"")
    pb = body.get("pip")
    if isinstance(pb, dict):      # a second stream (the camera over a screen recording, or the other way round)
        pmime = str(pb.get("mime") or mime)
        m["pip"] = {"name": str(pb.get("name") or "pip"), "mime": pmime, "ext": "mp4" if "mp4" in pmime else "webm",
                    "box": pb.get("box") or None, "fit": pb.get("fit") or "cover", "shape": pb.get("shape") or "round",
                    "offset": 0.0, "bytes": 0, "seq": 0, "pos": str(pb.get("pos") or "br")}
        (rec_dir(p) / f"{rid}.pip.part").write_bytes(b"")
    rec_save_manifest(p, m)
    return {"id": rid, "blip": m["blip"]}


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


# ------------------------------------------------------------------ voiceovers (audio layers)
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


# ---- narration extras (web/narrate.js, the recorder's ⋯ menu): fit timelapses to the words over them, captions
@app.get("/api/projects/{name}/narration/fit")
def narration_fit_get(name: str):
    from .. import narration
    p = load(name)
    return {"suggestions": narration.fit_suggestions(p, lambda r: file_duration(p, r))}


@app.post("/api/projects/{name}/narration/fit")
def narration_fit(name: str, body: dict):
    """Slow the timelapses whose narration runs past their end (all suggested, or `ids`): one undo step."""
    from .. import narration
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
    from .. import narration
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
    from .. import narration
    p = load(name)
    n = narration.unburn_captions(p)
    commit(p)
    return project_json(p) | {"removed": n}


# ------------------------------------------------------------------ a separately recorded camera, paired with the takes by sound (pairing.py)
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
            if ms:
                date_from_take(p, cam, ms)
        if changed:
            pairs_write(p, {k: v for k, v in found.items() if v})
    except Exception as e:      # never in the way of an import
        print(f"[pairing] {rel}: {e}")


SURE_SCORE, SURE_COMMON = 0.8, 10.0     # a sound match this good over this long also dates the camera's file
CLOCK_SLACK = 120.0                     # seconds a camera's own clock may differ from the take's before it is overruled


def date_from_take(p: Project, cam: str, ms: list[dict]) -> None:
    """The camera's file is dated from the take it recorded: the take's start (its REC_ name is the app's clock) minus
    the lag the pairing found. Done when the file's own time is not to be trusted (no time, the file's date, a clock
    that was never set: Kris's Sony came back from a battery change saying January 1) or is minutes off the take;
    kept in sources.json (`how: paired`) and, for a clip that came from Immich, written back to Immich so the picker
    files it under the right day."""
    sure = [m for m in ms if m.get("how") == "blip" or ((m.get("score") or 0) >= SURE_SCORE and (m.get("common") or 0) >= SURE_COMMON)]
    if not sure:
        return
    m = sure[0]
    take = chrono.clip_shot(p.folder, m["ref"], cfg)
    if not take or not take.get("utc"):
        return
    when = chrono.utc_dt(take["utc"]) - dt.timedelta(seconds=float(m["lag"]) / (float(m.get("rate") or 1.0) or 1.0))
    own = chrono.clip_shot(p.folder, cam, cfg) or {}
    off = abs((chrono.utc_dt(own["utc"]) - when).total_seconds()) if own.get("utc") else None
    if own.get("how") == "paired" and off is not None and off < 0.5:
        return
    if own.get("how") not in (None, "file", "clock", "paired") and off is not None and off < CLOCK_SLACK:
        return
    known = chrono.read_sources(p.folder).get(cam) or {}
    chrono.note_source(p.folder, cam, shot=chrono._utc(when), how="paired", paired_from=m["ref"])
    print(f"[pairing] {cam}: dated {chrono._utc(when)} from {m['ref']} (its own time said {own.get('utc')}, {own.get('how')})")
    if known.get("immich") and cfg.immich_url and cfg.immich_api_key:
        try:
            immich().set_date(known["immich"], when)
        except Exception as e:
            print(f"[pairing] {cam}: Immich kept its date: {e}")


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
