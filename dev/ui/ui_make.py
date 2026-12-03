"""Make clips mode (headless Chromium, fake camera + microphone)."""
import asyncio, sys
from playwright.async_api import async_playwright
OUT = sys.argv[1]; B = "http://127.0.0.1:8799"; NAME = "t8"
ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1
    print(("ok   " if cond else "FAIL ") + name, ("-> " + str(extra)) if not cond else "")
ST = """() => ({ making: document.body.classList.contains('making'), box: !!document.querySelector('#recBox'), sheet: !document.querySelector('#sheet').classList.contains('hidden'),
  mode: [...document.querySelectorAll('#modeSw button')].filter(b => b.classList.contains('on')).map(b => b.dataset.mode).join(),
  rec: isRecording(), stream: !!REC.stream, rows: [...document.querySelectorAll('#recList .mk-row')].map(r => r.textContent.replace(/\\s+/g, ' ').trim()),
  sum: (document.querySelector('#recSum') || {}).textContent || '', status: (document.querySelector('#recStatus') || {}).textContent || '',
  tl: P.timeline.map(s => ({id: s.id, kind: s.kind, src: s.clip || '', mk: (s.markers || []).length, dur: s.placed ? +s.placed.duration.toFixed(2) : null, start: s.placed ? +s.placed.start.toFixed(2) : null})), total: +P.layout.total.toFixed(2),
  pv: document.querySelector('#recPreview') ? document.querySelector('#recPreview').videoWidth : 0, play: document.querySelector('#recPlay') ? !document.querySelector('#recPlay').classList.contains('hidden') : false })"""
async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
        ctx = await br.new_context(viewport={"width": 1500, "height": 950}, permissions=["camera", "microphone"])
        pg = await ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
        await pg.goto(f"{B}/?project={NAME}")
        await pg.wait_for_function(f"typeof P !== 'undefined' && P && P.name === '{NAME}' && TL.blocks.length > 0", timeout=20000)
        await pg.wait_for_timeout(800)
        st = lambda: pg.evaluate(ST)
        s = await st()
        check("the header has the switch, on Mix; the toolbar has no Camera button", s["mode"] == "mix" and not s["making"] and await pg.evaluate("!document.querySelector('[data-act=record]')"), s)
        await pg.click("#modeSw [data-mode=make]"); await pg.wait_for_timeout(2500)
        s = await st()
        check("Make clips: a page with the live camera, nothing made yet", s["making"] and s["box"] and s["mode"] == "make" and s["stream"] and s["pv"] > 0 and not s["rows"] and await pg.evaluate("document.querySelector('#recList').textContent.includes('Nothing yet')"), s)
        await pg.screenshot(path=f"{OUT}/make-0.png")
        check("the editor's header actions are off while making clips", await pg.evaluate("getComputedStyle(document.querySelector('#addBtn')).pointerEvents") == "none")
        box = await pg.evaluate("(() => { const r = document.querySelector('#recPreview').getBoundingClientRect(); return [r.width, r.height, innerHeight]; })()")
        check("the camera is large on the page", box[1] > 0.4 * box[2], box)
        # a clip longer than the vlog (3.7 s), with a marker
        await pg.keyboard.press("r"); await pg.wait_for_function("isRecording()", timeout=8000)
        await pg.wait_for_timeout(4000); await pg.keyboard.press(" "); await pg.wait_for_timeout(4000)
        s = await st(); check("R records; Space leaves a marker and does not stop it (8 s in)", s["rec"] and await pg.evaluate("document.querySelector('#recMarks').textContent") == "◆ 1", s)
        await pg.screenshot(path=f"{OUT}/make-1.png")
        await pg.keyboard.press("r")
        await pg.wait_for_function("document.querySelectorAll('#recList .mk-row').length === 1", timeout=20000); await pg.wait_for_timeout(600)
        s = await st(); print("  ", s["rows"], s["sum"], s["tl"][-1])
        check("R again ends it: the clip is listed and sits at the end of the vlog", len(s["tl"]) == 3 and s["tl"][2]["kind"] == "clip" and abs(s["tl"][2]["start"] - 3.7) < 0.01 and abs(s["tl"][2]["dur"] - 8) < 0.8 and s["tl"][2]["mk"] == 1 and "Clip 1" in s["rows"][0] and "◆ 1" in s["rows"][0], s)
        check("still on the page with the camera live, ready for the next", s["making"] and s["stream"] and not s["rec"], s)
        await pg.keyboard.press("r"); await pg.wait_for_function("isRecording()", timeout=8000); await pg.wait_for_timeout(3000); await pg.click("#recGo")
        await pg.wait_for_function("document.querySelectorAll('#recList .mk-row').length === 2", timeout=20000); await pg.wait_for_timeout(600)
        s2 = await st()
        check("the next clip goes after it", len(s2["tl"]) == 4 and abs(s2["tl"][3]["start"] - s["total"]) < 0.02 and "2 clips" in s2["sum"], s2)
        # play one back, esc returns to the camera
        await pg.click("#recList .mk-row >> nth=0"); await pg.wait_for_timeout(1200)
        check("click a clip: it plays where the camera was", (await st())["play"] and await pg.evaluate("document.querySelector('#recPlay video').src.length > 0"))
        await pg.screenshot(path=f"{OUT}/make-2.png")
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(300)
        s = await st(); check("esc: back to the camera, still making clips", not s["play"] and s["making"], s)
        # take one off, undo
        await pg.click("#recList .mk-row >> nth=1 >> [data-del]"); await pg.wait_for_timeout(1000)
        s = await st(); check("✕ takes a clip off the vlog", len(s["rows"]) == 1 and len(s["tl"]) == 3, s)
        await pg.keyboard.press("Control+z"); await pg.wait_for_timeout(1200)
        s = await st(); check("undo brings it back", len(s["rows"]) == 2 and len(s["tl"]) == 4, s)
        # to Mix
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(600)
        s = await st()
        check("esc: Mix — the editor, the camera is off, the clips are on the timeline", not s["making"] and not s["box"] and not s["sheet"] and s["mode"] == "mix" and not s["stream"] and await pg.evaluate("TL.blocks.length") == 4, s)
        await pg.screenshot(path=f"{OUT}/make-3.png")
        # R from the editor, then Voiceover from the page
        await pg.keyboard.press("r"); await pg.wait_for_timeout(2000)
        s = await st(); check("R in the editor opens Make clips", s["making"] and len(s["rows"]) == 2, s)
        await pg.click("#narrateBtn"); await pg.wait_for_timeout(1500)
        s = await st(); check("Voiceover from there: back in the editor with the voice strip", not s["making"] and await pg.evaluate("NR.open"), s)
        # Mix clicked in the middle of a clip: the clip is kept, then the editor
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(500)
        await pg.keyboard.press("r"); await pg.wait_for_timeout(2000)
        await pg.keyboard.press("r"); await pg.wait_for_function("isRecording()", timeout=8000); await pg.wait_for_timeout(2500)
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(300)
        check("esc does not end a clip that is recording", (await st())["rec"])
        await pg.click("#modeSw [data-mode=mix]")
        await pg.wait_for_function("!document.querySelector('#recBox')", timeout=20000); await pg.wait_for_timeout(600)
        s = await st(); check("Mix mid-clip: the clip is kept and the editor opens", not s["making"] and len(s["tl"]) == 5 and not s["stream"] and abs(s["tl"][4]["dur"] - 2.8) < 0.8, s)
        check("no script errors", not errs, errs)
        await br.close()
    print(f"\n{ok} ok, {fail} failed")
asyncio.run(main())
