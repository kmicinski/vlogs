"""golden.py OUT_DIR — one recorded session against the sandbox, one file per answer (run by dev/check.sh, which
picks the source tree with PYTHONPATH and the sandbox with KRISVIDEOS_CONFIG_DIR, then diffs two OUT_DIRs).
The session: every read view of every vlog, ~60 API edits and ~20 CLI commands on the biggest vlog (project.yaml
after each), render plans (--dry-run), the first pass (local engine); then a vlog made in the sandbox from
ffmpeg-synthesized clips, for everything that writes media (imports, takes recorded in chunks, voice takes with
scenes and past the end, pictures, songs and music cues, camera pairing, the AI's cut when a clip lands) — the
shadow vlogs' clips/, audio/ and assets/ are links to the real ones, so those routes are never called on them."""
import hashlib, io, json, os, re, subprocess, sys, contextlib, pathlib, shutil, time
out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
BOX = pathlib.Path(os.environ["KRISVIDEOS_CONFIG_DIR"])
import krisvideos
SRC = str(pathlib.Path(krisvideos.__file__).parent)
from krisvideos import ai, server, cli, media
from krisvideos.config import Config
from fastapi.testclient import TestClient

def norm(s: str) -> str:
    s = s.replace(SRC, "<SRC>")
    s = re.sub(r'(\bt\\?"?: )(\d{10}\.\d+)', lambda m: m.group(1) + ("NOW" if float(m.group(2)) > 1795900000 else m.group(2)), s)
    s = re.sub(r'plan in [0-9.]+ ?s', 'plan in Ns', s)
    s = re.sub(r'"sig": "[0-9a-f]+"', '"sig": "SIG"', s)      # the state poll's hash: file times go into it
    return re.sub(r'"elapsed": [0-9.]+', '"elapsed": 0', s)
def put(name, text):
    (out / name).write_text(norm(text if isinstance(text, str) else json.dumps(text, indent=1, sort_keys=True, default=str)))
def quiet():
    """Wait for background media work so cached-loudness fields are settled."""
    for pool in (media._pool,):
        while pool._work_queue.qsize() or any(t.is_alive() and False for t in pool._threads):
            time.sleep(0.05)
        pool.submit(lambda: None).result()
def settle(timeout=600):
    """Wait until nothing is being prepared, measured, paired or looked at by the AI (and its cuts are committed)."""
    t0, calm = time.time(), 0
    while calm < 5 and time.time() - t0 < timeout:
        pools = [x for x in (getattr(media, n, None) for n in ("_thumbs", "_pool", "_later")) if x is not None]
        busy = bool(media._inflight) or any(x._work_queue.qsize() for x in pools) or any(not f.done() for f in list(getattr(ai, "_futures", {}).values()))
        for x in pools:
            x.submit(lambda: None).result()
        calm = 0 if busy else calm + 1
        time.sleep(0.15)
    if calm < 5:
        print("settle: still busy after", timeout, "s")

CONF = BOX / "config.yaml"; conf0 = CONF.read_text() if CONF.exists() else None      # put back whatever happens (settings and lenses are saved here)
import atexit; atexit.register(lambda: conf0 is not None and CONF.write_text(conf0))
cfg = Config.load()
app = server.create_app(cfg) if server.create_app.__code__.co_argcount else server.create_app()   # either side of the server/ split
live = getattr(getattr(server, "core", None), "cfg", cfg)        # the settings the routes read (the package keeps its own object)
c = TestClient(app, raise_server_exceptions=False)       # a route that throws answers 500 here too, and the session goes on
put("routes.txt", "\n".join(f"{sorted(getattr(r, 'methods', None) or [])} {getattr(r, 'path', r)}" for r in app.routes))
put("endpoints.txt", "\n".join(sorted(f"{sorted(getattr(r, 'methods', None) or [])} {getattr(r, 'path', r)} -> {getattr(getattr(r, 'endpoint', None), '__name__', type(r).__name__)}" for r in app.routes)))
put("openapi.json", app.openapi())
put("middleware.txt", "\n".join(f"{m.cls.__name__} {getattr(m.kwargs.get('dispatch'), '__name__', '')}" for m in app.user_middleware))
put("hooks.txt", f"ON_LAND {len(media.ON_LAND)} AFTER_PREPARE {len(media.AFTER_PREPARE)} ai.AFTER {len(ai.AFTER)}")

PROJECTS = [d.name for d in sorted((BOX / "vlogs").iterdir()) if (d / "project.yaml").exists()]
put("projects.json", c.get("/api/projects").json())
s = c.get("/api/settings").json(); s.pop("immich_api_key", None); put("settings.json", s)
put("index.html", c.get("/").text); put("calibration.html", c.get("/calibration").text)
put("headers.json", {u: {k: r.headers.get(k) for k in ("cache-control", "content-type", "accept-ranges")} | {"status": r.status_code}
                     for u in ("/", "/static/app.js", "/static/nope.js", "/media/nope/x.mp4", "/api/calibration/pattern.png", "/api/jobs", "/api/jobs/nope")
                     for r in [c.get(u)]})
for P in PROJECTS:
    for tail in ("", "/state", "/songs", "/recordings", "/narration/fit", "/command?mode=final", "/command?mode=preview"):
        r = c.get(f"/api/projects/{P}{tail}")
        put(f"get.{P}{re.sub(r'[^a-z]+', '_', tail)}.json", {"status": r.status_code, "body": r.json() if "json" in r.headers.get("content-type", "") else r.text})

# ---- API edits on the week vlog, project.yaml after each step
P = os.environ.get("KV_CHECK_PROJECT") or max(PROJECTS, key=lambda n: (BOX / "vlogs" / n / "project.yaml").stat().st_size)
pdir = BOX / "vlogs" / P; orig = (pdir / "project.yaml").read_text()
proj = c.get(f"/api/projects/{P}").json()
clips = [s for s in proj["timeline"] if s["kind"] == "clip"]; titles = [s for s in proj["timeline"] if s["kind"] == "title"]
a, b, d, e = (clips[i]["id"] for i in (0, 1, 2, 3)); t0 = titles[0]["id"] if titles else a
total = proj["layout"]["total"]; mid = clips[5].get("placed", {}).get("start", 60) + 0.8
song = (proj["stings"] or [{}])[0].get("file"); vo = (proj["voiceovers"] or [{}])[0].get("id")
steps = [
 ("PATCH", f"segments/{a}", {"in": "0:01.5", "out": 4.25, "speed": 2, "volume": 0.8, "mute": True, "markers": [1.2, "0:02.5", 1.2]}),
 ("PATCH", f"segments/{a}", {"out": "end", "fit": "cover", "transition": "fade", "transition_duration": 0.7, "caption": "Hello", "note": "say hi", "group": "gx"}),
 ("PATCH", f"segments/{a}", {"lens": {"k1": -0.12, "k2": 0.02}, "cam": "Anker PowerConf C200", "box": [0.5, 0.5, 0.8, 0.8]}),
 ("PATCH", f"segments/{a}", {"lens": "off", "box": None, "transition": "", "caption": "", "note": "", "duration": ""}),
 ("PATCH", f"segments/{a}", {"lens": "bogus"}),
 ("PATCH", f"segments/{a}", {"overlays": [{"text": "Lower third", "at": 0.5, "duration": 2}]}),
 ("PATCH", f"segments/{t0}", {"text": "New title", "subtitle": "sub", "kicker": "kick", "bg": "#102030", "fg": "", "layout": "lower", "duration": 2.5}),
 ("PATCH", f"segments/{b}", {"pip": {"clip": clips[4]["clip"], "offset": 1.0}}),
 ("PATCH", f"segments/{b}", {"pip_layout": "corner:tl"}),
 ("PATCH", f"segments/{b}", {"pip_layout": "stacked", "pip_in": "0:03"}),
 ("PATCH", f"segments/{b}", {"pip": {"volume": 0.3, "shape": "circle"}}),
 ("PATCH", f"segments/{b}", {"pip_swap": True}),
 ("PATCH", f"segments/{b}", {"pip_layout": "nope"}),
 ("PATCH", f"segments/{b}", {"pip": None}),
 ("POST", "segments/patch", {"ids": [d, e], "patch": {"speed": 3, "mute": False}}),
 ("POST", "segments/group", {"ids": [d, e]}), ("POST", "segments/ungroup", {"ids": [d]}),
 ("POST", "segments/group", {"ids": []}),
 ("POST", f"segments/{d}/unlink", None), ("POST", f"segments/{d}/unlink", None),
 ("POST", "split", {"time": mid}), ("POST", "split", {"time": 0.01}),
 ("POST", "cut", {"start": mid + 1, "end": mid + 2.5}), ("POST", "keep", {"start": mid + 3, "end": mid + 4}),
 ("POST", "title-at", {"time": mid + 6, "text": "Lunch", "subtitle": "at noon", "duration": 2}),
 ("POST", "segments", {"kind": "title", "text": "Card", "kicker": "K", "bg": "#000000", "duration": 1.5, "at": 3}),
 ("POST", "segments", {"kind": "clip", "src": clips[6]["clip"], "in": "0:01", "out": 3, "speed": 1.5, "at_time": mid + 9}),
 ("POST", "segments", {"kind": "clip", "src": clips[7]["clip"]}),
 ("POST", "segments", {"kind": "clip", "src": "clips/nope.mp4"}),
 ("POST", "segments", {"kind": "pip", "src": clips[8]["clip"], "at_time": mid + 12, "in": 1, "out": 4, "speed": 2, "layout": "full", "volume": 0.4}),
 ("POST", "segments", {"kind": "pip", "src": clips[8]["clip"], "over": e, "layout": "corner:bl"}),
 ("POST", "segments/batch", {"items": [{"src": clips[9]["clip"], "in": 1, "out": 2}, {"src": clips[10]["clip"], "speed": 4}], "at_time": mid + 20}),
 ("POST", "segments/batch", {"items": [{"src": clips[9]["clip"]}]}), ("POST", "segments/batch", {"items": []}),
 ("POST", "reorder", {"ids": [e, d]}), ("POST", "sort", None),
 ("POST", "images", {"file": "nope.png"}),
 ("PATCH", "", {"title": "Golden", "output": {"fps": 30}, "style": {"credit_seconds": 5}, "audio": {"target_lufs": -17.0, "match_levels": False}, "music": {"volume": 0.2}}),
 ("POST", "segments/remove", {"ids": [e]}), ("DELETE", f"segments/{d}", None),
 ("POST", "undo", None), ("POST", "undo", None), ("POST", "redo", None),
 ("GET", "narration/fit", None), ("POST", "narration/fit", {}),
 ("POST", "rename", {"title": "Golden week"}),
]
if song:
    steps += [("POST", "stings", {"file": song, "range": [mid, mid + 8]}), ("POST", "stings", {"file": song, "from": a, "to": b, "start": 2, "continue": True}),
              ("POST", "stings", {"file": song, "whole": True})]
if vo:
    steps += [("PATCH", f"voiceovers/{vo}", {"at": 12.5, "volume": 0.9, "in": 0.5}), ("POST", f"voiceovers/{vo}/split", {"at": 14.0}), ("DELETE", f"voiceovers/{vo}", None)]
KEEP = ("new_id", "new_ids", "removed", "at", "group", "seg_id", "detail", "name", "ids", "fits", "changed", "also", "end", "split", "pieces",
        "matches", "paired", "src", "id", "added", "markers", "made", "span", "grew", "cuts", "take", "punched", "n", "ok", "bytes", "seq", "dup",
        "songs", "library", "file", "duration", "intro", "boards", "frames", "found", "accepted", "saved", "lenses", "paths", "status", "list", "job", "configured")
log = []
def step(m, path, body=None, name=None, tag="api", clean=str, **kw):
    """One call on project P (or `name`): logged, the project.yaml after it kept; returns the answer."""
    name = name or P
    url = f"/api/projects/{name}" + (f"/{path}" if path else "")
    r = c.request(m, url, json=body, **kw) if body is not None else c.request(m, url, **kw)
    j = r.json() if "json" in r.headers.get("content-type", "") else {}
    extra = {k: v for k, v in j.items() if k in KEEP} if isinstance(j, dict) else j
    log.append({"step": len(log), "call": f"{m} {path}", "status": r.status_code, "extra": extra})
    y = BOX / "vlogs" / name / "project.yaml"
    put(f"{tag}.{len(log) - 1:03d}.yaml", clean(y.read_text() if y.exists() else "(gone)"))
    return j if isinstance(j, dict) else {"list": j}
for m, path, body in steps:
    step(m, path, body)
# the second video track and edits through every track (only project.yaml changes: this vlog's media are the real files)
now = c.get(f"/api/projects/{P}").json(); cl = [s for s in now["timeline"] if s["kind"] == "clip"]; T = now["layout"]["total"]
at = cl[len(cl) // 2].get("placed", {}).get("start", 30.0)
v1 = (step("POST", "videos", {"src": cl[1]["clip"], "at": at + 0.5, "in": 1, "out": 4}).get("new_ids") or ["b0"])[0]
vs = step("POST", "videos", {"items": [{"src": cl[2]["clip"], "in": "0:00.5", "out": 2.5, "speed": 2}, {"src": cl[1]["clip"], "out": 1.5}], "at": "0:20", "volume": 0.4}).get("new_ids") or ["b0", "b0"]
step("POST", "videos", {"src": "clips/nope.mp4"}); step("POST", "videos", {"items": []})
step("PATCH", f"videos/{v1}", {"at": at + 1, "in": 1.5, "out": "end", "speed": 1.5, "volume": 0, "fit": "cover", "fade": 0.5, "note": "over"})
step("PATCH", f"videos/{v1}", {"layout": "corner:tl"}); step("PATCH", f"videos/{vs[0]}", {"layout": "full", "box": [0.5, 0.5, 0.6, None]})
step("PATCH", f"videos/{vs[1]}", {"out": 1.0, "box": None}); step("PATCH", "videos/b9999", {"at": 1})
v2 = step("POST", f"videos/{vs[0]}/split", {"at": 20.4}).get("new_id") or "b0"; step("POST", f"videos/{vs[0]}/split", {"at": 99999})
step("POST", "videos/b9999/split", {"at": 1})
step("POST", "split", {"time": at + 2.2, "all": True}); step("POST", "split", {"time": T + 500, "all": True})
step("POST", "cut", {"start": 20.2, "end": 20.6, "linked": True}); step("POST", "cut", {"start": T + 500, "end": T + 501, "linked": True})
step("POST", "segments/lift", {"ids": [cl[3]["id"]], "at": "0:05"}); step("POST", "segments/lift", {"ids": [], "at": 0})
step("POST", f"videos/{v2}/drop"); step("POST", "videos/b9999/drop")
step("POST", "segments/remove", {"ids": [cl[4]["id"], v1], "linked": True}); step("POST", "segments/remove", {"ids": [vs[1]]})
step("DELETE", f"videos/{vs[0]}")
step("GET", "pair?src=clips/nope.mp4"); step("POST", "pair", {"src": cl[0]["clip"], "dismiss": True}); step("POST", "pair", {"src": "clips/nope.mp4"})
if song:
    m1 = step("POST", "stings", {"file": song, "from": cl[5]["id"], "to": cl[6]["id"], "volume": 0.5, "fade_in": 0.2, "credit": "A song", "credit_pos": "tr", "credit_for": 4}).get("new_id") or "m0"
    sp = [x for x in c.get(f"/api/projects/{P}").json()["stings"] if x["id"] == m1]
    if sp and sp[0].get("at") is not None:
        step("POST", f"stings/{m1}/split", {"at": sp[0]["at"] + 1.0}); step("POST", f"stings/{m1}/split", {"at": sp[0]["at"] - 50})
    step("POST", f"stings/{m1}/continue", {}); step("PATCH", f"stings/{m1}", {"volume": 0.3, "start": "0:02", "fade_out": 1, "loop": True, "credit": "", "to": cl[5]["id"]})
    step("DELETE", f"stings/{m1}")
step("POST", "undo"); step("POST", "redo")
put("api.log.json", log)
quiet(); put("api.final.project.json", c.get(f"/api/projects/{P}").json())
(pdir / "project.yaml").write_text(orig); (pdir / "cache" / "history.json").unlink(missing_ok=True)

# ---- a vlog made here, from synthesized clips: everything that writes media
SY = BOX.parent / "synth"; SY.mkdir(exist_ok=True)       # made once, so both sides get the same bytes
def synth(name, *args):
    if not (SY / name).exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(SY / name)], check=True)
    return SY / name
def av(name, secs, vsrc, hz, *codec):
    return synth(name, "-f", "lavfi", "-i", f"{vsrc}=size=640x360:rate=30:duration={secs}", "-f", "lavfi", "-i", f"sine=frequency={hz}:duration={secs}",
                 "-pix_fmt", "yuv420p", *codec)
MP4, WEBM = ("-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"), ("-c:v", "libvpx", "-b:v", "300k", "-c:a", "libopus")
ca, cb, cc = av("gold_a.mp4", 6, "testsrc2", 440, *MP4), av("gold_b.mp4", 4, "smptebars", 880, *MP4), av("gold_c.mp4", 5, "testsrc", 660, *MP4)
take, cam = av("take.webm", 3, "testsrc2", 500, *WEBM), av("cam.webm", 3, "smptebars", 300, *WEBM)
voice = synth("voice.webm", "-f", "lavfi", "-i", "sine=frequency=300:duration=3", "-c:a", "libopus")
long = synth("long.webm", "-f", "lavfi", "-i", "sine=frequency=300:duration=8", "-c:a", "libopus")
tune = synth("gold_song.wav", "-f", "lavfi", "-i", "sine=frequency=220:duration=20")
if not (SY / "pic.png").exists():
    from PIL import Image
    Image.new("RGB", (320, 200), (200, 60, 60)).save(SY / "pic.png")
for i, x in enumerate((ca, cb, cc)):
    os.utime(x, (1767348000 + 600 * i, 1767348000 + 600 * i))      # shot ten minutes apart

N = "kv-golden"
for inside in (live.vlogs_path, live.music_path):       # this part writes media: only ever inside the sandbox
    assert BOX.resolve() in inside.resolve().parents, f"{inside} is not in the sandbox {BOX}"
from krisvideos import library
(live.music_path / tune.name).unlink(missing_ok=True)   # the library remembers a song's credit and level: start without it
if (live.music_path / library.META).exists():
    import yaml
    (live.music_path / library.META).write_text(yaml.safe_dump({k: v for k, v in library.load_meta(live).items() if k != tune.name}))
for stale in [*(BOX / "vlogs").glob(N + "*"), *(BOX / "vlogs" / ".trash").glob(N + "*"), BOX / "vlogs" / ".uploads"]:     # what the last run left
    if stale.is_dir() and not stale.is_symlink():
        shutil.rmtree(stale)
rids = {}
def norm2(text):
    """Without what differs from run to run: recording ids (a time and a random tail), file times, today's date."""
    text = text if isinstance(text, str) else json.dumps(text, indent=1, sort_keys=True, default=str)
    text = re.sub(r"\d{8}-\d{6}-[0-9a-f]{4}", lambda m: rids.setdefault(m.group(0), f"RID{len(rids) + 1}"), text)
    text = re.sub(r"\?v=\d+", "?v=N", text)
    text = re.sub(r'"mtime": [0-9.]+', '"mtime": 0', text)
    text = re.sub(r"\b(title|layer)_[0-9a-f]{16}\.png", r"\1_HASH.png", text)       # cards and pictures drawn into cache/: named after the image file's time too
    text = re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", "TS", text)
    return re.sub(r"pasted-\d{8}-\d{6}", "pasted-TS", text)
ai_was = (live.ai_enabled, live.ai_autocut); live.ai_enabled = live.ai_autocut = False      # until the last import below
log, plog = [], log
def nstep(m, path, body=None, **kw):
    j = step(m, path, body, name=N, tag="tmp", **kw); settle()      # the yaml once the background work it started is done
    y = BOX / "vlogs" / N / "project.yaml"; (out / f"tmp.{len(log) - 1:03d}.yaml").unlink()
    put(f"new.{len(log) - 1:03d}.yaml", norm2(y.read_text() if y.exists() else "(gone)"))
    return j
r = c.post("/api/projects", json={"name": N, "title": "Golden new", "opening": True}); put("new.create.json", norm2({"status": r.status_code, "job": r.json().get("job")}))
put("new.create.again.json", {"status": c.post("/api/projects", json={"name": N}).status_code})
U = f"/api/projects/{N}"
nstep("POST", "import", {"paths": [str(ca), str(cb)]}); nstep("POST", "import", {"paths": [str(SY / "nope.mp4")]})
nstep("POST", "upload", files=[("files", ("gold_up.mp4", cb.read_bytes(), "video/mp4"))]); nstep("POST", "prepare")
g = c.get(U).json(); gc = [x for x in g["timeline"] if x["kind"] == "clip"]; end = g["layout"]["total"]; t1 = gc[0]["placed"]["start"]
put("new.day.json", norm2(c.get(U + "/day?date=2019-01-01").json()))
def record(body, main, pip=None, sync=None, markers=(), scenes=(), finish=True):
    rid = c.post(U + "/record/start", json=body).json()["id"]; half = len(main) // 2; seen = []
    for q, data in (("seq=0", main[:half]), ("seq=0", main[:half]), ("seq=7", b"x"), ("seq=1", main[half:])):
        r = c.post(f"{U}/record/{rid}/chunk?{q}", content=data); seen.append([r.status_code, r.json()])
    r = c.post(f"{U}/record/{rid}/chunk?seq=0&track=pip", content=pip or b"x"); seen.append([r.status_code, r.json()])
    seen.append(c.post(f"{U}/record/{rid}/sync", json={"offset": sync or 0}).json())
    seen += [c.post(f"{U}/record/{rid}/marker", json={"t": t}).json() for t in markers]
    seen += [c.post(f"{U}/record/{rid}/scene", json={"t": t, "scene": sc}).json() for t, sc in scenes]
    seen.append(c.get(U + "/recordings").json())
    log.append({"step": len(log), "call": "record " + json.dumps(body, sort_keys=True), "chunks": json.loads(norm2(seen))})
    put(f"new.{len(log) - 1:03d}.yaml", "(recording)")
    return nstep("POST", f"record/{rid}/finish") if finish else rid
record({"kind": "clip", "at": t1, "fit": "cover", "mic": "Golden Mic", "cam": "Golden Cam"}, take.read_bytes(), markers=(0.5, 1.25, 0.5))
record({"kind": "clip", "at": end, "name": "screen", "cam": "Golden Cam", "box": [0.5, 0.5, 1, None],
        "pip": {"name": "cam", "box": [0.8, 0.8, 0.3, None], "shape": "circle"}}, take.read_bytes(), pip=cam.read_bytes(), sync=0.2)
v_in = record({"kind": "voiceover", "at": t1 + 1, "punch": True, "mic": "Golden Mic", "cam": "Golden Cam", "pip": {"name": "cam", "pos": "tl"}},
              voice.read_bytes(), pip=cam.read_bytes(), sync=0.1, markers=(0.4,), scenes=((0.0, "footage"), (1.0, "me"), (2.0, "corner"), (2.6, "bogus")))
record({"kind": "voiceover", "at": t1 + 0.5, "punch": True, "until": t1 + 2, "replaces": v_in.get("take") or ""}, voice.read_bytes())
end = c.get(U).json()["layout"]["total"]
v_out = record({"kind": "voiceover", "at": end - 2, "pip": {"name": "cam"}}, long.read_bytes(), pip=cam.read_bytes(), scenes=((0.5, "me"),))    # past the end
record({"kind": "voiceover", "at": end - 2, "punch": True, "replaces": v_out.get("take") or ""}, long.read_bytes())                      # ... redone, no camera
end = c.get(U).json()["layout"]["total"]
record({"kind": "voiceover", "at": end, "mic": "Golden Mic", "pip": {"name": "cam"}}, voice.read_bytes(), pip=cam.read_bytes())           # begins at the end, camera on
rid = record({"kind": "clip"}, take.read_bytes(), finish=False); put("new.discard.json", [c.delete(f"{U}/recordings/{rid}").json(), c.get(U + "/recordings").json(),
     c.post(f"{U}/record/{rid}/finish").status_code, c.post(f"{U}/record/{rid}/chunk?seq=0", content=b"x").status_code])
nstep("POST", "record", files={"file": ("one.webm", take.read_bytes(), "video/webm")}, data={"kind": "clip", "at": "0", "markers": "[0.7]", "fit": "contain"})
g = c.get(U).json(); gc = [x for x in g["timeline"] if x["kind"] == "clip"]; vo = [v["id"] for v in g["voiceovers"]]
b1 = (nstep("POST", "videos", {"src": str(cc), "at": t1 + 0.5, "in": 1, "out": 3, "volume": 0.5}).get("new_ids") or ["b0"])[0]     # an absolute path: imported
nstep("PATCH", f"videos/{b1}", {"layout": "corner-large:bl", "volume": 0.7}); nstep("POST", "split", {"time": t1 + 1.5, "all": True})
nstep("POST", "cut", {"start": t1 + 0.2, "end": t1 + 0.6, "linked": True}); nstep("POST", "segments/lift", {"ids": [gc[-1]["id"]], "at": t1})
if vo:
    nstep("PATCH", f"voiceovers/{vo[0]}", {"volume": 0.8, "channel": "left", "polish": "on", "speed": 1.1}); nstep("POST", f"voiceovers/{vo[0]}/split", {"at": g["voiceovers"][0]["at"] + 0.8})
    nstep("DELETE", f"voiceovers/{vo[-1]}?remove_file=true")
nstep("POST", f"segments/{gc[0]['id']}/unlink"); au = next((v["id"] for v in c.get(U).json()["voiceovers"] if v["kind"] == "clip"), "v0"); nstep("POST", f"voiceovers/{au}/link")
nstep("POST", "voiceovers", {"file": str(tune), "at": 2}); nstep("POST", "voiceovers", {"file": str(SY / "nope.wav")})
put("new.song.json", norm2([c.post(U + "/songs", json={"path": str(tune)}).json(), c.post(U + "/songs", json={"path": "intro"}).status_code, c.get(U + "/songs").json()]))
m1 = nstep("POST", "stings", {"file": "audio/gold_song.wav", "range": [t1, t1 + 5], "credit": "Golden song", "volume": 0.4}).get("new_id") or "m0"
sp = next((x for x in c.get(U).json()["stings"] if x["id"] == m1), {})
nstep("POST", f"stings/{m1}/split", {"at": (sp.get("at") or 0) + 1.5}); nstep("POST", f"stings/{m1}/continue", {}); nstep("POST", "stings", {"file": "audio/gold_song.wav", "whole": True, "continue": True})
nstep("PATCH", f"stings/{m1}", {"fade_in": 0.5, "duck": True, "credit_pos": "bl", "note": "n"}); nstep("DELETE", f"stings/{m1}"); nstep("POST", "stings/m9999/split", {"at": 1})
nstep("POST", "images/upload", files=[("files", ("pic.png", (SY / "pic.png").read_bytes(), "image/png")), ("files", ("image.png", (SY / "pic.png").read_bytes(), "image/png")),
                                      ("files", ("notes.txt", b"x", "text/plain"))], data={"at": "1.5", "dur": "2"})
im = [x["id"] for x in c.get(U).json()["images"]]
nstep("POST", "images", {"file": str(SY / "pic.png"), "at": 4, "for": 2, "box": {"x": 0.7, "y": 0.3, "w": 0.3}}); nstep("POST", "images", {"files": []})
nstep("POST", "segments", {"kind": "title", "text": "Pic card", "image": str(SY / "pic.png"), "duration": 2, "at": 1}); nstep("POST", "segments", {"kind": "masthead"})
if im:
    nstep("PATCH", f"images/{im[0]}", {"at": 2.5, "duration": 1.5, "box": [0.2, 0.2, 0.25], "fit": "cover", "fade": 0.3}); nstep("PATCH", f"images/{im[0]}", {"box": "full", "file": "assets/pic.png"})
    nstep("DELETE", f"images/{im[-1]}")
rec = next((x["clip"] for x in c.get(U).json()["timeline"] if x["kind"] == "clip" and "REC_" in x["clip"]), gc[0]["clip"])
put("new.pair.json", norm2([[r.status_code, r.json()] for r in (c.get(U + "/pair", params={"src": "clips/gold_a.mp4"}), c.get(U + "/pair", params={"src": rec}), c.get(U + "/pair", params={"src": "clips/nope.mp4"}))]))
nstep("POST", "pair", {"src": "clips/gold_a.mp4"}); nstep("POST", "pair", {"src": "clips/gold_a.mp4", "dismiss": True})
def blob(u, **params):
    r = c.get(u, params=params)
    return {"status": r.status_code, "type": r.headers.get("content-type"), "cache": r.headers.get("cache-control"), "bytes": len(r.content) if r.status_code == 200 else r.text[:200],
            "sha": hashlib.sha1(r.content).hexdigest()[:12] if r.status_code == 200 else None}
put("new.views.json", norm2({
    "frame": blob(U + "/frame", src="clips/gold_a.mp4", t=1.0, w=320), "frame lens": blob(U + "/frame", src="clips/gold_a.mp4", t=1.0, k1=-0.2, k2=0.05, w=320),
    "frame nope": blob(U + "/frame", src="clips/nope.mp4"), "strip": blob(U + "/strip", src="clips/gold_a.mp4", n=4, start=0.5, end=4, h=48),
    "wave": blob(U + "/wave", src="clips/gold_a.mp4", w=200, h=30), "wave music": blob(U + "/wave", src="music"), "music": blob(U + "/music"),
    "media": blob(f"/media/{N}/clips/gold_a.mp4"), "media outside": blob(f"/media/{N}/../{P}/project.yaml"), "media nope": blob(f"/media/{N}/clips/nope.mp4"),
    "range": (lambda r: [r.status_code, r.headers.get("content-range", "").split("/")[0], r.headers.get("accept-ranges"), r.headers.get("cache-control")])(c.get(f"/media/{N}/clips/gold_a.mp4", headers={"Range": "bytes=0-99"})),
    "state": c.get(U + "/state").json(), "command": c.get(U + "/command?mode=preview").text}))
nstep("PUT", "yaml", {"yaml": (BOX / "vlogs" / N / "project.yaml").read_text().replace("Golden new", "Golden yaml")}); nstep("PUT", "yaml", {"yaml": "timeline: [{clip: 3"})
nstep("POST", "undo"); nstep("POST", "redo"); nstep("POST", "reorder", {"ids": [x["id"] for x in c.get(U).json()["timeline"]][::-1]}); nstep("POST", "sort")
# the AI: a clip lands, is looked at, and the cut it was waiting for is committed (server hooks: ON_LAND → ai.AFTER → on_analyzed)
live.ai_enabled, live.ai_autocut = ai_was
put("new.ai.available.json", {"ok": ai.available(live)["ok"], "enabled": live.ai_enabled, "autocut": live.ai_autocut})
nstep("POST", "import", {"paths": [str(cc)]})
g = c.get(U).json(); put("new.ai.json", norm2({"ai": g["ai"], "pairs": g["pairs"], "clips": [x["clip"] for x in g["timeline"] if x["kind"] == "clip"]}))
live.ai_enabled = live.ai_autocut = False
quiet(); put("new.final.project.json", norm2(c.get(U).json()))
# renders and jobs: the command only, then a preview render of this small vlog
j = c.post(U + "/preview").json(); t0 = time.time()
while time.time() - t0 < 300 and c.get(f"/api/jobs/{j['id']}").json()["status"] == "running":
    time.sleep(0.5)
jj = c.get(f"/api/jobs/{j['id']}").json()
put("new.preview.json", norm2({"kind": jj["kind"], "status": jj["status"], "error": jj["error"], "warnings": jj["warnings"], "output": jj["output"].replace(str(BOX), "<BOX>"),
                               "listed": sorted({x["kind"] for x in c.get("/api/jobs").json()}), "cancel": c.post(f"/api/jobs/{j['id']}/cancel").json(),
                               "cancel nope": c.post("/api/jobs/nope/cancel").status_code, "preview": bool(c.get(U).json()["preview"])}))
# settings, files picked for the server, calibration, Immich's status (asked, not changed)
st = c.get("/api/settings").json()
put("new.settings.json", {"put": {k: v for k, v in c.put("/api/settings", json={"render_workers": st["render_workers"], "immich_api_key": "••••zzzz", "lenses": st["lenses"] + [{"match": "", "k1": 1}],
                                                                               "vlogs_dir": st["vlogs_dir"]}).json().items() if k != "immich_api_key"},
                          "projects": [x["name"] for x in c.get("/api/projects").json()]})
r = c.post("/api/uploads", files=[("files", ("up one.png", (SY / "pic.png").read_bytes(), "image/png"))], data={"kind": "image"})
put("new.uploads.json", norm2({"status": r.status_code, "paths": [re.sub(r"\d{6,}", "T", x.replace(str(BOX), "<BOX>")) for x in r.json().get("paths", [])],
                               "bad kind": c.post("/api/uploads", files=[("files", ("x.png", b"x", "image/png"))], data={"kind": "nope"}).status_code,
                               "pick": [c.post("/api/pick", json={"kind": "files"}).status_code, c.post("/api/reveal", json={"path": str(SY)}).status_code, c.post("/api/open", json={"path": str(SY)}).status_code]}))
cid = c.post("/api/calibration/start", json={"cam": "Golden Cam zz"}).json()["id"]; png = c.get("/api/calibration/pattern.png").content
cal = [c.post(f"/api/calibration/{cid}/frame", content=png).json(), c.post(f"/api/calibration/{cid}/frame", content=b"junk").status_code, c.post(f"/api/calibration/{cid}/frame", content=b"").status_code,
       c.post(f"/api/calibration/{cid}/solve").status_code, blob(f"/api/calibration/{cid}/preview.jpg", k1=-0.1), c.post(f"/api/calibration/{cid}/save", json={}).status_code,
       c.post(f"/api/calibration/{cid}/save", json={"k1": -0.1, "k2": 0.01}).json(), c.post("/api/calibration/nope/solve").status_code, hashlib.sha1(png).hexdigest()[:12]]
put("new.calibration.json", norm2(json.loads(json.dumps(cal, default=str).replace(cid, "CID"))))
put("new.settings.after.json", {k: v for k, v in c.get("/api/settings").json().items() if k != "immich_api_key"})
put("new.immich.json", {k: v for k, v in c.get("/api/immich/status").json().items() if k in ("configured", "ok")})
# rename (the folder moves), then the vlog goes to the trash
r = c.post(U + "/rename", json={"title": "Golden moved", "name": N + "-2"}); put("new.rename.json", norm2({"status": r.status_code, "name": r.json().get("name"), "folders": sorted(d.name for d in (BOX / "vlogs").glob(N + "*"))}))
r = c.post(f"/api/projects/{N}-2/rename", json={"date": "2026-01-02", "today": False}); put("new.redate.json", norm2({"status": r.status_code, "name": r.json().get("name"), "date": (r.json().get("project") or {}).get("date")}))
r = c.delete(f"/api/projects/{N}-2"); put("new.delete.json", {"status": r.status_code, "body": re.sub(r"\d{6,}", "T", json.dumps(r.json())), "left": sorted(d.name for d in (BOX / "vlogs").glob(N + "*")),
                                                              "trash": sorted(re.sub(r"\d{6,}", "T", d.name) for d in (BOX / "vlogs" / ".trash").glob(N + "*"))[:1], "get": c.get(f"/api/projects/{N}-2").status_code})
put("new.log.json", norm2(log)); log = plog
live.ai_enabled, live.ai_autocut = ai_was
if conf0 is not None:
    CONF.write_text(conf0)

# ---- CLI on the same vlog (and read-only commands on all)
def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            cli.main(list(argv))
        except SystemExit as ex:
            print(f"[exit {ex.code}]")
        except Exception as ex:
            print(f"[{type(ex).__name__}] {ex}")
    return buf.getvalue()
for Q in PROJECTS:
    put(f"cli.show.{Q}.txt", run("show", Q))
    for mode in ("preview", "render"):
        put(f"cli.{mode}.{Q}.txt", run(mode, Q, "--dry-run")); put(f"cli.{mode}.w1.{Q}.txt", run(mode, Q, "--dry-run", "--workers", "1"))
put("cli.firstpass.txt", run("firstpass", P, "--dry-run", "--engine", "local", "--minutes", "8"))
put("cli.firstpass.all.txt", run("firstpass", P, "--dry-run", "--engine", "local", "--minutes", "4", "--all"))
(pdir / "project.yaml").write_text(orig)
cmds = [("title-at", P, "0:32", "Lunch"), ("cut", P, "0:40", "0:43"), ("keep", P, "0:50", "0:53"), ("caption", P, a, "Hi there"),
        ("trim", P, b, "--in", "0:01", "--out", "0:05"), ("set", P, b, "mute=true", "speed=1.5", "transition=fade", "lens=-0.12,0.02"),
        ("set", P, b, "channel=right", "polish=off", "lens=off"), ("set", P, "audio", "polish=off", "denoise=6"),
        ("group", P, d, e), ("ungroup", P, d), ("unlink", P, e), ("move", P, d, "2"), ("rm", P, d),
        ("title", P, "Chapter", "--sub", "two", "--kicker", "K", "--dur", "2", "--at", "1"),
        ("pip", P, b, "--layout", "full", "--sound", "0.5"), ("frame", P, clips[8]["clip"], "--at", "1:10", "--layout", "full", "--in", "0:01", "--out", "0:04", "--speed", "4"),
        ("rename", P, "--title", "CLI golden"), ("undo", P), ("undo", P), ("redo", P), ("show", P), ("firstpass", P, "--last"), ("show", P)]
clog = []
for i, cmd in enumerate(cmds):
    clog.append(f"$ vlog {' '.join(cmd)}\n{run(*cmd)}")
    put(f"cli.{i:02d}.yaml", (pdir / "project.yaml").read_text())
put("cli.log.txt", "\n".join(clog))
(pdir / "project.yaml").write_text(orig); (pdir / "cache" / "history.json").unlink(missing_ok=True)
print("ok", len(list(out.iterdir())), "files")
