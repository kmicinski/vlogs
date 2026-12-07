"""Routes: bringing footage in. Files and uploads, Immich, the day / week picker, the first pass."""
from __future__ import annotations

import datetime as dt
from pathlib import Path
import threading
import time

from fastapi import File, HTTPException, Request, UploadFile
from fastapi.responses import Response

from .. import ai, chrono, media, pairing, render
from ..probe import is_video, probe
from ..project import Project
from ..timeutil import parse_time
from .core import (
    _eta_text, _run_job, app, autocut_added, cfg, chrono_at, commit, immich, Job, JOBS, load, media_url, pairs_read, project_json, proxy_url, start_render,
)


immich_cache: dict[str, tuple[float, list]] = {}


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


def on_analyzed(folder: Path, rel: str, a: dict) -> None:
    """A clip's analysis is done: cut the segments of it that were waiting (one undo step)."""
    if folder.resolve().parent != cfg.vlogs_path.resolve() or not (folder / "project.yaml").exists():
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
    vlog, each with its shot time (chrono.shot_at), the other vlogs that used it, whether it is on
    the timeline, and whether it is a camera's own recording of takes made here (`pair`: found by
    pairing.py, offered; `paired`: its picture already stands in for a take). Sorted by when it was shot."""
    used = chrono.used_index(cfg.vlogs_path, exclude=p.name)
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
    found, live_takes = pairs_read(p), set(pairing.takes(p, ""))
    mates: dict[str, set[str]] = {}            # a camera's picture over a take's own sound: each side names the other
    try:                                       # (by where the sound lies, not `from`: the clip it came from is split and renamed by edits)
        placed = [q for q in render.compute_layout(p).placed if q.seg.kind == "clip" and q.seg.src and q.seg.src not in pip_only]
    except Exception:
        placed = []
    for v in p.voiceovers:
        if v.kind != "clip":
            continue
        length = ((v.src_out - v.src_in) / (v.speed or 1.0)) if v.src_out is not None else 0.5
        for q in placed:
            if q.seg.src != v.file and q.start < v.at + length - 1e-3 and q.end > v.at + 1e-3:
                mates.setdefault(q.seg.src, set()).add(v.file)
                mates.setdefault(v.file, set()).add(q.seg.src)
    for it in items:
        it["on_timeline"] = bool(it["rel"] and it["rel"] in on_tl)
        it["downloaded"] = bool(it["rel"])
        ms = [m for m in (found.get(it["rel"]) or []) if m.get("ref") in live_takes] if it["rel"] else []
        it["pair"] = {"takes": len(ms), "blips": sum(1 for m in ms if m.get("how") == "blip"),
                      "seconds": round(sum(m.get("common") or 0 for m in ms), 1)} if ms else None
        it["paired"] = sorted(Path(r).name for r in mates.get(it["rel"] or "", ()))
        it["is_take"] = bool(it["filename"] and it["filename"].startswith("REC_"))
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
        chrono.note_source(p.folder, it["rel"], immich=it["id"], shot=it["shot"], how="immich", device=it["device"],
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
        from .. import planner            # the edit planner (planner.py)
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
            chrono.note_source(p.folder, rel, immich=a["id"], shot=a.get("created_utc"), how="immich", device=a.get("device"),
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
