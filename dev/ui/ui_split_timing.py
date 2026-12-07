"""ui_split_timing.py BASE_URL PROJECT [T] — how long a split takes as the page sees it. Opens the editor in headless
Chromium, puts the playhead at T seconds, presses the toolbar's split, and reports: the time until the timeline shows one
more block, main-thread stalls (long tasks), and every request the page made in the 4 s after the click with its size and
duration. Run against a throwaway server on a shadow copy of a vlog, never the live app."""
import sys, time, json
from playwright.sync_api import sync_playwright
base, project = sys.argv[1], sys.argv[2]; T = float(sys.argv[3]) if len(sys.argv) > 3 else 300.0
with sync_playwright() as pw:
    b = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
    page = b.new_page(viewport={"width": 1600, "height": 900})
    errs = []; page.on("pageerror", lambda e: errs.append(str(e)[:200]))
    reqs = {}
    def on_req(r): reqs[r] = {"url": r.url, "t0": time.time()}
    def on_done(r):
        d = reqs.get(r)
        if d is None: return
        d["t1"] = time.time()
        try: d["bytes"] = int(r.response().headers.get("content-length") or 0) if r.response() else 0
        except Exception: d["bytes"] = -1
    page.on("request", on_req); page.on("requestfinished", on_done); page.on("requestfailed", on_done)
    page.goto(f"{base}/?project={project}"); page.wait_for_selector(".block", timeout=60000); page.wait_for_timeout(2500)
    page.evaluate("""() => { window.__long = []; new PerformanceObserver(l => l.getEntries().forEach(e => window.__long.push([Math.round(e.startTime), Math.round(e.duration)]))).observe({type: 'longtask', buffered: true}); }""")
    n0 = page.evaluate("() => document.querySelectorAll('#track .block, .track .block, .block').length")
    page.evaluate(f"() => seek({T}, true)"); page.wait_for_timeout(800)
    reqs.clear(); page.evaluate("() => { window.__long = []; window.__t0 = performance.now(); }")
    t_click = time.time()
    page.evaluate("() => { const b = document.querySelector('[data-act=split]'); if (!b) throw new Error('no split button'); b.click(); }")
    # until the timeline shows one more block
    page.wait_for_function(f"() => document.querySelectorAll('#track .block, .track .block, .block').length > {n0}", timeout=30000)
    t_blocks = time.time() - t_click
    page.wait_for_timeout(4000)
    long = page.evaluate("() => window.__long")
    print(f"blocks before {n0}; timeline shows the split after {t_blocks*1000:.0f} ms; page errors: {errs[:3]}")
    print("long tasks (start ms, length ms) in the 4 s after the click:", [l for l in long if l[1] >= 50][:20])
    rows = sorted(((d.get("t1", time.time()) - d["t0"], d.get("bytes", 0), d["url"].replace(base, "")) for d in reqs.values()), key=lambda r: -r[0])
    print(f"{len(rows)} requests in the 4 s after the click; total bytes {sum(max(0, r[1]) for r in rows)/1e6:.1f} MB; slowest / biggest:")
    for dt, nb, u in rows[:12]: print(f"  {dt*1000:7.0f} ms {nb/1e6:7.2f} MB  {u[:150]}")
    kinds = {}
    for dt, nb, u in rows: k = u.split("?")[0].split("/")[-1]; kinds.setdefault(k, [0, 0.0, 0]); kinds[k][0] += 1; kinds[k][1] += dt; kinds[k][2] += max(0, nb)
    print("by kind (count, total s, MB):", {k: (v[0], round(v[1], 2), round(v[2]/1e6, 1)) for k, v in sorted(kinds.items(), key=lambda kv: -kv[1][1])})
    b.close()
