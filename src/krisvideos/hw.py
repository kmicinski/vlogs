"""Platform-specific video hardware: which encoder to use and how HDR is tone-mapped.

On a Mac everything runs on VideoToolbox (hardware decode, `scale_vt` tone-map, `h264_videotoolbox`).
On Linux (the `sonic` server) the encoder is NVENC when an NVIDIA GPU answers, else libx264, and HDR
iPhone footage is tone-mapped in software with zscale + tonemap (hable), which is fast on many cores.
`KRISVIDEOS_ENCODER=videotoolbox|nvenc|x264` forces a backend (tests, a box with a broken GPU).
"""
from __future__ import annotations

import os
import subprocess
import sys
from functools import lru_cache

IS_MAC = sys.platform == "darwin"

# hdr_mode values (render.build_plan): "vt" = VideoToolbox, "zs" = zscale/tonemap (Linux),
# "sw" = plain swscale transfer conversion (last-resort fallback), "none" = no conversion.
DEFAULT_HDR_MODE = "vt" if IS_MAC else "zs"


# A GeForce card opens only a handful of NVENC sessions at once (and Plex may hold some), so a parallel
# export runs at most this many shards on the GPU. 6 shards on NVENC export as fast as 32 on libx264 here
# (3-min vlog: 28 s vs 31 s) at a fifth of the CPU.
MAX_NVENC_JOBS = int(os.environ.get("KRISVIDEOS_NVENC_JOBS", "6"))
_forced: str | None = None      # software_encoding() sets it while a render redoes itself without the GPU


def encoder() -> str:
    return _forced or _detect()


@lru_cache(maxsize=1)
def _detect() -> str:
    forced = os.environ.get("KRISVIDEOS_ENCODER", "").strip().lower()
    if forced in ("videotoolbox", "nvenc", "x264"):
        return forced
    if IS_MAC:
        return "videotoolbox"
    try:  # NVENC is compiled into most ffmpegs; ask the GPU whether it will actually open a session
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                            "color=black:s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"],
                           capture_output=True, timeout=20)
        if r.returncode == 0:
            return "nvenc"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "x264"


def h264(bitrate: int | str, profile: str = "high", realtime: bool = False, gop: int = 0) -> list[str]:
    """Arguments for an H.264 video stream at about `bitrate` bits/s. `gop` > 0: a keyframe every `gop` frames
    and no B-frames, for files that are scrubbed and stepped through (proxies) rather than just played."""
    br = str(bitrate)
    enc = encoder()
    if enc == "videotoolbox":
        g = ["-g", str(gop), "-bf", "0"] if gop else []
        return ["-c:v", "h264_videotoolbox", "-b:v", br, "-profile:v", profile] + g + (["-realtime", "1"] if realtime else [])
    if enc == "nvenc":
        g = ["-g", str(gop), "-bf", "0", "-forced-idr", "1", "-no-scenecut", "1"] if gop else []
        return ["-c:v", "h264_nvenc", "-preset", "p2" if realtime else "p5", "-rc", "vbr", "-b:v", br,
                "-maxrate", _scale(br, 1.5), "-bufsize", _scale(br, 2), "-profile:v", profile] + g
    g = ["-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-bf", "0"] if gop else []
    return ["-c:v", "libx264", "-preset", "veryfast" if realtime else "medium", "-b:v", br,
            "-maxrate", _scale(br, 1.5), "-bufsize", _scale(br, 2), "-profile:v", profile] + g


def hevc(bitrate: int | str, ten_bit: bool = False) -> list[str]:
    """Arguments for an HEVC stream; `ten_bit` is the Main 10 profile the HDR (HLG) export needs (render passes
    `-pix_fmt p010le` with it): VideoToolbox and NVENC both encode it on the hardware, libx265 in software."""
    br = str(bitrate)
    enc = encoder()
    prof = "main10" if ten_bit else "main"
    if enc == "videotoolbox":
        return ["-c:v", "hevc_videotoolbox", "-b:v", br, "-tag:v", "hvc1", "-profile:v", prof]
    if enc == "nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-b:v", br, "-maxrate", _scale(br, 1.5),
                "-bufsize", _scale(br, 2), "-tag:v", "hvc1", "-profile:v", prof]
    return ["-c:v", "libx265", "-preset", "medium", "-b:v", br, "-tag:v", "hvc1"] + (["-profile:v", "main10"] if ten_bit else [])


def max_workers(n: int) -> int:
    """How many ffmpegs a parallel export may run at once with this encoder."""
    return max(1, min(n, MAX_NVENC_JOBS)) if encoder() == "nvenc" else n


def uses_gpu_encoder(cmd: list[str]) -> bool:
    return any(c in ("h264_nvenc", "hevc_nvenc") for c in cmd)


def gpu_encoder_failed(cmd: list[str], stderr: str) -> bool:
    """The GPU would not take the encode (too many sessions, driver trouble), as opposed to a bad graph."""
    e = stderr or ""
    return uses_gpu_encoder(cmd) and any(k in e for k in ("nvenc", "NVENC", "OpenEncodeSession", "Could not open encoder"))


def software(cmd: list[str]) -> list[str]:
    """The same ffmpeg command with its NVENC encoder swapped for libx264 / libx265."""
    out, i = [], 0
    while i < len(cmd):
        c = cmd[i]
        if c == "-c:v" and i + 1 < len(cmd) and cmd[i + 1] in ("h264_nvenc", "hevc_nvenc"):
            out += ["-c:v", "libx264" if cmd[i + 1] == "h264_nvenc" else "libx265"]
            i += 2
            continue
        if c == "-rc" and i + 1 < len(cmd) and cmd[i + 1] == "vbr":
            i += 2
            continue
        if c == "-preset" and i + 1 < len(cmd) and cmd[i + 1].startswith("p") and cmd[i + 1][1:].isdigit():
            out += ["-preset", "veryfast" if int(cmd[i + 1][1:]) <= 3 else "medium"]
            i += 2
            continue
        out.append(c)
        i += 1
    return out


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """subprocess.run(capture_output, text) that redoes an encode on the CPU when the GPU refuses it."""
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0 and gpu_encoder_failed(cmd, r.stderr):
        r = subprocess.run(software(cmd), capture_output=True, text=True, **kw)
    return r


class software_encoding:
    """with software_encoding(): plans built inside use libx264 instead of NVENC."""
    def __enter__(self):
        global _forced
        self._prev, _forced = _forced, "x264"

    def __exit__(self, *exc):
        global _forced
        _forced = self._prev


def _scale(br: str, k: float) -> str:
    s = br.strip().upper()
    mult = {"K": 1_000, "M": 1_000_000}.get(s[-1:], 1)
    n = float(s[:-1]) if mult != 1 else float(s)
    return str(int(n * mult * k))


def hw_device_args(hdr_mode: str) -> list[str]:
    """Global ffmpeg options a filter graph needs for this HDR mode (VideoToolbox's device)."""
    if hdr_mode == "vt":
        return ["-init_hw_device", "videotoolbox=vt", "-filter_hw_device", "vt"]
    return []


def hwdec_args() -> list[str]:
    """Hardware decode for an HDR HEVC input whose tone-map also runs on that hardware (Mac only)."""
    return ["-hwaccel", "videotoolbox"] if IS_MAC else []


def keyframe_decode_args() -> list[str]:
    """Hardware decode for keyframe-only filmstrips."""
    return ["-hwaccel", "videotoolbox"] if IS_MAC else ["-hwaccel", "cuda"] if encoder() == "nvenc" else []


_gop_cache: dict[tuple, float | None] = {}


def keyframe_interval(path) -> float | None:
    """Typical seconds between keyframes (the median gap over the first 30 s), cached per file version; None if
    unknown. An iPhone writes ~0.93 s; a screen recording or a proxy can go many seconds without one."""
    from pathlib import Path
    path = Path(path)
    try:
        st = path.stat()
    except OSError:
        return None
    key = (str(path), st.st_size, int(st.st_mtime))
    if key in _gop_cache:
        return _gop_cache[key]
    gop = None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-skip_frame", "nokey", "-select_streams", "v:0",
                            "-read_intervals", "%+30", "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=60)
        ts = sorted(float(x.split(",")[0]) for x in r.stdout.split() if x.split(",")[0] not in ("", "N/A"))
        gaps = sorted(b - a for a, b in zip(ts, ts[1:]) if b > a)
        if len(gaps) >= 3:
            gop = gaps[len(gaps) // 2]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        gop = None
    _gop_cache[key] = gop
    return gop


def hdr_chain(mode: str, w: int, h: int) -> list[str]:
    """Filters turning an HDR (HLG / PQ / Dolby Vision) picture into SDR bt709 at w×h."""
    if mode == "vt":
        return ["hwupload", f"scale_vt=w={w}:h={h}:color_matrix=bt709:color_primaries=bt709:color_transfer=bt709",
                "hwdownload", "format=p010le"]
    if mode == "zs":
        return [f"zscale=w={w}:h={h}:t=linear:npl=203", "format=gbrpf32le", "zscale=p=bt709",
                "tonemap=tonemap=hable:desat=0", "zscale=t=bt709:m=bt709:r=tv", "format=yuv420p10le"]
    if mode == "sw":
        return [f"scale={w}:{h}:out_transfer=bt709:out_primaries=bt709:out_color_matrix=bt709"]
    return []


FONT_DIRS_MAC = ["/System/Library/Fonts", "/Library/Fonts", "~/Library/Fonts", "/System/Library/Fonts/Supplemental"]
FONT_DIRS_LINUX = ["~/.local/share/fonts", "~/.fonts", "/usr/local/share/fonts", "/usr/share/fonts"]
