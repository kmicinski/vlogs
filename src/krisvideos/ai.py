"""Local footage analysis, free, on the server's GPU: who is in frame, how much moves, what is said.

Per clip, cached as `cache/<name>.ai.json` (keyed by the file's size + mtime and `VERSION`):
  samples     ~one per second: [t, people, person_area, person_conf, luma, sharpness, motion]
              (YOLO `yolo11s` person boxes on the decoded frame; the frames are the source's keyframes,
              about one a second on an iPhone, else a 1 fps decode)
  transcript  Whisper large-v3-turbo segments with word times
The raw signals are stored; the judgments (`empty_spans`, `keep_ranges`, `activity`) are computed from
them on demand, so thresholds can change without re-running the models.

"Empty" = nobody in frame and nothing said for at least `min_gap` seconds (config `ai_min_gap`):
the stretches the auto-cut removes. Someone talking behind the camera keeps a shot.

Models are optional (`uv sync --extra ai`, `scripts/get-ai-models.sh`); `available()` says whether they
are there. One analysis runs at a time (`analyze_async`, a single worker) so the GPU is never shared
between two of them; the models stay loaded once used.
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import Config
from .probe import probe

VERSION = 1
STEP = 1.0                 # seconds between samples
MAX_SAMPLES = 3000         # a longer clip samples sparser
KEYFRAME_GAP_MAX = 2.5     # keyframes further apart than this: decode at 1 fps instead
SAMPLE_LONG = 640          # px, the long side of the analyzed frame
PERSON_CONF = 0.40         # a person box this confident...
PERSON_AREA = 0.004        # ...and at least this much of the frame (0.4 %: a person across the room)
SPEECH_PAD = 0.75          # s: a sample this close to a spoken word counts as "something said"
EDGE_PAD = 0.5             # s: kept on either side of the action when an empty stretch is cut
SAMPLE_FIELDS = ("t", "people", "area", "conf", "luma", "sharp", "motion")

_lock = threading.Lock()
_models: dict = {}
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai")
STATUS: dict[str, dict] = {}      # "<project folder>|<src>" -> {state: queued|running|done|error, ...}
AFTER: list = []                  # callbacks(project_folder: Path, src_rel: str, analysis: dict) once one is done


# ------------------------------------------------------------------ setup
def models_dir(cfg: Config | None = None) -> Path:
    return Path((cfg or Config.load()).ai_models_dir).expanduser()


def available(cfg: Config | None = None) -> dict:
    """What the analysis can use here: {ok, why, whisper, yolo, gpu}."""
    d = models_dir(cfg)
    out = {"ok": False, "why": "", "yolo": (d / "yolo11s.pt").exists(),
           "whisper": (d / "whisper-large-v3-turbo" / "model.bin").exists(), "gpu": False}
    try:
        import ultralytics  # noqa: F401
        import faster_whisper  # noqa: F401
        import torch
        out["gpu"] = bool(torch.cuda.is_available())
    except ImportError:
        out["why"] = "the AI packages are not installed (uv sync --extra ai)"
        return out
    if not out["yolo"] or not out["whisper"]:
        out["why"] = f"models missing in {d} (scripts/get-ai-models.sh)"
        return out
    out["ok"] = True
    return out


def _yolo(cfg: Config):
    with _lock:
        if "yolo" not in _models:
            from ultralytics import YOLO
            _models["yolo"] = YOLO(str(models_dir(cfg) / "yolo11s.pt"))
        return _models["yolo"]


def _cuda12_libs() -> None:
    """CTranslate2 (Whisper) is built for CUDA 12, PyTorch here brings CUDA 13: load the CUDA 12 cuBLAS and
    cuDNN from the nvidia-*-cu12 wheels by path, globally, before CTranslate2 asks for them by name."""
    import ctypes
    import site
    for sp in site.getsitepackages():
        for sub, names in (("cublas", ("libcublasLt.so.12", "libcublas.so.12")),
                           ("cudnn", ("libcudnn.so.9", "libcudnn_ops.so.9", "libcudnn_cnn.so.9"))):
            for n in names:
                f = Path(sp) / "nvidia" / sub / "lib" / n
                if f.exists():
                    try:
                        ctypes.CDLL(str(f), mode=ctypes.RTLD_GLOBAL)
                    except OSError:
                        pass


def _whisper(cfg: Config):
    with _lock:
        if "whisper" not in _models:
            _cuda12_libs()
            from faster_whisper import WhisperModel
            import torch
            gpu = torch.cuda.is_available()
            _models["whisper"] = WhisperModel(str(models_dir(cfg) / "whisper-large-v3-turbo"),
                                              device="cuda" if gpu else "cpu",
                                              compute_type="int8_float16" if gpu else "int8")
        return _models["whisper"]


# ------------------------------------------------------------------ cache
def analysis_path(cache_dir: Path, src: Path) -> Path:
    return cache_dir / f"{src.name}.ai.json"


def _key(src: Path) -> dict:
    st = src.stat()
    return {"version": VERSION, "size": st.st_size, "mtime": int(st.st_mtime)}


def load(cache_dir: Path, src: Path) -> dict | None:
    """The cached analysis of a file, or None when there is none for this version of it."""
    f = analysis_path(cache_dir, src)
    try:
        a = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    try:
        if any(a.get(k) != v for k, v in _key(src).items()):
            return None
    except OSError:
        return None
    return a


def status_key(folder: Path, src_rel: str) -> str:
    return f"{Path(folder).resolve()}|{src_rel}"


# ------------------------------------------------------------------ analysis
def analyze(folder: Path, src_rel: str, cache_dir: Path | None = None, cfg: Config | None = None,
            force: bool = False, progress=None) -> dict:
    """Analyze one clip (or return the cached result). `progress(text)` hears what it is doing."""
    cfg = cfg or Config.load()
    folder = Path(folder)
    src = Path(src_rel) if Path(src_rel).is_absolute() else folder / src_rel
    cache_dir = cache_dir or folder / "cache"
    if not force:
        a = load(cache_dir, src)
        if a is not None:
            return a
    av = available(cfg)
    if not av["ok"]:
        raise RuntimeError(av["why"])
    info = probe(src, cache_dir)
    t0 = time.time()
    if progress:
        progress("looking for people")
    samples = _sample_and_detect(src, info, cfg) if info.has_video else []
    t1 = time.time()
    if progress:
        progress("listening")
    transcript = _transcribe(src, cfg) if info.has_audio else []
    t2 = time.time()
    a = _key(src) | {
        "src": src_rel, "duration": info.duration, "has_video": info.has_video, "has_audio": info.has_audio,
        "fields": list(SAMPLE_FIELDS), "samples": samples, "transcript": transcript,
        "timing": {"frames": round(t1 - t0, 2), "speech": round(t2 - t1, 2)},
    }
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = analysis_path(cache_dir, src).with_suffix(".tmp")
    tmp.write_text(json.dumps(a, separators=(",", ":")))
    tmp.replace(analysis_path(cache_dir, src))
    return a


def analyze_async(folder: Path, src_rel: str, cfg: Config | None = None, force: bool = False) -> None:
    """Queue a clip for analysis on the single AI worker; AFTER callbacks run when it is done."""
    cfg = cfg or Config.load()
    if not cfg.ai_enabled or not available(cfg)["ok"]:
        return
    key = status_key(folder, src_rel)
    if STATUS.get(key, {}).get("state") in ("queued", "running"):
        return
    STATUS[key] = {"state": "queued", "since": time.time()}

    def work():
        st = STATUS[key] = {"state": "running", "since": time.time(), "step": ""}
        try:
            a = analyze(folder, src_rel, cfg=cfg, force=force, progress=lambda s: st.update(step=s))
            STATUS[key] = {"state": "done", "since": time.time()}
            for cb in list(AFTER):
                try:
                    cb(Path(folder), src_rel, a)
                except Exception:
                    traceback.print_exc()
        except Exception as e:
            STATUS[key] = {"state": "error", "since": time.time(), "error": str(e)[-300:]}
            traceback.print_exc()
    _pool.submit(work)


def _frame_size(info) -> tuple[int, int]:
    w, h = max(2, info.width), max(2, info.height)
    k = SAMPLE_LONG / max(w, h)
    return max(2, int(round(w * k / 2)) * 2), max(2, int(round(h * k / 2)) * 2)


def _decode(src: Path, info, keyframes: bool, step: float):
    """Yield (t, bgr frame) about every `step` seconds: the keyframes, thinned, or a decode at 1/step fps."""
    import numpy as np
    W, H = _frame_size(info)
    if keyframes:
        sel = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{step * 0.9:.3f})',"
        pre = ["-skip_frame", "nokey"]
    else:
        sel, pre = f"fps=1/{step:.3f}:round=down,", []
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", *pre, "-i", str(src), "-an",
           "-vf", f"{sel}scale={W}:{H},showinfo", "-fps_mode", "passthrough",
           "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    times: list[float] = []

    def read_err():
        assert proc.stderr
        for line in proc.stderr:
            s = line.decode("utf-8", "replace")
            if "Parsed_showinfo" in s and "pts_time:" in s:
                try:
                    times.append(float(s.split("pts_time:")[1].split()[0]))
                except (ValueError, IndexError):
                    pass
    th = threading.Thread(target=read_err, daemon=True)
    th.start()
    n, size = 0, W * H * 3
    assert proc.stdout
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        # showinfo logs a frame just before ffmpeg writes it, so its time is (almost always) there already
        for _ in range(200):
            if len(times) > n or proc.poll() is not None:
                break
            time.sleep(0.002)
        t = times[n] if len(times) > n else n * step
        yield t, frame
        n += 1
    proc.wait()
    th.join(timeout=5)


def _sample_and_detect(src: Path, info, cfg: Config) -> list[list]:
    import cv2
    import numpy as np
    step = max(STEP, info.duration / MAX_SAMPLES) if info.duration else STEP
    yolo = _yolo(cfg)

    def run(keyframes: bool) -> list[list]:
        rows, batch, prev = [], [], None
        for t, frame in _decode(src, info, keyframes, step):
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            small = cv2.resize(gray, (160, max(2, int(160 * gray.shape[0] / gray.shape[1]))))
            luma = float(gray.mean()) / 255
            sharp = float(cv2.Laplacian(small, cv2.CV_64F).var())
            motion = float(np.abs(small.astype(np.int16) - prev).mean()) / 255 if prev is not None else 0.0
            prev = small.astype(np.int16)
            rows.append([round(t, 3), 0, 0.0, 0.0, round(luma, 3), round(sharp, 1), round(motion, 4)])
            batch.append(frame)
            if len(batch) == 32:
                _people(yolo, batch, rows[-len(batch):])
                batch = []
        if batch:
            _people(yolo, batch, rows[-len(batch):])
        return rows

    rows = run(keyframes=True)
    gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    sparse = not rows or (info.duration > 4 * KEYFRAME_GAP_MAX and
                          (len(rows) < info.duration / (KEYFRAME_GAP_MAX * 1.5) or
                           (gaps and sorted(gaps)[len(gaps) // 2] > KEYFRAME_GAP_MAX)))
    if sparse:        # a screen recording or a proxy: keyframes seconds apart; decode at 1/step fps instead
        rows = run(keyframes=False)
    return rows


def _people(yolo, frames, rows) -> None:
    res = yolo.predict(frames, classes=[0], conf=0.25, imgsz=SAMPLE_LONG, verbose=False)
    for r, row in zip(res, rows):
        b = r.boxes
        if b is None or len(b) == 0:
            continue
        conf = b.conf.tolist()
        wh = b.xywhn[:, 2:4].tolist()
        good = [(c, w * h) for c, (w, h) in zip(conf, wh) if c >= PERSON_CONF and w * h >= PERSON_AREA]
        row[1] = len(good)
        row[2] = round(max((a for _, a in good), default=max(w * h for w, h in wh)), 4)
        row[3] = round(max(conf), 3)


def _transcribe(src: Path, cfg: Config) -> list[dict]:
    import numpy as np
    model = _whisper(cfg)
    # our ffmpeg decodes the sound (16 kHz mono float), not Whisper's PyAV loader: any file ffmpeg reads works
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
                        "-ar", "16000", "-f", "f32le", "pipe:1"], capture_output=True)
    audio = np.frombuffer(r.stdout, np.float32)
    if audio.size < 16000 // 2:
        return []
    segs, _info = model.transcribe(audio, language=cfg.ai_language or None, word_timestamps=True,
                                   vad_filter=True, condition_on_previous_text=False, beam_size=5)
    out = []
    for s in segs:
        if s.no_speech_prob > 0.6 and s.avg_logprob < -0.8:
            continue          # Whisper "hearing" words in noise
        words = [[round(float(w.start), 2), round(float(w.end), 2), w.word.strip()] for w in (s.words or []) if w.word.strip()]
        out.append({"start": round(float(s.start), 2), "end": round(float(s.end), 2), "text": s.text.strip(), "words": words})
    return out


# ------------------------------------------------------------------ judgments
def rows(a: dict) -> list[dict]:
    f = a.get("fields") or SAMPLE_FIELDS
    return [dict(zip(f, r)) for r in a.get("samples") or []]


def speech_spans(a: dict, join: float = 1.5) -> list[tuple[float, float]]:
    spans: list[list[float]] = []
    for s in a.get("transcript") or []:
        for w0, w1, _ in s.get("words") or [[s["start"], s["end"], ""]]:
            if spans and w0 - spans[-1][1] <= join:
                spans[-1][1] = max(spans[-1][1], w1)
            else:
                spans.append([w0, w1])
    return [(x, y) for x, y in spans]


def _near_speech(t: float, spans, pad: float = SPEECH_PAD) -> bool:
    return any(a - pad <= t <= b + pad for a, b in spans)


def empty_spans(a: dict, min_gap: float = 3.0) -> list[tuple[float, float]]:
    """Source-clip stretches with nobody in frame and nothing said, at least `min_gap` long, trimmed by
    EDGE_PAD where they meet the action (a clip's own start and end are not padded)."""
    dur = float(a.get("duration") or 0)
    rs = rows(a)
    if not rs or not dur:
        return []
    sp = speech_spans(a)
    alive = [r["people"] > 0 or _near_speech(r["t"], sp) for r in rs]
    out: list[tuple[float, float]] = []
    i = 0
    while i < len(rs):
        if alive[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(rs) and not alive[j + 1]:
            j += 1
        # the stretch runs from midway after the last live sample to midway before the next live one
        x0 = 0.0 if i == 0 else (rs[i - 1]["t"] + rs[i]["t"]) / 2
        x1 = dur if j == len(rs) - 1 else (rs[j]["t"] + rs[j + 1]["t"]) / 2
        if i > 0:
            x0 += EDGE_PAD
        if j < len(rs) - 1:
            x1 -= EDGE_PAD
        if x1 - x0 >= min_gap:
            out.append((round(x0, 3), round(x1, 3)))
        i = j + 1
    return out


def keep_ranges(a: dict, a_in: float, a_out: float, min_gap: float = 3.0, min_piece: float = 0.75) -> list[tuple[float, float]]:
    """The parts of [a_in, a_out] (source seconds) left once the empty stretches are cut; [] = all empty."""
    pieces = [(a_in, a_out)]
    for e0, e1 in empty_spans(a, min_gap):
        nxt = []
        for p0, p1 in pieces:
            if e1 <= p0 or e0 >= p1:
                nxt.append((p0, p1))
                continue
            if e0 > p0:
                nxt.append((p0, e0))
            if e1 < p1:
                nxt.append((e1, p1))
        pieces = nxt
    return [(round(x, 3), round(y, 3)) for x, y in pieces if y - x >= min_piece]


def summary(a: dict, min_gap: float = 3.0) -> dict:
    """A clip at a glance, for the GUI and the edit planner."""
    dur = float(a.get("duration") or 0)
    rs = rows(a)
    sp = speech_spans(a)
    empty = empty_spans(a, min_gap)
    return {
        "duration": round(dur, 2),
        "people": round(sum(1 for r in rs if r["people"] > 0) / len(rs), 3) if rs else 0.0,
        "speech": round(sum(b - x for x, b in sp) / dur, 3) if dur else 0.0,
        "empty": [list(e) for e in empty],
        "empty_total": round(sum(b - x for x, b in empty), 2),
        "words": sum(len(s.get("words") or []) for s in a.get("transcript") or []),
    }


def activity(a: dict, window: float = 5.0) -> list[dict]:
    """The clip in `window`-second rows: people, motion, what was said. The edit planner's footage log."""
    dur = float(a.get("duration") or 0)
    rs = rows(a)
    tr = a.get("transcript") or []
    out = []
    t = 0.0
    while t < dur - 1e-6:
        t1 = min(dur, t + window)
        win = [r for r in rs if t <= r["t"] < t1]
        said = " ".join(w[2] for s in tr for w in s.get("words") or [] if t <= w[0] < t1)
        out.append({
            "t0": round(t, 1), "t1": round(t1, 1),
            "people": max((r["people"] for r in win), default=0),
            "motion": round(sum(r["motion"] for r in win) / len(win), 3) if win else 0.0,
            "dark": bool(win) and sum(r["luma"] for r in win) / len(win) < 0.06,
            "said": said,
        })
        t = t1
    return out


# ------------------------------------------------------------------ the auto-cut
def autocut_segment(p, seg, a: dict, min_gap: float = 3.0) -> dict | None:
    """Cut the empty stretches out of one clip segment: it becomes the pieces in between (each keeps the
    segment's settings; markers stay on the piece they fall in), or goes altogether when nobody is ever in
    frame. Segments with an inset or timed overlays are left alone. Returns a report, or None if nothing
    changed."""
    import copy
    if seg.kind != "clip" or seg.pip or seg.overlays:
        return None
    dur = float(a.get("duration") or 0)
    s_in = seg.in_ or 0.0
    s_out = min(seg.out, dur) if seg.out is not None else dur
    if s_out - s_in <= 0:
        return None
    keeps = keep_ranges(a, s_in, s_out, min_gap)
    if keeps == [(round(s_in, 3), round(s_out, 3))] or (len(keeps) == 1 and abs(keeps[0][0] - s_in) < 0.05
                                                         and abs(keeps[0][1] - s_out) < 0.05):
        return None
    at = p.index_of(seg.id)
    p.timeline.pop(at)
    pieces = []
    for n, (k0, k1) in enumerate(keeps):
        s = copy.deepcopy(seg)
        s.in_, s.out = k0, (None if seg.out is None and abs(k1 - dur) < 0.05 else k1)
        s.markers = [m for m in seg.markers if k0 - 1e-3 <= m <= k1 + 1e-3]
        if n:
            s.transition, s.transition_duration = None, None
        s.id = seg.id if n == 0 else p.next_id()
        p.timeline.insert(at + n, s)
        pieces.append(s.id)
    kept = sum(k1 - k0 for k0, k1 in keeps)
    return {"src": seg.src, "seg": seg.id, "pieces": pieces, "removed": round((s_out - s_in) - kept, 2),
            "gone": not keeps}


def pending(p) -> list[str]:
    return list(((p.extra.get("ai") or {}).get("pending")) or [])


def set_pending(p, ids) -> None:
    d = dict(p.extra.get("ai") or {})
    if ids:
        d["pending"] = sorted(set(ids))
    else:
        d.pop("pending", None)
    if d:
        p.extra["ai"] = d
    else:
        p.extra.pop("ai", None)


def log_event(p, ev: dict) -> None:
    d = dict(p.extra.get("ai") or {})
    d["log"] = (list(d.get("log") or []) + [{"t": round(time.time(), 1), **ev}])[-20:]
    p.extra["ai"] = d


def autocut_new(p, seg_ids: list[str], cfg: Config | None = None) -> list[dict]:
    """The auto-cut for clips just added: those whose analysis is ready are cut now; the others wait in
    `ai.pending` (project.yaml) until it is (`autocut_ready`)."""
    cfg = cfg or Config.load()
    if not cfg.ai_autocut:
        return []
    reports, wait = [], set(pending(p))
    for sid in seg_ids:
        try:
            seg = p.timeline[p.index_of(sid)]
        except KeyError:
            continue
        a = load(p.cache_dir, p.resolve(seg.src)) if seg.kind == "clip" else None
        if a is None:
            wait.add(sid)
            continue
        r = autocut_segment(p, seg, a, cfg.ai_min_gap)
        if r:
            reports.append(r)
    set_pending(p, wait)
    return reports


def autocut_ready(p, src_rel: str, a: dict, cfg: Config | None = None) -> list[dict]:
    """A clip's analysis just finished: cut its segments that were waiting for it."""
    cfg = cfg or Config.load()
    wait = set(pending(p))
    reports = []
    for s in list(p.timeline):
        if s.id in wait and s.kind == "clip" and s.src == src_rel:
            wait.discard(s.id)
            if cfg.ai_autocut:
                r = autocut_segment(p, s, a, cfg.ai_min_gap)
                if r:
                    reports.append(r)
    wait &= {s.id for s in p.timeline}         # forget ids that no longer exist
    set_pending(p, wait)
    return reports
