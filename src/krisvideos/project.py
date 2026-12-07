"""Project schema: the YAML "video language" for a vlog, plus timeline math.

A project folder looks like:

    2026-10-22/
      project.yaml      <- the script (this module)
      clips/            <- original media (pulled from Immich or imported)
      cache/            <- probe json, proxies, thumbnails, rendered title PNGs
      out/              <- preview.mp4 and final renders

Segment types in `timeline`:
  - title:  a full-frame title card (text, subtitle, kicker, duration; optional background `image`)
            an `image:` entry with no text is a plain image card (e.g. the show's masthead)
  - clip:   a slice of a media file (in/out, speed, mute, caption, overlays); optionally placed in a
            `box` on the frame and with a `pip` (a second clip in a box over it, e.g. the camera over
            a screen recording) that plays in sync with it
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

import yaml

from .timeutil import parse_time

PROJECT_FILE = "project.yaml"


def _slug(s: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", s.strip()).strip("-").lower()
    return s or "untitled"


# segment.channel values: auto (mirror a one-sided take, else stereo), stereo (as recorded), left / right
# (that channel to both ears), mix (both channels summed to mono)
# segment / voiceover `polish` values: auto (the project's audio.polish), on, off
POLISH = ("auto", "on", "off")
CHANNELS = ("auto", "stereo", "left", "right", "mix")

@dataclass
class Overlay:
    """Text shown over a clip for a window of time (clip-relative seconds)."""
    text: str
    at: float = 0.0            # seconds into the (trimmed) clip
    duration: float | None = None  # None = until clip end
    position: str = "bottom"   # bottom | top | center
    style: str = "caption"     # caption (pill) | big (large centered text)

    @classmethod
    def from_dict(cls, d: dict) -> "Overlay":
        if isinstance(d, str):
            return cls(text=d)
        return cls(
            text=str(d.get("text", "")),
            at=parse_time(d.get("at", 0)),
            duration=parse_time(d["for"]) if d.get("for") is not None else None,
            position=d.get("position", "bottom"),
            style=d.get("style", "caption"),
        )

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"text": self.text, "at": round(self.at, 3)}
        if self.duration is not None:
            d["for"] = round(self.duration, 3)
        if self.position != "bottom":
            d["position"] = self.position
        if self.style != "caption":
            d["style"] = self.style
        return d


@dataclass
class Voiceover:
    """An audio layer laid over the output timeline: narration (`kind: voice`), or a clip's own sound
    unlinked from its picture (`kind: clip`: the file is the clip, `from` is the clip segment it came from, so
    it can be linked back). Either kind plays the part of its file from `in` to `out` (default: all of it) —
    splitting a layer makes two with the same file — at `speed` (clip kind only), hearing `channel`."""
    file: str                       # project-relative (audio/VO_....m4a, or clips/... for unlinked sound)
    at: float = 0.0                 # output-timeline seconds
    volume: float = 1.0
    duck_clips: bool = True         # lower clip audio while this plays
    polish: str = "auto"            # voice polish (media.voice_chain): auto = audio.polish | on | off
    kind: str = "voice"             # voice | clip
    src_in: float = 0.0             # clip kind: the part of the file (source seconds) and its speed
    src_out: float | None = None
    speed: float = 1.0
    channel: str = "auto"
    mic: str = ""
    from_seg: str = ""              # clip kind: the segment whose sound this is
    id: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict, idx: int) -> "Voiceover":
        kind = "clip" if str(d.get("kind") or "voice") == "clip" else "voice"
        ch = str(d.get("channel") or "auto")
        return cls(file=str(d["file"]), at=parse_time(d.get("at", 0)), volume=float(d.get("volume", 1.0)),
                   duck_clips=bool(d.get("duck_clips", kind == "voice")), polish=polish_value(d.get("polish")),
                   kind=kind, src_in=parse_time(d.get("in", 0)), src_out=parse_time(d["out"]) if d.get("out") is not None else None,
                   speed=max(0.05, float(d.get("speed", 1.0) or 1.0)), channel=ch if ch in CHANNELS else "auto",
                   mic=str(d.get("mic") or ""), from_seg=str(d.get("from") or ""),
                   id=str(d.get("id") or f"v{idx+1}"), note=str(d.get("note") or ""))

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"file": self.file, "at": round(self.at, 3)}
        if self.kind == "clip":
            d["kind"] = "clip"
            if self.speed != 1.0:
                d["speed"] = self.speed
            if self.from_seg:
                d["from"] = self.from_seg
        if self.src_in:
            d["in"] = round(self.src_in, 3)
        if self.src_out is not None:
            d["out"] = round(self.src_out, 3)
        if self.channel != "auto":
            d["channel"] = self.channel
        if self.mic:
            d["mic"] = self.mic
        if self.volume != 1.0:
            d["volume"] = self.volume
        if self.duck_clips != (self.kind == "voice"):
            d["duck_clips"] = self.duck_clips
        if self.polish != "auto":
            d["polish"] = self.polish
        if self.note:
            d["note"] = self.note
        d["id"] = self.id
        return d


@dataclass
class ImageLayer:
    """A picture shown over the video for a while (the track above the clips). Full screen, or in a
    box given as fractions of the frame: centre x/y and width (the height follows the picture)."""
    file: str                       # project-relative (assets/...) or absolute
    at: float = 0.0                 # output-timeline seconds
    duration: float = 3.0
    box: tuple | None = None        # (x, y, w); None = full screen
    fit: str = "contain"            # full screen: contain (whole picture, blurred fill) | cover (crop to fill)
    fade: float = 0.25
    id: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict, idx: int) -> "ImageLayer":
        box = d.get("box")
        if isinstance(box, dict):
            box = (float(box.get("x", 0.5)), float(box.get("y", 0.5)), float(box.get("w", 0.4)))
        elif isinstance(box, (list, tuple)) and len(box) == 3:
            box = tuple(float(v) for v in box)
        else:
            box = None
        return cls(file=str(d.get("image") or d.get("file")), at=parse_time(d.get("at", 0)),
                   duration=float(parse_time(d.get("for", d.get("duration", 3)))), box=box,
                   fit=str(d.get("fit") or "contain"), fade=float(d.get("fade", 0.25)),
                   id=str(d.get("id") or f"i{idx+1}"), note=str(d.get("note") or ""))

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"image": self.file, "at": round(self.at, 3), "for": round(self.duration, 3)}
        if self.box:
            d["box"] = {"x": round(self.box[0], 4), "y": round(self.box[1], 4), "w": round(self.box[2], 4)}
        if self.fit != "contain":
            d["fit"] = self.fit
        if self.fade != 0.25:
            d["fade"] = self.fade
        if self.note:
            d["note"] = self.note
        d["id"] = self.id
        return d


def box4(v) -> tuple | None:
    """A box on the frame as (x, y, w, h): centre x/y and width as fractions of the frame, and the
    height (None = follows the picture's own aspect). Accepts a dict or a 3/4-list."""
    if isinstance(v, dict):
        h = v.get("h")
        return (float(v.get("x", 0.5)), float(v.get("y", 0.5)), float(v.get("w", 0.4)), None if h in (None, "") else float(h))
    if isinstance(v, (list, tuple)) and len(v) in (3, 4):
        vals = [None if x is None else float(x) for x in v]
        return (vals[0], vals[1], vals[2], vals[3] if len(vals) == 4 else None)
    return None


def box_dict(b) -> dict:
    d = {"x": round(b[0], 4), "y": round(b[1], 4), "w": round(b[2], 4)}
    if len(b) > 3 and b[3] is not None:
        d["h"] = round(b[3], 4)
    return d


@dataclass
class Pip:
    """A second picture shown in a box over a clip (picture in picture): the camera over a screen
    recording, or the screen over the camera. It plays in sync with the clip: this file's time is
    `offset + speed * (the clip's source time)`, so trims and splits never need to touch it."""
    src: str                                # project-relative (clips/REC_..-cam.mp4)
    offset: float = 0.0
    box: tuple = (0.82, 0.84, 0.3, None)    # centre x/y, width, height (None = the picture's own aspect)
    fit: str = "cover"                      # cover (crop to the box) | contain
    shape: str = "round"                    # round | rect | circle
    hidden: bool = False                    # keep it but don't show it (the clip fills the frame)
    speed: float = 1.0                      # the inset's own speed, on top of the clip's (a 4x timelapse in a frame)
    volume: float = 0.0                     # the inset's own sound mixed in: 0 = silent (the clip's sound carries on), 1 = full
    cam: str = ""                           # camera this picture was recorded with (device label), for lens correction

    @classmethod
    def from_dict(cls, d: dict) -> "Pip":
        return cls(src=str(d.get("clip") or d.get("src")), offset=float(parse_time(d.get("offset", 0) or 0)),
                   box=box4(d.get("box")) or (0.82, 0.84, 0.3, None), fit=str(d.get("fit") or "cover"),
                   shape=str(d.get("shape") or "round"), hidden=bool(d.get("hidden", False)),
                   speed=max(0.01, float(d.get("speed", 1.0) or 1.0)), volume=max(0.0, float(d.get("volume", 0.0) or 0.0)),
                   cam=str(d.get("cam") or ""))

    def time(self, src_t: float) -> float:
        """The inset file's time at main-clip source time `src_t`."""
        return self.offset + self.speed * src_t

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"clip": self.src}
        if self.offset:
            d["offset"] = round(self.offset, 3)
        if self.speed != 1.0:
            d["speed"] = self.speed
        d["box"] = box_dict(self.box)
        if self.fit != "cover":
            d["fit"] = self.fit
        if self.shape != "round":
            d["shape"] = self.shape
        if self.hidden:
            d["hidden"] = True
        if self.volume:
            d["volume"] = self.volume
        if self.cam:
            d["cam"] = self.cam
        return d


def lens_value(v) -> "tuple[float, float] | str | None":
    """A clip's lens setting: None = the camera's configured correction, "off" = none, (k1, k2) = its own.
    Accepts {k1, k2}, [k1, k2], "k1,k2", "off"/"none", ""/None/"auto"."""
    if v is None or v == "" or v == "auto" or v is True:
        return None
    if v is False:                  # a hand-written `lens: off` is a YAML boolean
        return "off"
    if isinstance(v, str):
        if v.strip().lower() in ("off", "none", "no", "false"):
            return "off"
        parts = [x for x in re.split(r"[,\s]+", v.strip()) if x]
        return (float(parts[0]), float(parts[1]) if len(parts) > 1 else 0.0)
    if isinstance(v, dict):
        return (float(v.get("k1") or 0.0), float(v.get("k2") or 0.0))
    if isinstance(v, (list, tuple)) and v:
        return (float(v[0]), float(v[1]) if len(v) > 1 else 0.0)
    raise ValueError(f"lens must be off, auto or k1,k2: {v!r}")


@dataclass
class VideoLayer:
    """A video on the track above the main one (V2): it covers the picture from output time `at` for the
    part of its file from `in` to `out` at `speed`, while the main track's sound carries on — B-roll over
    a talking take, as in any editor with two video tracks. `volume` > 0 mixes its own sound in. It lives
    in timeline time, so it can be dragged anywhere, runs across cuts in the main track, and is split,
    cut and deleted together with what is under it (edits.split_all / ripple_layers)."""
    file: str                       # project-relative (clips/...)
    at: float = 0.0                 # output-timeline seconds
    src_in: float = 0.0
    src_out: float | None = None    # None = the end of the file
    speed: float = 1.0
    volume: float = 0.0             # its own sound: 0 = silent (the main track's sound carries on)
    fit: str = "contain"            # contain (the whole picture, bars filled like a clip's) | cover (crop to fill)
    fade: float = 0.0               # seconds it dissolves in and out (0 = a cut)
    channel: str = "auto"           # how its sound is heard, like a clip's
    polish: str = "auto"
    mic: str = ""
    cam: str = ""                   # the camera it was recorded with (lens correction), like a clip's
    lens: tuple | str | None = None
    box: tuple | None = None        # in a frame on the picture (x, y, w, h fractions, like an inset); None = the whole frame
    shape: str = "round"            # the frame's corners: round | rect | circle
    take: str = ""                  # the narration take (its audio file) this picture was recorded with: Kris on camera
                                    # while narrating (a "scene"); re-recording that stretch replaces it with the words
    id: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict, idx: int) -> "VideoLayer":
        ch = str(d.get("channel") or "auto")
        return cls(file=str(d.get("clip") or d.get("file")), at=max(0.0, parse_time(d.get("at", 0))),
                   src_in=max(0.0, parse_time(d.get("in", 0))), src_out=parse_time(d["out"]) if d.get("out") is not None else None,
                   speed=max(0.01, float(d.get("speed", 1.0) or 1.0)), volume=max(0.0, float(d.get("volume", 0.0) or 0.0)),
                   fit=str(d.get("fit") or "contain"), fade=max(0.0, float(d.get("fade", 0.0) or 0.0)),
                   channel=ch if ch in CHANNELS else "auto", polish=polish_value(d.get("polish")), mic=str(d.get("mic") or ""),
                   cam=str(d.get("cam") or ""), lens=lens_value(d.get("lens")),
                   box=box4(d.get("box")), shape=str(d.get("shape") or "round"), take=str(d.get("take") or ""),
                   id=str(d.get("id") or f"b{idx+1}"), note=str(d.get("note") or ""))

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"clip": self.file, "at": round(self.at, 3)}
        if self.src_in:
            d["in"] = round(self.src_in, 3)
        if self.src_out is not None:
            d["out"] = round(self.src_out, 3)
        if self.speed != 1.0:
            d["speed"] = self.speed
        if self.volume:
            d["volume"] = self.volume
        if self.fit != "contain":
            d["fit"] = self.fit
        if self.fade:
            d["fade"] = self.fade
        if self.channel != "auto":
            d["channel"] = self.channel
        if self.polish != "auto":
            d["polish"] = self.polish
        if self.mic:
            d["mic"] = self.mic
        if self.cam:
            d["cam"] = self.cam
        if self.lens == "off":
            d["lens"] = "off"
        elif isinstance(self.lens, tuple):
            d["lens"] = {"k1": round(self.lens[0], 4), "k2": round(self.lens[1], 4)}
        if self.box:
            d["box"] = box_dict(self.box)
            if self.shape != "round":
                d["shape"] = self.shape
        if self.take:
            d["take"] = self.take
        if self.note:
            d["note"] = self.note
        d["id"] = self.id
        return d


CREDIT_POSITIONS = ("tl", "tr", "bl", "br")


STING_FADE_IN, STING_FADE_OUT = 0.6, 1.0      # a cue's fades when nothing is set (none where two cues meet)


@dataclass
class Sting:
    """A music cue laid over a run of segments: the intro song over the masthead + date card, or a
    track under a few clips. Anchored to segment ids so it follows the segments when the timeline
    changes (splitting a clip keeps the music over both halves). `start` picks where in the song it
    begins; `loop` repeats the song when the segments run longer; `credit` is the attribution shown
    in a corner when it first comes in."""
    file: str                       # project-relative (audio/sting.mp3) or absolute
    from_id: str = ""               # first segment it plays over
    to_id: str = ""                 # last segment (default: same as from_id)
    start: float = 0.0              # offset into the music file
    volume: float = 0.7
    fade_in: float | None = None    # seconds; None = automatic: STING_FADE_IN, or none when another cue ends right there
    fade_out: float | None = None   # None = automatic: STING_FADE_OUT as the next segment cuts in, or none into an abutting cue
    duck: bool = True               # lower it while clips have speech (like the background music)
    loop: bool = False              # repeat the song if the segments run longer than it
    credit: str = ""                # attribution text (multi-line ok) shown when the cue starts
    credit_pos: str = ""            # tl | tr | bl | br (default: style.credit_position)
    credit_for: float | None = None # seconds it stays up (default: style.credit_seconds)
    id: str = ""
    note: str = ""

    @classmethod
    def from_dict(cls, d: dict, idx: int) -> "Sting":
        cf = d.get("credit_for")
        return cls(file=str(d["file"]), from_id=str(d.get("from") or ""), to_id=str(d.get("to") or d.get("from") or ""),
                   start=parse_time(d.get("start", 0)), volume=float(d.get("volume", 0.7)),
                   fade_in=None if d.get("fade_in") in (None, "", "auto") else float(d["fade_in"]),
                   fade_out=None if d.get("fade_out") in (None, "", "auto") else float(d["fade_out"]),
                   duck=bool(d.get("duck", True)), loop=bool(d.get("loop", False)),
                   credit=str(d.get("credit") or ""), credit_pos=str(d.get("credit_pos") or ""),
                   credit_for=None if cf in (None, "") else float(cf),
                   id=str(d.get("id") or f"m{idx+1}"), note=str(d.get("note") or ""))

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"file": self.file, "from": self.from_id}
        if self.to_id and self.to_id != self.from_id:
            d["to"] = self.to_id
        if self.start:
            d["start"] = round(self.start, 3)
        if self.volume != 0.7:
            d["volume"] = self.volume
        if self.fade_in is not None:
            d["fade_in"] = self.fade_in
        if self.fade_out is not None:
            d["fade_out"] = self.fade_out
        if not self.duck:
            d["duck"] = False
        if self.loop:
            d["loop"] = True
        if self.credit:
            d["credit"] = self.credit
        if self.credit_pos:
            d["credit_pos"] = self.credit_pos
        if self.credit_for is not None:
            d["credit_for"] = self.credit_for
        if self.note:
            d["note"] = self.note
        d["id"] = self.id
        return d


@dataclass
class Segment:
    kind: str                       # "clip" | "title"
    id: str = ""
    # clip fields
    src: str = ""                   # path relative to project folder (clips/IMG_1234.MOV)
    in_: float = 0.0
    out: float | None = None        # None = clip end
    speed: float = 1.0
    mute: bool = False
    volume: float = 1.0
    channel: str = "auto"           # auto | stereo | left | right | mix: which channel(s) to hear (left/right: that
                                    # channel copied to both ears, for a mic plugged into one side; auto = detect)
    polish: str = "auto"            # voice polish (media.voice_chain): auto = the project's audio.polish | on | off
    mic: str = ""                   # the microphone a take was recorded with (its browser label); auto polish skips good ones
    group: str = ""                 # segments sharing a tag are selected (and moved, deleted...) together in the GUI
    caption: str | None = None      # convenience: a lower-third shown for the whole clip
    fit: str = "contain"            # contain (letterbox) | cover (crop to fill the canvas)
    overlays: list[Overlay] = field(default_factory=list)
    markers: list[float] = field(default_factory=list)   # moments to come back to (source-clip seconds)
    box: tuple | None = None        # where the picture goes on the frame (x, y, w, h fractions); None = the whole frame
    pip: Pip | None = None          # a second picture in a box over this one (camera over a screen recording)
    cam: str = ""                   # the camera this take was recorded with (browser device label), like a mic name
    lens: tuple | str | None = None # barrel-distortion fix: None = config `lenses` entry for `cam`, "off", or (k1, k2)
    # title fields
    text: str = ""
    subtitle: str = ""
    kicker: str = ""                # small line above the title ("Daily Vlogs")
    image: str | None = None        # background image (project-relative or absolute); text optional
    duration: float = 3.0
    bg: str | None = None           # per-title overrides of style.title_bg / title_fg
    fg: str | None = None
    layout: str = "center"          # center | lower (lower-third style, left aligned)
    # shared
    transition: str | None = None   # transition INTO this segment: cut | fade | dip (None = project default)
    transition_duration: float | None = None
    take: str = ""                  # made by a voice-recorder take that ran past the end of the vlog (the take's file):
                                    # redoing that take removes it
    note: str = ""                  # free-form, ignored by renderer

    # ------------------------------------------------------------------ io
    @classmethod
    def from_dict(cls, d: dict, idx: int) -> "Segment":
        if "clip" in d or "src" in d:
            seg = cls(kind="clip", src=str(d.get("clip") or d.get("src")))
            seg.in_ = parse_time(d.get("in", 0))
            seg.out = parse_time(d["out"]) if d.get("out") is not None else None
            seg.speed = float(d.get("speed", 1.0) or 1.0)
            seg.mute = bool(d.get("mute", False))
            seg.volume = float(d.get("volume", 1.0))
            seg.channel = str(d.get("channel") or "auto")
            if seg.channel not in CHANNELS:
                seg.channel = "auto"
            seg.polish = polish_value(d.get("polish"))
            seg.mic = str(d.get("mic") or "")
            seg.caption = d.get("caption")
            seg.fit = str(d.get("fit") or "contain")
            seg.overlays = [Overlay.from_dict(o) for o in d.get("overlays", []) or []]
            seg.markers = sorted(float(parse_time(x)) for x in d.get("markers") or [])
            seg.box = box4(d.get("box"))
            seg.pip = Pip.from_dict(d["pip"]) if isinstance(d.get("pip"), dict) and (d["pip"].get("clip") or d["pip"].get("src")) else None
            seg.cam = str(d.get("cam") or "")
            seg.lens = lens_value(d.get("lens"))
        elif "title" in d or "image" in d:
            seg = cls(kind="title", text=str(d.get("title") or ""))
            seg.subtitle = str(d.get("subtitle") or "")
            seg.kicker = str(d.get("kicker") or "")
            seg.image = str(d["image"]) if d.get("image") else None
            seg.fit = str(d.get("fit") or "contain")
            seg.duration = float(parse_time(d.get("duration", 3)))
            seg.bg = d.get("bg") or None
            seg.fg = d.get("fg") or None
            seg.layout = str(d.get("layout") or "center")
        else:
            raise ValueError(f"timeline entry #{idx} must have `clip:`, `title:` or `image:`: {d}")
        seg.id = str(d.get("id") or f"s{idx+1}")
        seg.group = str(d.get("group") or "")
        seg.transition = d.get("transition")
        if d.get("transition_duration") is not None:
            seg.transition_duration = float(d["transition_duration"])
        seg.take = str(d.get("take") or "")
        seg.note = str(d.get("note") or "")
        return seg

    def to_dict(self) -> dict:
        d: dict[str, Any] = {}
        if self.kind == "clip":
            d["clip"] = self.src
            if self.in_:
                d["in"] = round(self.in_, 3)
            if self.out is not None:
                d["out"] = round(self.out, 3)
            if self.speed != 1.0:
                d["speed"] = self.speed
            if self.mute:
                d["mute"] = True
            if self.volume != 1.0:
                d["volume"] = self.volume
            if self.channel != "auto":
                d["channel"] = self.channel
            if self.polish != "auto":
                d["polish"] = self.polish
            if self.mic:
                d["mic"] = self.mic
            if self.caption:
                d["caption"] = self.caption
            if self.fit != "contain":
                d["fit"] = self.fit
            if self.overlays:
                d["overlays"] = [o.to_dict() for o in self.overlays]
            if self.markers:
                d["markers"] = [round(x, 3) for x in self.markers]
            if self.box:
                d["box"] = box_dict(self.box)
            if self.pip:
                d["pip"] = self.pip.to_dict()
            if self.cam:
                d["cam"] = self.cam
            if self.lens == "off":
                d["lens"] = "off"
            elif isinstance(self.lens, tuple):
                d["lens"] = {"k1": round(self.lens[0], 4), "k2": round(self.lens[1], 4)}
        else:
            if self.text or not self.image:
                d["title"] = self.text
            if self.image:
                d["image"] = self.image
            if self.kicker:
                d["kicker"] = self.kicker
            if self.subtitle:
                d["subtitle"] = self.subtitle
            d["duration"] = self.duration
            if self.fit != "contain":
                d["fit"] = self.fit
            if self.bg:
                d["bg"] = self.bg
            if self.fg:
                d["fg"] = self.fg
            if self.layout != "center":
                d["layout"] = self.layout
        if self.group:
            d["group"] = self.group
        if self.transition:
            d["transition"] = self.transition
        if self.transition_duration is not None:
            d["transition_duration"] = self.transition_duration
        if self.take:
            d["take"] = self.take
        if self.note:
            d["note"] = self.note
        d["id"] = self.id
        return d


@dataclass
class Output:
    orientation: str = "auto"       # auto | portrait | landscape | square
    resolution: int = 1080          # short side: 720 | 1080 | 2160
    width: int | None = None        # explicit override
    height: int | None = None
    fps: int = 30
    codec: str = "h264"             # h264 | hevc
    quality: str = "high"           # high | medium
    hdr: bool = False               # export HDR (HLG, 10-bit HEVC): iPhone HDR clips keep their look, SDR clips and
                                    # titles are placed at SDR brightness inside it; False = SDR (the HDR clips tone-mapped)
    filename: str = ""              # default: <project-name>.mp4


@dataclass
class Style:
    font: str = "Avenir Next"
    title_bg: str = "#0b0b0f"
    title_fg: str = "#ffffff"
    title_accent: str = "#9aa0b4"   # subtitle color
    caption_bg: str = "#000000a0"   # RGBA hex
    caption_fg: str = "#ffffff"
    transition: str = "cut"         # default transition between segments: cut | fade | dip
    transition_duration: float = 0.5
    fade_in: float = 0.5            # fade from black at start
    fade_out: float = 0.8           # fade to black at end
    title_fade: float = 0.4         # title cards fade their text in/out
    credit_position: str = "tl"     # where music credits appear: tl | tr | bl | br
    credit_seconds: float = 6.0     # how long a music credit stays up
    backdrop: str = "blur"          # behind a picture that doesn't fill the frame (a phone held upright): blur | black


@dataclass
class Music:
    file: str = ""
    volume: float = 0.18
    duck: bool = True               # lower music under speech
    start: float = 0.0              # offset into music file
    fade_out: float = 3.0
    credit: str = ""                # attribution shown in a corner when the vlog starts


@dataclass
class Audio:
    normalize: bool = True          # loudness-normalize the final mix
    match_levels: bool = True       # auto-gain each clip/voiceover toward the same loudness
    target_lufs: float = -18.0
    polish: bool = True             # voice polish on clips and voiceovers (media.voice_chain; per-item `polish` overrides)
    denoise: float = 10.0           # roughly the dB taken off the room noise by the polish (0 = no denoising)
    master_volume: float = 1.0


@dataclass
class Project:
    name: str
    folder: Path
    title: str = ""
    date: str = ""
    output: Output = field(default_factory=Output)
    style: Style = field(default_factory=Style)
    music: Music = field(default_factory=Music)
    audio: Audio = field(default_factory=Audio)
    timeline: list[Segment] = field(default_factory=list)
    voiceovers: list[Voiceover] = field(default_factory=list)
    stings: list[Sting] = field(default_factory=list)
    images: list[ImageLayer] = field(default_factory=list)
    videos: list[VideoLayer] = field(default_factory=list)     # V2: videos over the main track
    extra: dict = field(default_factory=dict)    # unknown top-level keys, preserved

    # ------------------------------------------------------------------ paths
    @property
    def path(self) -> Path:
        return self.folder / PROJECT_FILE

    @property
    def clips_dir(self) -> Path:
        return self.folder / "clips"

    @property
    def cache_dir(self) -> Path:
        return self.folder / "cache"

    @property
    def out_dir(self) -> Path:
        return self.folder / "out"

    @property
    def audio_dir(self) -> Path:
        return self.folder / "audio"

    def ensure_dirs(self) -> None:
        for d in (self.folder, self.clips_dir, self.cache_dir, self.out_dir, self.audio_dir):
            d.mkdir(parents=True, exist_ok=True)

    def resolve(self, rel: str) -> Path:
        p = Path(rel).expanduser()
        return p if p.is_absolute() else (self.folder / p)

    def output_filename(self) -> str:
        return self.output.filename or f"{_slug(self.title or self.name)}.mp4"

    # ------------------------------------------------------------------ io
    @classmethod
    def new(cls, folder: Path, title: str = "", date: str = "") -> "Project":
        folder = Path(folder)
        date = date or dt.date.today().isoformat()
        p = cls(name=folder.name, folder=folder, title=title or folder.name, date=date)
        return p

    @classmethod
    def load(cls, folder: Path) -> "Project":
        folder = Path(folder)
        path = folder / PROJECT_FILE
        data = yaml.load(path.read_text(), Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader)) or {}   # libyaml: 5x faster
        return cls.from_dict(data, folder)

    @classmethod
    def from_dict(cls, data: dict, folder: Path) -> "Project":
        folder = Path(folder)
        known = {"title", "date", "output", "style", "music", "audio", "timeline", "voiceovers", "stings", "images", "videos"}
        p = cls(name=folder.name, folder=folder)
        p.title = str(data.get("title") or folder.name)
        p.date = str(data.get("date") or "")
        p.output = _fill(Output, data.get("output"))
        p.style = _fill(Style, data.get("style"))
        p.music = _fill(Music, data.get("music"))
        p.audio = _fill(Audio, data.get("audio"))
        p.timeline = [Segment.from_dict(s, i) for i, s in enumerate(data.get("timeline") or [])]
        p.voiceovers = [Voiceover.from_dict(v, i) for i, v in enumerate(data.get("voiceovers") or [])]
        p.stings = [Sting.from_dict(v, i) for i, v in enumerate(data.get("stings") or [])]
        p.images = [ImageLayer.from_dict(v, i) for i, v in enumerate(data.get("images") or [])]
        p.videos = [VideoLayer.from_dict(v, i) for i, v in enumerate(data.get("videos") or []) if isinstance(v, dict) and (v.get("clip") or v.get("file"))]
        seen_b: set[str] = set()
        for i, b in enumerate(p.videos):
            if not b.id or b.id in seen_b:
                b.id = p._free_id("b", seen_b | {x.id for x in p.videos[i + 1:]})
            seen_b.add(b.id)
        p.extra = {k: v for k, v in data.items() if k not in known}
        p.renumber_ids()
        return p

    def to_dict(self) -> dict:
        d: dict[str, Any] = {"title": self.title, "date": self.date}
        for key, obj, default in (("output", self.output, Output()), ("style", self.style, Style())):
            c = _compact(asdict(obj), default)
            if c:
                d[key] = c
        if self.music.file:
            d["music"] = _compact(asdict(self.music), Music(), keep={"file"})
        au = _compact(asdict(self.audio), Audio())
        if au:
            d["audio"] = au
        d.update(self.extra)
        d["timeline"] = [s.to_dict() for s in self.timeline]
        if self.voiceovers:
            d["voiceovers"] = [v.to_dict() for v in self.voiceovers]
        if self.stings:
            d["stings"] = [m.to_dict() for m in self.stings]
        if self.images:
            d["images"] = [m.to_dict() for m in self.images]
        if self.videos:
            d["videos"] = [m.to_dict() for m in self.videos]
        return d

    def save(self) -> None:
        self.ensure_dirs()
        header = (
            "# krisvideos project. Edit freely; the app reloads on change.\n"
            "# Times accept seconds (12.5) or m:ss (0:12.5). `in`/`out` are source-clip times.\n"
        )
        self.path.write_text(header + yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True, width=100))

    # ------------------------------------------------------------------ edits
    def renumber_ids(self) -> None:
        seen: set[str] = set()
        for i, s in enumerate(self.timeline):
            if not s.id or s.id in seen:
                s.id = f"s{i+1}"
                n = i + 1
                while s.id in seen:
                    n += 1
                    s.id = f"s{n}"
            seen.add(s.id)

    def add_voiceover(self, file: str, at: float, **kw) -> Voiceover:
        ids = {v.id for v in self.voiceovers}
        n = len(self.voiceovers) + 1
        while f"v{n}" in ids:
            n += 1
        vo = Voiceover(file=file, at=at, id=f"v{n}", **kw)
        self.voiceovers.append(vo)
        self.voiceovers.sort(key=lambda v: v.at)
        return vo

    def add_sting(self, file: str, from_id: str, to_id: str = "", **kw) -> Sting:
        ids = {m.id for m in self.stings}
        n = len(self.stings) + 1
        while f"m{n}" in ids:
            n += 1
        m = Sting(file=file, from_id=from_id, to_id=to_id or from_id, id=f"m{n}", **kw)
        self.stings.append(m)
        return m

    def add_image(self, file: str, at: float, duration: float = 3.0, **kw) -> ImageLayer:
        ids = {m.id for m in self.images}
        n = len(self.images) + 1
        while f"i{n}" in ids:
            n += 1
        m = ImageLayer(file=file, at=max(0.0, at), duration=max(0.2, duration), id=f"i{n}", **kw)
        self.images.append(m)
        return m

    @staticmethod
    def _free_id(prefix: str, taken) -> str:
        n = 1
        while f"{prefix}{n}" in taken:
            n += 1
        return f"{prefix}{n}"

    def add_video(self, file: str, at: float, **kw) -> VideoLayer:
        """A video on the track above the main one, from output time `at`."""
        b = VideoLayer(file=file, at=max(0.0, at), id=self._free_id("b", {x.id for x in self.videos}), **kw)
        self.videos.append(b)
        self.videos.sort(key=lambda x: x.at)
        return b

    def video(self, bid: str) -> VideoLayer:
        for b in self.videos:
            if b.id == bid:
                return b
        raise KeyError(bid)

    def image(self, iid: str) -> ImageLayer:
        for m in self.images:
            if m.id == iid:
                return m
        raise KeyError(iid)

    def sting(self, mid: str) -> Sting:
        for m in self.stings:
            if m.id == mid:
                return m
        raise KeyError(mid)

    def voiceover(self, vid: str) -> Voiceover:
        for v in self.voiceovers:
            if v.id == vid:
                return v
        raise KeyError(vid)

    def next_group(self) -> str:
        tags = {s.group for s in self.timeline if s.group}
        n = 1
        while f"g{n}" in tags:
            n += 1
        return f"g{n}"

    def index_of(self, seg_id: str) -> int:
        for i, s in enumerate(self.timeline):
            if s.id == seg_id:
                return i
        raise KeyError(seg_id)

    def next_id(self) -> str:
        ids = {s.id for s in self.timeline}
        n = len(self.timeline) + 1
        while f"s{n}" in ids:
            n += 1
        return f"s{n}"

    def add_clip(self, src: str, at: int | None = None, **kw) -> Segment:
        seg = Segment(kind="clip", src=src, id=self.next_id(), **kw)
        self._insert(seg, at)
        return seg

    def add_title(self, text: str, subtitle: str = "", duration: float = 3.0, at: int | None = None, **kw) -> Segment:
        seg = Segment(kind="title", text=text, subtitle=subtitle, duration=duration, id=self.next_id(), **kw)
        self._insert(seg, at)
        return seg

    def _insert(self, seg: Segment, at: int | None) -> None:
        if at is None or at >= len(self.timeline):
            self.timeline.append(seg)
        else:
            self.timeline.insert(max(0, at), seg)

    def remove(self, seg_id: str) -> Segment:
        return self.timeline.pop(self.index_of(seg_id))

    def move(self, seg_id: str, new_index: int) -> None:
        seg = self.remove(seg_id)
        self.timeline.insert(max(0, min(new_index, len(self.timeline))), seg)


def polish_value(v) -> str:
    """Normalize a `polish` value: bools and on/off/auto strings → "auto" | "on" | "off"."""
    if isinstance(v, bool):
        return "on" if v else "off"
    v = str(v or "auto").lower()
    return v if v in POLISH else "auto"


def _fill(cls, data):
    data = data or {}
    obj = cls()
    for k, v in data.items():
        if hasattr(obj, k) and v is not None:
            cur = getattr(obj, k)
            if isinstance(cur, bool):
                v = bool(v)
            elif isinstance(cur, int) and not isinstance(cur, bool):
                v = int(v)
            elif isinstance(cur, float):
                v = float(v)
            setattr(obj, k, v)
    return obj


def _compact(d: dict, default_obj, keep: set | None = None) -> dict:
    """Drop keys equal to their defaults so the YAML stays short."""
    defaults = asdict(default_obj)
    return {k: v for k, v in d.items() if (keep and k in keep) or defaults.get(k) != v}
