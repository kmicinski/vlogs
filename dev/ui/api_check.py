"""The upper track through the HTTP API, on a copy of the test vlog."""
import json, os, shutil, sys, urllib.request
from pathlib import Path
S = Path(os.environ["S"]); B = "http://127.0.0.1:8799"
def api(method, path, body=None):
    req = urllib.request.Request(B + path, method=method, data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(req))
    except urllib.error.HTTPError as e:
        return {"__error": e.code, "detail": e.read().decode()[:200]}
ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1
    print(("ok   " if cond else "FAIL ") + name, extra if not cond else "")
def state(p):
    return {"tl": [(s["id"], round(s["placed"]["start"], 2), round(s["placed"]["end"], 2)) for s in p["timeline"]],
            "b": [(b["id"], round(b["at"], 2), round(b["end"], 2), round(b["in"], 2), round(b["out"], 2)) for b in p["videos"]],
            "v": [(v["id"], round(v["at"], 2), round(v["at"] + v["duration"], 2)) for v in p["voiceovers"]]}
N = "/api/projects/t2"
p = api("GET", N)
check("project lists 3 videos over the video", len(p["videos"]) == 3, state(p))
check("layers carry urls + duration", all(b["src_url"] and b["duration"] > 0 for b in p["videos"]))
# narration layer over 2..12 (the main clip's own file as a stand-in sound)
p = api("POST", N + "/voiceovers", {"file": str(S / "vo.m4a"), "at": 2.0})
if "__error" in p: print(p)
v = p["voiceovers"][0]; p = api("PATCH", N + f"/voiceovers/{v['id']}", {"in": 0, "out": 10})
print(state(p))
# split everything at 5.0: clip s1, narration, b1 (3..9)
p = api("POST", N + "/split", {"time": 5.0, "all": True})
st = state(p); print(st)
check("split all: 3 clips", len(st["tl"]) == 3 and st["tl"][0][2] == 5.0)
check("split all: narration in two at 5", [x[1:] for x in st["v"]] == [(2.0, 5.0), (5.0, 12.0)], st["v"])
check("split all: b1 in two at 5", [x[1:3] for x in st["b"][:2]] == [(3.0, 5.0), (5.0, 9.0)] and st["b"][1][3] == 4.0, st["b"])
check("pieces reported", p.get("pieces") == 3, p.get("pieces"))
# split again at 7, then delete the middle clip linked: 5..7 goes from every track
p = api("POST", N + "/split", {"time": 7.0, "all": True})
mid = [s for s in p["timeline"] if abs(s["placed"]["start"] - 5.0) < 0.01][0]["id"]
tot = p["layout"]["total"]
p = api("POST", N + "/segments/remove", {"ids": [mid], "linked": True})
st = state(p); print(st)
check("linked delete: 2 s shorter", abs(p["layout"]["total"] - (tot - 2)) < 0.02, p["layout"]["total"])
check("linked delete: narration pieces 2-5, 5-10", [x[1:] for x in st["v"]] == [(2.0, 5.0), (5.0, 10.0)], st["v"])
check("linked delete: b1 pieces 3-5, 5-7 (file 6..8)", [x[1:] for x in st["b"][:2]] == [(3.0, 5.0, 2.0, 4.0), (5.0, 7.0, 6.0, 8.0)], st["b"])
check("linked delete: later layers moved up 2 s", abs(st["b"][2][1] - 12.517) < 0.01 and abs(st["b"][3][1] - 25.0) < 0.01, st["b"])
check("also-removed count", p.get("also") == 2, p.get("also"))
p = api("POST", N + "/undo"); st = state(p)
check("undo brings it all back", len(st["tl"]) == 4 and len(st["v"]) == 3 and len(st["b"]) == 5, st)
# linked cut of a marked range 6..8 through everything
p = api("POST", N + "/cut", {"start": 6.0, "end": 8.0, "linked": True}); st = state(p); print(st)
check("linked cut: narration 2-5, 5-6, 6-10", [x[1:] for x in st["v"]] == [(2.0, 5.0), (5.0, 6.0), (6.0, 10.0)], st["v"])
check("linked cut: b pieces", [x[1:3] for x in st["b"][:3]] == [(3.0, 5.0), (5.0, 6.0), (6.0, 7.0)], st["b"])
p = api("POST", N + "/undo")
# unlinked delete keeps the layers (old behaviour)
p = api("POST", N + "/segments/remove", {"ids": [mid]}); st = state(p)
check("unlinked delete keeps every layer", len(st["v"]) == 3 and len(st["b"]) == 5, st)
p = api("POST", N + "/undo")
# layer CRUD
p = api("POST", N + "/videos", {"src": "clips/tall.mp4", "at": 1.0, "in": 2, "out": 4}); nb = p["new_ids"][0]
b = [x for x in p["videos"] if x["id"] == nb][0]
check("add a video over the video", abs(b["at"] - 1.0) < 1e-6 and abs(b["duration"] - 2.0) < 1e-6 and p["end"] == 3.0, b)
p = api("PATCH", N + f"/videos/{nb}", {"at": 30.0, "speed": 2, "volume": 0.5, "fade": 0.4, "fit": "cover"})
b = [x for x in p["videos"] if x["id"] == nb][0]
check("patch a layer", (b["at"], b["speed"], b["volume"], b["fade"], b["fit"], b["duration"]) == (30.0, 2.0, 0.5, 0.4, "cover", 1.0), b)
p = api("POST", N + f"/videos/{nb}/split", {"at": 30.5})
check("split one layer", "new_id" in p and len([x for x in p["videos"] if x["file"] == "clips/tall.mp4"]) == 3, p.get("detail"))
p = api("DELETE", N + f"/videos/{p['new_id']}"); p = api("DELETE", N + f"/videos/{nb}")
# lift: the last main clip goes over the video at 1.0; drop: back into the main track
last = p["timeline"][-1]; tot = p["layout"]["total"]; nb0 = len(p["videos"])
p = api("POST", N + "/segments/lift", {"ids": [last["id"]], "at": 1.0})
check("lift: off the main track, onto V2 at 1.0", len(p["videos"]) == nb0 + 1 and abs(p["layout"]["total"] - (tot - last["placed"]["duration"])) < 0.02 and any(abs(b["at"] - 1.0) < 1e-6 and b["id"] in p["new_ids"] for b in p["videos"]), state(p))
lb = p["new_ids"][0]
p = api("POST", N + f"/videos/{lb}/drop")
check("drop: back in the main track at 1.0", abs(p["layout"]["total"] - tot) < 0.02 and any(s["id"] == p["new_id"] and abs(s["placed"]["start"] - 1.0) < 0.01 for s in p["timeline"]), state(p))
p = api("POST", N + "/segments/lift", {"ids": [s["id"] for s in p["timeline"]], "at": 0})
check("lifting everything is refused", p.get("__error") == 400, p.get("detail"))
print(f"\n{ok} ok, {fail} failed"); sys.exit(1 if fail else 0)
