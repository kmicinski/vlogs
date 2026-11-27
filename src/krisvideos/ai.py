"""Local footage analysis, free, on the server's GPU: who is in frame, how much moves, what is said.

Per clip, cached as `cache/<name>.ai.json` (keyed by the file's size + mtime and `VERSION`):
  samples     ~one per second: [t, people, person_area, person_conf, luma, sharpness, motion]
              (YOLO `yolo11s` person boxes on the decoded frame; the frames are the source's keyframes,
              about one a second on an iPhone, else a 1 fps decode)
  sig         per sample, the frame's look in 128 base64 characters (`SIG_FORMAT`: an 8×8 luma + 4×4
              chroma thumbnail), so shot changes and repeated footage can be found without decoding again
              (`scenes`, `similar`)
  transcript  Whisper large-v3-turbo segments with word times
The raw signals are stored; the judgments (`empty_spans`, `keep_ranges`, `activity`, `scenes`) are computed
from them on demand, so thresholds can change without re-running the models.

"Empty" = nobody in frame and nothing said for at least `min_gap` seconds (config `ai_min_gap`):
the stretches the auto-cut removes. Someone talking behind the camera keeps a shot.

Speed: the frames are decoded on the GPU (NVDEC, `hw.keyframe_decode_args`; the CPU when that fails) by a
reader thread while YOLO looks at the previous batch, and Whisper listens at the same time, so a clip
costs about its slowest part instead of the sum (24-min iPhone HEVC clip: 85–160 s → 11–13 s; a CPU decode of
its keyframes alone took 74 s, NVDEC 3.7 s).

Models are optional (`uv sync --extra ai`, `scripts/get-ai-models.sh`); `available()` says whether they
are there. `GPU` is held for a whole analysis, so two of them never share the card, whoever calls
(`analyze_async`'s single worker, `analyze_many`, the CLI); the models stay loaded once used.
"""
from __future__ import annotations

import base64
import json
import os
import queue
import subprocess
import threading
import time
import traceback
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from . import hw
from .config import Config
from .probe import probe

VERSION = 2                # 2: per-sample signatures (`sig`), Whisper's made-up words filtered, word times clamped
STEP = 1.0                 # seconds between samples
MAX_SAMPLES = 3000         # a longer clip samples sparser
KEYFRAME_GAP_MAX = 2.5     # keyframes further apart than this: decode at 1 fps instead
SAMPLE_LONG = 640          # px, the long side of the analyzed frame
PERSON_CONF = 0.40         # a person box this confident...
PERSON_AREA = 0.004        # ...and at least this much of the frame (0.4 %: a person across the room)
SPEECH_PAD = 0.75          # s: a sample this close to a spoken word counts as "something said"
EDGE_PAD = 0.5             # s: kept on either side of the action when an empty stretch is cut
SAMPLE_FIELDS = ("t", "people", "area", "conf", "luma", "sharp", "motion")
SIG_FORMAT = "ycc8x8+4x4"  # Y 8×8 then Cr, Cb 4×4 (row-major uint8), base64: 96 bytes → 128 characters
YOLO_BATCH = 16            # frames per YOLO call (the card is shared: 32 ran out of memory next to Whisper)
WORD_MAX = 1.5             # s: a longer "word" swallowed a pause (Whisper stretches edge words); clamped

_lock = threading.Lock()
GPU = threading.RLock()           # held by analyze() for a whole clip: one analysis on the card at a time
_models: dict = {}
MODEL_IDLE = 120.0          # s after the last analysis before the models leave the GPU (renders want the memory)
_idle_timer: threading.Timer | None = None


def release_models_later(delay: float | None = None) -> None:
    """Free the GPU memory the models hold (~2.5 GB) once nothing has been analyzed for `delay` seconds; the next
    analysis loads them again in a few seconds."""
    global _idle_timer
    delay = MODEL_IDLE if delay is None else delay
    with _lock:
        if _idle_timer:
            _idle_timer.cancel()
        _idle_timer = threading.Timer(delay, _release_models)
        _idle_timer.daemon = True
        _idle_timer.start()


class _models_idle_after:
    """Around an analysis: when it leaves the GPU (done, failed or cancelled), restart the idle countdown."""
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        release_models_later()


def _release_models() -> None:
    if not GPU.acquire(blocking=False):        # an analysis is running: try again later
        release_models_later()
        return
    try:
        with _lock:
            if not _models:
                return
            _models.clear()
        import gc
        gc.collect()
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass
    finally:
        GPU.release()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ai")
_futures: dict[str, Future] = {}  # status key -> the worker's job for it (analyze_many joins a queued one)
STATUS: dict[str, dict] = {}      # "<project folder>|<src>" -> {state: queued|running|done|error|cancelled, ...}
AFTER: list = []                  # callbacks(project_folder: Path, src_rel: str, analysis: dict) once one is done


class Cancelled(Exception):
    """An analysis stopped because its `cancel` event was set (nothing is cached)."""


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
            force: bool = False, progress=None, cancel: threading.Event | None = None) -> dict:
    """Analyze one clip (or return the cached result). `progress(text)` hears what it is doing; setting
    `cancel` stops it (raises `Cancelled`). Holds `GPU` while it works: a second caller waits its turn and
    then finds the first one's result in the cache."""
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
    try:
        info = probe(src, cache_dir)
    except Exception as e:
        raise RuntimeError(f"{src.name} could not be read: is it a whole video file?") from e
    with GPU, _models_idle_after():
        if not force:
            a = load(cache_dir, src)
            if a is not None:          # someone else analyzed it while we waited for the card
                return a
        if progress:
            progress("looking for people and listening" if info.has_video and info.has_audio else
                     "looking for people" if info.has_video else "listening")
        t0 = time.time()
        # Whisper listens on its own thread while the frames go through YOLO: both are GPU work, but neither
        # keeps the card busy on its own (YOLO waits on the CPU side between batches, Whisper on its decoder)
        heard: dict = {}
        halt = threading.Event()         # the frames failed: Whisper can stop too

        def stop() -> bool:
            return halt.is_set() or (cancel is not None and cancel.is_set())

        def listen():
            try:
                heard["t"] = _transcribe(src, cfg, stop)
            except BaseException as e:   # noqa: BLE001 (re-raised in the caller's thread)
                heard["e"] = e
            heard["s"] = round(time.time() - t0, 2)
        ear = threading.Thread(target=listen, name="ai-listen", daemon=True) if info.has_audio else None
        if ear:
            ear.start()
        try:
            samples, sigs, how = _sample_and_detect(src, info, cfg, cancel) if info.has_video else ([], [], "")
        except BaseException:
            halt.set()
            if ear:
                ear.join()
            raise
        t1 = time.time()
        if ear:
            if progress and ear.is_alive():
                progress("listening")
            ear.join()
            if "out of memory" in str(heard.get("e") or "").lower():
                # the card was full while YOLO ran too (it is shared with exports and other work): once more alone
                _free_gpu()
                time.sleep(3)
                heard.pop("e")
                heard["t"] = _transcribe(src, cfg, stop)
                heard["s"] = round(time.time() - t0, 2)
            if "e" in heard:
                raise heard["e"]
        transcript = heard.get("t") or []
        t2 = time.time()
    a = _key(src) | {
        "src": src_rel, "duration": info.duration, "has_video": info.has_video, "has_audio": info.has_audio,
        "fields": list(SAMPLE_FIELDS), "samples": samples, "sig_format": SIG_FORMAT, "sig": sigs,
        "transcript": transcript,
        "timing": {"frames": round(t1 - t0, 2), "speech": heard.get("s", 0.0), "total": round(t2 - t0, 2),
                   "decode": how},
    }
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = analysis_path(cache_dir, src).with_suffix(".tmp")
    tmp.write_text(json.dumps(a, separators=(",", ":")))
    tmp.replace(analysis_path(cache_dir, src))
    return a


def _job(folder: Path, src_rel: str, cfg: Config, force: bool, cancel: threading.Event | None = None):
    """One clip on the AI worker: STATUS while it runs, AFTER callbacks when done. Returns the analysis
    (None when cancelled); an error is kept in STATUS and raised to whoever waits on the job."""
    key = status_key(folder, src_rel)
    if cancel is not None and cancel.is_set():
        STATUS[key] = {"state": "cancelled", "since": time.time()}
        return None
    st = STATUS[key] = {"state": "running", "since": time.time(), "step": ""}
    try:
        a = analyze(folder, src_rel, cfg=cfg, force=force, progress=lambda s: st.update(step=s), cancel=cancel)
    except Cancelled:
        STATUS[key] = {"state": "cancelled", "since": time.time()}
        return None
    except Exception as e:
        STATUS[key] = {"state": "error", "since": time.time(), "error": str(e)[-300:]}
        traceback.print_exc()
        raise
    STATUS[key] = {"state": "done", "since": time.time()}
    for cb in list(AFTER):
        try:
            cb(Path(folder), src_rel, a)
        except Exception:
            traceback.print_exc()
    return a


def _submit(folder: Path, src_rel: str, cfg: Config, force: bool = False,
            cancel: threading.Event | None = None) -> Future:
    """The worker's job for this clip: the one already queued or running, else a new one."""
    key = status_key(folder, src_rel)
    with _lock:
        f = _futures.get(key)
        if f is not None and not f.done() and STATUS.get(key, {}).get("state") in ("queued", "running"):
            return f
        STATUS[key] = {"state": "queued", "since": time.time()}
        f = _futures[key] = _pool.submit(_job, Path(folder), src_rel, cfg, force, cancel)
        return f


def analyze_async(folder: Path, src_rel: str, cfg: Config | None = None, force: bool = False) -> Future | None:
    """Queue a clip for analysis on the single AI worker; AFTER callbacks run when it is done.
    Returns the worker's job (None when the AI is off or missing)."""
    cfg = cfg or Config.load()
    if not cfg.ai_enabled or not available(cfg)["ok"]:
        return None
    return _submit(folder, src_rel, cfg, force)


def analyze_many(folder: Path, srcs: list[str], cfg: Config | None = None, progress=None,
                 cancel: threading.Event | None = None, force: bool = False,
                 errors: dict | None = None, retry: bool = True) -> dict[str, dict]:
    """Analyze many clips of one folder (a week of footage) on the AI worker and wait for all of them.
    Cached ones come back at once; the others run one at a time on the GPU, in order, joining a job
    `analyze_async` already queued for the same clip (AFTER callbacks run for each, so the auto-cut still
    happens). `progress(done, total, current_src, step)` hears how far it got; setting `cancel` stops the
    clips this call queued and returns what is done. A clip that fails is skipped: its error goes to
    `errors[src]` (and STATUS) and the rest carry on. Returns {src: analysis} for the clips that are done."""
    cfg = cfg or Config.load()
    folder = Path(folder)
    cache_dir = folder / "cache"
    errors = errors if errors is not None else {}
    total, out = len(srcs), {}
    todo = []
    for s in srcs:
        src = Path(s) if Path(s).is_absolute() else folder / s
        a = None if force else load(cache_dir, src)
        if a is not None:
            out[s] = a
        else:
            todo.append(s)

    def tell(cur, step):
        if progress:
            try:
                progress(len(out) + len(errors), total, cur, step)
            except Exception:
                traceback.print_exc()
    tell(None, "cached" if out else "starting")
    if not todo:
        return out
    av = available(cfg)
    if not av["ok"]:
        for s in todo:
            errors[s] = av["why"]
        tell(None, "error")
        return out
    jobs = [(s, _submit(folder, s, cfg, force, cancel)) for s in todo]
    for s, f in jobs:
        key, last = status_key(folder, s), None
        while True:
            if cancel is not None and cancel.is_set():
                tell(None, "cancelled")
                return out
            try:
                a = f.result(timeout=0.5)
            except TimeoutError:
                st = STATUS.get(key) or {}
                step = st.get("step") or st.get("state") or ""
                if step != last:
                    tell(s, step)
                    last = step
                continue
            except Exception as e:
                errors[s] = str(e)[-300:] or type(e).__name__
                break
            if a is not None:
                out[s] = a
            elif not (cancel is not None and cancel.is_set()):
                errors[s] = "cancelled"
            break
        tell(s, "done" if s in out else "error")
    # a CUDA hiccup (memory taken by a render, Immich's models or a second analysis; seen as "invalid device
    # ordinal" or out-of-memory) usually passes: give each failed clip one more go before reporting it
    again = [s for s in todo if s in errors and errors[s] != "cancelled"]
    if retry and again and not (cancel is not None and cancel.is_set()):
        time.sleep(3)
        for s in again:
            errors.pop(s, None)
        out.update(analyze_many(folder, again, cfg, None, cancel, force, errors, retry=False))
        tell(None, "done")
    return out


def _frame_size(info) -> tuple[int, int]:
    w, h = max(2, info.width), max(2, info.height)
    k = SAMPLE_LONG / max(w, h)
    return max(2, int(round(w * k / 2)) * 2), max(2, int(round(h * k / 2)) * 2)


def _put(q: queue.Queue, item, stop: threading.Event) -> bool:
    """Hand `item` to the consumer unless it has gone away (`stop`): a reader must never hang on a full queue."""
    while not stop.is_set():
        try:
            q.put(item, timeout=0.2)
            return True
        except queue.Full:
            pass
    return False


def _scan(src: Path, info, keyframes: bool, step: float, hwdec: list[str], yolo, cancel=None):
    """One pass over the clip's frames, about every `step` seconds (the keyframes, thinned, or a decode at
    1/step fps). ffmpeg decodes (on the GPU with `hwdec`) and a reader thread does the cheap per-frame
    numbers (luma, sharpness, motion, signature) while the main thread runs YOLO on the batch before.
    Returns (rows, sigs, ffmpeg exit code, the end of its log)."""
    import numpy as np
    W, H = _frame_size(info)
    if keyframes:
        sel = f"select='isnan(prev_selected_t)+gte(t-prev_selected_t\\,{step * 0.9:.3f})',"
        pre = ["-skip_frame", "nokey"]
    else:
        sel, pre = f"fps=1/{step:.3f}:round=down,", []
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", *hwdec, *pre, "-i", str(src), "-an", "-sn",
           "-dn", "-vf", f"{sel}scale={W}:{H},showinfo", "-fps_mode", "passthrough",
           "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    times: list[float] = []
    tail: deque = deque(maxlen=15)
    stop = threading.Event()
    q: queue.Queue = queue.Queue(maxsize=6)        # batches: ~100 frames of look-ahead, ~70 MB at most

    def read_err():
        assert proc.stderr
        for line in proc.stderr:
            s = line.decode("utf-8", "replace")
            if "Parsed_showinfo" in s:
                if "pts_time:" in s:
                    try:
                        times.append(float(s.split("pts_time:")[1].split()[0]))
                    except (ValueError, IndexError):
                        pass
            else:
                tail.append(s.rstrip())

    def read_frames():
        # times come from showinfo on stderr (frame n's line precedes its bytes); they are filled in at the
        # end, so this loop never waits for the other pipe
        size, prev, batch = W * H * 3, None, []
        try:
            assert proc.stdout
            while not stop.is_set():
                buf = proc.stdout.read(size)
                if len(buf) < size:
                    break
                frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
                row, sig, prev = _frame_stats(frame, prev)
                batch.append((frame, row, sig))
                if len(batch) == YOLO_BATCH:
                    if not _put(q, batch, stop):
                        return
                    batch = []
            if batch:
                _put(q, batch, stop)
        except Exception as e:    # noqa: BLE001 (handed to the consumer)
            _put(q, e, stop)
        finally:
            _put(q, None, stop)

    th_err = threading.Thread(target=read_err, daemon=True)
    th_rd = threading.Thread(target=read_frames, name="ai-frames", daemon=True)
    th_err.start()
    th_rd.start()
    rows, sigs = [], []
    try:
        while True:
            item = q.get()
            if item is None:
                break
            if isinstance(item, Exception):
                raise item
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            _people(yolo, [f for f, _, _ in item], [r for _, r, _ in item])
            rows += [r for _, r, _ in item]
            sigs += [s for _, _, s in item]
    finally:
        stop.set()
        if proc.poll() is None and (cancel is not None and cancel.is_set() or th_rd.is_alive()):
            proc.kill()
        proc.wait()
        th_rd.join(timeout=5)
        th_err.join(timeout=5)
    for n, row in enumerate(rows):
        row[0] = round(times[n] if n < len(times) else n * step, 3)
    return rows, sigs, proc.returncode, "\n".join(tail)


def _frame_stats(frame, prev):
    """The cheap numbers of one frame: a sample row (people filled in later by YOLO), its signature, and
    the small grey picture the next frame's motion is measured against."""
    import cv2
    import numpy as np
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (160, max(2, int(160 * gray.shape[0] / gray.shape[1]))))
    luma = float(gray.mean()) / 255
    sharp = float(cv2.Laplacian(small, cv2.CV_64F).var())
    small = small.astype(np.int16)
    motion = float(np.abs(small - prev).mean()) / 255 if prev is not None else 0.0
    row = [0.0, 0, 0.0, 0.0, round(luma, 3), round(sharp, 1), round(motion, 4)]
    return row, _signature(frame), small


def _signature(frame) -> str:
    """The frame's look in 96 bytes (base64): an 8×8 luma thumbnail and 4×4 of each chroma channel, area-
    averaged, like a tiny JPEG with 4:2:0. Enough to tell a shot change, a dark pocket, the same view again."""
    import cv2
    ycc = cv2.cvtColor(cv2.resize(frame, (8, 8), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2YCrCb)
    c = cv2.resize(ycc[:, :, 1:], (4, 4), interpolation=cv2.INTER_AREA)
    return base64.b64encode(ycc[:, :, 0].tobytes() + c[:, :, 0].tobytes() + c[:, :, 1].tobytes()).decode()


def _sample_and_detect(src: Path, info, cfg: Config, cancel=None) -> tuple[list[list], list[str], str]:
    """(rows, sigs, how the frames were decoded: "gpu" | "cpu", + "/1fps" when the keyframes were too sparse)."""
    step = max(STEP, info.duration / MAX_SAMPLES) if info.duration else STEP
    yolo = _yolo(cfg)
    hwdec = hw.keyframe_decode_args()

    def run(keyframes: bool):
        # a GPU decode that fails (a codec NVDEC lacks usually just falls back inside ffmpeg; this catches the
        # rest: no free decoder, a broken driver, an odd file) is redone on the CPU from the start
        if hwdec:
            rows, sigs, rc, log = _scan(src, info, keyframes, step, hwdec, yolo, cancel)
            if rc == 0 and rows:
                return rows, sigs, "gpu"
            print(f"[ai] GPU decode of {src.name} failed (exit {rc}, {len(rows)} frames), using the CPU:\n{log[-600:]}")
        rows, sigs, rc, log = _scan(src, info, keyframes, step, [], yolo, cancel)
        if rc != 0 and not rows:
            raise RuntimeError(f"could not read the video of {src.name}: {log[-300:]}")
        return rows, sigs, "cpu"

    rows, sigs, how = run(keyframes=True)
    gaps = [b[0] - a[0] for a, b in zip(rows, rows[1:])]
    sparse = not rows or (info.duration > 4 * KEYFRAME_GAP_MAX and
                          (len(rows) < info.duration / (KEYFRAME_GAP_MAX * 1.5) or
                           (gaps and sorted(gaps)[len(gaps) // 2] > KEYFRAME_GAP_MAX)))
    if sparse:        # a screen recording or a proxy: keyframes seconds apart; decode at 1/step fps instead
        rows, sigs, how = run(keyframes=False)
        how += "/1fps"
    return rows, sigs, how


def _precision() -> dict:
    """fp16 on the GPU (RTX 3050: 241 frames/s against 143 in fp32, the very same people counts on a 24-min
    clip), fp32 on the CPU."""
    import torch
    return {"quantize": 16} if torch.cuda.is_available() else {}


def _people(yolo, frames, rows) -> None:
    """Fill in rows' people / area / conf from YOLO. Out of GPU memory (the card is shared with exports and
    other work) → smaller batches, then a short wait and one more try, before giving up."""
    import torch
    try:
        res = yolo.predict(frames, classes=[0], conf=0.25, imgsz=SAMPLE_LONG, verbose=False, **_precision())
    except torch.OutOfMemoryError:
        _free_gpu()
        if len(frames) > 2:
            h = len(frames) // 2
            _people(yolo, frames[:h], rows[:h])
            _people(yolo, frames[h:], rows[h:])
            return
        time.sleep(3)
        res = yolo.predict(frames, classes=[0], conf=0.25, imgsz=SAMPLE_LONG, verbose=False, **_precision())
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


# Silero VAD in front of Whisper: its own settings (tried shorter silences and a minimum speech length on
# real footage: they clipped short replies like "Yeah," and glued phrases minutes apart into one segment).
# The guard against made-up words is `hallucination_silence_threshold` (a segment around >2 s of silence
# is re-decoded without it) plus the filters in `_transcribe`.
VAD = {"threshold": 0.5, "min_silence_duration_ms": 2000, "speech_pad_ms": 400}
# what Whisper "hears" in room noise, wind and music (its subtitle training data): dropped unless clearly said
_PHANTOM = ("thank you", "thank you.", "thanks for watching", "thank you for watching", "thank you so much",
            "please subscribe", "subscribe", "bye", "bye bye", "you", "music", "applause", "the end")


def _phantom(text: str) -> bool:
    import re
    t = re.sub(r"[^a-z.' ]+", " ", text.lower()).strip(" .")
    return not t or t in _PHANTOM or "subtitles" in t or "amara.org" in t or "♪" in text


def _clamp_words(ws, dur: float) -> list[list]:
    """[start, end, word] with sane times: in order, inside the clip, none longer than a word can be said in
    (Whisper hands a pause to the word next to it: a phrase's first word then starts too early, any other
    word ends too late)."""
    out: list[list] = []
    for i, w in enumerate(ws):
        a, b, text = float(w.start), float(w.end), w.word.strip()
        cap = min(WORD_MAX, 0.35 + 0.09 * len(text))
        if b - a > cap:
            if i == 0 and len(ws) > 1:
                a = b - cap
            else:
                b = a + cap
        a = max(a, out[-1][1] if out else 0.0)
        b = min(max(b, a), dur) if dur else max(b, a)
        out.append([round(a, 2), round(max(b, a), 2), text])
    return out


def _free_gpu() -> None:
    try:
        import torch
        torch.cuda.empty_cache()
    except Exception:
        pass


def _transcribe(src: Path, cfg: Config, stop=None) -> list[dict]:
    """Whisper's segments with word times, minus what it made up. `stop()` true → `Cancelled`."""
    import numpy as np
    model = _whisper(cfg)
    # our ffmpeg decodes the sound (16 kHz mono float), not Whisper's PyAV loader: any file ffmpeg reads works
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(src), "-vn", "-ac", "1",
                        "-ar", "16000", "-f", "f32le", "pipe:1"], capture_output=True)
    audio = np.frombuffer(r.stdout, np.float32)
    dur = audio.size / 16000
    if audio.size < 16000 // 2:
        return []
    segs, _info = model.transcribe(audio, language=cfg.ai_language or None, word_timestamps=True,
                                   vad_filter=True, vad_parameters=VAD, condition_on_previous_text=False,
                                   beam_size=5, hallucination_silence_threshold=2.0)
    out = []
    for s in segs:                       # a generator: each step decodes the next 30 s window
        if stop is not None and stop():
            raise Cancelled()
        ws = [w for w in (s.words or []) if w.word.strip()]
        if not ws:
            continue
        p = sum(float(w.probability) for w in ws) / len(ws)
        if s.no_speech_prob > 0.6 and s.avg_logprob < -0.8:
            continue                     # Whisper "hearing" words in noise
        if s.compression_ratio > 2.4 or (s.avg_logprob < -1.0 and p < 0.4):
            continue                     # a repetition loop, or words it is not sure of at all
        if _phantom(s.text) and (p < 0.7 or s.no_speech_prob > 0.3):
            continue                     # a lone "Thank you." out of the fan noise
        words = _clamp_words(ws, dur)
        out.append({"start": words[0][0], "end": words[-1][1], "text": s.text.strip(), "words": words})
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


# ------------------------------------------------------------------ the look of the footage (signatures)
SCENE_CUT = 0.15     # sig_distance between the samples either side of a moment: above it, a new view there
SCENE_DRIFT = 0.22   # this far from how a stretch started (a walk, a slow pan): a new stretch
SIG_SAME = 0.30      # similar() reaches 0 at this distance


def _sig_vecs(sigs) -> "np.ndarray":
    """Signatures (base64 strings, 96 bytes each) as an (n, 96) float array. 96 bytes are exactly 128
    base64 characters, so the whole list decodes in one go."""
    import numpy as np
    if not sigs:
        return np.zeros((0, 96), np.float32)
    return np.frombuffer(base64.b64decode("".join(sigs)), np.uint8).reshape(-1, 96).astype(np.float32)


def _sig_dist(a, b):
    """sig_distance on arrays: (..., 96) against (..., 96), broadcast."""
    import numpy as np
    ya, yb = a[..., :64], b[..., :64]
    ma, mb = ya.mean(-1, keepdims=True), yb.mean(-1, keepdims=True)
    struct = np.abs((ya - ma) - (yb - mb)).mean(-1)      # the layout of light and dark
    level = np.abs(ma - mb)[..., 0]                      # exposure (the iPhone moves it on its own: counts half)
    chroma = np.abs(a[..., 64:] - b[..., 64:]).mean(-1)  # colour (small numbers: counts double)
    return (struct + 0.5 * level + 2 * chroma) / 255


def sig_distance(s1, s2) -> float:
    """How different two frames look, from their signatures (`a["sig"][i]`, a scene's "sig"): 0 = the same
    picture, ~0.01–0.05 the same shot a second later, above SCENE_CUT (0.15) another view."""
    v = _sig_vecs([s1, s2])
    return round(float(_sig_dist(v[0], v[1])), 4)


def similar(s1, s2) -> float:
    """1 = the same look, 0 = unrelated (sig_distance ≥ SIG_SAME). For repeated footage: two scenes (of one
    clip or of two) with similar() above ~0.7 show the same place from about the same spot (other rooms of
    one house come out around 0.3–0.5)."""
    return round(max(0.0, 1.0 - sig_distance(s1, s2) / SIG_SAME), 3)


def sig_at(a: dict, t: float) -> str | None:
    """The signature of the sample nearest source time `t`."""
    sg, sm = a.get("sig") or [], a.get("samples") or []
    if not sg or not sm:
        return None
    i = min(range(len(sm)), key=lambda k: abs(sm[k][0] - t))
    return sg[i] if i < len(sg) else None


def scenes(a: dict, min_len: float = 4.0, cut: float = SCENE_CUT, drift: float = SCENE_DRIFT) -> list[dict]:
    """The clip as coherent stretches, for the edit planner: a new one where the view changes (a cut, the
    camera turned), where the view has drifted away from how the stretch began (a walk), or where the activity
    changes (someone comes into frame / leaves, talking starts / stops), none shorter than `min_len` (a short
    one joins the neighbour it looks most like). Each: {start, end, people (mean count), people_frac, motion,
    luma, speech (fraction of the time talked), words, said, rep (the time of its most typical sharp frame,
    for a still or a thumbnail), sig (its mean signature, for `similar`)}."""
    import numpy as np
    dur = float(a.get("duration") or 0)
    rs = rows(a)
    sp = speech_spans(a)
    n = len(rs)
    if not n:
        return [_scene(a, [], 0.0, dur, sp)] if dur else []
    t = np.array([r["t"] for r in rs])
    V = _sig_vecs(a.get("sig"))
    if len(V) != n:
        V = np.zeros((n, 96), np.float32)            # no signatures: the activity alone splits it
    # the activity state per sample, smoothed so a one-sample flicker of the detector is no change
    state = np.array([(1 if r["people"] > 0 else 0) + (2 if _near_speech(r["t"], sp) else 0) for r in rs])
    k = 2
    sm_state = np.array([np.bincount(state[max(0, i - k):i + k + 1], minlength=4).argmax() for i in range(n)])
    # visual change at i (between i-1 and i): the means of a few samples either side, so one blurred frame
    # or a hand in front of the lens is not a cut; only the local peak of a change counts
    w = 2
    dv = np.zeros(n)
    for i in range(1, n):
        dv[i] = _sig_dist(V[max(0, i - w):i].mean(0), V[i:i + w].mean(0))
    bounds = set()
    for i in range(1, n):
        if dv[i] > cut and dv[i] >= dv[max(1, i - 2):i + 3].max():
            bounds.add(i)
        if sm_state[i] != sm_state[i - 1]:
            bounds.add(i)
    # drift: walk through, starting a new anchor at every boundary
    start = 0
    for i in range(1, n):
        if i in bounds:
            start = i
            continue
        anchor = V[start:min(start + w, i)].mean(0)
        if i + 1 < n and _sig_dist(V[i], anchor) > drift and _sig_dist(V[i + 1], anchor) > drift:
            bounds.add(i)
            start = i
    edges = [0] + sorted(bounds) + [n]
    parts = [[edges[j], edges[j + 1]] for j in range(len(edges) - 1)]

    def length(p):
        x0 = 0.0 if p[0] == 0 else (t[p[0] - 1] + t[p[0]]) / 2
        x1 = dur if p[1] == n else (t[p[1] - 1] + t[p[1]]) / 2
        return x1 - x0
    # join the shortest stretch into its more alike neighbour until all are long enough
    while len(parts) > 1:
        j = min(range(len(parts)), key=lambda q: length(parts[q]))
        if length(parts[j]) >= min_len:
            break
        me = V[parts[j][0]:parts[j][1]].mean(0)
        cand = [q for q in (j - 1, j + 1) if 0 <= q < len(parts)]
        q = min(cand, key=lambda q: (_sig_dist(me, V[parts[q][0]:parts[q][1]].mean(0)), length(parts[q])))
        lo, hi = min(j, q), max(j, q)
        parts[lo:hi + 1] = [[parts[lo][0], parts[hi][1]]]
    out = []
    for i0, i1 in parts:
        x0 = 0.0 if i0 == 0 else (t[i0 - 1] + t[i0]) / 2
        x1 = dur if i1 == n else (t[i1 - 1] + t[i1]) / 2
        out.append(_scene(a, list(range(i0, i1)), x0, x1, sp, rs, V))
    return out


def _scene(a: dict, idx: list[int], x0: float, x1: float, sp, rs=None, V=None) -> dict:
    import numpy as np
    win = [rs[i] for i in idx] if rs else []
    said = [w for s in a.get("transcript") or [] for w in s.get("words") or [] if x0 <= w[0] < x1]
    talk = sum(max(0.0, min(b, x1) - max(s, x0)) for s, b in sp)
    x0, x1 = float(x0), float(x1)
    d = {"start": round(x0, 2), "end": round(x1, 2),
         "people": round(sum(r["people"] for r in win) / len(win), 2) if win else 0.0,
         "people_frac": round(sum(1 for r in win if r["people"] > 0) / len(win), 2) if win else 0.0,
         "motion": round(sum(r["motion"] for r in win) / len(win), 4) if win else 0.0,
         "luma": round(sum(r["luma"] for r in win) / len(win), 3) if win else 0.0,
         "speech": round(talk / (x1 - x0), 2) if x1 > x0 else 0.0,
         "words": len(said), "said": " ".join(w[2] for w in said),
         "rep": round((x0 + x1) / 2, 2), "sig": None}
    if win and V is not None and len(V):
        sub = V[idx]
        mean = sub.mean(0)
        # the most typical frame among the sharper half (and with people, when the stretch mostly has them)
        sharp = np.array([r["sharp"] for r in win])
        ok = sharp >= np.median(sharp)
        if d["people_frac"] >= 0.5:
            ok &= np.array([r["people"] > 0 for r in win])
        if not ok.any():
            ok[:] = True
        dist = np.where(ok, _sig_dist(sub, mean[None, :]), np.inf)
        d["rep"] = round(win[int(dist.argmin())]["t"], 2)
        d["sig"] = base64.b64encode(np.clip(mean.round(), 0, 255).astype(np.uint8).tobytes()).decode()
    return d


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
