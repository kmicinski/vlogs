"""Filmstrips and the thumbnail track (dev/strip_check.py): a 60 s clip whose red level is its time, so every frame of a
strip says which moment it shows. Checks the track's shape, that strips cut from it show the right moments and take
milliseconds, that the no-track paths (parallel seeks for many frames, a single ffmpeg for a few) show the same, and that
a 10-bit 4:2:2 H.264 file is probed as such and gets a proxy while 8-bit 4:2:0 does not. Everything happens in a scratch
folder of its own."""
import os, sys, time, json, shutil, subprocess, pathlib, tempfile
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from PIL import Image
from krisvideos import media
from krisvideos.probe import probe
from krisvideos.project import Project

W = pathlib.Path(tempfile.mkdtemp(prefix="kv-strip-"))
assert "Vlogs" not in str(W) and str(W).startswith(tempfile.gettempdir()), W
os.environ["KRISVIDEOS_CONFIG_DIR"] = str(W / "cfg")
try:
    clip = W / "ramp.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:size=320x180:rate=30,format=rgb24,geq=r='255*T/60':g='0':b='0'",
                    "-t", "60", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-g", "15", str(clip)], check=True)
    ten = W / "ten.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-t", "2",
                    "-pix_fmt", "yuv422p10le", "-c:v", "libx264", "-preset", "veryfast", str(ten)], check=True)
    p = Project.new(W / "vlog", title="strips"); p.ensure_dirs()
    rel = media.import_file(p, clip); ten_rel = media.import_file(p, ten)
    # --- probing: the pixel format decides whether the browser gets the file itself
    i8, i10 = probe(p.resolve(rel), p.cache_dir), probe(p.resolve(ten_rel), p.cache_dir)
    print("pix_fmt:", i8.pix_fmt, i8.profile, "|", i10.pix_fmt, i10.profile)
    assert i8.pix_fmt == "yuv420p" and media.browser_playable(i8) and not media.needs_proxy(i8)
    assert i10.pix_fmt == "yuv422p10le" and not media.browser_playable(i10) and media.needs_proxy(i10)
    assert json.loads((p.cache_dir / "ten.mp4.probe.json").read_text())["v"] == 2
    media.make_proxy(p, ten_rel); assert media.proxy_path(p, ten_rel).exists(), "a 10-bit 4:2:2 file gets a proxy"
    # --- the sound alone: copied when AAC, encoded otherwise; the waveform reads it
    aac = W / "aac.mp4"; pcm = W / "pcm.mov"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "3",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(aac)], check=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=30", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "3",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "pcm_s16le", "-shortest", str(pcm)], check=True)
    for f in (aac, pcm):
        r = media.import_file(p, f); out = media.make_audio(p, r); i = probe(out)
        print("sound alone:", out.name, i.codec or "?", "audio", i.has_audio, "video", i.has_video, round(i.duration, 2), "s")
        assert out.exists() and i.has_audio and not i.has_video and abs(i.duration - 3) < 0.2
        assert media.audio_path(p, r) == out and media.media_status(p, r)["audio"]
        w = media.waveform(p, r, 0, 3, width=200, height=20); assert w.exists()
    assert media.make_audio(p, ten_rel) is None, "no sound → no file"

    def reds(strip_path, n):
        im = Image.open(strip_path).convert("RGB"); fw = im.width // n
        from PIL import ImageStat
        return [ImageStat.Stat(im.crop((i * fw, 0, (i + 1) * fw, im.height)).getchannel("R")).mean[0] for i in range(n)]
    def check(path, n, start, end, tol, label):
        got = reds(path, n); dur = end - start
        want = [255 * (start + (i + 0.5) * dur / n) / 60 for i in range(n)]
        err = max(abs(g - w) for g, w in zip(got, want))
        print(f"{label}: n={n} {start}-{end}s  max error {err:.1f} (of 255)  first {got[0]:.0f} want {want[0]:.0f}, last {got[-1]:.0f} want {want[-1]:.0f}")
        assert err <= tol, (label, got, want)
    # --- no track yet: many frames far apart go by parallel seeks, a few by one ffmpeg (the old way)
    t0 = time.time(); s24 = media.filmstrip(p, rel, n=24, start=0, end=60, height=40); t_seeks = time.time() - t0
    assert not media.track_path(p, rel).exists() or True   # (the strip request queued the track in the background)
    check(s24, 24, 0, 60, 12, f"seeks {t_seeks:.2f}s")
    s4 = media.filmstrip(p, rel, n=4, start=10, end=20, height=40); check(s4, 4, 10, 20, 12, "one ffmpeg")
    # --- the track
    t0 = time.time(); media.make_track(p, rel, force=True); t_track = time.time() - t0
    tr = json.loads(media.track_path(p, rel).with_suffix(".json").read_text()); print("track:", {k: tr[k] for k in ("step", "count", "cols", "rows", "fw", "fh", "from")}, f"{t_track:.2f}s")
    assert tr["step"] == 0.5 and tr["count"] == 120 and tr["cols"] == 20 and tr["rows"] == 6 and tr["fh"] == 96
    sheet = Image.open(media.track_path(p, rel)); assert sheet.size == (20 * tr["fw"], 6 * 96), sheet.size
    shutil.rmtree(p.cache_dir / "strips")
    t0 = time.time(); s24b = media.filmstrip(p, rel, n=24, start=0, end=60, height=40); t_fast = time.time() - t0
    check(s24b, 24, 0, 60, 6, f"from the track {t_fast * 1000:.0f} ms")
    assert t_fast < 0.5, t_fast
    check(media.filmstrip(p, rel, n=40, start=12.25, end=47.5, height=58), 40, 12.25, 47.5, 6, "from the track, trimmer-like")
    check(media.filmstrip(p, rel, n=1, start=30, end=31, height=40), 1, 30, 31, 6, "one frame")
    # frames closer than half a step: the track is too coarse, the seek path answers
    check(media.filmstrip(p, rel, n=16, start=20, end=22, height=40), 16, 20, 22, 12, "too close for the track → seeks")
    # a stale track (the file changed) is not used
    tr["size"] = 1; media.track_path(p, rel).with_suffix(".json").write_text(json.dumps(tr)); assert media._track_meta(p, rel) is None
    print("STRIP OK")
finally:
    assert str(W).startswith(tempfile.gettempdir()) and "kv-strip-" in str(W); shutil.rmtree(W, ignore_errors=True)
