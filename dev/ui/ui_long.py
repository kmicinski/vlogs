import asyncio, sys
from playwright.async_api import async_playwright
B = "http://127.0.0.1:8799"; NAME = "t8"; SECS = 100
async def main():
    async with async_playwright() as pw:
        br = await pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream", "--autoplay-policy=no-user-gesture-required"])
        ctx = await br.new_context(viewport={"width": 1500, "height": 950}, permissions=["camera", "microphone"])
        await ctx.add_init_script("try { localStorage.setItem('kv.narrCount', '0'); localStorage.setItem('kv.narrCam', '1'); } catch (e) {}")
        pg = await ctx.new_page(); errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)[:300]))
        await pg.goto(f"{B}/?project={NAME}")
        await pg.wait_for_function(f"typeof P !== 'undefined' && P && P.name === '{NAME}' && TL.blocks.length > 0", timeout=20000)
        await pg.keyboard.press("r"); await pg.wait_for_timeout(2500)
        await pg.keyboard.press("r"); await pg.wait_for_function("isRecording()", timeout=8000)
        await pg.wait_for_timeout(SECS * 1000)
        print("make: still recording at", SECS, "s:", await pg.evaluate("isRecording()"), await pg.evaluate("document.querySelector('#recStatus').textContent"))
        await pg.keyboard.press("r")
        await pg.wait_for_function("document.querySelectorAll('#recList .mk-row').length === 1", timeout=30000)
        print("make:", await pg.evaluate("P.timeline.map(s => [s.id, s.kind, s.placed && +s.placed.duration.toFixed(1)])"))
        await pg.keyboard.press("Escape"); await pg.wait_for_timeout(800)
        await pg.keyboard.press("End"); await pg.evaluate("seek(total(), true)")
        await pg.keyboard.press("n"); await pg.wait_for_timeout(2500)
        await pg.keyboard.press("n"); await pg.wait_for_function("NR.state === 'rec'", timeout=8000)
        await pg.wait_for_timeout(SECS * 1000)
        print("voice: still recording at", SECS, "s:", await pg.evaluate("NR.state"), await pg.evaluate("document.querySelector('#voClock').textContent"))
        await pg.keyboard.press(" ")
        for _ in range(120):
            if await pg.evaluate("NR.state === 'idle' && !NR.saving"): break
            await pg.wait_for_timeout(250)
        await pg.wait_for_timeout(500)
        print("voice:", await pg.evaluate("P.timeline.map(s => [s.id, s.kind, s.placed && +s.placed.duration.toFixed(1), !!s.mute])"), await pg.evaluate("[P.layout.total, (P.voiceovers||[]).length, document.querySelector('#voLast').textContent]"))
        print("errors:", errs)
        await br.close()
asyncio.run(main())
