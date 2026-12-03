"""ui_check.py TREE PORT OUT.json — serve TREE on PORT from the sandbox (KRISVIDEOS_CONFIG_DIR), drive the page in
headless Chromium (select, mark, play, open each sheet) and write what a script can see: script errors, every
global function (a hash of its source), the type of every top-level name. Run by dev/check.sh with the Playwright venv."""
import hashlib, json, os, re, subprocess, sys, time, pathlib, urllib.request
tree, port, out = pathlib.Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
env = dict(os.environ, PYTHONPATH=str(tree / "src"))
box = pathlib.Path(os.environ["KRISVIDEOS_CONFIG_DIR"]) / "vlogs"
project = os.environ.get("KV_CHECK_PROJECT") or max((d.name for d in box.iterdir() if (d / "project.yaml").exists()), key=lambda n: (box / n / "project.yaml").stat().st_size)
srv = subprocess.Popen([os.environ.get("KV_PY", sys.executable), "-c",
                        f"from krisvideos.cli import main; main(['serve', '--port', '{port}'])"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
try:
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/settings", timeout=1); break
        except Exception:
            time.sleep(0.3)
    else:
        raise SystemExit("server did not start: " + srv.stderr.read().decode()[-2000:])
    web = tree / "src/krisvideos/web"
    scripts = re.findall(r'<script src="/static/([\w.]+)"', (web / "index.html").read_text())
    names = sorted({m for f in scripts for m in re.findall(r"(?m)^(?:const|let|var) ([A-Za-z_$][\w$]*)", (web / f).read_text())})
    from playwright.sync_api import sync_playwright
    res = {"errors": [], "scripts": scripts}
    with sync_playwright() as pw:
        b = pw.chromium.launch(args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        page = b.new_page(viewport={"width": 1500, "height": 900})
        page.on("pageerror", lambda e: res["errors"].append("pageerror: " + str(e)[:300]))
        page.on("console", lambda m: res["errors"].append("console: " + m.text[:300]) if m.type == "error" else None)
        page.goto(f"http://127.0.0.1:{port}/?project={project}"); page.wait_for_selector(".block", timeout=30000); page.wait_for_timeout(1500)
        res["functions"] = page.evaluate("""() => Object.fromEntries(Object.getOwnPropertyNames(window).filter(k => typeof window[k] === 'function' && !/\\[native code\\]/.test(String(window[k]))).sort().map(k => [k, String(window[k])]))""")
        res["functions"] = {k: hashlib.sha1(v.encode()).hexdigest()[:12] for k, v in res["functions"].items()}
        res["state"] = page.evaluate("(names) => Object.fromEntries(names.map(n => { try { return [n, typeof eval(n)]; } catch (e) { return [n, 'ERR ' + e.message]; } }))", names)
        def snap(tag):
            res[tag] = page.evaluate("""() => ({blocks: document.querySelectorAll('.block').length, nodes: document.querySelectorAll('*').length,
                sheets: [...document.querySelectorAll('.sheet, .modal, dialog, #narr, #picker')].filter(e => e.offsetParent !== null).map(e => e.id || e.className),
                inspector: (document.querySelector('#inspector') || {innerText: ''}).innerText.replace(/\\s+/g, ' ').slice(0, 400)})""")
        snap("loaded")
        page.locator(".block").nth(3).click(); page.wait_for_timeout(300); snap("selected")
        page.keyboard.press("ArrowRight"); page.keyboard.press("i"); page.keyboard.press("ArrowRight"); page.keyboard.press("o"); page.wait_for_timeout(200); snap("marked")
        page.keyboard.press("Space"); page.wait_for_timeout(1200); page.keyboard.press("Space"); page.wait_for_timeout(200)
        res["played"] = page.evaluate("() => typeof T === 'number' && T > 0")
        for fn in ("openSettings", "openRecorder", "openNarrate", "openTrimmer"):
            ok = page.evaluate(f"async () => {{ if (typeof {fn} !== 'function') return 'missing'; try {{ await {fn}(); return 'ok'; }} catch (e) {{ return 'threw ' + e.message; }} }}")
            page.wait_for_timeout(700); snap(f"after {fn}"); res[f"call {fn}"] = ok
            page.keyboard.press("Escape"); page.wait_for_timeout(300); page.keyboard.press("Escape"); page.wait_for_timeout(300)
        page.screenshot(path=out.replace(".json", ".png"))
        res["errors"] = sorted(e for e in res["errors"] if "Failed to load resource" not in e)   # media behind the sandbox's links 404
        b.close()
    json.dump(res, open(out, "w"), indent=1, sort_keys=True)
    print("script errors:", len(res["errors"]), "| functions:", len(res["functions"]), "| top-level names:", len(res["state"]))
    for e in res["errors"][:8]:
        print("  ", e)
finally:
    srv.terminate()
