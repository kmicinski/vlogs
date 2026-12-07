"""End to end, through the server: a take whose session got a sync blip code (record/start … finish: the blip is heard
in the take and the clip starts after it), then a "camera" file that was rolling 17.5 s earlier and heard the same blip
through the room, imported like any clip: offered by the pair bar as found by the blip, matched to the sample, applied.
Run with a sandbox config (never the real vlogs): KRISVIDEOS_CONFIG_DIR=<sandbox>/cfg .venv/bin/python dev/blip_e2e.py
(serves this tree on port 8799 itself; numpy + ffmpeg; ~40 s)"""
import os, sys, time, json, shutil, subprocess, urllib.request, pathlib, wave, tempfile
import numpy as np
SRC = pathlib.Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC)); os.environ["PYTHONPATH"] = str(SRC)
if not os.environ.get("KRISVIDEOS_CONFIG_DIR"):
    sys.exit("set KRISVIDEOS_CONFIG_DIR to a sandbox config (this makes and deletes a vlog)")
from krisvideos.config import Config
from krisvideos.cli import main
from krisvideos import blip
cfg = Config.load()
real = (pathlib.Path.home() / "Vlogs", pathlib.Path("/mnt/nvme2tb/kmicinski/Vlogs"))
assert pathlib.Path(cfg.vlogs_dir).resolve() not in [r.resolve() for r in real], f"refusing to run against the real vlogs: {cfg.vlogs_dir}"
NAME = "bliptest"; PD = pathlib.Path(cfg.vlogs_dir) / NAME
if PD.exists(): shutil.rmtree(PD)
M = pathlib.Path(tempfile.mkdtemp(prefix="kv-blip-")); main(["new", NAME, "--title", "Blip test", "--no-opening"])
PORT = 8799; BASE = f"http://127.0.0.1:{PORT}"
def api(method, path, body=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(BASE + path, method=method, data=data, headers={"Content-Type": "application/octet-stream" if raw is not None else "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return json.loads(r.read())
    except urllib.error.HTTPError as e: raise SystemExit(f"{method} {path} -> {e.code}: {e.read().decode()[:400]}")
def wav(path, x, sr=48000):
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(sr); f.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
rng = np.random.default_rng(3); SR = 48000
def speechy(n):
    x = rng.normal(0, 1, n).astype(np.float32)
    env = np.abs(np.convolve(rng.normal(0, 1, n), np.ones(int(0.08 * SR)) / (0.08 * SR), mode="same")).astype(np.float32)
    k = np.exp(-np.arange(200) / 40).astype(np.float32); k /= k.sum()
    return np.convolve(x * env * 3, k, mode="same").astype(np.float32)
srv = subprocess.Popen([sys.executable, "-c", f"from krisvideos.cli import main; main(['serve','--port','{PORT}'])"], env=os.environ | {"PYTHONPATH": str(SRC)}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
    for _ in range(100):
        try: api("GET", "/api/projects"); break
        except Exception: time.sleep(0.2)
    else: raise SystemExit("server did not come up: " + srv.stderr.read().decode()[-2000:])
    # --- a take: record/start hands out the code; the "page" plays it 0.3 s in, then talks for 12 s
    r = api("POST", f"/api/projects/{NAME}/record/start", {"kind": "clip", "mime": "video/mp4", "blip": True, "at": 0})
    rid, code = r["id"], r["blip"]; assert code and 0 < code < 65536, r
    print("take session", rid, "code", blip.code_str(code))
    TAKE_LEN = 12.0; talk = speechy(int(TAKE_LEN * SR)) * 0.2; w = blip.synth(code, SR, 0.35); talk[int(0.3 * SR): int(0.3 * SR) + len(w)] += w
    END = TAKE_LEN - 1.0; w2 = blip.synth(code, SR, 0.35, end=True); talk[int(END * SR): int(END * SR) + len(w2)] += w2      # the end blip, a second before the recorder stopped
    wav(M / "take.wav", talk)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-i", str(M / "take.wav"), "-t", str(TAKE_LEN), "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(M / "take.mp4")], check=True)
    api("POST", f"/api/projects/{NAME}/record/{rid}/chunk?seq=0&track=main", raw=(M / "take.mp4").read_bytes())
    fin = api("POST", f"/api/projects/{NAME}/record/{rid}/finish")
    seg = [s for s in fin["project"]["timeline"] if s["id"] == fin["id"]][0]
    print("finished:", fin["added"], "blip", fin.get("blip"), "in =", seg["in"])
    assert fin["blip"]["heard"] and fin["blip"]["code"] == blip.code_str(code), fin.get("blip")
    assert abs(seg["in"] - (0.3 + blip.BLIP_LEN + 0.05)) < 0.01, seg["in"]
    assert seg.get("out") is not None and abs(seg["out"] - (END - 0.05)) < 0.01, seg.get("out")
    # --- the camera: rolling since 17.5 s before the take, a far mic in the room (echo, noise, its own gain), AAC
    LEAD = 17.5; cam = rng.normal(0, 0.015, int((LEAD + TAKE_LEN + 9) * SR)).astype(np.float32)
    far = talk * 0.5; far[int(0.019 * SR):] += 0.35 * talk[:-int(0.019 * SR)]
    i = int(LEAD * SR); cam[i:i + len(far)] += far
    wav(M / "cam.wav", cam)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "smptebars=size=1920x1080:rate=30", "-i", str(M / "cam.wav"), "-t", str(LEAD + TAKE_LEN + 9), "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest", str(M / "CAM_0007.mp4")], check=True)
    r = api("POST", f"/api/projects/{NAME}/import", {"paths": [str(M / "CAM_0007.mp4")]})
    for _ in range(120):
        P = api("GET", f"/api/projects/{NAME}")
        if P.get("pairs"): break
        time.sleep(0.5)
    else: raise SystemExit("the camera's file was never offered: " + json.dumps(P.get("pairs")))
    print("offered:", P["pairs"])
    assert P["pairs"][0]["blips"] == 1 and P["pairs"][0]["takes"] == 1, P["pairs"]
    f = api("GET", f"/api/projects/{NAME}/pair?src={P['pairs'][0]['src']}")
    m = f["matches"][0]; print("match:", m)
    assert m["how"] == "blip" and abs(m["lag"] - LEAD) < 0.004 and abs(m["rate"] - 1.0) < 2e-5, m
    day = api("GET", f"/api/projects/{NAME}/day?date={time.strftime('%Y-%m-%d')}")
    cam_item = [it for it in day["items"] if it.get("rel") == P["pairs"][0]["src"]]
    print("picker item:", [(it["filename"], it["pair"], it["paired"]) for it in cam_item])
    assert cam_item and cam_item[0]["pair"] == {"takes": 1, "blips": 1, "seconds": 12.0} and not cam_item[0]["paired"], cam_item
    # the camera's file (its mtime was its only date) is now dated from the take: the take's start minus the lead
    take_item = [it for it in day["items"] if it.get("rel") == seg["clip"]][0]
    import datetime as dt
    iso = lambda s: dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    print("dated:", cam_item[0]["how"], cam_item[0]["shot"], "take", take_item["shot"])
    assert cam_item[0]["how"] == "paired" and abs((iso(take_item["shot"]) - iso(cam_item[0]["shot"])).total_seconds() - LEAD) < 0.05, (cam_item[0], take_item)
    before = [s for s in P["timeline"] if s["id"] == fin["id"]][0]
    P2 = api("POST", f"/api/projects/{NAME}/pair", {"src": P["pairs"][0]["src"]})
    after = [s for s in P2["timeline"] if s["id"] == fin["id"]][0]
    print("paired clip:", after["clip"], "in", after["in"], "out", after.get("out"), "mute", after.get("mute"))
    assert after["clip"].endswith("CAM_0007.mp4") and abs(after["in"] - (before["in"] + LEAD)) < 0.004 and abs(after["out"] - (before["out"] + LEAD)) < 0.004 and after["mute"], (before, after)
    assert not any(s["kind"] == "clip" and s["clip"].endswith("CAM_0007.mp4") and s["in"] == 0 for s in P2["timeline"]), "the import's whole-file clip should be gone"
    assert any(v.get("kind") == "clip" for v in P2["voiceovers"]), "the take's own sound should be on A2"
    day = api("GET", f"/api/projects/{NAME}/day?date={time.strftime('%Y-%m-%d')}")
    cam_item = [it for it in day["items"] if it.get("rel") == P["pairs"][0]["src"]]
    assert cam_item and cam_item[0]["paired"] == [pathlib.Path(seg["clip"]).name] and not cam_item[0]["pair"], cam_item
    take_item = [it for it in day["items"] if it.get("rel") == seg["clip"]][0]
    assert take_item["paired"] == ["CAM_0007.mp4"] and take_item["is_take"], take_item
finally:
    srv.terminate(); srv.wait(timeout=10)
main(["blip", str(M / "CAM_0007.mp4"), str(M / "take.mp4")])
print("E2E OK")
