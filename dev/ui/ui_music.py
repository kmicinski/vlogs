import sys, json, urllib.request
from playwright.sync_api import sync_playwright
ok = 0; bad = 0
def check(name, cond, extra=''):
    global ok, bad
    print(('ok   ' if cond else 'FAIL ') + name, extra)
    if cond: ok += 1
    else: bad += 1
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={'width': 1440, 'height': 850})
    errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto('http://127.0.0.1:8799/?project=t1'); pg.wait_for_timeout(1500)
    check('toolbar has no Music button', pg.locator('[data-act=musicMenu]').count() == 0)
    n0 = pg.evaluate("(P.stings||[]).length")
    # select the first clip, open + Add
    cid = pg.evaluate("P.timeline.find(s => s.kind === 'clip').id")
    pg.evaluate(f"select('{cid}')")
    pg.click('#addBtn'); pg.wait_for_timeout(200)
    item = pg.get_by_text('Continue the intro song here')
    check('+ Add lists "Continue the intro song here"', item.count() == 1 and item.is_visible())
    check('+ Add lists "Other music here…"', pg.get_by_text('Other music here…').count() == 1)
    pg.screenshot(path=sys.argv[1] + '/add_music.png')
    item.click(); pg.wait_for_timeout(1500)
    n1 = pg.evaluate("(P.stings||[]).length")
    check('the intro song was added over the selected clip', n1 == n0 + 1, f'{n0} -> {n1}')
    m = pg.evaluate("(P.stings||[]).slice(-1)[0]")
    print('   cue:', json.dumps(m))
    pg.evaluate("undo()"); pg.wait_for_timeout(800)
    check('undo removes it', pg.evaluate("(P.stings||[]).length") == n0)
    # nothing selected, playhead at the very end: the item says to select a clip
    pg.evaluate("select(null); seek(total(), true)"); pg.wait_for_timeout(200)
    pg.click('#addBtn'); pg.wait_for_timeout(200)
    pg.screenshot(path=sys.argv[1] + '/add_music_end.png')
    pg.keyboard.press('Escape')
    check('no page errors', not errs, str(errs))
    b.close()
print(f'{ok} passed, {bad} failed'); sys.exit(1 if bad else 0)
