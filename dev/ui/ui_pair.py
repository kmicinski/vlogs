"""A separately recorded camera dropped into the vlog: found by its sound, offered in one bar, applied in one click."""
import asyncio, json, sys, urllib.request
from playwright.async_api import async_playwright
B = "http://127.0.0.1:8799"; N = "/api/projects/t7"; CAM = sys.argv[1]; OUT = sys.argv[2]
ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1
    print(("ok   " if cond else "FAIL ") + name, ("-> " + str(extra)) if not cond else "")
def api(method, path, body=None):
    req = urllib.request.Request(B + path, method=method, data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))
async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.launch(); pg = await br.new_page(viewport={"width": 1500, "height": 950})
        errs = []; pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
        await pg.goto(f"{B}/?project=t7")
        await pg.wait_for_function("typeof P !== 'undefined' && P && P.name === 't7' && TL.blocks.length > 0", timeout=20000)
        check("no offer before the camera's file is here", await pg.evaluate("document.querySelector('#pairBar').classList.contains('hidden')"))
        r = api("POST", N + "/import", {"paths": [CAM]})       # the way any clip comes in
        try:
            await pg.wait_for_function("!document.querySelector('#pairBar').classList.contains('hidden')", timeout=60000)
        except Exception: pass
        msg = await pg.evaluate("document.querySelector('#pairBar .msg').textContent")
        check("the editor offers it by itself, saying what it found", "CAM_0001.mp4 also recorded 2 takes" in msg, msg)
        await pg.screenshot(path=f"{OUT}/p1-offer.png")
        n_before = await pg.evaluate("P.timeline.length")
        await pg.click("#pairUse"); await pg.wait_for_timeout(1500)
        st = await pg.evaluate("""() => ({ tl: P.timeline.map(s => [s.id, s.clip, +s.in.toFixed(2), +(s.out || 0).toFixed(2), s.speed || 1, !!s.mute, s.audio_unlinked || null]),
            b: P.videos.map(b => [b.file, +b.in.toFixed(2), +b.out.toFixed(2), b.speed]), snd: P.voiceovers.filter(v => v.kind === 'clip').map(v => [v.file, +v.at.toFixed(2), +v.in.toFixed(2), +v.out.toFixed(2)]),
            total: +total().toFixed(2), bar: document.querySelector('#pairBar').classList.contains('hidden'), toast: document.querySelector('#toast').textContent })""")
        print("  ", st)
        tl = {x[0]: x for x in st["tl"]}
        check("the take's clips now show the camera, at the same moments", tl["s1"][1:5] == ["clips/CAM_0001.mp4", 57.3, 87.3, 1] and tl["s3"][1] == "clips/CAM_0001.mp4" and abs(tl["s3"][2] - 107.3) < 0.011 and abs(tl["s3"][3] - 147.3) < 0.011 and tl["s3"][4] == 1, st["tl"])
        check("their sound is still the take's own (unlinked, same place)", sorted(st["snd"]) == [["clips/REC_a.webm", 0, 10, 40], ["clips/REC_a.webm", 50, 60, 100]] and tl["s1"][5] and tl["s1"][6], st["snd"])
        check("the picture of him over the video comes from the camera too", st["b"] == [["clips/CAM_0001.mp4", 214.76, 224.76, 1]] or (len(st["b"]) == 1 and abs(st["b"][0][1] - 214.76) < 0.02 and st["b"][0][3] == 1), st["b"])
        check("a take the camera did not record is left alone", tl["s2"][1] == "clips/REC_c.webm")
        check("the import's own clip of the whole file is off the timeline; nothing moved", len(st["tl"]) == 3 and st["total"] == 90.0, (len(st["tl"]), st["total"]))
        check("the offer is gone and the toast says what happened", st["bar"] and "lined up by its sound" in st["toast"], st["toast"])
        await pg.evaluate("undo()"); await pg.wait_for_timeout(800)
        check("one undo puts the stand-in back", await pg.evaluate("P.timeline.find(s => s.id === 's1').clip") == "clips/REC_a.webm")
        check("no script errors", not errs, errs[:4])
        print(f"\n{ok} ok, {fail} failed"); await br.close()
asyncio.run(main())
