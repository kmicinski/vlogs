"""Scenes in the voice recorder (headless Chromium, fake camera + microphone)."""
import asyncio, json, sys, urllib.request
from playwright.async_api import async_playwright
OUT = sys.argv[1]; NAME = "t3"; B = "http://127.0.0.1:8799"
ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1
    print(("ok   " if cond else "FAIL ") + name, ("-> " + str(extra)) if not cond else "")
ST = """() => ({ b: (P.videos || []).map(b => ({id: b.id, at: +b.at.toFixed(2), end: +b.end.toFixed(2), in: +b.in.toFixed(2), box: !!b.box, take: b.take, file: b.file, ready: !!(b.proxy_url || b.src_url)})),
  v: (P.voiceovers || []).map(v => ({id: v.id, at: +v.at.toFixed(2), end: +(v.at + v.duration).toFixed(2), file: v.file})), state: NR.state, scene: NR.scene, cam: !!NR.cam, saving: NR.saving })"""
async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
        ctx = await br.new_context(viewport={"width": 1500, "height": 950}, permissions=["camera", "microphone"])
        await ctx.add_init_script("try { localStorage.setItem('kv.narrCount', '0'); localStorage.removeItem('kv.narrCam'); } catch (e) {}")
        pg = await ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
        await pg.goto(f"{B}/?project={NAME}")
        await pg.wait_for_function(f"typeof P !== 'undefined' && P && P.name === '{NAME}' && TL.blocks.length > 0", timeout=20000)
        await pg.wait_for_timeout(1000)
        st = lambda: pg.evaluate(ST)
        async def settle():
            for _ in range(60):
                s = await st()
                if s["state"] == "idle" and not s["saving"]: return s
                await pg.wait_for_timeout(250)
            return await st()
        await pg.evaluate("seek(2.0, true)"); await pg.keyboard.press("n"); await pg.wait_for_timeout(1200)
        check("the strip has three scenes, Footage lit", await pg.evaluate("[...document.querySelectorAll('#voScenes button')].map(b => b.textContent + (b.classList.contains('on') ? '*' : '')).join('|')") == "1Footage*|2Me|3Me in the corner")
        check("the camera is not opened until a scene needs it", not (await st())["cam"])
        # idle: switch to Me -> the camera opens and shows over the picture; back to Footage hides it
        await pg.keyboard.press("2"); await pg.wait_for_timeout(1500)
        s = await st()
        check("2 = Me: the camera opens and covers the picture", s["cam"] and s["scene"] == "me" and await pg.evaluate("!document.querySelector('#voCam').classList.contains('hidden') && document.querySelector('#voCam').videoWidth > 0"), s)
        await pg.keyboard.press("1"); await pg.wait_for_timeout(300)
        check("1 = Footage: the camera view goes", await pg.evaluate("document.querySelector('#voCam').classList.contains('hidden')") and (await st())["scene"] == "footage")
        # a take from 2.0: footage 1.5 s, me 2 s, corner 1.5 s, footage 1 s
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(1500); await pg.keyboard.press("2")
        await pg.wait_for_timeout(300); await pg.screenshot(path=f"{OUT}/s1-me.png")
        await pg.wait_for_timeout(1700); await pg.keyboard.press("3")
        await pg.wait_for_timeout(300); await pg.screenshot(path=f"{OUT}/s2-corner.png")
        await pg.wait_for_timeout(1200); await pg.keyboard.press("1")
        await pg.wait_for_timeout(1000); await pg.keyboard.press(" ")
        s = await settle(); await pg.wait_for_timeout(500); s = await st()
        print("  ", s)
        b = s["b"]
        check("the take became narration + two pictures of him", len(s["v"]) == 1 and len(b) == 2 and all(x["take"] == s["v"][0]["file"] for x in b), s)
        if len(b) == 2:
            check("Me: the whole picture for the stretch he chose (~3.5 → ~5.5)", not b[0]["box"] and abs(b[0]["at"] - 3.5) < 0.35 and abs((b[0]["end"] - b[0]["at"]) - 2.0) < 0.35, b[0])
            check("Me in the corner: framed, right after (~5.5 → ~7.0)", b[1]["box"] and abs(b[1]["at"] - b[0]["end"]) < 0.02 and abs((b[1]["end"] - b[1]["at"]) - 1.5) < 0.35, b[1])
            check("the camera's time follows the words (in ≈ at − take start)", abs(b[0]["in"] - (b[0]["at"] - 2.0)) < 0.35 and b[0]["file"].startswith("clips/REC_") and "-cam" in b[0]["file"], b[0])
            check("the narration runs under all of it", s["v"][0]["at"] == 2.0 and s["v"][0]["end"] > b[1]["end"] + 0.5, s["v"])
            check("blocks on V2 say it is him", await pg.evaluate("[...document.querySelectorAll('#v2Lane .bblk .meta')].every(m => m.textContent.includes('you'))"))
            await pg.evaluate(f"seek({b[0]['at'] + 0.8}, true)"); await pg.wait_for_timeout(1500)
            ly = await pg.evaluate("(() => { const e = [document.querySelector('#vL0'), document.querySelector('#vL1')].find(e => !e.classList.contains('hidden')); return e ? { t: +e.currentTime.toFixed(2), rs: e.readyState, boxed: e.classList.contains('boxed') } : null; })()")
            check("the player shows him there", ly and not ly["boxed"] and abs(ly["t"] - (b[0]["in"] + 0.8)) < 0.2, ly)
            await pg.evaluate(f"seek({b[1]['at'] + 0.5}, true)"); await pg.wait_for_timeout(1200)
            ly = await pg.evaluate("(() => { const e = [document.querySelector('#vL0'), document.querySelector('#vL1')].find(e => !e.classList.contains('hidden')); return e ? { boxed: e.classList.contains('boxed'), w: e.getBoundingClientRect().width / document.querySelector('#canvas').getBoundingClientRect().width } : null; })()")
            check("... and in his corner frame", ly and ly["boxed"] and 0.25 < ly["w"] < 0.35, ly)
            await pg.screenshot(path=f"{OUT}/s3-result.png")
        # a new take over 4.5.. (inside the Me stretch), footage only: his old picture there goes with his old words
        await pg.evaluate("seek(4.5, true)"); await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(1600); await pg.keyboard.press(" ")
        s2 = await settle(); await pg.wait_for_timeout(400); s2 = await st()
        print("  ", s2["b"], s2["v"])
        me = [x for x in s2["b"] if not x["box"]]
        check("re-recording part of it trims his picture to the words that are left", len(me) >= 1 and abs(me[0]["end"] - 4.5) < 0.05 and not any(x["at"] < 6.05 and x["end"] > 4.55 and x["at"] >= 4.5 and x["end"] <= 6.1 and not x["box"] for x in s2["b"][1:2]), s2["b"])
        check("no camera file kept for a take that never showed him", len({x["file"] for x in s2["b"]}) == 1)
        # undo twice: back to nothing
        await pg.evaluate("undo()"); await pg.wait_for_timeout(600); await pg.evaluate("undo()"); await pg.wait_for_timeout(700)
        s3 = await st()
        check("each take is one undo step", len(s3["b"]) == 0 and len(s3["v"]) == 0, s3)
        await pg.evaluate("redo()"); await pg.wait_for_timeout(700)
        # the export accepts it
        req = urllib.request.Request(f"{B}/api/projects/{NAME}/preview", method="POST", data=b"{}", headers={"Content-Type": "application/json"})
        job = json.load(urllib.request.urlopen(req)); jid = job.get("id")
        for _ in range(120):
            j = json.load(urllib.request.urlopen(f"{B}/api/jobs/{jid}"))
            if j.get("status") in ("done", "error", "cancelled"): break
            await asyncio.sleep(1)
        check("a preview render with him in it finishes", j.get("status") == "done", j)
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(400)
        check("closing the strip lets the camera go", not (await st())["cam"])
        check("no script errors", not errs, errs[:5])
        print(f"\n{ok} ok, {fail} failed")
        await br.close()
asyncio.run(main())
