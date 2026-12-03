"""The second video track in the editor (headless Chromium, VP9 clips so the player shows pictures)."""
import asyncio, json, sys
from playwright.async_api import async_playwright
OUT = sys.argv[1]; NAME = sys.argv[2] if len(sys.argv) > 2 else "t3"
ok = fail = 0
def check(name, cond, extra=""):
    global ok, fail
    if cond: ok += 1
    else: fail += 1
    print(("ok   " if cond else "FAIL ") + name, ("-> " + str(extra)) if not cond else "")
ST = """() => ({ tl: P.timeline.map(s => [s.id, +s.placed.start.toFixed(2), +s.placed.end.toFixed(2)]),
  b: (P.videos || []).map(b => [b.id, +b.at.toFixed(2), +b.end.toFixed(2), +b.in.toFixed(2), +b.out.toFixed(2)]),
  total: +total().toFixed(2), T: +T.toFixed(2), sels: [...SELS], selB, sel })"""
LYR = """() => { const els = [document.querySelector('#vL0'), document.querySelector('#vL1')].filter(e => !e.classList.contains('hidden'));
  return els.length ? { n: els.length, t: +els[0].currentTime.toFixed(2), src: els[0].dataset.url, rs: els[0].readyState, muted: els[0].muted, op: els[0].style.opacity } : null; }"""
async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.launch()
        pg = await br.new_page(viewport={"width": 1500, "height": 950})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
        pg.on("console", lambda m: errs.append("console: " + m.text[:200]) if m.type == "error" and "favicon" not in m.text else None)
        await pg.goto(f"http://127.0.0.1:8799/?project={NAME}")
        await pg.wait_for_function(f"typeof P !== 'undefined' && P && P.name === '{NAME}' && TL.blocks.length > 0", timeout=20000)
        await pg.wait_for_timeout(1200)
        st = lambda: pg.evaluate(ST)
        toast = lambda: pg.evaluate("document.querySelector('#toast').textContent")
        s0 = await st()
        check("page loads without script errors", not errs, errs)
        check("V2 lane with its hint", await pg.evaluate("!!document.querySelector('#v2Lane .hint') && document.querySelector('#v2Lane .tlbl').textContent === 'V2'"))
        check("pictures lane is V3 now", await pg.evaluate("document.querySelector('#imgLane .tlbl').textContent === 'V3'"))
        check("All tracks is on by default", await pg.evaluate("document.querySelector('#linkedBtn').textContent.includes('All tracks') && document.querySelector('#linkedBtn').classList.contains('on')"))
        # ---- B with the playhead inside the selection: told what to do, nothing changes
        await pg.click("#track .block[data-id=s2]")
        await pg.keyboard.press("b"); await pg.wait_for_timeout(300)
        check("B inside the selection explains instead of guessing", "playhead where they should start" in await toast() and len((await st())["b"]) == 0, await toast())
        # ---- click the ruler over the take, B: s2 leaves the main track, plays over 4.0..14.0
        await pg.evaluate("seek(4.0, true)")
        check("selection survives moving the playhead", (await st())["sels"] == ["s2"])
        await pg.keyboard.press("b"); await pg.wait_for_timeout(900)
        s1 = await st()
        check("B lifts the clip to V2 at the playhead", len(s1["b"]) == 1 and s1["b"][0][1:] == [4.0, 14.0, 5.0, 15.0] and [x[0] for x in s1["tl"]] == ["s1", "s3", "s4"], s1)
        check("the vlog got shorter by the clip", abs(s1["total"] - (s0["total"] - 10)) < 0.05, (s0["total"], s1["total"]))
        check("the new layer is selected, its inspector is open", s1["selB"] == s1["b"][0][0] and await pg.evaluate("!!document.querySelector('#bVol') && !document.querySelector('#inspector').classList.contains('hidden')"))
        check("a block on the V2 lane", await pg.evaluate("document.querySelectorAll('#v2Lane .bblk').length") == 1)
        # ---- the player: inside the layer its video shows at the right time; outside it is hidden
        await pg.evaluate("seek(8.0, true)"); await pg.wait_for_timeout(1500)
        ly = await pg.evaluate(LYR)
        check("player shows the layer at in + (T - at)", ly and abs(ly["t"] - 9.0) < 0.15 and "broll" in ly["src"] and ly["rs"] >= 2, ly)
        await pg.evaluate("seek(20.0, true)"); await pg.wait_for_timeout(400)
        check("player hides it outside its stretch", await pg.evaluate(LYR) is None)
        await pg.evaluate("seek(6.0, true); play()"); await pg.wait_for_timeout(2000)
        ly = await pg.evaluate(LYR); T = (await st())["T"]
        await pg.evaluate("stop()")
        check("it plays along (in step with the playhead, silent)", ly and abs(ly["t"] - (5 + T - 4)) < 0.6 and ly["muted"], (ly, T))
        await pg.screenshot(path=f"{OUT}/1-lifted.png")
        # ---- drag the block later; trim its end
        bid = s1["b"][0][0]
        box = await pg.evaluate(f"(() => {{ const r = document.querySelector('#v2Lane .bblk[data-id={bid}]').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
        await pg.mouse.move(box[0] + box[2] / 2, box[1] + box[3] / 2); await pg.mouse.down(); await pg.mouse.move(box[0] + box[2] / 2 + 60, box[1] + box[3] / 2, steps=6); await pg.mouse.up(); await pg.wait_for_timeout(700)
        s2 = await st()
        check("dragging the block moves it in time", s2["b"][0][1] > 4.5 and abs((s2["b"][0][2] - s2["b"][0][1]) - 10) < 0.05, s2["b"])
        box = await pg.evaluate(f"(() => {{ const r = document.querySelector('#v2Lane .bblk[data-id={bid}]').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; }})()")
        await pg.mouse.move(box[0] + box[2] - 3, box[1] + box[3] / 2); await pg.mouse.down(); await pg.mouse.move(box[0] + box[2] - 43, box[1] + box[3] / 2, steps=6); await pg.mouse.up(); await pg.wait_for_timeout(700)
        s3 = await st()
        check("dragging its end trims it", s3["b"][0][4] < 14.9 and abs(s3["b"][0][1] - s2["b"][0][1]) < 0.01 and s3["b"][0][3] == 5.0, s3["b"])
        await pg.evaluate("undo()"); await pg.wait_for_timeout(500); await pg.evaluate("undo()"); await pg.wait_for_timeout(600)
        check("undo x2 puts it back at 4..14", (await st())["b"][0][1:] == [4.0, 14.0, 5.0, 15.0], (await st())["b"])
        # ---- S: everything under the playhead splits (the take and the video over it)
        await pg.evaluate("select(null); seek(7.0, true)"); await pg.keyboard.press("s"); await pg.wait_for_timeout(700)
        s4 = await st()
        check("S splits the clip and the video over it", len(s4["tl"]) == 4 and [b[1:3] for b in s4["b"]] == [[4.0, 7.0], [7.0, 14.0]] and "Split 2 tracks" in await toast(), (s4, await toast()))
        await pg.evaluate("seek(9.0, true)"); await pg.keyboard.press("s"); await pg.wait_for_timeout(700)
        s5 = await st()
        mid = [x[0] for x in s5["tl"] if x[1] == 7.0][0]
        # ---- delete the middle piece of the take: the video over it goes too, the rest closes up
        await pg.click(f"#track .block[data-id={mid}]"); await pg.keyboard.press("Backspace"); await pg.wait_for_timeout(800)
        s6 = await st()
        check("deleting a piece takes what is over it and closes every track up", abs(s6["total"] - (s5["total"] - 2)) < 0.05 and [b[1:] for b in s6["b"]] == [[4.0, 7.0, 5.0, 8.0], [7.0, 12.0, 10.0, 15.0]], (s6, await toast()))
        check("the toast says what else went", "what was over it" in await toast(), await toast())
        await pg.evaluate("undo()"); await pg.wait_for_timeout(600)
        check("undo brings the piece and the video back", len((await st())["b"]) == 3 and abs((await st())["total"] - s5["total"]) < 0.05)
        # ---- one track at a time
        await pg.click("#linkedBtn"); await pg.wait_for_timeout(200)
        check("the switch says One track", await pg.evaluate("document.querySelector('#linkedBtn').textContent.includes('One track')"))
        await pg.evaluate("select(null); seek(12.0, true)"); await pg.keyboard.press("s"); await pg.wait_for_timeout(700)
        s7 = await st()
        check("with it off S splits only the clip", len(s7["tl"]) == len(s5["tl"]) + 1 and len(s7["b"]) == 3, s7)
        await pg.evaluate("undo()"); await pg.wait_for_timeout(500); await pg.click("#linkedBtn"); await pg.wait_for_timeout(200)
        # ---- inspector: its own sound, dissolve; B puts it into the main track
        b_last = (await st())["b"][-1][0]
        await pg.evaluate(f"selectB('{b_last}')"); await pg.wait_for_timeout(300)
        await pg.evaluate("(() => { const x = document.querySelector('#bVol'); x.value = 0.5; x.dispatchEvent(new Event('change')); })()"); await pg.wait_for_timeout(600)
        await pg.select_option("#bFade", "0.5"); await pg.wait_for_timeout(600)
        vb = await pg.evaluate(f"(() => {{ const b = bOf('{b_last}'); return [b.volume, b.fade]; }})()")
        check("inspector sets its sound and a dissolve", vb == [0.5, 0.5], vb)
        check("the block shows it has sound", await pg.evaluate(f"document.querySelector('#v2Lane .bblk[data-id={b_last}] .meta').textContent.includes('♪')"))
        n_tl = len((await st())["tl"]); tot = (await st())["total"]
        await pg.keyboard.press("b"); await pg.wait_for_timeout(900)
        s8 = await st()
        check("B on a V2 video puts it into the main track", len(s8["b"]) == 2 and s8["total"] > tot + 4 and s8["sel"] and not s8["selB"], s8)
        await pg.evaluate("undo()"); await pg.wait_for_timeout(600)
        # ---- drag a clip from the main track up onto V2
        src = await pg.evaluate("(() => { const r = document.querySelector('#track .block[data-id=s3]').getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; })()")
        dst = await pg.evaluate("(() => { const r = document.querySelector('#v2Lane').getBoundingClientRect(); const x = document.querySelector('#tlInner').getBoundingClientRect().left + tToX(17.0); return [x, r.top + r.height / 2]; })()")
        await pg.screenshot(path=f"{OUT}/1b-before-drag.png"); print("   heights:", await pg.evaluate("[...document.querySelectorAll('#app > *, main > *, main > section > *')].map(e => [e.id || e.tagName, Math.round(e.getBoundingClientRect().top), Math.round(e.getBoundingClientRect().height)])"))
        nb = len((await st())["b"])
        await pg.evaluate("""window.LOG = []; for (const ev of ['dragstart','dragenter','dragover','dragleave','drop','dragend','pointerdown','pointerup','pointercancel']) document.addEventListener(ev, e => { const t = e.target; const k = ev + ':' + (t.id || t.className || t.tagName); if (LOG[LOG.length-1] !== k) LOG.push(k); }, true);""")
        print("   drag from", src, "to", dst, await pg.evaluate("[TL.dragging, innerWidth, innerHeight, document.querySelector('#tl').scrollLeft, document.querySelector('#tl').getBoundingClientRect().toJSON(), document.querySelector('#inspector').className]"))
        await pg.mouse.move(*src); await pg.mouse.down(); await pg.mouse.move(src[0] + 5, src[1] - 5, steps=2); await pg.mouse.move(*dst, steps=8); await pg.wait_for_timeout(300); await pg.mouse.up(); await pg.wait_for_timeout(1200)
        s9 = await st()
        print("   events:", await pg.evaluate("LOG"))
        got = [b for b in s9["b"] if abs(b[1] - 17.0) < 0.6]
        check("dragging a clip up onto V2 puts it over the video there", len(s9["b"]) == nb + 1 and bool(got) and "s3" not in [x[0] for x in s9["tl"]], s9)
        await pg.screenshot(path=f"{OUT}/2-dragged.png")
        # ---- two layers back to back cut cleanly in the player (second element takes over)
        await pg.evaluate("seek(6.9, true)"); await pg.wait_for_timeout(700); a = await pg.evaluate(LYR)
        await pg.evaluate("seek(7.1, true)"); await pg.wait_for_timeout(700); b = await pg.evaluate(LYR)
        check("back-to-back pieces: one picture each side of the cut", a and b and a["n"] == 1 and b["n"] == 1 and abs(a["t"] - 7.9) < 0.2 and abs(b["t"] - 8.1) < 0.2, (a, b))
        check("no script errors during the session", not errs, errs[:6])
        print(f"\n{ok} ok, {fail} failed")
        await br.close()
asyncio.run(main())
