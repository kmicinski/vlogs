"""Build and run one ffmpeg command that renders a whole project.

The graph: every segment is conformed to the output canvas (scale+pad, fps,
yuv420p, 48k stereo), text is overlaid from Pillow-rendered PNGs, then segments
are joined pairwise (concat for cuts, xfade/acrossfade for fades), then music is
mixed under with optional ducking, then global fades and loudness normalization.
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import hw
from . import media, titles
from .config import Config, lens_for
from .probe import MediaInfo, probe
from .project import Overlay, Pip, Project, Segment, Voiceover

AUDIO_FMT = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
MASTER_LUFS = -16.0      # loudness of the final mix (clips are matched to audio.target_lufs, then gained to this)
MUTE_ABOVE = 20.0     # a clip faster than this plays silent (a timelapse): sped-up speech is just noise
PIP_FADE = 0.5        # seconds a video over a clip dissolves out when its footage runs out before the clip does
SEEK_BACK = 3.0       # seconds a clip is read from before its in point: a screen take only stores a frame when the screen
                      # changes (a second or more apart when it is still), and a seek that lands between two such
                      # frames must still show the earlier one until the next arrives, not start at the next
CANVAS = {"portrait": (1080, 1920), "landscape": (1920, 1080), "square": (1080, 1080)}


@dataclass
class Placed:
    """A segment placed on the output timeline."""
    seg: Segment
    index: int
    start: float
    duration: float        # effective duration on the timeline (after speed)
    transition: str        # transition INTO this segment ("cut" for first)
    transition_duration: float
    info: MediaInfo | None = None
    src_in: float = 0.0
    src_out: float = 0.0
    skip: float = 0.0       # output seconds of this segment cut off its head (a render window starting inside it)
    cut_end: float = 0.0    # ... and off its tail (the window ends inside it)

    @property
    def end(self) -> float:
        return self.start + self.duration

    def to_dict(self) -> dict:
        d = {
            "id": self.seg.id, "kind": self.seg.kind, "index": self.index,
            "start": round(self.start, 3), "end": round(self.end, 3), "duration": round(self.duration, 3),
            "transition": self.transition, "transition_duration": self.transition_duration,
            "src_in": round(self.src_in, 3), "src_out": round(self.src_out, 3),
        }
        return d


@dataclass
class Layout:
    width: int
    height: int
    fps: int
    placed: list[Placed]
    total: float
    orientation: str


@dataclass
class Plan:
    cmd: list[str]
    output: Path
    layout: Layout
    hdr_mode: str = hw.DEFAULT_HDR_MODE
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- layout

def _even(n: float) -> int:
    n = int(round(n))
    return n if n % 2 == 0 else n - 1


def probe_project(p: Project) -> dict[str, MediaInfo]:
    infos: dict[str, MediaInfo] = {}
    for s in p.timeline:
        if s.kind == "clip" and s.src not in infos:
            path = p.resolve(s.src)
            if not path.exists():
                raise FileNotFoundError(f"clip not found: {s.src}")
            infos[s.src] = probe(path, p.cache_dir)
    return infos


def pick_orientation(p: Project, infos: dict[str, MediaInfo]) -> str:
    if p.output.orientation != "auto":
        return p.output.orientation
    # Vote by total duration. Clips set to crop-to-fill (e.g. webcam recordings) and clips placed in
    # a box (screen + camera layouts) adapt to any canvas, so they only vote when nothing else does.
    votes = {"contain": [0.0, 0.0], "cover": [0.0, 0.0]}
    for s in p.timeline:
        if s.kind == "clip" and s.src in infos:
            info = infos[s.src]
            dur = (info.duration if s.out is None else s.out) - s.in_
            votes["cover" if (s.fit == "cover" or s.box) else "contain"][0 if info.portrait else 1] += max(0.0, dur)
    por, land = votes["contain"] if sum(votes["contain"]) > 0 else votes["cover"]
    if por == 0 and land == 0:
        return "landscape"
    return "portrait" if por >= land else "landscape"


def compute_layout(p: Project, infos: dict[str, MediaInfo] | None = None, scale: float = 1.0) -> Layout:
    infos = infos if infos is not None else probe_project(p)
    orientation = pick_orientation(p, infos)
    if p.output.width and p.output.height:
        w, h = p.output.width, p.output.height
    else:
        w, h = CANVAS[orientation]
        res = p.output.resolution if p.output.resolution in (720, 1080, 2160) else 1080
        w, h = w * res / 1080, h * res / 1080
    w, h = _even(w * scale), _even(h * scale)
    placed: list[Placed] = []
    t = 0.0
    for i, s in enumerate(p.timeline):
        if s.kind == "clip":
            info = infos[s.src]
            src_in = max(0.0, min(s.in_, info.duration))
            src_out = info.duration if s.out is None else max(src_in, min(s.out, info.duration))
            dur = (src_out - src_in) / max(0.05, s.speed)
        else:
            info, src_in, src_out = None, 0.0, 0.0
            dur = max(0.2, s.duration)
        trans = "cut" if i == 0 else (s.transition or p.style.transition or "cut")
        tdur = 0.0
        if i > 0 and trans != "cut":
            tdur = s.transition_duration if s.transition_duration is not None else p.style.transition_duration
            tdur = max(0.0, min(tdur, placed[-1].duration / 2, dur / 2))
            if tdur <= 0.05:
                trans, tdur = "cut", 0.0
        t -= tdur
        placed.append(Placed(seg=s, index=i, start=t, duration=dur, transition=trans,
                             transition_duration=tdur, info=info, src_in=src_in, src_out=src_out))
        t += dur
    return Layout(width=w, height=h, fps=int(p.output.fps or 30), placed=placed, total=max(0.0, t),
                  orientation=orientation)


def sting_span(layout: Layout, m) -> tuple[float, float] | None:
    """Output-timeline (start, end) a sting plays over, from its anchor segments. None if both are gone."""
    by_id = {pl.seg.id: pl for pl in layout.placed}
    a, b = by_id.get(m.from_id), by_id.get(m.to_id or m.from_id)
    a, b = a or b, b or a
    if a is None:
        return None
    if a.index > b.index:
        a, b = b, a
    end = b.end
    nx = next((pl for pl in layout.placed if pl.index == b.index + 1), None)
    if nx is not None and nx.start < end - 1e-3:
        # the next segment crossfades in over the end of this one: the cue stops where that segment (and any cue on
        # it) begins, so two cues never play on top of each other through a transition (2026-11-20: the same song
        # twice, half a second apart, through a 0.5 s fade into the end card)
        end = nx.start
    return a.start, end


def sting_fades(p: Project, layout: Layout, m) -> tuple[float, float]:
    """A cue's (fade_in, fade_out) in seconds: the numbers it was given, or — left automatic — the usual fades,
    except none at an end where another cue starts or stops (two songs back to back, or the pieces of a split
    cue, join without the dip of a fade-out into a fade-in). A forced number always wins."""
    from .project import STING_FADE_IN, STING_FADE_OUT
    span = sting_span(layout, m)
    fi, fo = m.fade_in, m.fade_out
    if span is not None and (fi is None or fo is None):
        a, b = span
        for o in p.stings:
            if o is m:
                continue
            so = sting_span(layout, o)
            if so is None:
                continue
            if fi is None and abs(so[1] - a) < 0.05:
                fi = 0.0
            if fo is None and abs(so[0] - b) < 0.05:
                fo = 0.0
    return (STING_FADE_IN if fi is None else fi), (STING_FADE_OUT if fo is None else fo)


def credit_spans(p: Project, layout: Layout) -> list[tuple[str, float, float, str]]:
    """(text, start, seconds, corner) for every music credit: each cue with a `credit` shows it when
    it comes in; the looping background music shows its credit at the start of the vlog."""
    out = []
    st = p.style
    pos_default = st.credit_position if st.credit_position in ("tl", "tr", "bl", "br") else "tl"
    for m in p.stings:
        if not m.credit.strip():
            continue
        span = sting_span(layout, m)
        if span is None or not p.resolve(m.file).exists():
            continue
        out.append((m.credit.strip(), span[0], m.credit_for if m.credit_for else st.credit_seconds,
                    m.credit_pos if m.credit_pos in ("tl", "tr", "bl", "br") else pos_default))
    if p.music.file and p.music.credit.strip() and p.resolve(p.music.file).exists():
        out.append((p.music.credit.strip(), 0.0, st.credit_seconds, pos_default))
    return out


def locate(layout: Layout, t: float) -> tuple[Placed | None, float]:
    """Map an output-timeline time to (placed segment, seconds into that segment)."""
    for pl in layout.placed:
        if pl.start <= t < pl.end:
            return pl, t - pl.start
    if layout.placed and t >= layout.total:
        pl = layout.placed[-1]
        return pl, pl.duration
    return None, 0.0


# --------------------------------------------------------------------------- graph

def _hdr_chain(mode: str, fit_w: int, fit_h: int) -> str:
    """HDR source → SDR picture (an SDR export). "vt" is Apple's own conversion on the VideoToolbox hardware (the
    same picture Photos/QuickTime make of the clip on an SDR screen), "zs" the Linux twin (`hw.hdr_chain`), "sw" the
    last-resort software fallback: linear light, a Hable curve, back to BT.709 (zscale + tonemap; swscale has no
    colour-managed scaling in these ffmpegs)."""
    if mode in ("vt", "zs"):
        return ",".join(hw.hdr_chain(mode, fit_w, fit_h)) + ","
    if mode == "sw":
        return (f"zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
                f"zscale=t=bt709:m=bt709:r=tv,format=yuv420p,scale={fit_w}:{fit_h}:flags=bicubic,")
    return ""


# An HDR export is HLG (the iPhone's own HDR format), BT.2020, 10-bit. Everything SDR in it — webcam and screen takes,
# title cards, captions, pictures, credits — is mapped so that SDR white sits at 203 nits (75 % HLG, ITU-R BT.2408):
# the graphics look as they do in an SDR export while the iPhone footage keeps its highlights and colours.
HLG_PIX = "yuv420p10le"
_HLG_OUT = "zscale=p=bt2020:t=arib-std-b67:m=bt2020nc:r=tv:npl=203"
TO_HLG_YUV = "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709," + _HLG_OUT       # an SDR video
TO_HLG_RGB = "format=gbrp,setparams=color_primaries=bt709:color_trc=bt709," + _HLG_OUT             # a PNG (sRGB)
HLG_TAGS = "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc"


def _hdr_passthrough(info: MediaInfo) -> str:
    """An HDR source inside an HDR export: HLG footage is used as it is; PQ (HDR10 / Dolby Vision profile 5)
    is re-expressed as HLG with a 1000-nit peak."""
    if info.color_transfer == "smpte2084":
        return "zscale=p=bt2020:t=arib-std-b67:m=bt2020nc:r=tv:npl=1000,"
    return ""


_no_gpu_decode = threading.local()     # set while a plan is rebuilt after the GPU could not take its decoders
_cpu_only = threading.Event()          # set while a whole render is redone on the CPU (its shards run on other threads)
GPU_DECODE_SHARDS = 3                  # shards decoding on NVDEC at once: an HEVC 10-bit decoder holds up to ~1.5 GB
_gpu_decode_slots = threading.BoundedSemaphore(GPU_DECODE_SHARDS)
GPU_DECODE_ERRORS = ("CUDA_ERROR", "No device available for decoder", "Hardware device setup failed",
                     "Failed setup for format cuda", "cuCtxCreate")
# A timelapse decodes its keyframes only once the output wants a frame no more often than the file has them
# (an iPhone: a keyframe every 0.933 s, so from 28x at 30 fps, where each keyframe becomes exactly one output
# frame): no picture is ever shown twice. Below that every frame is decoded, which is most of a long export's
# time (tried 2026-12-01: keyframes only at 20x halved the export but showed 21 distinct pictures a second,
# visibly unsmooth). The editor shows each clip's speed for this (`media.smooth_speed`).
KEYFRAMES_ONLY_MARGIN = float(os.environ.get("KRISVIDEOS_KEYFRAME_MARGIN", "1.0"))


def _hwdec(info: MediaInfo, hdr_mode: str, want_v: bool = True, speed: float = 1.0, path: Path | None = None,
           fps: float = 30.0) -> list[str]:
    """Input options that make decoding a clip cheap.
    Mac: an HDR HEVC file decodes on VideoToolbox when its tone-map runs there too (the 10-bit software decode was
    the biggest CPU cost of a B-roll shard; the software HDR fallback "sw" decodes in software as well).
    Linux with an NVIDIA GPU: H.264/HEVC/AV1/VP9 decode on NVDEC (keyframes of a 24-min HEVC clip: 74 s on the CPU,
    3.6 s on the 3050; ffmpeg falls back to software by itself when the GPU can't take a stream).
    Both: a timelapse fast enough that the output needs a frame less often than the source has keyframes (an
    iPhone writes one every ~0.93 s; 60x at 30 fps wants one every 2 s) decodes the keyframes only, instead of
    every frame of an hour of footage. The frame grid (_grid_chain) clones and drops as usual."""
    if not want_v:
        return []
    out: list[str] = []
    codec = (info.codec or "").lower()
    if hw.IS_MAC:
        if hdr_mode == "vt" and info.hdr and codec in ("hevc", "h265"):
            out += hw.hwdec_args()
    elif codec in ("h264", "hevc", "h265", "av1", "vp9") and hw.encoder() == "nvenc" \
            and not getattr(_no_gpu_decode, "on", False) and not _cpu_only.is_set():
        out += ["-hwaccel", "cuda"]
    if speed > 1 and path is not None:
        gop = hw.keyframe_interval(path)
        if gop and speed / fps >= gop * KEYFRAMES_ONLY_MARGIN - 1e-3:
            # on the GPU the decoder skips them (exact timestamps); on the CPU that is as slow as decoding
            # everything (48 s vs 9 s for an 11-minute clip), so the demuxer drops the other packets instead
            # (its frames come out stamped up to 0.17 s early: _on_keyframes leaves room for that)
            out += ["-skip_frame", "nokey"] if "-hwaccel" in out else ["-discard:v", "nokey"]
    return out
def lens_params(override, cam: str, lenses: list) -> tuple[float, float] | None:
    """The (k1, k2) barrel-distortion correction for a picture: the clip's own setting (a tuple), nothing
    for "off", else the config `lenses` entry matching the camera label it was recorded with."""
    if override == "off":
        return None
    if isinstance(override, tuple):
        k1, k2 = override
    else:
        hit = lens_for(cam, lenses)
        if not hit:
            return None
        k1, k2 = float(hit.get("k1") or 0.0), float(hit.get("k2") or 0.0)
    if abs(k1) < 1e-6 and abs(k2) < 1e-6:
        return None
    return (k1, k2)


def lens_filter(k: tuple[float, float] | None) -> str:
    """ffmpeg `lenscorrection` for (k1, k2); negative k1 straightens a wide-angle webcam's barrel distortion."""
    if not k:
        return ""
    return f"lenscorrection=k1={k[0]:.4f}:k2={k[1]:.4f}:i=bilinear"


def _fit(iw: int, ih: int, W: int, H: int) -> tuple[int, int]:
    if iw <= 0 or ih <= 0:
        return W, H
    r = min(W / iw, H / ih)
    return _even(iw * r), _even(ih * r)


def region(box: tuple | None, W: int, H: int, aspect: float | None = None) -> tuple[int, int, int, int]:
    """Pixel rectangle (left, top, width, height) for a box given as frame fractions (centre x/y,
    width, height). A missing height follows `aspect` (height / width of the picture)."""
    if not box:
        return 0, 0, W, H
    x, y, w, h = box
    bw = max(2, _even(w * W))
    bh = max(2, _even(h * H)) if h is not None else max(2, _even(bw * (aspect if aspect else H / W)))
    return int(round(x * W - bw / 2)), int(round(y * H - bh / 2)), bw, bh


def pip_rect(pip: Pip, info: MediaInfo, W: int, H: int) -> tuple[int, int, int, int]:
    aspect = info.height / info.width if info.width and info.height else 9 / 16
    left, top, pw, ph = region(pip.box, W, H, aspect)
    if pip.shape == "circle":
        ph = pw
        top = int(round(pip.box[1] * H - ph / 2))
    return left, top, pw, ph


def polish_on(p: Project, setting: str, mic: str = "") -> bool:
    """Does this clip / narration get the voice polish? on/off say so; auto follows the vlog's audio.polish,
    except that a take recorded with a good microphone (`mic`, see media.good_mic) stays as recorded."""
    if setting == "on":
        return True
    if setting == "off":
        return False
    return bool(p.audio.polish) and not media.good_mic(mic)


def _atempo(speed: float) -> str:
    """Chain atempo filters so every factor stays in [0.5, 100]."""
    parts = []
    s = speed
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    while s > 100:
        parts.append("atempo=100")
        s /= 100
    parts.append(f"atempo={s:.4f}")
    return ",".join(parts)


def _hexcolor(s: str) -> str:
    return "0x" + s.strip().lstrip("#")[:6]


def sound_chain(p: Project, src: Path, src_in: float, src_out: float, speed: float, volume: float, channel: str,
                polish_setting: str, mic: str, add_input, raw: str) -> tuple[str, list[str]]:
    """The filters that turn a file's sound (ffmpeg stream `raw`, e.g. "3:a", decoded from `src_in`) into the
    conformed, level-matched, maybe polished stereo signal every clip and audio layer gets: returns
    (stream to read from, chain). With the polish on, the cached polished sound (media.polished_audio)
    is added as its own input and read instead, so the slow denoiser stays out of the graph."""
    achain = ["asetpts=PTS-STARTPTS"]
    ch = media.effective_channel(src, p.cache_dir, channel)
    polished = polish_on(p, polish_setting, mic)
    a_src, lift = raw, 1.0
    if polished:                     # voice polish: denoise / de-ess / EQ / compress, before any speed change
        chain, lufs = media.voice_filters(src, p.cache_dir, ch, p.audio.denoise)
        vf = media.polished_audio(src, p.cache_dir, ch, p.audio.denoise, build=False)
        if vf is not None:
            kv = add_input(["-ss", f"{src_in:.3f}", "-t", f"{src_out - src_in + 0.1:.3f}", "-i", str(vf)])
            a_src, lift = f"{kv}:a", 1.0 / media.VOICE_HEADROOM
        else:
            if ch in media.CHANNEL_PAN:      # one channel to both ears (a mic on one side only) / mono mix
                achain.append(media.CHANNEL_PAN[ch])
            achain.append(chain)
    else:
        if ch in media.CHANNEL_PAN:
            achain.append(media.CHANNEL_PAN[ch])
        lufs = media.measure_loudness(src, p.cache_dir, ch) if p.audio.match_levels else None
    if speed != 1.0:
        achain.append(_atempo(speed))
    achain.append(AUDIO_FMT)
    gain = media.level_gain_db(lufs, p.audio.target_lufs) if p.audio.match_levels else 0.0
    if volume != 1.0 or abs(gain) > 0.1 or lift != 1.0:
        achain.append(f"volume={volume * lift:.4g}*{10 ** (gain / 20):.4f}")
    if polished:
        achain.append(media.VOICE_LIMITER)
    return a_src, achain


def voice_jobs(p: Project, infos=None) -> list[tuple[Path, Path, str, float]]:
    """(file, cache dir, channel, denoise) for every clip and audio layer whose sound gets the voice polish in a render."""
    out, seen = [], set()
    items = [(s.src, s.channel, s.polish, s.mic) for s in p.timeline
             if s.kind == "clip" and not s.mute and s.volume > 0 and s.speed <= MUTE_ABOVE]
    items += [(v.file, v.channel, v.polish, v.mic) for v in p.voiceovers if v.volume > 0]
    items += [(b.file, b.channel, b.polish, b.mic) for b in p.videos if b.volume > 0 and b.speed <= MUTE_ABOVE]
    for rel, channel, setting, mic in items:
        if not polish_on(p, setting, mic):
            continue
        src = p.resolve(rel)
        if not src.exists():
            continue
        try:
            info = (infos or {}).get(rel) or probe(src, p.cache_dir)
        except Exception:
            continue
        if not info.has_audio:
            continue
        ch = media.effective_channel(src, p.cache_dir, channel)
        if (src, ch) not in seen:
            seen.add((src, ch))
            out.append((src, p.cache_dir, ch, p.audio.denoise))
    return out


def _duck(key: str, compressor: str, total: float) -> str:
    """`sidechaincompress` fed by `[key]`, written so the sound it ducks keeps its last second: the filter closes its
    output the moment its main input ends and throws away whatever of that input is still queued (1-2 s, varying from
    run to run with thread timing: an export's audio came out 28-29 s long under a 30 s picture). The main input is
    padded on without end (`apad`) so it never ends inside the filter, and the result is cut to `total` after it."""
    return f"apad[_dk{key}];[_dk{key}][{key}]{compressor},atrim=duration={total:.3f}"


def _delay(seconds: float) -> str:
    """Silence of `seconds` in front of a sound layer. ffmpeg 7.1's adelay stamps the silence it inserts with garbage
    timestamps when the input was seeked (-ss) — an AAC take's unlinked sound, a polished cache read from its in point —
    and everything downstream then drops the silence, so the layer plays at 0 instead of at its time (a saw over the
    intro, 2026-11-19). Re-stamping from the sample count right after it puts the layer where it belongs."""
    return f"adelay={int(round(seconds * 1000))}:all=1,asetpts=N/SR/TB"


_kf_after: dict[tuple, float | None] = {}


def _keyframe_after(path: Path, t: float) -> float | None:
    """When the first keyframe at or after `t` is shown (None: unknown, or none within 4 s)."""
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, int(st.st_mtime), round(t, 3))
    if key not in _kf_after:
        kf = None
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{max(0.0, t - 0.02):.3f}%+4",
                                "-show_entries", "packet=pts_time,flags", "-of", "csv=p=0", str(path)],
                               capture_output=True, text=True, timeout=30)
            for line in r.stdout.splitlines():
                parts = line.split(",")
                if len(parts) >= 2 and "K" in parts[1] and parts[0] not in ("", "N/A"):
                    pts = float(parts[0])
                    if pts >= t - 1e-3 and (kf is None or pts < kf):
                        kf = pts
        except (OSError, ValueError, subprocess.TimeoutExpired):
            kf = None
        _kf_after[key] = kf
    return _kf_after[key]


def _on_keyframes(path: Path, seek_at: float, step: float) -> float:
    """The seek point of a keyframes-only timelapse moved (by at most half a grid step: half an output frame)
    so the file's keyframes fall on the grid's ticks. The grid is anchored at the seek point; with a keyframe
    every step (28x for an iPhone) and the keyframes half a step off it, the smallest timestamp wobble puts
    two in one tick and none in the next, and every fourth output frame repeats."""
    kf = _keyframe_after(path, seek_at)
    if kf is None or step <= 0:
        return seek_at
    d = ((kf - seek_at) + step / 2) % step - step / 2
    new = seek_at + d
    return new if new >= 0 else new + step


def _lead_in(src_in: float, info, rate: float) -> tuple[float, float]:
    """Where to start reading a clip for a piece that begins at `src_in`, and how much lead-in that is: SEEK_BACK
    before the in point (a whole number of frames of the `rate` grid, so the grid anchored at the in point lands on
    whole ticks), and never past the last frame (the sound of a take can outlast its picture), so that the frame to
    show *at* the in point is always decoded even when the file has no frame right there."""
    back = SEEK_BACK
    if info is not None and getattr(info, "video_end", 0) and src_in - back > info.video_end - 1.0:
        back = src_in - (info.video_end - 1.0)
    back = math.ceil(back * rate - 1e-6) / rate
    if back > src_in:
        back = src_in
    return src_in - back, back


def _grid_chain(fps: float, speed: float, back: float, src_len: float) -> list[str]:
    """The head of a clip's video chain: the frame grid first (anchored at the seek point; a gap between a take's
    frames is filled by cloning, a faster clip is decimated *before* the costly conversions, a slower one gets the
    frames its slow motion needs), the last frame cloned on for as long as the piece needs if the footage stops short
    (even when it stopped before the in point), then the lead-in cut off on the grid: `back` is a whole number of
    grid steps (_lead_in), so the in point is a tick and a shard's piece and the whole piece share the same frames.
    fps leaves a coarse 1/rate timebase behind: settb restores a fine one before the speed change divides the stamps."""
    rate = fps / speed
    pad = int(math.ceil((back + src_len + 1.0) * rate)) + 2
    chain = [f"fps={rate:.6g}", f"tpad=stop={pad}:stop_mode=clone"]
    chain.append(f"trim=start={back:.4f}:end={back + src_len:.3f}" if back > 0 else f"trim=end={src_len:.3f}")
    return chain + ["settb=AVTB", "setpts=PTS-STARTPTS"]


def window_layout(layout: Layout, t0: float, t1: float) -> Layout:
    """The part of a layout between output times t0 and t1, re-based so t0 is 0: segments outside are
    dropped, the ones across an edge are clipped (`skip` = head cut off, `src_in`/`src_out` follow at the
    clip's speed). The window must not start inside a transition overlap or a title card
    (see no_split_zones), so the first segment simply comes in with a cut."""
    out: list[Placed] = []
    for pl in layout.placed:
        a, b = max(pl.start, t0), min(pl.end, t1)
        if round((b - t0) * layout.fps) - round((a - t0) * layout.fps) < 1:     # nothing of it on this window's frame grid
            continue
        skip = a - pl.start
        spd = (pl.seg.speed or 1.0) if pl.seg.kind == "clip" else 1.0
        keep_fade = skip <= 1e-6 and bool(out)      # its fade partner (the segment before) is in the window too
        out.append(Placed(seg=pl.seg, index=pl.index, start=a - t0, duration=b - a,
                          transition=pl.transition if keep_fade else "cut",
                          transition_duration=pl.transition_duration if keep_fade else 0.0,
                          info=pl.info, src_in=pl.src_in + skip * spd, src_out=pl.src_in + (skip + (b - a)) * spd,
                          skip=pl.skip + skip, cut_end=pl.cut_end + (pl.end - b)))
    return Layout(width=layout.width, height=layout.height, fps=layout.fps, placed=out, total=t1 - t0,
                  orientation=layout.orientation)


def build_plan(p: Project, mode: str = "final", hdr_mode: str = hw.DEFAULT_HDR_MODE, infos=None, *, window: tuple[float, float] | None = None,
               part: str = "both", output: Path | None = None, lenses: list | None = None) -> Plan:
    """mode: 'final' or 'preview' (half-res, fast encode). `window` = (t0, t1) renders just that stretch of
    the output timeline (a shard of a parallel export, see render_parallel); `part` = both | video | audio
    picks the streams built (a shard is video only, the whole sound is one audio pass). `lenses`: the config's
    camera lens corrections (default: read from the config file)."""
    infos = infos if infos is not None else probe_project(p)
    # an HDR export (HLG 10-bit): no tone-map on the HDR clips, the SDR sources mapped into HLG, a 10-bit graph
    hdr_out = bool(mode == "final" and p.output.hdr)
    PIX = HLG_PIX if hdr_out else "yuv420p"
    OVF = ":format=yuv420p10" if hdr_out else ""        # overlay keeps the 10-bit picture (its default is 8-bit)
    if lenses is None:
        try:
            lenses = Config.load().lenses
        except Exception:
            lenses = []
    scale = 0.5 if mode == "preview" else 1.0
    full = compute_layout(p, infos, scale=scale)
    st = p.style
    warnings: list[str] = []
    if not full.placed:
        raise ValueError("timeline is empty")
    want_v, want_a = part != "audio", part != "video"
    t0, t1 = window if window else (0.0, full.total)
    layout = window_layout(full, t0, t1) if window else full
    if not layout.placed:
        raise ValueError(f"nothing between {t0:.3f} and {t1:.3f}")
    first, last = t0 <= 1e-6, t1 >= full.total - 1e-6     # the global fades belong to the first / last window
    W, H, FPS = layout.width, layout.height, layout.fps

    inputs: list[str] = []
    filters: list[str] = []
    n_in = 0

    def add_input(args: list[str]) -> int:
        nonlocal n_in
        inputs.extend(args)
        n_in += 1
        return n_in - 1

    def png_frames(k: int, fades: list[str], extra: str, label: str) -> None:
        """A PNG input (RGBA, sRGB) as frames to lay over the picture. In an HDR export its colours are first
        mapped into HLG (white at 203 nits) with the alpha kept aside (zimg does not carry alpha; alphamerge is
        8-bit, which is plenty for graphics), so titles and captions sit at SDR brightness on an HDR screen."""
        chain = "".join("," + x for x in fades) + extra
        if not hdr_out:
            filters.append(f"[{k}:v]format=rgba{chain}[{label}]")
            return
        filters.append(f"[{k}:v]format=rgba{chain},split[{label}c][{label}a]")
        filters.append(f"[{label}a]alphaextract[{label}al]")
        filters.append(f"[{label}c]{TO_HLG_RGB},format=yuv420p[{label}cc]")
        filters.append(f"[{label}cc][{label}al]alphamerge[{label}]")

    # a video-only run never decodes the sound and an audio-only run never decodes the pictures
    only = ["-an"] if not want_a else (["-vn"] if not want_v else [])

    v_labels: list[str] = []
    a_labels: list[str] = []
    any_hdr = False

    for pl in layout.placed:
        s, i = pl.seg, pl.index
        dur = pl.duration
        # every segment yields exactly the frames between its rounded start and end on the output's frame
        # grid (`exact`): the cut points then never drift from the audio, and a parallel render's shards
        # line up frame for frame with a single pass (fps alone rounds each segment up on its own)
        nf = max(1, int(round(pl.end * FPS)) - int(round(pl.start * FPS)))
        # (tpad clones the last frame for as long as the footage falls short of the piece: a take whose picture
        # ends before its sound, or a seek inside a frame gap, would otherwise leave the piece short and every
        # later picture early against the sound)
        exact = f"fps={FPS},tpad=stop={nf}:stop_mode=clone,trim=end_frame={nf},fps={FPS}"
        if s.kind == "title" and not want_v:
            filters.append(f"anullsrc=r=48000:cl=stereo:d={dur:.3f}[a{i}]")
        elif s.kind == "title":
            bg, fg = s.bg or st.title_bg, s.fg or st.title_fg
            image = None
            if s.image:
                image = p.resolve(s.image)
                if not image.exists():
                    warnings.append(f"card image not found: {s.image}")
                    image = None
            png = titles.render_title_card(p.cache_dir, W, H, s.text, s.subtitle, font=st.font, bg=bg,
                                           fg=fg, accent=st.title_accent, layout=s.layout, kicker=s.kicker,
                                           image=image, fit=s.fit)
            k = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{dur + 0.25:.3f}", "-i", str(png)])
            tf = min(st.title_fade, dur / 3)
            fade = ""
            if tf > 0 and image is None:   # text cards fade their text in/out; image cards are joined by transitions
                c = _hexcolor(bg)
                fade = f",fade=t=in:st=0:d={tf:.3f}:c={c},fade=t=out:st={dur - tf:.3f}:d={tf:.3f}:c={c}"
            # NB: `fps` must come after trim/setpts/fade, or the stream loses its constant frame rate and xfade refuses it
            card = f"{TO_HLG_RGB},format={PIX}" if hdr_out else "format=yuv420p"
            filters.append(f"[{k}:v]{card},setsar=1,trim=duration={dur + 0.25:.3f},setpts=PTS-STARTPTS{fade},{exact},settb=AVTB[v{i}]")
            if want_a:
                filters.append(f"anullsrc=r=48000:cl=stereo:d={dur:.3f}[a{i}]")
        else:
            info = pl.info
            assert info is not None
            src = p.resolve(s.src)
            # read from SEEK_BACK before the in point so the frame shown *at* the in point is there even when the file
            # has no frame between (fps clones it across the gap); trim takes the lead-in off again on the frame grid
            seek_at, back = _lead_in(pl.src_in, info, FPS / s.speed) if want_v else (pl.src_in, 0.0)
            tone = info.hdr and hdr_mode != "none" and not hdr_out        # HDR footage tone-mapped for an SDR export
            dec = _hwdec(info, hdr_mode if tone else "none", want_v, s.speed, src, FPS)
            if "nokey" in dec and seek_at > 0:
                seek_at = _on_keyframes(src, seek_at, s.speed / FPS)
            seek = ["-ss", f"{seek_at:.3f}"] if seek_at > 0 else []
            src_len = (pl.src_out - pl.src_in) + 0.25 * s.speed
            k = add_input(only + dec + seek + ["-t", f"{src_len + back:.3f}", "-i", str(src)])
            vchain = _grid_chain(FPS, s.speed, back, src_len)
            if s.speed != 1.0:
                vchain.append(f"setpts=PTS/{s.speed:.6g}")
                vchain.append(f"fps={FPS}")
            # the picture fills the frame, or the box it was given (screen + camera layouts)
            bx, by, bw, bh = region(s.box, W, H)
            fw, fh = _fit(info.width, info.height, bw, bh)
            # wide-angle webcam: straighten the barrel distortion at the source resolution, before scaling
            # (an HDR source goes through the tone-map first: lenscorrection is 8-bit only)
            lens = lens_filter(lens_params(s.lens, s.cam, lenses))
            if lens and not info.hdr:
                vchain.append(lens)
            if tone:
                any_hdr = True
                vchain.append(_hdr_chain(hdr_mode, fw, fh).rstrip(","))
                if lens:
                    vchain.append(lens)
            elif info.hdr and hdr_out and _hdr_passthrough(info):
                vchain.append(_hdr_passthrough(info).rstrip(","))
            if s.fit == "cover":
                vchain.append(f"scale={bw}:{bh}:force_original_aspect_ratio=increase:flags=bicubic,crop={bw}:{bh}")
                fw, fh = bw, bh
            else:
                vchain.append(f"scale={fw}:{fh}:flags=bicubic")
            if (fw, fh) != (W, H):
                ox, oy = bx + (bw - fw) // 2, by + (bh - fh) // 2
                if p.style.backdrop == "blur" and s.box is None and (fw < W * 0.92 or fh < H * 0.92):
                    # an upright phone clip in a landscape vlog (or the other way round): the bars get the same
                    # picture, filled, blurred and dimmed, instead of black. Blurred at 1/8 size: nearly free.
                    sw, sh = max(2, W // 8 // 2 * 2), max(2, H // 8 // 2 * 2)
                    vchain.append(f"split=2[fg{i}][bk{i}];[bk{i}]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                                  f"crop={sw}:{sh},boxblur=6:2,eq=brightness=-0.10:saturation=0.85,"
                                  f"scale={W}:{H}:flags=bilinear,setsar=1[bb{i}];[bb{i}][fg{i}]overlay={ox}:{oy}")
                else:
                    vchain.append(f"pad={W}:{H}:{ox}:{oy}:color=black")
            if hdr_out and not info.hdr:
                vchain.append(TO_HLG_YUV)
            vchain.append(f"setsar=1,format={PIX},trim=duration={dur + 0.25:.3f},setpts=PTS-STARTPTS,{exact}")
            if want_v:
                filters.append(f"[{k}:v]{','.join(vchain)}[vb{i}]")
            cur = f"vb{i}"
            # picture in picture: a second clip in a box over this one, in sync (pip time = source time + offset)
            pip, pinfo, pip_audio = s.pip, None, None
            if pip and not pip.hidden:
                ppath = p.resolve(pip.src)
                if not ppath.exists():
                    warnings.append(f"inset clip not found: {pip.src}")
                else:
                    pinfo = probe(ppath, p.cache_dir)
                    if not pinfo.has_video:
                        pinfo = None
            if pinfo is not None:
                px, py, pw, ph = pip_rect(pip, pinfo, W, H)
                rate = s.speed * (pip.speed or 1.0)        # the inset runs at its own speed on top of the clip's
                pin = pip.time(pl.src_in)
                pseek, pback = _lead_in(max(0.0, pin), pinfo, FPS / rate) if want_v else (max(0.0, pin), 0.0)     # lead-in, as for the clip above
                seek = ["-ss", f"{pseek:.3f}"] if pseek > 0 else []
                psrc_len = (pl.src_out - pl.src_in) * (pip.speed or 1.0) + max(0.0, -pin) + 0.5
                ptone = pinfo.hdr and hdr_mode != "none" and not hdr_out
                kp = add_input(only + _hwdec(pinfo, hdr_mode if ptone else "none", want_v, rate, ppath, FPS) + seek + ["-t", f"{psrc_len + pback:.3f}", "-i", str(ppath)])
                # where (in output seconds from the clip's start) the inset's footage runs out; past that
                # it dissolves away over PIP_FADE and the clip shows again
                pend = (pinfo.duration - pin) / rate if pinfo.duration and rate > 0 else dur
                ends_early = pend < dur - 0.05
                pdur = min(dur, max(0.1, pend)) if ends_early else dur
                pfade = f"fade=t=out:st={max(0.0, pdur - PIP_FADE):.3f}:d={min(PIP_FADE, pdur):.3f}:alpha=1"
                if pip.volume > 0 and pinfo.has_audio and rate <= MUTE_ABOVE:
                    pip_audio = (kp, pin, rate, pip.volume, pdur if ends_early else None, pback)   # mixed into the clip's sound below
            if pinfo is not None and want_v:
                covers = px <= 0 and py <= 0 and px + pw >= W and py + ph >= H     # B-roll: covers the picture
                pchain = _grid_chain(FPS, rate, pback, psrc_len)
                if pin < 0:            # the inset's file starts after the clip's in point: hold its first frame until then
                    pchain.append(f"tpad=start_duration={-pin:.3f}:start_mode=clone")
                if rate != 1.0:        # (decimated above, before the tone-map / scale below see the frames)
                    pchain.append(f"setpts=PTS/{rate:.6g}")
                    pchain.append(f"fps={FPS}")
                plens = lens_filter(lens_params(None, pip.cam, lenses))   # the camera as the inset of a screen take
                if plens and not pinfo.hdr:
                    pchain.append(plens)
                if ptone:
                    any_hdr = True
                    pchain.append(_hdr_chain(hdr_mode, *_fit(pinfo.width, pinfo.height, pw, ph)).rstrip(","))
                    if plens:
                        pchain.append(plens)
                elif pinfo.hdr and hdr_out and _hdr_passthrough(pinfo):
                    pchain.append(_hdr_passthrough(pinfo).rstrip(","))
                if pip.fit == "contain":
                    qw, qh = _fit(pinfo.width, pinfo.height, pw, ph)
                    pchain.append(f"scale={qw}:{qh}:flags=bicubic,pad={pw}:{ph}:(ow-iw)/2:(oh-ih)/2:color=black")
                else:
                    pchain.append(f"scale={pw}:{ph}:force_original_aspect_ratio=increase:flags=bicubic,crop={pw}:{ph}")
                if hdr_out and not pinfo.hdr:
                    pchain.append(TO_HLG_YUV)
                pchain.append(f"setsar=1,format={PIX},trim=duration={pdur:.3f},setpts=PTS-STARTPTS,fps={FPS}")
                radius = max(2, int(min(W, H) * 0.02))
                # when the footage runs out early the inset (and its shadow) dissolve out and the overlay
                # ends (eof_action=pass: the clip shows again); otherwise the last frame stays up to the end
                eof = "pass" if ends_early else "repeat"
                if covers:                     # no mask, no shadow: the inset simply replaces the picture
                    filters.append(f"[{kp}:v]{','.join(pchain)}" + (f",format=yuva420p,{pfade}" if ends_early else "") + f"[pa{i}]")
                    filters.append(f"[{cur}][pa{i}]overlay=0:0:eof_action={eof}{OVF}[pp{i}]")
                    cur = f"pp{i}"
                else:
                    if pip.shape in ("round", "circle"):
                        km = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{pdur:.3f}",
                                        "-i", str(titles.render_pip_mask(p.cache_dir, pw, ph, pip.shape, radius))])
                        filters.append(f"[{kp}:v]{','.join(pchain)}[pv{i}]")
                        filters.append(f"[{km}:v]format=gray,fps={FPS}[pm{i}]")
                        filters.append(f"[pv{i}][pm{i}]alphamerge" + (f",{pfade}" if ends_early else "") + f"[pa{i}]")
                    else:
                        filters.append(f"[{kp}:v]{','.join(pchain)}" + (f",format=yuva420p,{pfade}" if ends_early else "") + f"[pa{i}]")
                    ks = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{pdur:.3f}",
                                    "-i", str(titles.render_pip_shadow(p.cache_dir, W, H, px, py, pw, ph, pip.shape, radius))])
                    filters.append(f"[{ks}:v]format=yuva420p,fps={FPS}" + (f",{pfade}" if ends_early else "") + f"[psh{i}]")
                    filters.append(f"[{cur}][psh{i}]overlay=0:0:eof_action=pass{OVF}[ps{i}]")
                    filters.append(f"[ps{i}][pa{i}]overlay={px}:{py}:eof_action={eof}{OVF}[pp{i}]")
                    cur = f"pp{i}"
            # captions/overlays
            ovs = list(s.overlays)
            if s.caption:
                ovs.insert(0, Overlay(text=s.caption, at=0.0, duration=None))
            for j, ov in enumerate(ovs if want_v else []):
                # overlay times are output seconds into the whole clip piece; this may be a window into it
                # (pl.skip cut off its head, pl.cut_end its tail), so a text that starts or ends outside the
                # window shows from the edge without fading there
                a0 = ov.at - pl.skip
                b0 = (dur + pl.cut_end) if ov.duration is None else a0 + ov.duration
                a, b = max(0.0, min(a0, dur)), max(0.0, min(b0, dur))
                if b - a < 0.1:
                    continue
                png = titles.render_caption(p.cache_dir, W, H, ov.text, font=st.font, bg=st.caption_bg,
                                            fg=st.caption_fg, position=ov.position, style=ov.style)
                ko = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{dur:.3f}", "-i", str(png)])
                f_in = min(0.3, (b - a) / 3)
                fades = []
                if a0 >= -1e-3:
                    fades.append(f"fade=t=in:st={a:.3f}:d={f_in:.3f}:alpha=1")
                if b0 <= dur + 1e-3:
                    fades.append(f"fade=t=out:st={b - f_in:.3f}:d={f_in:.3f}:alpha=1")
                png_frames(ko, fades, "", f"ov{i}_{j}")
                filters.append(
                    f"[{cur}][ov{i}_{j}]overlay=0:0:eof_action=pass:enable='between(t,{a:.3f},{b:.3f})'{OVF}[vo{i}_{j}]")
                cur = f"vo{i}_{j}"
            if want_v:
                filters.append(f"[{cur}]settb=AVTB[v{i}]")
            if want_a:
                # audio (the clip's own; an inset's sound, if it has any turned on, is mixed in after)
                a_main = f"a{i}m" if pip_audio else f"a{i}"
                if info.has_audio and not s.mute and s.volume > 0 and s.speed <= MUTE_ABOVE:
                    a_src, achain = sound_chain(p, src, pl.src_in, pl.src_out, s.speed, s.volume, s.channel, s.polish, s.mic,
                                                add_input, f"{k}:a")
                    if back > 0 and a_src == f"{k}:a":       # the sound read along with the picture carries the lead-in too
                        achain.insert(0, f"atrim=start={back:.3f}")
                    achain.append(f"atrim=duration={dur:.3f},asetpts=PTS-STARTPTS,apad=whole_dur={dur:.3f}")
                    filters.append(f"[{a_src}]{','.join(achain)}[{a_main}]")
                else:
                    filters.append(f"anullsrc=r=48000:cl=stereo:d={dur:.3f}[{a_main}]")
                if pip_audio:
                    kp, pin, rate, vol, pend_, pback = pip_audio
                    pch = ([f"atrim=start={pback:.3f}"] if pback > 0 else []) + ["asetpts=PTS-STARTPTS"]
                    if pin < 0:
                        pch.append(_delay(-pin))
                    pch_ = media.effective_channel(ppath, p.cache_dir, "auto")
                    if pch_ in media.CHANNEL_PAN:
                        pch.append(media.CHANNEL_PAN[pch_])
                    if rate != 1.0:
                        pch.append(_atempo(rate))
                    # level-matched like a clip (ambient sound under the picture sits at `vol` of the target level)
                    plufs = media.measure_loudness(ppath, p.cache_dir, pch_) if p.audio.match_levels else None
                    pgain = media.level_gain_db(plufs, p.audio.target_lufs) if p.audio.match_levels else 0.0
                    pch += [AUDIO_FMT, f"volume={vol:.3f}*{10 ** (pgain / 20):.4f}"]
                    if pend_ is not None:          # its sound fades with its picture
                        pch.append(f"afade=t=out:st={max(0.0, pend_ - PIP_FADE):.3f}:d={min(PIP_FADE, pend_):.3f}")
                    pch.append(f"atrim=duration={dur:.3f},asetpts=PTS-STARTPTS,apad=whole_dur={dur:.3f}")
                    filters.append(f"[{kp}:a]{','.join(pch)}[ap{i}]")
                    filters.append(f"[{a_main}][ap{i}]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a{i}]")
        v_labels.append(f"v{i}")
        a_labels.append(f"a{i}")

    # join segments: runs of cut-joined segments go through ONE concat filter with video and
    # audio together (ffmpeg pads the shorter stream per segment, keeping A/V in sync); runs are
    # joined to each other with xfade / acrossfade.
    groups: list[list[int]] = [[0]]
    for n, pl in enumerate(layout.placed[1:], start=1):
        if pl.transition == "cut" or pl.transition_duration <= 0:
            groups[-1].append(n)
        else:
            groups.append([n])

    def join_group(gi: int, idxs: list[int]) -> tuple[str, str]:
        if len(idxs) == 1:
            return v_labels[idxs[0]], a_labels[idxs[0]]
        ins = "".join((f"[{v_labels[i]}]" if want_v else "") + (f"[{a_labels[i]}]" if want_a else "") for i in idxs)
        outs = (f"[gv{gi}]" if want_v else "") + (f"[ga{gi}]" if want_a else "")
        filters.append(f"{ins}concat=n={len(idxs)}:v={int(want_v)}:a={int(want_a)}{outs}")
        return f"gv{gi}", f"ga{gi}"

    V, A = join_group(0, groups[0])
    acc = sum(layout.placed[i].duration for i in groups[0])
    for gi, idxs in enumerate(groups[1:], start=1):
        gv, ga = join_group(gi, idxs)
        pl = layout.placed[idxs[0]]
        d = pl.transition_duration
        kind = "fadeblack" if pl.transition == "dip" else "fade"
        if want_v:
            filters.append(f"[{V}][{gv}]xfade=transition={kind}:duration={d:.3f}:offset={acc - d:.3f}[V{gi}]")
        if want_a:
            filters.append(f"[{A}][{ga}]acrossfade=d={d:.3f}:c1=tri:c2=tri[A{gi}]")
        acc += sum(layout.placed[i].duration for i in idxs) - d
        V, A = f"V{gi}", f"A{gi}"
    total = layout.total

    def timed_overlay(tag: str, n: int, png: Path, at_abs: float, hold: float, fd: float) -> None:
        """A PNG over the picture from output time `at_abs` for `hold` seconds, fading in and out over
        `fd` — clipped to this window (no fade at an edge the overlay runs across)."""
        nonlocal V
        a0 = at_abs - t0
        b0 = a0 + hold
        a, b = max(0.0, a0), min(total, b0)
        d = b - a
        if d < 0.05:
            return
        k = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}", "-i", str(png)])
        fd = min(fd, hold / 3)
        fades = []
        if fd > 0 and a0 >= -1e-3:
            fades.append(f"fade=t=in:st=0:d={fd:.3f}:alpha=1")
        if fd > 0 and b0 <= total + 1e-3:
            fades.append(f"fade=t=out:st={d - fd:.3f}:d={fd:.3f}:alpha=1")
        png_frames(k, fades, f",setpts=PTS-STARTPTS+{a:.3f}/TB", f"{tag}{n}")
        filters.append(f"[{V}][{tag}{n}]overlay=0:0:eof_action=pass:enable='between(t,{a:.3f},{b:.3f})'{OVF}[V{tag}{n}]")
        V = f"V{tag}{n}"

    # videos over the video (the track above the main one, project.videos): each covers the picture for its
    # stretch of the timeline while the main track's sound carries on. A layer in this window yields exactly the
    # frames fa..fb-1 of the window's grid (so a shard's part and the whole agree frame for frame), stamped 0.4
    # of a frame early: the overlay then pairs output frame n with layer frame n whatever microsecond rounding
    # the joined picture's stamps picked up, and `enable` switches it on for exactly those frames.
    for n, b in enumerate(p.videos if want_v else []):
        bpath = p.resolve(b.file)
        if not bpath.exists():
            warnings.append(f"video over the video not found: {b.file}")
            continue
        try:
            binfo = probe(bpath, p.cache_dir)
        except Exception:
            warnings.append(f"video over the video {b.id}: cannot read {b.file}")
            continue
        if not binfo.has_video:
            continue
        spd = b.speed or 1.0
        b_in = max(0.0, min(b.src_in, binfo.duration))
        b_out = binfo.duration if b.src_out is None else max(b_in, min(b.src_out, binfo.duration))
        end_abs = min(full.total, b.at + (b_out - b_in) / spd)
        # on the output's frame grid, in whole frames from the start of the vlog: the layer is frames F0..F1-1,
        # this window shows Fa..Fe-1 of them, and frame Fa plays the file from (Fa - F0) frames in — the same in a
        # shard as in a single pass, wherever the window starts
        F0, F1 = int(round(b.at * FPS)), int(round(end_abs * FPS))
        w0 = int(round(t0 * FPS))
        Fa, Fe = max(F0, w0), min(F1, int(round(t1 * FPS)))
        fa, fb = Fa - w0, Fe - w0
        nf = fb - fa
        if nf < 1:
            continue
        ldur = nf / FPS
        src_a = b_in + (Fa - F0) / FPS * spd
        seek_at, back = _lead_in(src_a, binfo, FPS / spd)
        dec = _hwdec(binfo, hdr_mode, True, spd, bpath, FPS)
        if "nokey" in dec and seek_at > 0:
            seek_at = _on_keyframes(bpath, seek_at, spd / FPS)
        src_len = ldur * spd + 0.25 * spd
        kb = add_input(["-an"] + dec + (["-ss", f"{seek_at:.3f}"] if seek_at > 0 else []) + ["-t", f"{src_len + back:.3f}", "-i", str(bpath)])
        chain = _grid_chain(FPS, spd, back, src_len)
        if spd != 1.0:
            chain += [f"setpts=PTS/{spd:.6g}", f"fps={FPS}"]
        blens = lens_filter(lens_params(b.lens, b.cam, lenses))
        hdr = binfo.hdr and hdr_mode != "none"
        fw, fh = _fit(binfo.width, binfo.height, W, H)
        if blens and not hdr:
            chain.append(blens)
        if hdr:
            any_hdr = True
            chain.append(_hdr_chain(hdr_mode, fw, fh).rstrip(","))
            if blens:
                chain.append(blens)
        # in a frame on the picture (him in a corner while the footage plays), or over the whole of it
        bx = by = 0
        boxed = b.box is not None
        if boxed:
            bx, by, bw_, bh_ = pip_rect(Pip(src=b.file, box=b.box, fit="cover", shape=b.shape), binfo, W, H)
            chain.append(f"scale={bw_}:{bh_}:force_original_aspect_ratio=increase:flags=bicubic,crop={bw_}:{bh_}")
        elif b.fit == "cover":
            chain.append(f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=bicubic,crop={W}:{H}")
        else:
            chain.append(f"scale={fw}:{fh}:flags=bicubic")
            if (fw, fh) != (W, H):
                ox, oy = (W - fw) // 2, (H - fh) // 2
                if p.style.backdrop == "blur" and (fw < W * 0.92 or fh < H * 0.92):
                    sw, sh = max(2, W // 8 // 2 * 2), max(2, H // 8 // 2 * 2)
                    chain.append(f"split=2[bfg{n}][bbk{n}];[bbk{n}]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
                                 f"crop={sw}:{sh},boxblur=6:2,eq=brightness=-0.10:saturation=0.85,"
                                 f"scale={W}:{H}:flags=bilinear,setsar=1[bbb{n}];[bbb{n}][bfg{n}]overlay={ox}:{oy}")
                else:
                    chain.append(f"pad={W}:{H}:{ox}:{oy}:color=black")
        chain.append(f"setsar=1,format=yuv420p,trim=duration={ldur + 0.25:.3f},setpts=PTS-STARTPTS,"
                     f"fps={FPS},tpad=stop={nf}:stop_mode=clone,trim=end_frame={nf},fps={FPS}")
        fd = min(b.fade, (end_abs - b.at) / 3)
        fades = []
        if fd > 0.02:              # a dissolve in / out, only at the layer's own ends (not where a window cuts it)
            if b.at >= t0 - 1e-3:
                fades.append(f"fade=t=in:st=0:d={fd:.3f}:alpha=1")
            if end_abs <= t1 + 1e-3:
                fades.append(f"fade=t=out:st={max(0.0, ldur - fd):.3f}:d={fd:.3f}:alpha=1")
        shift = f"settb=AVTB,setpts=PTS+{(fa - 0.4) / FPS:.6f}/TB"
        # (eof_action=repeat: at the layer's end ffmpeg's framesync drops a `pass` input one tick after its last
        # stamp, i.e. before the output frame that belongs to it; `enable` is what ends the layer)
        on = f"eof_action=repeat:enable='between(t,{(fa - 0.5) / FPS:.5f},{(fb - 0.5) / FPS:.5f})'"
        if boxed:                  # rounded corners (a mask) and a soft shadow under it, like an inset's
            radius = max(2, int(min(W, H) * 0.02))
            if b.shape in ("round", "circle"):
                km = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{ldur:.3f}",
                                "-i", str(titles.render_pip_mask(p.cache_dir, bw_, bh_, b.shape, radius))])
                filters.append(f"[{kb}:v]{','.join(chain)}[blv{n}]")
                filters.append(f"[{km}:v]format=gray,fps={FPS}[blm{n}]")
                filters.append(f"[blv{n}][blm{n}]alphamerge{''.join(',' + x for x in fades)},{shift}[bl{n}]")
            else:
                filters.append(f"[{kb}:v]{','.join(chain)},format=yuva420p{''.join(',' + x for x in fades)},{shift}[bl{n}]")
            ks = add_input(["-loop", "1", "-framerate", str(FPS), "-t", f"{ldur:.3f}",
                            "-i", str(titles.render_pip_shadow(p.cache_dir, W, H, bx, by, bw_, bh_, b.shape, radius))])
            filters.append(f"[{ks}:v]format=yuva420p,fps={FPS}{''.join(',' + x for x in fades)},{shift}[bls{n}]")
            filters.append(f"[{V}][bls{n}]overlay=0:0:{on}[Vbs{n}]")
            V = f"Vbs{n}"
        else:
            if fades:
                chain.append("format=yuva420p," + ",".join(fades))
            chain.append(shift)
            filters.append(f"[{kb}:v]{','.join(chain)}[bl{n}]")
        filters.append(f"[{V}][bl{n}]overlay={bx}:{by}:{on}[Vbl{n}]")
        V = f"Vbl{n}"

    # pictures over the video (the images track), stacked in list order, each fading in and out
    for n, im in enumerate(p.images):
        src = p.resolve(im.file)
        if not src.exists():
            warnings.append(f"image not found: {im.file}")
            continue
        if want_v and im.at < full.total:
            timed_overlay("im", n, titles.render_layer(p.cache_dir, W, H, src, im.box, im.fit),
                          max(0.0, im.at), min(im.duration, full.total - max(0.0, im.at)), im.fade)

    # music credits: small attribution text in a corner when a song first comes in
    for n, (text, at, hold, pos) in enumerate(credit_spans(p, full) if want_v else []):
        if min(hold, full.total - at) < 0.3:
            continue
        timed_overlay("cr", n, titles.render_credit(p.cache_dir, W, H, text, font=st.font, position=pos),
                      at, min(hold, full.total - at), 0.4)

    # global video fades (the first / last window of a parallel render carry them)
    vf = []
    if st.fade_in > 0 and first:
        vf.append(f"fade=t=in:st=0:d={min(st.fade_in, full.total / 2):.3f}")
    if st.fade_out > 0 and last:
        fo = min(st.fade_out, full.total / 2)
        vf.append(f"fade=t=out:st={total - fo:.3f}:d={fo:.3f}")
    vf.append(f"format={PIX}," + (HLG_TAGS if hdr_out else "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"))
    if want_v:
        filters.append(f"[{V}]{','.join(vf)}[vout]")

    if want_a:
        # voiceovers (narration layers), mixed over the segment audio with optional ducking
        vos = [v for v in p.voiceovers if p.resolve(v.file).exists() and v.at < total]
        # a video over the video with its own sound turned up plays it like an unlinked clip's sound
        vos += [Voiceover(file=b.file, at=b.at, volume=b.volume, duck_clips=False, polish=b.polish, kind="clip",
                          src_in=b.src_in, src_out=b.src_out, speed=b.speed, channel=b.channel, mic=b.mic, id=b.id)
                for b in p.videos if b.volume > 0 and p.resolve(b.file).exists() and b.at < total]
        for v in p.voiceovers:
            if not p.resolve(v.file).exists():
                warnings.append(f"voiceover file not found: {v.file}")
        if vos:
            labels = []
            for n, v in enumerate(vos):
                vf = p.resolve(v.file)
                try:
                    vinfo = probe(vf, p.cache_dir)
                except Exception:
                    warnings.append(f"audio layer {v.id}: cannot read {v.file}")
                    continue
                if not vinfo.has_audio or v.volume <= 0:
                    continue
                # narration or a clip's sound unlinked from its picture: the part of the file from in to out (a
                # split layer is two such parts), at its speed, heard through its channel setting like a clip
                a0 = max(0.0, min(v.src_in, vinfo.duration))
                b0 = vinfo.duration if v.src_out is None else max(a0, min(v.src_out, vinfo.duration))
                if b0 - a0 < 0.05 or v.speed > MUTE_ABOVE:
                    continue
                kv = add_input(["-vn"] + (["-ss", f"{a0:.3f}"] if a0 > 0 else []) + ["-t", f"{b0 - a0:.3f}", "-i", str(vf)])
                a_src, chain = sound_chain(p, vf, a0, b0, v.speed, v.volume, v.channel, v.polish, v.mic, add_input, f"{kv}:a")
                chain.append(f"atrim=duration={(b0 - a0) / v.speed:.3f}")      # ends at its out point (the inputs read a little spare)
                chain += [_delay(v.at), f"atrim=duration={total:.3f}", f"apad=whole_dur={total:.3f}"]
                filters.append(f"[{a_src}]{','.join(chain)}[vo{n}]")
                labels.append(f"vo{n}")
            if not labels:
                pass
            elif len(labels) == 1:
                filters.append(f"[{labels[0]}]anull[vobus]")
            else:
                filters.append("".join(f"[{l}]" for l in labels) + f"amix=inputs={len(labels)}:duration=longest:normalize=0[vobus]")
            if not labels:
                pass
            elif any(v.duck_clips for v in vos):
                filters.append("[vobus]asplit[vomix][vokey]")
                filters.append(f"[{A}]{_duck('vokey', 'sidechaincompress=threshold=0.03:ratio=6:attack=80:release=700:makeup=1', total)}[Aducked]")
                filters.append("[Aducked][vomix]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[Avo]")
            else:
                filters.append(f"[{A}][vobus]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[Avo]")
            if labels:
                A = "Avo"

        # stings: short music cues anchored to segments, mixed at full level (music ducks under them)
        stings = []
        for m in p.stings:
            span = sting_span(full, m)
            if span is None:
                warnings.append(f"sting {m.id}: its segments are gone")
            elif not p.resolve(m.file).exists():
                warnings.append(f"sting file not found: {m.file}")
            elif span[1] - span[0] > 0.1:
                stings.append((m, span))
        if stings:
            labels = []
            for n, (m, (ta, tb)) in enumerate(stings):
                length = tb - ta
                seek = ["-ss", f"{m.start:.3f}"] if m.start > 0 else []
                loop = ["-stream_loop", "-1"] if m.loop else []
                km = add_input(loop + seek + ["-t", f"{length:.3f}", "-i", str(p.resolve(m.file))])
                fi, fo = sting_fades(p, full, m)
                fi, fo = min(fi, length / 2), min(fo, length / 2)
                chain = [AUDIO_FMT, "asetpts=PTS-STARTPTS", f"atrim=duration={length:.3f}", f"apad=whole_dur={length:.3f}",
                         f"volume={m.volume}"]
                if fi > 0:
                    chain.append(f"afade=t=in:st=0:d={fi:.3f}")
                if fo > 0:
                    chain.append(f"afade=t=out:st={length - fo:.3f}:d={fo:.3f}")
                chain += [_delay(ta), f"atrim=duration={total:.3f}", f"apad=whole_dur={total:.3f}"]
                filters.append(f"[{km}:a]{','.join(chain)}[st{n}]")
                labels.append(f"st{n}")
            if len(labels) == 1:
                filters.append(f"[{labels[0]}]anull[stbus]")
            else:
                filters.append("".join(f"[{l}]" for l in labels) + f"amix=inputs={len(labels)}:duration=longest:normalize=0[stbus]")
            if any(m.duck for m, _ in stings):
                # duck the cue bus under speech in the clips (same sidechain as the background music)
                filters.append(f"[{A}]asplit[Akeep][Askey]")
                filters.append(f"[stbus]{_duck('Askey', 'sidechaincompress=threshold=0.04:ratio=5:attack=150:release=900:makeup=1', total)}[stducked]")
                filters.append("[Akeep][stducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[Ast]")
            else:
                filters.append(f"[{A}][stbus]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[Ast]")
            A = "Ast"

        # music
        if p.music.file:
            mpath = p.resolve(p.music.file)
            if mpath.exists():
                seek = ["-ss", f"{p.music.start:.3f}"] if p.music.start else []
                km = add_input(["-stream_loop", "-1"] + seek + ["-i", str(mpath)])
                mfo = min(p.music.fade_out, total / 2)
                filters.append(
                    f"[{km}:a]{AUDIO_FMT},atrim=duration={total:.3f},asetpts=PTS-STARTPTS,volume={p.music.volume},"
                    f"afade=t=out:st={total - mfo:.3f}:d={mfo:.3f}[music]")
                if p.music.duck:
                    filters.append(f"[{A}]asplit[Aspeech][Akey]")
                    filters.append(f"[music]{_duck('Akey', 'sidechaincompress=threshold=0.04:ratio=5:attack=150:release=900:makeup=1', total)}[ducked]")
                    filters.append("[Aspeech][ducked]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[Amix]")
                else:
                    filters.append(f"[{A}][music]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[Amix]")
                A = "Amix"
            else:
                warnings.append(f"music file not found: {p.music.file}")

        af = []
        if st.fade_in > 0:
            af.append(f"afade=t=in:st=0:d={min(st.fade_in, total / 2):.3f}")
        if st.fade_out > 0:
            fo = min(st.fade_out, total / 2)
            af.append(f"afade=t=out:st={total - fo:.3f}:d={fo:.3f}")
        if p.audio.normalize and mode == "final":
            if p.audio.match_levels:
                # every clip and voiceover is already gained to target_lufs, so the master is a plain gain to
                # MASTER_LUFS and a true-peak limiter: single-pass loudnorm is an AGC that pumps the room noise
                # back up between phrases (6 dB measured), undoing the voice polish
                af.append(f"volume={MASTER_LUFS - p.audio.target_lufs:.2f}dB,alimiter=limit=0.841:attack=5:release=100:level=0,aresample=48000")
            else:
                af.append(f"loudnorm=I={MASTER_LUFS:g}:TP=-1.5:LRA=11,aresample=48000")
        if p.audio.master_volume != 1.0:
            af.append(f"volume={p.audio.master_volume}")
        filters.append(f"[{A}]{','.join(af) if af else 'anull'}[aout]")

    # encoder
    p.ensure_dirs()
    if mode == "preview":
        out = p.out_dir / "preview.mp4"
        venc = hw.h264("3M", "main", realtime=True)
        aenc = ["-c:a", "aac", "-b:a", "128k"]
    else:
        out = p.out_dir / p.output_filename()
        pixels = W * H * FPS
        base = {"high": 16_000_000, "medium": 9_000_000}.get(p.output.quality, 16_000_000)
        br = int(base * pixels / (1920 * 1080 * 30))
        if hdr_out:        # HLG 10-bit HEVC (h264 has no 10-bit profile on the hardware); the bits an HDR picture needs
            venc = hw.hevc(br, ten_bit=True)
        elif p.output.codec == "hevc":
            venc = hw.hevc(int(br * 0.6))
        else:
            venc = hw.h264(br, "high") + ["-tag:v", "avc1"]
        aenc = ["-c:a", "aac", "-b:a", "192k"]

    if output is not None:
        out = output
    cmd = ["ffmpeg", "-hide_banner", "-y", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
    if any_hdr and want_v:
        cmd += hw.hw_device_args(hdr_mode)
    cmd += inputs
    cmd += ["-filter_complex", ";\n".join(filters)]
    if want_v:
        if hdr_out:
            cmd += ["-map", "[vout]"] + venc + ["-r", str(FPS), "-pix_fmt", "p010le", "-color_primaries:v", "bt2020",
                                                "-color_trc:v", "arib-std-b67", "-colorspace:v", "bt2020nc"]
        else:
            cmd += ["-map", "[vout]"] + venc + ["-r", str(FPS), "-pix_fmt", "yuv420p", "-color_primaries:v", "bt709",
                                                "-color_trc:v", "bt709", "-colorspace:v", "bt709"]
    if want_a:
        cmd += ["-map", "[aout]"] + aenc
    if part == "both":
        cmd += ["-movflags", "+faststart", "-metadata", f"title={p.title}"]
    if part == "video":          # a shard: its frames, exactly (the stitched picture is then on the grid everywhere)
        total = (int(round(t1 * FPS)) - int(round(t0 * FPS))) / FPS
    cmd += ["-t", f"{total:.3f}", str(out)]
    return Plan(cmd=cmd, output=out, layout=layout, hdr_mode=hdr_mode, warnings=warnings)


# --------------------------------------------------------------------------- run

class RenderError(RuntimeError):
    pass


def run_plan(plan: Plan, progress: Callable[[float, float], None] | None = None,
             cancel: threading.Event | None = None) -> Path:
    """Run ffmpeg; progress(fraction, seconds_done). Raises RenderError on failure."""
    proc = subprocess.Popen(plan.cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    total = max(plan.layout.total, 0.001)
    err_lines: list[str] = []

    def drain_err():
        assert proc.stderr
        for line in proc.stderr:
            err_lines.append(line.rstrip())

    t = threading.Thread(target=drain_err, daemon=True)
    t.start()
    assert proc.stdout
    for line in proc.stdout:
        if cancel is not None and cancel.is_set():
            proc.kill()
            raise RenderError("cancelled")
        m = re.match(r"out_time_us=(\d+)", line)
        if m and progress:
            secs = int(m.group(1)) / 1_000_000
            progress(min(1.0, secs / total), secs)
    proc.wait()
    t.join(timeout=2)
    if proc.returncode != 0:
        raise RenderError("\n".join(err_lines[-30:]) or f"ffmpeg exited {proc.returncode}")
    if progress:
        progress(1.0, total)
    return plan.output


def _run_with_hdr_fallback(p: Project, plan: Plan, infos, progress, cancel, build) -> Plan:
    """Run a plan; if the VideoToolbox HDR path fails, rebuild it with the software conversion (`build(hdr_mode)`)."""
    try:
        run_plan(plan, progress, cancel)
    except RenderError as e:
        if "cancelled" in str(e):
            raise
        if any(k in str(e) for k in GPU_DECODE_ERRORS) and "-hwaccel" in plan.cmd and "cuda" in plan.cmd:
            # the GPU had no room for this run's decoders (other work holds its memory): decode on the CPU
            _no_gpu_decode.on = True
            try:
                plan = build(plan.hdr_mode)
                plan.warnings.append("the GPU was busy; decoded on the CPU")
                return _run_with_hdr_fallback(p, plan, infos, progress, cancel, build)
            finally:
                _no_gpu_decode.on = False
        if plan.hdr_mode in ("vt", "zs") and any(i.hdr for i in infos.values()):
            failed = plan.hdr_mode
            plan = build("sw")
            plan.warnings.append(f"{'VideoToolbox' if failed == 'vt' else 'zscale'} HDR conversion failed; used software path")
            run_plan(plan, progress, cancel)
        else:
            raise
    return plan


# --------------------------------------------------------------------------- parallel render
#
# One ffmpeg runs its whole filter graph on one thread, so a 15-minute export used to crawl along at about
# realtime whatever the machine. Instead the output is cut into windows ("shards") along the timeline at
# points nothing runs across (no transition, title card, caption or picture fade, inset dissolve or global
# fade there), every shard is rendered as its own video-only ffmpeg (so N shards use N cores, and the
# hardware encoder and the GPU tone-map are shared), the whole soundtrack is mixed by one audio-only
# ffmpeg alongside (sound is cheap and its compressors/limiters must see the whole mix), and the pieces
# are stitched with the concat demuxer without re-encoding. Shard edges sit on the frame grid, so the
# stitched picture is frame for frame the single-pass result.

MIN_SHARD = 4.0          # seconds: a shorter shard spends more on seeking and start-up than it saves
SHARDS_PER_WORKER = 3    # shards outnumber workers so a slow (HDR, inset) shard doesn't leave cores idle at the end
EDGE_GUARD = 0.6         # seconds kept clear on each side of anything a shard edge must not cut through


def render_workers(setting: int | None = None) -> int:
    """How many ffmpegs run at once: the setting, or every core (0 / None)."""
    if setting and setting > 0:
        return int(setting)
    return max(1, os.cpu_count() or 4)


def no_split_zones(p: Project, layout: Layout) -> list[tuple[float, float]]:
    """Output-time stretches a shard edge must stay out of: anything whose look depends on frames on both
    sides of the edge (a transition, a title card and its text fades, a caption's or picture's fade, an inset
    dissolving out, the opening / closing fade)."""
    g = EDGE_GUARD
    zones: list[tuple[float, float]] = []
    st = p.style
    if st.fade_in > 0:
        zones.append((0.0, st.fade_in + g))
    if st.fade_out > 0:
        zones.append((layout.total - st.fade_out - g, layout.total))
    for pl in layout.placed:
        s = pl.seg
        if s.kind == "title":
            zones.append((pl.start - g, pl.end + g))
            continue
        if pl.transition != "cut":
            zones.append((pl.start - g, pl.start + pl.transition_duration + g))
        ovs = list(s.overlays) + ([Overlay(text=s.caption, at=0.0, duration=None)] if s.caption else [])
        for ov in ovs:
            a = pl.start + ov.at
            b = pl.end if ov.duration is None else min(pl.end, a + ov.duration)
            zones += [(a - g, a + 0.3 + g), (b - 0.3 - g, b + g)]
        if s.pip and not s.pip.hidden:
            ppath = p.resolve(s.pip.src)
            try:
                pinfo = probe(ppath, p.cache_dir) if ppath.exists() else None
            except Exception:
                pinfo = None
            rate = (s.speed or 1.0) * (s.pip.speed or 1.0)
            if pinfo is not None and pinfo.duration and rate > 0:
                pend = pl.start + (pinfo.duration - s.pip.time(pl.src_in)) / rate
                if pend < pl.end - 0.05:          # the inset dissolves out there
                    zones.append((pend - PIP_FADE - g, pend + g))
    for im in p.images:
        a, b = im.at, im.at + im.duration
        zones += [(a - g, a + im.fade + g), (b - im.fade - g, b + g)]
    for bl in p.videos:                 # a video over the video that dissolves in / out
        if bl.fade > 0.02:
            try:
                bdur = probe(p.resolve(bl.file), p.cache_dir).duration
            except Exception:
                continue
            e = bl.at + (min(bl.src_out, bdur) if bl.src_out is not None else bdur) / (bl.speed or 1.0) - bl.src_in / (bl.speed or 1.0)
            zones += [(bl.at - g, bl.at + bl.fade + g), (e - bl.fade - g, e + g)]
    for _, at, hold, _ in credit_spans(p, layout):
        zones += [(at - g, at + 0.4 + g), (at + hold - 0.4 - g, at + hold + g)]
    zones.sort()
    merged: list[tuple[float, float]] = []
    for a, b in zones:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def shard_bounds(p: Project, layout: Layout, n: int) -> list[float]:
    """Output times that cut the timeline into about `n` shards of similar length, each edge on the frame
    grid and outside every no-split zone. Always starts with 0 and ends with the total."""
    total, fps = layout.total, layout.fps
    n = max(1, min(int(n), int(total / MIN_SHARD)))
    if n <= 1:
        return [0.0, total]
    zones = no_split_zones(p, layout)

    def allowed(t: float) -> bool:
        return all(not (a < t < b) for a, b in zones)

    step = max(1, int(round(fps / 2)))           # candidate edges every half second, on whole frames
    cands = [k / fps for k in range(step, int(total * fps), step)]
    cands = [t for t in cands if MIN_SHARD <= t <= total - MIN_SHARD and allowed(t)]
    bounds = [0.0]
    target = total / n
    want = target
    j = 0
    while want < total - MIN_SHARD / 2 and j < len(cands):
        # the allowed edge nearest to where this shard should end, but never a tiny shard
        best = None
        for t in cands[j:]:
            if t <= bounds[-1] + MIN_SHARD:
                continue
            if best is None or abs(t - want) < abs(best - want):
                best = t
            if t > want:
                break
        if best is None:
            break
        bounds.append(best)
        j = cands.index(best) + 1
        want = best + target
    bounds.append(total)
    return bounds


class _Stop:
    """A cancel flag for the shards: the job's own flag, or one shard having failed."""
    def __init__(self, outer):
        self.outer, self.local = outer, threading.Event()

    def is_set(self) -> bool:
        return self.local.is_set() or (self.outer is not None and self.outer.is_set())


def render_parallel(p: Project, mode: str, infos: dict, hdr_mode: str, progress, cancel, workers: int,
                    status=None) -> Plan | None:
    """Render the project as video shards + one audio pass on `workers` ffmpegs at once, then stitch.
    Returns None when the timeline is too short to be worth sharding (the caller renders in one go)."""
    import shutil
    from concurrent.futures import ThreadPoolExecutor, as_completed

    full = compute_layout(p, infos, scale=0.5 if mode == "preview" else 1.0)
    bounds = shard_bounds(p, full, workers * SHARDS_PER_WORKER)
    if len(bounds) < 3:
        return None
    work = p.cache_dir / "render" / mode
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)
    windows = list(zip(bounds[:-1], bounds[1:]))
    if status:
        status(f"rendering {len(windows)} parts, {workers} at a time on all {os.cpu_count()} cores…")

    done: dict[str, float] = {}
    lock = threading.Lock()
    stop = _Stop(cancel)
    warnings: list[str] = []
    plans: dict[str, Plan] = {}

    def report(key: str, length: float):
        def cb(frac: float, secs: float):
            with lock:
                done[key] = min(secs, length)
                tot = sum(done.values())
            if progress:
                progress(min(1.0, tot / max(full.total, 0.001)), tot)
        return cb

    def shard(i: int, a: float, b: float) -> None:
        out = work / f"v{i:03d}.mp4"
        build = lambda hm: build_plan(p, mode=mode, hdr_mode=hm, infos=infos, window=(a, b), part="video", output=out)
        # the 8 GB card holds a few NVDEC decoders next to NVENC and the AI models; the other shards decode on
        # the CPU from the start rather than failing on the GPU and starting over
        gpu = _gpu_decode_slots.acquire(blocking=False)
        _no_gpu_decode.on = not gpu
        try:
            plan = _run_with_hdr_fallback(p, build(hdr_mode), infos, report(f"v{i}", b - a), stop, build)
        finally:
            _no_gpu_decode.on = False
            if gpu:
                _gpu_decode_slots.release()
        with lock:
            plans[f"v{i}"] = plan
            warnings.extend(w for w in plan.warnings if w not in warnings)

    def audio() -> None:
        out = work / "audio.m4a"
        plan = build_plan(p, mode=mode, hdr_mode="none", infos=infos, part="audio", output=out)
        run_plan(plan, None, stop)
        with lock:
            plans["audio"] = plan
            warnings.extend(w for w in plan.warnings if w not in warnings)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(audio)] + [ex.submit(shard, i, a, b) for i, (a, b) in enumerate(windows)]
        try:
            for f in as_completed(futs):
                f.result()
        except BaseException:
            stop.local.set()
            for f in futs:
                f.cancel()
            raise
    if cancel is not None and cancel.is_set():
        raise RenderError("cancelled")

    # stitch: the shards' video copied back to back, the one soundtrack beside it
    if status:
        status("joining the parts…")
    listing = work / "shards.txt"
    listing.write_text("".join(f"file '{(work / f'v{i:03d}.mp4').name}'\n" for i in range(len(windows))))
    p.ensure_dirs()
    out = p.out_dir / ("preview.mp4" if mode == "preview" else p.output_filename())
    cmd = ["ffmpeg", "-hide_banner", "-y", "-loglevel", "error", "-nostats", "-f", "concat", "-safe", "0", "-i", str(listing),
           "-i", str(work / "audio.m4a"), "-map", "0:v", "-map", "1:a", "-c", "copy", "-movflags", "+faststart",
           "-metadata", f"title={p.title}", "-t", f"{full.total:.3f}", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RenderError(r.stderr.strip()[-2000:] or f"ffmpeg exited {r.returncode}")
    shutil.rmtree(work, ignore_errors=True)
    if progress:
        progress(1.0, full.total)
    return Plan(cmd=cmd, output=out, layout=full, hdr_mode=hdr_mode, warnings=warnings)


def render(p: Project, mode: str = "final", progress=None, cancel=None, hdr_mode: str = hw.DEFAULT_HDR_MODE, status=None,
           workers: int | None = None) -> Plan:
    """Build + run. `status(text)` gets what is going on around the ffmpeg runs (polishing voices ahead of
    it, how many parts are rendering, joining). `workers` ffmpegs run at once (default: every core); 1
    renders the whole thing in one pass, retrying with software HDR conversion if the VideoToolbox path fails."""
    infos = probe_project(p)
    if p.audio.polish:
        media.polish_many(voice_jobs(p, infos), cancel=cancel, status=status)
    if status:
        status("")
    try:
        return _render_encode(p, mode, progress, cancel, hdr_mode, status, workers, infos)
    except RenderError as e:
        # the GPU refused an encode (all its sessions taken, e.g. by Plex): do the export again on the CPU
        # rather than stitch shards from two different encoders
        gpu = ("nvenc", "NVENC", "Could not open encoder", "OpenEncodeSession") + GPU_DECODE_ERRORS
        if "cancelled" in str(e) or hw.IS_MAC or not any(k in str(e) for k in gpu):
            raise
        if status:
            status("the GPU is busy; rendering on the CPU…")
        # the GPU refused an encode or a decode (its sessions or memory are taken, e.g. by Plex, Immich's models,
        # an analysis): do the whole export on the CPU rather than stitch shards from two different encoders
        _cpu_only.set()
        try:
            with hw.software_encoding():
                plan = _render_encode(p, mode, progress, cancel, hdr_mode, status, workers, infos)
        finally:
            _cpu_only.clear()
        plan.warnings.append("the GPU was busy; rendered on the CPU")
        return plan


def _render_encode(p: Project, mode, progress, cancel, hdr_mode, status, workers, infos) -> Plan:
    n = hw.max_workers(render_workers(workers))
    if n > 1:
        plan = render_parallel(p, mode, infos, hdr_mode, progress, cancel, n, status=status)
        if plan is not None:
            return plan
    build = lambda hm: build_plan(p, mode=mode, hdr_mode=hm, infos=infos)
    return _run_with_hdr_fallback(p, build(hdr_mode), infos, progress, cancel, build)


def cmd_string(plan: Plan) -> str:
    import shlex
    return " ".join(shlex.quote(c) for c in plan.cmd)
