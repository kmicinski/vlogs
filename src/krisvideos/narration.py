"""Narration mode helpers (the GUI's voiceover booth, web/narrate.js): captions from the narration, and timelapses
slowed down so the picture lasts as long as the words over it.

Captions: every narration layer (`kind: voice`) is transcribed by the local Whisper model (`ai._whisper`, the same
large-v3-turbo the footage analysis uses) with word timestamps, once per file (`cache/<file>.words.json`, keyed by
size/mtime), and only the part of the file the layer plays (`in`→`out`) is kept, moved to timeline time. Words are
grouped into short cues (≤ 42 characters, ≤ 3.5 s, broken at pauses and sentence ends) → an .srt next to the export,
or burned in as caption overlays on the clips (`burn_captions`; replaced on the next run, removed by `unburn_captions`).

Fit to voice: a timelapse (speed > 1.5) whose narration runs on past its end is slowed (never below 1×) so the
picture ends with the words (`fit_suggestions` / `apply_fit`); the server's commit then moves every later layer
along with its frames (`edits.follow_content`)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .config import Config
from .project import Overlay, Project

MAX_CHARS = 42
MAX_SECS = 3.5
PAUSE = 0.6
LAPSE = 1.5          # a clip faster than this counts as a timelapse
FIT_MARGIN = 0.3     # seconds of picture left after the last word


# ------------------------------------------------------------------ words
def _words_path(p: Project, rel: str) -> Path:
    return p.cache_dir / f"{Path(rel).name}.words.json"


def file_words(p: Project, rel: str, cfg: Config) -> list[list]:
    """[[start, end, word], ...] in file seconds (cached)."""
    f = p.resolve(rel)
    st = f.stat()
    key = {"size": st.st_size, "mtime": int(st.st_mtime), "v": 1}
    cp = _words_path(p, rel)
    try:
        c = json.loads(cp.read_text())
        if c.get("key") == key:
            return c["words"]
    except (OSError, ValueError):
        pass
    from . import ai           # GPU / model only when captions are asked for
    import numpy as np
    model = ai._whisper(cfg)
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(f), "-vn", "-ac", "1", "-ar", "16000",
                        "-f", "f32le", "pipe:1"], capture_output=True)
    audio = np.frombuffer(r.stdout, np.float32)
    words: list[list] = []
    if audio.size >= 8000:
        segs, _ = model.transcribe(audio, language=cfg.ai_language or None, word_timestamps=True, vad_filter=True,
                                   condition_on_previous_text=False, beam_size=5)
        for s in segs:
            if s.no_speech_prob > 0.6 and s.avg_logprob < -0.8:
                continue
            words += [[round(float(w.start), 2), round(float(w.end), 2), w.word.strip()] for w in (s.words or []) if w.word.strip()]
    p.cache_dir.mkdir(parents=True, exist_ok=True)
    cp.write_text(json.dumps({"key": key, "words": words}))
    return words


def timeline_words(p: Project, cfg: Config, file_duration=lambda rel: None) -> list[list]:
    """Every narrated word on the timeline: [[t0, t1, word], ...] sorted, from the part of each layer that plays."""
    out = []
    for v in p.voiceovers:
        if v.kind != "voice" or v.volume <= 0 or not p.resolve(v.file).exists():
            continue
        end = v.src_out if v.src_out is not None else (file_duration(v.file) or 1e9)
        for w0, w1, w in file_words(p, v.file, cfg):
            mid = (w0 + w1) / 2
            if v.src_in - 1e-3 <= mid < end:
                out.append([round(v.at + (max(w0, v.src_in) - v.src_in), 3), round(v.at + (min(w1, end) - v.src_in), 3), w])
    out.sort()
    return out


def cues(words: list[list]) -> list[dict]:
    """Group words into caption cues: {start, end, text}."""
    out: list[dict] = []
    cur: list[list] = []

    def flush():
        if cur:
            out.append({"start": cur[0][0], "end": cur[-1][1], "text": " ".join(w for _, _, w in cur).strip()})
            cur.clear()
    for w in words:
        if cur:
            text = " ".join(x for _, _, x in cur) + " " + w[2]
            if (w[0] - cur[-1][1] > PAUSE or len(text) > MAX_CHARS or w[1] - cur[0][0] > MAX_SECS
                    or cur[-1][2][-1:] in ".?!"):
                flush()
        cur.append(w)
    flush()
    for a, b in zip(out, out[1:]):       # a cue stays up until the next one (or a short hold), never overlapping it
        a["end"] = round(min(max(a["end"], a["start"] + 1.0), b["start"]), 3)
    if out:
        out[-1]["end"] = round(max(out[-1]["end"], out[-1]["start"] + 1.0), 3)
    return out


def srt(cs: list[dict]) -> str:
    def ts(t: float) -> str:
        ms = int(round(max(0.0, t) * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    return "".join(f"{i}\n{ts(c['start'])} --> {ts(c['end'])}\n{c['text']}\n\n" for i, c in enumerate(cs, 1))


# ------------------------------------------------------------------ burned-in captions
def unburn_captions(p: Project) -> int:
    """Take off the caption overlays an earlier `burn_captions` put on the clips (only those: matched by segment,
    time and text, so captions Kris typed himself stay)."""
    old = p.extra.get("narration_captions") or []
    mine = {(o.get("seg"), round(float(o.get("at", 0)), 3), o.get("text")) for o in old if isinstance(o, dict)}
    n = 0
    for s in p.timeline:
        keep = [o for o in s.overlays if (s.id, round(o.at, 3), o.text) not in mine]
        n += len(s.overlays) - len(keep)
        s.overlays = keep
    p.extra.pop("narration_captions", None)
    return n


def burn_captions(p: Project, cs: list[dict]) -> int:
    """Put the cues on the clips as caption overlays (segment-relative output seconds), split at clip edges."""
    from . import render
    unburn_captions(p)
    layout = render.compute_layout(p)
    made = []
    for c in cs:
        for pl in layout.placed:
            a, b = max(c["start"], pl.start), min(c["end"], pl.end)
            if b - a < 0.3 or pl.seg.kind != "clip":
                continue
            ov = Overlay(text=c["text"], at=round(a - pl.start, 3), duration=round(b - a, 3), position="bottom", style="caption")
            pl.seg.overlays.append(ov)
            made.append({"seg": pl.seg.id, "at": ov.at, "text": ov.text})
    for s in p.timeline:
        s.overlays.sort(key=lambda o: o.at)
    p.extra["narration_captions"] = made
    return len(made)


# ------------------------------------------------------------------ fit pictures to the voice
def fit_suggestions(p: Project, file_duration=lambda rel: None) -> list[dict]:
    """Timelapses whose narration runs past their end: {id, note, speed, new_speed, over (s), fits}. The words that
    start in (or run into) the segment and end after it decide: the piece must grow by k = (b - a') / (E - a') where a'
    is where the words enter the segment (their frames keep their place when it slows), E its end, b their end."""
    from . import render
    from .edits import layer_span
    layout = render.compute_layout(p)
    spans = [s for s in (layer_span(v, file_duration(v.file)) for v in p.voiceovers if v.kind == "voice") if s]
    out = []
    for pl in layout.placed:
        s = pl.seg
        spd = s.speed or 1.0
        if s.kind != "clip" or spd <= LAPSE:
            continue
        S, E = pl.start, pl.end
        k, over = 1.0, 0.0
        for a, b in spans:
            if a < E - 0.05 and b > E + 0.05:
                a2 = max(a, S)
                need = (b + FIT_MARGIN - a2) / max(0.05, E - a2)
                if need > k:
                    k, over = need, b - E
        if k <= 1.0:
            continue
        new = max(1.0, spd / k)
        out.append({"id": s.id, "note": s.note, "speed": spd, "new_speed": round(new, 3), "over": round(over, 2),
                    "fits": spd / k >= 1.0, "duration": round(pl.duration, 2),
                    "new_duration": round(pl.duration * spd / new, 2)})
    return out


def apply_fit(p: Project, ids: list[str] | None = None, file_duration=lambda rel: None) -> list[dict]:
    """Slow the suggested timelapses (all, or `ids`). The caller commits (follow_content moves the later layers)."""
    sug = [x for x in fit_suggestions(p, file_duration) if ids is None or x["id"] in ids]
    for x in sug:
        seg = next(s for s in p.timeline if s.id == x["id"])
        seg.speed = x["new_speed"]
    return sug
