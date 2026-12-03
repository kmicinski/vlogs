"""Takes that start at / run past the end of the vlog (headless Chromium, fake camera + microphone)."""
import asyncio, json, sys
from playwright.async_api import async_playwright
OUT = sys.argv[1]; B = "http://127.0.0.1:8799"
ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1
    print(("ok   " if cond else "FAIL ") + name, ("-> " + str(extra)) if not cond else "")
ST = """() => ({ tl: P.timeline.map(s => ({id: s.id, kind: s.kind, take: s.take || '', src: s.clip || '', mute: !!s.mute, in: s.in || 0, dur: s.placed ? +s.placed.duration.toFixed(2) : null, start: s.placed ? +s.placed.start.toFixed(2) : null})),
  b: (P.videos || []).map(b => ({id: b.id, at: +b.at.toFixed(2), end: +b.end.toFixed(2), take: b.take})),
  v: (P.voiceovers || []).map(v => ({id: v.id, at: +v.at.toFixed(2), dur: +v.duration.toFixed(2), file: v.file})), total: +P.layout.total.toFixed(2), T: +T.toFixed(2),
  state: NR.state, scene: NR.scene, cam: !!NR.cam, saving: NR.saving, sub: document.querySelector('#voSub').textContent, last: document.querySelector('#voLast').textContent,
  camShown: !document.querySelector('#voCam').classList.contains('hidden'), corner: document.querySelector('#voCam').classList.contains('corner'),
  scenes: [...document.querySelectorAll('#voScenes button')].map(b => (b.classList.contains('on') ? '*' : '') + (b.disabled ? '-' : '')).join('|') })"""
async def page(pw, name, cam=None):
    br = await pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
    ctx = await br.new_context(viewport={"width": 1500, "height": 950}, permissions=["camera", "microphone"])
    await ctx.add_init_script("try { localStorage.setItem('kv.narrCount', '0'); %s } catch (e) {}" % ("localStorage.setItem('kv.narrCam', '1');" if cam else "localStorage.removeItem('kv.narrCam');"))
    pg = await ctx.new_page()
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
    pg.on("console", lambda m: errs.append("console: " + m.text[:300]) if m.type == "error" and "Failed to load resource" not in m.text else None)
    await pg.goto(f"{B}/?project={name}")
    await pg.wait_for_function(f"typeof P !== 'undefined' && P && P.name === '{name}' && TL.blocks.length > 0", timeout=20000)
    await pg.wait_for_timeout(800)
    return br, pg, errs
async def settle(pg):
    for _ in range(80):
        s = await pg.evaluate(ST)
        if s["state"] == "idle" and not s["saving"]: break
        await pg.wait_for_timeout(250)
    await pg.wait_for_timeout(400)
    return await pg.evaluate(ST)
async def main():
    async with async_playwright() as pw:
        # ---------------- A: a new vlog (cards only, 3.7 s): talk to the camera for longer than the vlog
        br, pg, errs = await page(pw, "t8")
        await pg.keyboard.press("n"); await pg.wait_for_timeout(1200)
        s = await pg.evaluate(ST)
        check("A no clips yet: the recorder opens with the playhead at the end", abs(s["T"] - 3.7) < 0.01 and "end of the vlog" in s["sub"], s)
        check("A at the end without a camera: black, and it says how to show yourself", s["camShown"] and not s["cam"] and "voice only" in s["sub"], s)
        await pg.keyboard.press("2"); await pg.wait_for_timeout(1500)
        s = await pg.evaluate(ST)
        check("A 2 turns the camera on: the picture is him, full frame", s["cam"] and s["camShown"] and not s["corner"] and "picture is you" in s["sub"] and s["scenes"] == "-|*|-", s)
        await pg.screenshot(path=f"{OUT}/tail-a0.png")
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(6500)
        s = await pg.evaluate(ST)
        check("A the take is still running after 6.5 s (the vlog was 3.7 s)", s["state"] == "rec" and "past the end" in s["sub"], s)
        await pg.screenshot(path=f"{OUT}/tail-a1.png")
        await pg.keyboard.press(" ")
        s = await settle(pg); print("  ", {k: s[k] for k in ("tl", "v", "b", "total", "T", "last")})
        tl = s["tl"]
        check("A it became one clip of him on the main track, with its sound, no narration layer", len(tl) == 3 and tl[2]["kind"] == "clip" and "-cam" in tl[2]["src"] and not tl[2]["mute"] and tl[2]["take"] and not s["v"] and not s["b"], s)
        check("A the vlog is as much longer as he talked (~6.5 s)", len(tl) == 3 and abs(tl[2]["dur"] - 6.5) < 0.6 and abs(s["total"] - 3.7 - tl[2]["dur"]) < 0.02 and abs(tl[2]["start"] - 3.7) < 0.01, s)
        check("A the playhead waits at the new end, the strip says what happened", abs(s["T"] - s["total"]) < 0.05 and "longer" in s["last"], s)
        check("A the clip's picture is ready to play", await pg.evaluate("(() => { const s = P.timeline[2]; return !!(s && (s.proxy_url || s.src_url)); })()"))
        # a second take right away
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000); await pg.wait_for_timeout(3000); await pg.keyboard.press(" ")
        s2 = await settle(pg); tl = s2["tl"]
        check("A the next take goes after it", len(tl) == 4 and abs(tl[3]["start"] - s["total"]) < 0.02 and abs(tl[3]["dur"] - 3.0) < 0.6, s2)
        # redo it, shorter
        await pg.keyboard.press("Shift+N"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        s = await pg.evaluate(ST)
        check("A redo: records from the same end, nothing plays", "past the end" in s["sub"], s)
        await pg.wait_for_timeout(1500); await pg.keyboard.press(" ")
        s3 = await settle(pg); tl = s3["tl"]
        check("A redo replaced the last take (same place, shorter)", len(tl) == 4 and abs(tl[3]["start"] - s2["tl"][3]["start"]) < 0.02 and abs(tl[3]["dur"] - 1.5) < 0.6 and tl[3]["src"] != s2["tl"][3]["src"], s3)
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(300)
        await pg.evaluate("undo()"); await pg.wait_for_timeout(1200)
        s4 = await pg.evaluate(ST)
        check("A one undo brings the redone take back", len(s4["tl"]) == 4 and s4["tl"][3]["src"] == s2["tl"][3]["src"], s4)
        check("A no script errors", not errs, errs)
        await br.close()
        # ---------------- B: narrating footage and talking on past its end, camera on (t3 is 68 s)
        br, pg, errs = await page(pw, "t3", cam=True)
        await pg.evaluate("seek(66.0, true)"); await pg.keyboard.press("n"); await pg.wait_for_timeout(2500)
        s = await pg.evaluate(ST)
        check("B inside the vlog: footage, camera ready but not shown", s["cam"] and not s["camShown"] and s["scene"] == "footage", s)
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(1000)
        s = await pg.evaluate(ST); check("B before the end the footage plays", not s["camShown"] and s["T"] > 66.5, s)
        await pg.wait_for_timeout(4500)
        s = await pg.evaluate(ST); check("B past the end he is the picture and the take goes on", s["state"] == "rec" and s["camShown"] and "past the end" in s["sub"], s)
        await pg.keyboard.press(" ")
        s = await settle(pg); print("  ", {k: s[k] for k in ("tl", "v", "b", "total", "T", "last")}); tl = s["tl"]
        check("B his voice is one narration piece over all of it", len(s["v"]) == 1 and abs(s["v"][0]["at"] - 66) < 0.01 and abs(s["v"][0]["dur"] - 5.5) < 0.6, s)
        check("B the main track goes on with his camera, silent, from the old end", len(tl) == 5 and tl[4]["kind"] == "clip" and tl[4]["mute"] and abs(tl[4]["start"] - 68) < 0.01 and abs(tl[4]["in"] - 2.0) < 0.4 and abs(s["total"] - (66 + s["v"][0]["dur"])) < 0.15, s)
        check("B no pictures over the video (he stayed on Footage)", not s["b"], s)
        # redo: crosses the same old end
        await pg.keyboard.press("Shift+N"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(3500)
        s = await pg.evaluate(ST); check("B redo: past the old end it is the camera again", s["state"] == "rec" and s["camShown"], s)
        await pg.keyboard.press(" ")
        s = await settle(pg); tl = s["tl"]
        check("B redo replaced narration and tail", len(s["v"]) == 1 and len(tl) == 5 and abs(tl[4]["start"] - 68) < 0.01 and abs(s["v"][0]["dur"] - 3.5) < 0.6, s)
        # a marked stretch still stops at its end
        await pg.evaluate("MK.in = 60; MK.out = 62; renderTimeline && renderTimeline()"); await pg.wait_for_timeout(300)
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(3200)
        s = await settle(pg)
        check("B a take over a marked part still stops by itself", s["state"] == "idle" and any(abs(v["at"] - 60) < 0.01 and abs(v["dur"] - 2.0) < 0.1 for v in s["v"]), s)
        check("B no script errors", not errs, errs)
        await br.close()
        # ---------------- C: the same without a camera: voice on black
        import subprocess
        subprocess.run(["bash", sys.argv[2]], check=True)
        br, pg, errs = await page(pw, "t3")
        await pg.wait_for_timeout(2500)
        await pg.evaluate("seek(66.5, true)"); await pg.keyboard.press("n"); await pg.wait_for_timeout(1200)
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(4500); await pg.keyboard.press(" ")
        s = await settle(pg); print("  ", {k: s[k] for k in ("tl", "v", "b", "total")}); tl = s["tl"]
        check("C no camera: the narration runs on over a black card", len(s["v"]) == 1 and len(tl) == 5 and tl[4]["kind"] == "title" and abs(tl[4]["start"] - 68) < 0.01 and abs(tl[4]["dur"] - 3.0) < 0.6 and abs(s["total"] - (66.5 + s["v"][0]["dur"])) < 0.05, s)
        check("C no script errors", not errs, errs)
        await br.close()
    print(f"\n{ok} ok, {fail} failed")
asyncio.run(main())
