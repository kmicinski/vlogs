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


@lru_cache(maxsize=1)
def encoder() -> str:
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


def h264(bitrate: int | str, profile: str = "high", realtime: bool = False) -> list[str]:
    """Arguments for an H.264 video stream at about `bitrate` bits/s."""
    br = str(bitrate)
    enc = encoder()
    if enc == "videotoolbox":
        return ["-c:v", "h264_videotoolbox", "-b:v", br, "-profile:v", profile] + (["-realtime", "1"] if realtime else [])
    if enc == "nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p2" if realtime else "p5", "-rc", "vbr", "-b:v", br,
                "-maxrate", _scale(br, 1.5), "-bufsize", _scale(br, 2), "-profile:v", profile]
    return ["-c:v", "libx264", "-preset", "veryfast" if realtime else "medium", "-b:v", br,
            "-maxrate", _scale(br, 1.5), "-bufsize", _scale(br, 2), "-profile:v", profile]


def hevc(bitrate: int | str) -> list[str]:
    br = str(bitrate)
    enc = encoder()
    if enc == "videotoolbox":
        return ["-c:v", "hevc_videotoolbox", "-b:v", br, "-tag:v", "hvc1", "-profile:v", "main"]
    if enc == "nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p5", "-rc", "vbr", "-b:v", br, "-maxrate", _scale(br, 1.5),
                "-bufsize", _scale(br, 2), "-tag:v", "hvc1", "-profile:v", "main"]
    return ["-c:v", "libx265", "-preset", "medium", "-b:v", br, "-tag:v", "hvc1"]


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
