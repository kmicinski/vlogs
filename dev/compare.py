"""compare.py BASE_OUT NEW_OUT — what differs between two runs of golden.py / ui_check.py (run by dev/check.sh)."""
import difflib, itertools, json, pathlib, re, sys
a, b = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
SKIP = {"routes.txt", "ui.json", "ui.png", "index.html"}     # compared below / expected to change with the page
names = sorted({f.name for d in (a, b) for f in d.iterdir()} - SKIP)
diff = [n for n in names if not ((a / n).exists() and (b / n).exists() and (a / n).read_text() == (b / n).read_text())]
print(f"\n== answers: {len(names) - len(diff)} of {len(names)} identical")
for n in diff[:12]:
    x, y = ((d / n).read_text().splitlines() if (d / n).exists() else [] for d in (a, b))
    lines = [l for l in difflib.unified_diff(x, y, "base/" + n, "new/" + n, lineterm="", n=0)]
    print("\n".join(l[:200] for l in lines[:14]) + (f"\n   … {len(lines) - 14} more lines" if len(lines) > 14 else ""))
if len(diff) > 12:
    print("also differ:", ", ".join(diff[12:]))


def routes(f):
    return [(frozenset(re.findall(r"'(\w+)'", m.group(1))), m.group(2)) for m in (re.match(r"\[(.*?)\] (.*)", l.strip()) for l in open(f)) if m]


def overlap(p, q):      # could one request match both paths? then their order matters
    for x, y in zip(p.strip("/").split("/"), q.strip("/").split("/")):
        if ":path" in x or ":path" in y:
            return True
        if not (x == y or x.startswith("{") or y.startswith("{")):
            return False
    return p.count("/") == q.count("/")


ra, rb = routes(a / "routes.txt"), routes(b / "routes.txt")
gone, added = [r for r in ra if r not in rb], [r for r in rb if r not in ra]
swapped = [(p1, p2) for (m1, p1), (m2, p2) in itertools.combinations([r for r in ra if r in rb], 2)
           if (m1 & m2 or not m1 or not m2) and p1 != p2 and overlap(p1, p2) and rb.index((m1, p1)) > rb.index((m2, p2))]
print(f"\n== routes: {len(ra)} → {len(rb)}" + "".join(f"\n  - {sorted(m)} {p}" for m, p in gone) + "".join(f"\n  + {sorted(m)} {p}" for m, p in added)
      + "".join(f"\n  ORDER CHANGED (the first used to win): {p1}  vs  {p2}" for p1, p2 in swapped))

if (a / "ui.json").exists() and (b / "ui.json").exists():
    ua, ub = json.load(open(a / "ui.json")), json.load(open(b / "ui.json"))
    fa, fb = ua["functions"], ub["functions"]
    changed = sorted(k for k in fa.keys() & fb.keys() if fa[k] != fb[k])
    print(f"\n== page: {len(fb)} global functions; changed: {changed or 'none'}; removed: {sorted(fa.keys() - fb.keys()) or 'none'}; "
          f"added: {sorted(fb.keys() - fa.keys()) or 'none'}")
    st = sorted(k for k in ua["state"].keys() | ub["state"].keys() if ua["state"].get(k) != ub["state"].get(k))
    print(f"   top-level names that differ: {st or 'none'}; sheets opened: " + ", ".join(f"{k[5:]}={v}" for k, v in ub.items() if k.startswith("call ")))
    print(f"   script errors: base {len(ua['errors'])}, new {len(ub['errors'])}" + "".join("\n     " + e for e in ub["errors"][:8]))
same = not diff and not gone and not added and not swapped
print("\nIDENTICAL" if same else "\nDIFFERENT (see above)")
sys.exit(0 if same else 1)
