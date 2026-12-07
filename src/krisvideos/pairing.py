"""Pairing a camera that recorded on its own with the takes made in the app, by their sound.

Kris records in the app (the webcam as a stand-in picture, the good microphone) while a better camera rolls
on its own. Its file is then dropped into the vlog like any clip: `find` hears which takes it also recorded and
where, `apply` puts its picture in place of the stand-in's (every clip and every video over the video that used
the take), frame-accurately, while the sound stays the app's own recording.

No clap or click is needed: both recordings hear the same room, and speech lines up to well under a frame.
Anything loud and sharp at the start (the count-in beeps through speakers, a clap) only makes the match surer.

How: (1) a coarse search over the whole file on loudness envelopes (200 values a second: an hour of camera is
720 000 numbers, so every take is tried against all of it in milliseconds; envelopes agree between very
different microphones); (2) around that, the exact offset from the waveforms themselves (phase-weighted
cross-correlation, the standard time-delay estimate between two microphones), at the start and at the end of
the take, which also gives the drift between the two devices' clocks (a camera's clock runs up to a few frames
an hour off the computer's).
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

from . import blip, edits, render
from .probe import probe
from .project import Project

SR = 8000               # samples a second for the exact step (speech up to 4 kHz is plenty)
HOP = 40                # samples per envelope value: 200 a second
ENV_RATE = SR / HOP
MIN_COMMON = 3.0        # seconds two recordings must share to be called the same take
MIN_SCORE = 0.15       # how alike the loudness of the shared part must be (a far, noisy camera mic: ~0.2; another take: ~0.1)
MIN_PEAK = 8.0          # ... and how far the best offset stands above every other one, in standard deviations (true: 14–48; false: ~4)
REFINE = 12.0           # seconds of waveform used for each exact measurement
SLACK = 0.25            # seconds around the coarse answer the exact one is looked for in
MAX_DRIFT = 4e-4        # clocks further apart than this are a wrong match, not drift


@dataclass
class Match:
    ref: str            # the take recorded in the app (project-relative)
    lag: float          # time t of the take is time t * rate + lag of the camera's file
    rate: float         # the camera's clock against the app's (1.0 = the same; drift otherwise)
    score: float        # likeness of the shared part, 0 … 1
    common: float       # seconds the two share
    clips: int = 0      # main-track clips that would take the camera's picture
    layers: int = 0     # videos over the video that would
    how: str = "sound"  # what found it: "blip" (the take's sync blip heard in the camera's file) or "sound" (the loudness search)


def _np():
    import numpy as np
    return np


def pcm(path: Path, start: float = 0.0, dur: float | None = None, cache_dir: Path | None = None):
    """The file's sound as mono float32 at SR (empty when it has none)."""
    np = _np()
    idx = 0
    try:
        idx = getattr(probe(path, cache_dir) if cache_dir else None, "audio_index", 0) or 0
    except Exception:
        idx = 0
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if dur is not None:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-i", str(path), "-vn", "-map", f"0:a:{idx}", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    return np.frombuffer(r.stdout, dtype=np.float32) if r.returncode == 0 else np.zeros(0, dtype=np.float32)


def envelope(path: Path, cache_dir: Path | None = None):
    """How loud the file is, 200 times a second: log energy of the speech band with the slow level taken out
    (what a different microphone at a different distance still agrees on). Cached next to the other analyses."""
    np = _np()
    cf = None
    if cache_dir is not None:
        st = path.stat()
        cf = cache_dir / f"{path.name}.env.npy"
        mf = cache_dir / f"{path.name}.env.json"
        try:
            if json.loads(mf.read_text()) == [st.st_size, int(st.st_mtime)]:
                return np.load(cf)
        except Exception:
            pass
    x = pcm(path, cache_dir=cache_dir)
    n = len(x) // HOP
    if n < int(ENV_RATE):
        env = np.zeros(0, dtype=np.float32)
    else:
        d = np.diff(x[: n * HOP], prepend=x[:1])                    # pre-emphasis: rumble and hum out
        e = (d.reshape(n, HOP) ** 2).sum(axis=1)
        e = np.convolve(e, np.ones(4) / 4, mode="same")             # 20 ms windows
        env = np.log1p(e * 1e4)
        k = int(ENV_RATE)                                           # take the level of the second around out
        env = (env - np.convolve(env, np.ones(k) / k, mode="same")).astype(np.float32)
    if cf is not None:
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            np.save(cf, env)
            mf.write_text(json.dumps([st.st_size, int(st.st_mtime)]))
        except OSError:
            pass
    return env


def coarse(take, cam) -> tuple[float, float, float, float] | None:
    """Where the take's envelope sits in the camera's: (lag seconds, score, peak height in standard deviations,
    seconds in common), lag = the camera's time at the take's start (negative: the take began before the camera
    rolled). None when they share too little."""
    np = _np()
    n, m = len(take), len(cam)
    if n < MIN_COMMON * ENV_RATE or m < MIN_COMMON * ENV_RATE:
        return None
    size = 1 << int(np.ceil(np.log2(n + m)))
    cc = np.fft.irfft(np.fft.rfft(cam, size) * np.conj(np.fft.rfft(take, size)), size)      # cc[k] = sum take[t] * cam[t + k]
    need = int(MIN_COMMON * ENV_RATE)
    lags = np.concatenate([np.arange(0, m - need + 1), np.arange(-(n - need), 0)])          # every lag with enough in common
    vals = np.concatenate([cc[: m - need + 1], cc[size - (n - need):]]) if n > need else cc[: m - need + 1]
    if not len(vals):
        return None
    # likeness of the shared parts at each lag would need their energies; the raw peak finds the place, the exact
    # likeness is then computed there
    k = int(np.argmax(vals))
    lag = int(lags[k])
    a0, b0 = max(0, -lag), max(0, lag)
    c = min(n - a0, m - b0)
    ta, cb = take[a0: a0 + c], cam[b0: b0 + c]
    den = float(np.sqrt(np.dot(ta, ta) * np.dot(cb, cb)))
    score = float(np.dot(ta, cb) / den) if den > 1e-9 else 0.0
    rest = np.abs(lags - lag) > ENV_RATE                                                     # everything a second or more away
    sd = float(vals[rest].std()) if rest.sum() > 100 else float(vals.std())
    peak = float((vals[k] - (vals[rest].mean() if rest.sum() > 100 else vals.mean())) / (sd + 1e-9))
    return lag / ENV_RATE, score, peak, c / ENV_RATE


def exact(take_path: Path, cam_path: Path, t: float, lag: float, cache_dir: Path | None = None) -> float | None:
    """The offset to the sample: the camera's time for the take's time `t`, looked for within SLACK of `t + lag`
    on REFINE seconds of both waveforms (phase-weighted cross-correlation over the speech band)."""
    np = _np()
    cs = t + lag - SLACK
    pre = max(0.0, -cs)                                  # the camera's file starts later than the window would
    x = pcm(take_path, t, REFINE, cache_dir)
    y = pcm(cam_path, max(0.0, cs), REFINE + 2 * SLACK - pre, cache_dir)
    if pre > 0:
        y = np.concatenate([np.zeros(int(round(pre * SR)), dtype=np.float32), y])
    if len(x) < SR * 2 or len(y) < SR * 2:
        return None
    size = 1 << int(np.ceil(np.log2(len(x) + len(y))))
    X, Y = np.fft.rfft(x, size), np.fft.rfft(y, size)
    R = Y * np.conj(X)
    f = np.fft.rfftfreq(size, 1 / SR)
    R = np.where((f > 200) & (f < 3400), R / (np.abs(R) + 1e-9), 0)
    cc = np.fft.irfft(R, size)
    m = int(2 * SLACK * SR)
    k = int(np.argmax(cc[: m + 1]))                      # y[s + k] ~ x[s]: k samples into the camera's window
    if cc[k] < 6 * cc[: m + 1].std():
        return None
    return cs + k / SR - t                               # the exact lag at take time t


def match(take_path: Path, cam_path: Path, cache_dir: Path | None = None, hint: float | None = None,
          rate_hint: float | None = None) -> Match | None:
    """Is the camera's file a second recording of this take, and exactly where? None when it is not.
    `hint` = the lag already known from the take's sync blip heard in the camera's file (blip.py): the coarse
    search is skipped and only the exact offset (and the drift) is measured around it; `rate_hint` = the clocks'
    rate from the start and end blips, used when the take is too short to measure the drift from its sound."""
    how = "sound"
    if hint is None:
        te, ce = envelope(take_path, cache_dir), envelope(cam_path, cache_dir)
        hit = coarse(te, ce)
        if hit is None:
            return None
        lag, score, peak, common = hit
        if score < MIN_SCORE or peak < MIN_PEAK or common < MIN_COMMON:
            return None
    else:
        try:
            td = probe(take_path, cache_dir).duration or 0.0
            cd = probe(cam_path, cache_dir).duration or 0.0
        except Exception:
            return None
        lag, score, how = hint, 1.0, "blip"
        common = min(td, cd - lag) - max(0.0, -lag)
        if common < 1.0:
            return None
    # the exact offset near the start and near the end of what they share: the difference is the clocks' drift
    t0 = max(0.0, -lag) + 0.5
    t1 = t0 + common - 1.0
    a = exact(take_path, cam_path, t0, lag, cache_dir)
    if a is None:
        rate = rate_hint if rate_hint is not None and abs(rate_hint - 1.0) <= MAX_DRIFT else 1.0
        return Match(ref="", lag=round(lag, 3), rate=round(rate, 7), score=round(score, 3), common=round(common, 2), how=how)   # to 5 ms (a blip: ~1 ms)
    rate, lag0 = 1.0, a
    if t1 - REFINE - t0 > 30.0:                          # long enough for drift to be measurable (and to matter)
        b = exact(take_path, cam_path, t1 - REFINE, lag, cache_dir)
        if b is not None:
            r = (b - a) / (t1 - REFINE - t0)
            if abs(r) <= MAX_DRIFT:
                rate = 1.0 + r
                lag0 = a - r * t0                        # camera time = t * rate + lag0
    if rate == 1.0 and rate_hint is not None and abs(rate_hint - 1.0) <= MAX_DRIFT:
        rate = rate_hint                                 # the two blips, a millisecond each: good to a few ppm over minutes
        lag0 = a - (rate - 1.0) * t0
    return Match(ref="", lag=round(lag0, 4), rate=round(rate, 7), score=round(score, 3), common=round(common, 2), how=how)


def takes(p: Project, cam_rel: str) -> list[str]:
    """The takes recorded in the app that are in use (their picture or sound is on a track), other than the
    camera's own file: the files a better picture could stand in for."""
    out: list[str] = []
    for rel in [s.src for s in p.timeline if s.kind == "clip"] + [s.pip.src for s in p.timeline if s.kind == "clip" and s.pip] + [b.file for b in p.videos]:
        if rel and rel != cam_rel and Path(rel).name.startswith("REC_") and rel not in out:
            out.append(rel)
    return out


def _blips(path: Path, cache_dir: Path, label: str) -> dict[int, dict[str, float]]:
    """The sync blips heard in a file: code -> {"start": seconds, "end": seconds} (the first of each)."""
    out: dict[int, dict[str, float]] = {}
    try:
        for b in blip.decode(path, cache_dir):
            out.setdefault(b["code"], {}).setdefault(b.get("kind", "start"), b["at"])
    except Exception as e:
        print(f"[pairing] blips of {label}: {e}")
    return out


def find(p: Project, cam_rel: str) -> list[Match]:
    """Every take of the vlog the camera's file also recorded, with how many clips / videos over the video would
    take its picture."""
    cam = p.resolve(cam_rel)
    heard = _blips(cam, p.cache_dir, cam_rel)                # the sync blips the camera heard: code -> {start: when, end: when}
    out = []
    for rel in takes(p, cam_rel):
        f = p.resolve(rel)
        if not f.exists():
            continue
        hint = rate = None
        if heard:                                            # the take's own blips: its start and its end
            for code, mine in _blips(f, p.cache_dir, rel).items():
                h = heard.get(code)
                if not h:
                    continue
                for k in ("start", "end"):
                    if k in h and k in mine:
                        hint = h[k] - mine[k]
                        break
                if all(k in h and k in mine for k in ("start", "end")) and mine["end"] - mine["start"] > 1.0:
                    rate = (h["end"] - h["start"]) / (mine["end"] - mine["start"])
                break
        try:
            m = match(f, cam, p.cache_dir, hint=hint, rate_hint=rate) if hint is not None else None
            if m is None:
                m = match(f, cam, p.cache_dir)
        except Exception as e:
            print(f"[pairing] {rel} vs {cam_rel}: {e}")
            m = None
        if m is None:
            continue
        m.ref = rel
        m.clips = sum(1 for s in p.timeline if s.kind == "clip" and (s.src == rel or (s.pip is not None and s.pip.src == rel)))
        m.layers = sum(1 for b in p.videos if b.file == rel)
        out.append(m)
    return out


def apply(p: Project, cam_rel: str, matches: list[Match] | None = None) -> list[Match]:
    """Put the camera's picture in place of the stand-in's wherever a matched take is used. The sound stays the
    app's recording: a main-track clip's sound is unlinked first (it keeps playing from the take's own file, as
    its block on A2) and the clip then shows the camera, silent; a video over the video simply changes file.
    In / out points move through the measured offset and clock rate, so every cut stays on the same moment.
    The clip the import made of the camera's whole, untrimmed file is taken off the timeline again.
    Returns the matches applied."""
    matches = matches if matches is not None else find(p, cam_rel)
    if not matches:
        return []
    by = {m.ref: m for m in matches}
    cinfo = probe(p.resolve(cam_rel), p.cache_dir)
    cdur = cinfo.duration or 0.0

    def to_cam(m: Match, t: float) -> float:
        t = t * m.rate + m.lag
        return max(0.0, min(t, cdur) if cdur else t)

    def span(m: Match, a: float, b: float, speed: float) -> tuple[float, float, float]:
        """A piece that played the take from a to b at `speed`: the camera's (in, out, speed). Each piece is put
        where it belongs through the clocks' drift; its own speed only changes when the drift inside it would
        show (more than a third of a frame), so ordinary pieces stay at exactly 1x."""
        ca = to_cam(m, a)
        if abs(m.rate - 1.0) * (b - a) > 0.011:
            return round(ca, 3), round(to_cam(m, b), 3), round(speed * m.rate, 7)
        return round(ca, 3), round(min(ca + (b - a), cdur) if cdur else ca + (b - a), 3), speed

    # the clip the import made of the camera's whole file (untrimmed) goes first: its picture is about to be where
    # it belongs, and the unlinked sounds below must land where their clips are once it is gone
    p.timeline = [s for s in p.timeline if not (s.kind == "clip" and s.src == cam_rel and not s.in_ and s.out is None)]
    layout = render.compute_layout(p)
    for pl in list(layout.placed):
        s = pl.seg
        if s.kind != "clip":
            continue
        if s.pip is not None and s.pip.src in by:           # the camera as the inset of a screen take
            m = by[s.pip.src]                               # inset time = offset + speed * clip time → through the pairing
            s.pip.offset = round(s.pip.offset * m.rate + m.lag, 3)
            s.pip.src, s.pip.cam = cam_rel, ""
        if s.src in by:
            m = by[s.src]
            has_sound = bool(pl.info and pl.info.has_audio) and not s.mute and not any(v.kind == "clip" and v.from_seg == s.id for v in p.voiceovers)
            if has_sound:
                edits.detach_audio(p, s.id, layout)         # the app's microphone keeps speaking
            s.mute = True
            s.markers = sorted(round(to_cam(m, x), 3) for x in s.markers)
            s.in_, s.out, s.speed = span(m, pl.src_in, pl.src_out, s.speed or 1.0)
            s.src, s.cam, s.lens = cam_rel, "", None
    for b in p.videos:
        if b.file in by:
            m = by[b.file]
            sp = edits.video_span(p, b)
            end = b.src_out if b.src_out is not None else (b.src_in + (sp[1] - sp[0]) * b.speed if sp else b.src_in)
            b.src_in, b.src_out, b.speed = span(m, b.src_in, end, b.speed)
            b.file, b.cam, b.lens = cam_rel, "", None
    return matches


def to_json(ms: list[Match]) -> list[dict]:
    return [asdict(m) for m in ms]
