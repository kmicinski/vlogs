"""A clip's unlinked sound follows its pictures (dev/sound_follow_check.py): the camera take's sound under the camera's
picture after pairing. The clip under it is split, slowed, deleted, trimmed, moved, sped up, and a card is put in between;
after each edit `edits.follow_content` must leave every piece of sound on the frames it was recorded with. Synthetic clip
in a scratch folder of its own."""
import os, sys, shutil, subprocess, pathlib, tempfile
from copy import deepcopy
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
W = pathlib.Path(tempfile.mkdtemp(prefix="kv-sound-"))
assert "Vlogs" not in str(W) and str(W).startswith(tempfile.gettempdir()), W
os.environ["KRISVIDEOS_CONFIG_DIR"] = str(W / "cfg")
from krisvideos import edits, media, render
from krisvideos.project import Project

def layers(p):
    return [(round(v.at, 3), round(v.src_in, 3), (round(v.src_out, 3) if v.src_out is not None else None), round(v.speed, 4)) for v in sorted(p.voiceovers, key=lambda v: v.at)]
def edit(p, fn, label):
    before = deepcopy(p); fn(p); edits.follow_content(before, p); got = layers(p); print(f"{label}: {got}"); return got
def placed(p, sid):
    return next(q for q in render.compute_layout(p).placed if q.seg.id == sid)
def close(got, want):
    assert len(got) == len(want), (got, want)
    for g, w in zip(got, want):
        assert all(abs(a - b) < 0.002 for a, b in zip(g, w)), (got, want)
try:
    clip = W / "cam.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-f", "lavfi", "-i", "sine=frequency=440",
                    "-t", "60", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(clip)], check=True)
    p = Project.new(W / "vlog", title="sound"); p.ensure_dirs()
    rel = media.import_file(p, clip)
    s = p.add_clip(rel, in_=0.0, out=60.0)
    v = edits.detach_audio(p, s.id)
    close(layers(p), [(0, 0, 60, 1)])
    # split under it: still one piece
    close(edit(p, lambda p: edits.split_segment(p, placed(p, s.id), 20.0), "split at 20"), [(0, 0, 60, 1)])
    close(edit(p, lambda p: edits.split_segment(p, placed(p, p.timeline[1].id), 20.0), "split at 40"), [(0, 0, 60, 1)])
    a, b, c = [x.id for x in p.timeline]
    # the middle piece slowed to half speed: three pieces, the middle one at half speed, the last one back in step
    def slow(p): next(x for x in p.timeline if x.id == b).speed = 0.5
    close(edit(p, slow, "middle at 0.5×"), [(0, 0, 20, 1), (20, 20, 40, 0.5), (60, 40, 60, 1)])
    # ... and back to 1×: three pieces that play on from each other (pieces are never merged across layers)
    def normal(p): next(x for x in p.timeline if x.id == b).speed = 1.0
    close(edit(p, normal, "middle back to 1×"), [(0, 0, 20, 1), (20, 20, 40, 1), (40, 40, 60, 1)])
    # (the rest of the checks start from one layer again)
    p.voiceovers[:] = [p.voiceovers[0]]; p.voiceovers[0].src_out = 60.0
    # the middle piece deleted: its sound goes with it
    def delete(p): p.timeline[:] = [x for x in p.timeline if x.id != b]
    close(edit(p, delete, "middle deleted"), [(0, 0, 20, 1), (20, 40, 60, 1)])
    # the last piece trimmed at its head
    def trim(p): next(x for x in p.timeline if x.id == c).in_ = 45.0
    close(edit(p, trim, "last trimmed to 45"), [(0, 0, 20, 1), (20, 45, 60, 1)])
    # the last piece moved to the front: its sound moves with it
    def move(p): p.timeline[:] = [next(x for x in p.timeline if x.id == c), next(x for x in p.timeline if x.id == a)]
    close(edit(p, move, "last moved first"), [(0, 45, 60, 1), (15, 0, 20, 1)])
    # the (now second) piece at 2×: its sound at 2× too
    def fast(p): next(x for x in p.timeline if x.id == a).speed = 2.0
    close(edit(p, fast, "second at 2×"), [(0, 45, 60, 1), (15, 0, 20, 2)])
    # a card between them: the sound after it moves along
    close(edit(p, lambda p: p.add_title("x", duration=3.0, at=1), "card in between"), [(0, 45, 60, 1), (18, 0, 20, 2)])
    # a layer with no out point (to the file's end) still follows: the clip under it sped up
    p2 = Project.new(W / "vlog2", title="sound2"); p2.ensure_dirs(); rel2 = media.import_file(p2, clip)
    s2 = p2.add_clip(rel2, in_=10.0, out=None); v2 = edits.detach_audio(p2, s2.id); v2.src_out = None
    def fast2(p): p.timeline[0].speed = 2.0
    close(edit(p2, fast2, "open-ended layer, clip at 2×"), [(0, 10, 60, 2)])
    # narration keeps the old behaviour: its start follows the frame it was on, nothing else
    from krisvideos.project import Voiceover
    p2.voiceovers.append(Voiceover(file=rel2, at=10.0, kind="voice", id="v9"))
    def trimhead(p): p.timeline[0].in_ = 20.0
    got = edit(p2, trimhead, "narration over a clip trimmed at the head")
    assert (5.0, 0.0, None, 1.0) in got, got    # 10 s at 2× = 5 s of picture gone before it
    print("SOUND FOLLOW OK")
finally:
    assert str(W).startswith(tempfile.gettempdir()) and "kv-sound-" in str(W); shutil.rmtree(W, ignore_errors=True)
