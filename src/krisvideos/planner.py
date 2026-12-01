"""The first-pass edit: hours of analyzed footage → a 5–15 minute vlog Kris only has to narrate over.

Two engines share one pipeline:

  local   (heuristic, no network, < 1 s for a hundred clips, deterministic) reads each clip's analysis
          (`ai.py`: people / motion / light per second, Whisper words) and turns it into *candidates*:
            talk    him speaking (in whole sentences: cut points snap to Whisper word edges), kept at 1×
            work    stretches with someone in frame and nothing said: timelapses
            broll   a short clip with nobody in it but something moving (a look around), kept short
          dropping what is empty (`ai.empty_spans`), dark (a pocket) or too short to be meant.
          Work candidates are grouped into *sessions* (one activity: consecutive clips shot minutes apart
          from the same spot), because "an hour of painting" is often twelve 5-minute clips: the speed is
          chosen for the session as a whole, sublinearly in its length (SPEED_CURVE: 20 s → 2×, 5 min →
          16×, an hour → 60×), snapped to nice values, and its first and last pieces (the start and the
          reveal) play slower than its middle. Then `_fit` hits the target length with one global
          compression factor (bisection), dropping the least valuable pieces only when even the
          fastest version is too long; at least one talk piece always survives.
  claude  (only when asked for: engine="claude"; "auto" means local) headless Claude Code on Kris's claude.ai
          subscription — `claude_subscription_ok` checks the login before each run and every credential that could
          bill per token is stripped from its environment (`_clean_env`), so it never spends money — gets a footage log (the
          local candidates + a 10-s activity table per clip) and contact sheets (labelled frames, one
          JPEG per clip or a few short clips) and returns an edit decision list with a narrator note per
          piece. Its answer is validated and repaired (clips exist, times inside them, shooting order,
          length re-fit with the same `_fit`); any failure falls back to the local plan with a warning.

The result is a `Plan` of `Piece`s (clips with in/out/speed/note, and title cards); `apply_plan` puts it on
the timeline after the intro cards; the last plan is kept in `<project>/cache/plan.json`.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import ai, chrono
from .config import Config

# ------------------------------------------------------------------ knobs
NICE_SPEEDS = (1, 1.5, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 100, 150, 200, 300, 500, 1000)
# source seconds of one activity → its natural speed, interpolated in log-log: output = len / speed grows
# sublinearly (8 s → 8 s, 20 s → 10 s, 1 min → 12 s, 5 min → 19 s, 1 h → 1 min, 4 h → 2 min)
SPEED_CURVE = ((8, 1.0), (20, 2.0), (60, 5.0), (300, 16.0), (3600, 60.0), (14400, 120.0))
MAX_SPEED = 1000.0
MIN_CLIP = 1.5          # s: shorter files are accidents
MIN_WORK = 2.0          # s: a shorter stretch of work between cuts is not worth a piece
MIN_SCENE = 20.0        # s: a change of view only splits work into pieces at least this long
MIN_OUT = 2.5          # s on screen: a shorter piece flashes by (choppy); it is left out and the rest slow down
WORD_JOIN = 1.5         # s: words closer than this are one utterance
TALK_JOIN = 4.0         # s: utterances closer than this stay one talk piece (the pause plays)
TALK_MAX = 45.0         # s: a longer conversation is split (at a pause) into pieces that can be dropped one by one
TALK_AROUND = 60.0      # s either side of a talk piece looked at for `chatter`
LONG_TALK = 90.0        # s of talk with hardly a pause: a conversation, a podcast or the TV more than him talking to
                        # the camera, so it is kept only when there is room (lowest talk value)
TALK_MIN_WORDS = 4      # fewer words ("Good job.") is incidental: it stays part of the work around it
TALK_PAD = (0.35, 0.6)  # s before the first / after the last word (Whisper edges are a little tight)
DARK = 0.06             # mean luma: a pocket or a lens cap
HANDHELD_MOTION = 0.06  # median frame difference of a piece: the camera is moving, not just him
SAME_VIEW = 0.2         # ai.similar() of two neighbouring scenes below this = the camera moved (him walking close
                        # past the lens drops it to ~0.25, so only a real change of view cuts)
SAME_PLACE = 0.25       # ...of two pieces: below this = another place, a new activity (same shop ~0.35–0.85, driveway vs
                        # garage ~0.1)
SESSION_GAP = 600.0     # s between clips that can still be one activity
SCENE_LUMA_JUMP = 0.12  # a brightness change this big (smoothed) = the camera moved to another spot
REVEAL = 1.5            # first/last piece of an activity: this much slower (and worth more) than its middle
SPLIT_LONG = 300.0      # s: a single piece longer than this gets its own start / middle / finish
TALK_SHARE_MAX = 0.4    # talk beyond this share of the target is thinned (lowest value first) before work is
C_MIN, C_MAX = 0.3, 6.0  # compression range: never slower than ~1/3 of the natural speed (an hour of
                        # painting doesn't become 10 minutes of it), at most 6× faster before pieces are dropped
OVERSHOOT = 0.03        # aim at most this far over the target ("going over a bit is fine")
DAY_CARD = 2.0
BROLL_SECS = 4.0        # a look-around clip contributes this much at most...
BROLL_MAX_COMP = 2.5    # ...and none once the day has to be squeezed this hard
MUTE_FASTER = 2.5       # a timelapse faster than this plays silent (sped-up shop noise is not nice)
CLAUDE_TIMEOUT = 15 * 60
CLAUDE_MODEL = "opus"
SHEET_COLS, TILE_W = 5, 288       # contact sheets: 5 tiles across, 288 px wide each (landscape 16:9)
SHEET_MAX_TILES = 40
TILE_BUDGET = 1100                # frames over all sheets (≈ 28 sheets): what one Claude run looks at


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ the contract
@dataclass
class Piece:
    kind: str = "clip"          # "clip" | "title"
    src: str = ""               # project-relative clip path
    in_: float = 0.0            # source seconds
    out: float = 0.0
    speed: float = 1.0
    note: str = ""              # what happens here, for the narrator (a teleprompter beat)
    text: str = ""              # title text (kind == "title"), e.g. "Tuesday"
    duration: float = 2.0       # title duration
    # optional extras
    subtitle: str = ""          # title: a second line ("Nov 25")
    mute: bool = False          # a timelapse plays silent
    role: str = ""              # talk | work | broll | day (what the planner thought it was)
    cand: str = ""              # the candidate id it came from (footage log)
    when: str = ""              # local shot time of its first frame, "1:28 pm"

    @property
    def length(self) -> float:
        """Seconds on the output timeline."""
        if self.kind == "title":
            return self.duration
        return max(0.0, self.out - self.in_) / max(0.05, self.speed)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["in"] = round(d.pop("in_"), 3)
        d["out"] = round(self.out, 3)
        d["length"] = round(self.length, 2)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Piece":
        names = set(cls.__dataclass_fields__)
        kw = {k: v for k, v in d.items() if k in names}
        if "in" in d:
            kw["in_"] = float(d["in"])
        return cls(**kw)


@dataclass
class Plan:
    pieces: list[Piece]
    engine: str
    target: float
    total: float
    title: str = ""
    summary: str = ""
    warnings: list[str] = field(default_factory=list)
    srcs: list[str] = field(default_factory=list)       # the clips it was planned from (a re-plan starts from these)
    prompt: str = ""
    stats: dict = field(default_factory=dict)            # footage seconds, timings, counts

    def to_dict(self) -> dict:
        return {"engine": self.engine, "target": round(self.target, 2), "total": round(self.total, 2),
                "title": self.title, "summary": self.summary, "warnings": list(self.warnings),
                "srcs": list(self.srcs), "prompt": self.prompt, "stats": self.stats,
                "pieces": [p.to_dict() for p in self.pieces]}

    @classmethod
    def from_dict(cls, d: dict) -> "Plan":
        return cls(pieces=[Piece.from_dict(x) for x in d.get("pieces") or []], engine=str(d.get("engine") or ""),
                   target=float(d.get("target") or 0), total=float(d.get("total") or 0),
                   title=str(d.get("title") or ""), summary=str(d.get("summary") or ""),
                   warnings=list(d.get("warnings") or []), srcs=list(d.get("srcs") or []),
                   prompt=str(d.get("prompt") or ""), stats=dict(d.get("stats") or {}))


def plan_path(folder: Path) -> Path:
    return Path(folder) / "cache" / "plan.json"


def load_plan(folder: Path) -> Plan | None:
    try:
        return Plan.from_dict(json.loads(plan_path(folder).read_text()))
    except (OSError, ValueError, TypeError):
        return None


def save_plan(folder: Path, plan: Plan, **extra) -> None:
    f = plan_path(folder)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan.to_dict() | extra, indent=1))
    tmp.replace(f)


# ------------------------------------------------------------------ candidates
@dataclass
class Cand:
    """A stretch of one clip the plan may use."""
    id: str
    src: str
    in_: float
    out: float
    role: str                       # talk | work | broll
    shot: dt.datetime | None = None # UTC of its in point
    said: str = ""
    words: int = 0
    people: float = 0.0             # share of samples with someone in frame
    motion: float = 0.0             # median frame difference
    luma: float = 0.5
    handheld: bool = False
    session: int = -1
    pos: str = ""                   # only | first | mid | last within its session
    base: float = 1.0               # natural speed
    k: float = 1.0                  # how strongly the global compression applies (short activities resist)
    value: float = 1.0
    long_talk: bool = False         # part of a long unbroken stretch of talk (LONG_TALK)
    chatter: float = 0.0            # talk: share of the surrounding ±TALK_AROUND s that is speech too
    fixed: bool = False             # talk: always 1×, never compressed
    sig: str | None = None          # ai.sig_at at its middle (what the picture looks like), when the analysis has it

    @property
    def length(self) -> float:
        return self.out - self.in_


def _interp_speed(secs: float) -> float:
    """SPEED_CURVE in log-log."""
    pts = SPEED_CURVE
    if secs <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if secs <= x1:
            f = (math.log(secs) - math.log(x0)) / (math.log(x1) - math.log(x0))
            return math.exp(math.log(y0) + f * (math.log(y1) - math.log(y0)))
    (x0, y0), (x1, y1) = pts[-2], pts[-1]
    slope = (math.log(y1) - math.log(y0)) / (math.log(x1) - math.log(x0))
    return y1 * (secs / x1) ** slope


def snap_speed(v: float) -> float:
    """The nearest nice speed (in log terms): 2, 3, 4, 6, 8, 12, 16, 24 … 1000."""
    v = min(MAX_SPEED, max(1.0, v))
    return float(min(NICE_SPEEDS, key=lambda s: abs(math.log(s) - math.log(v))))


def quick_speed(p, src_rel: str, v: float, fps: float = 30.0) -> float:
    """A timelapse speed moved onto the clip's quick-export speed when it is close (media.smooth_speed: 28x for
    iPhone footage, or twice that): 24x and 32x become 28x, 48x and 64x become 56x. Just below it a timelapse
    costs the most to export (every frame decoded); on it, one keyframe per output frame."""
    from . import media
    t = media.smooth_speed(media.keyframe_gap(p, src_rel), fps)
    if not t or t < 4 or v < 0.7 * t:
        return v
    k = max(1, round(v / t))
    return round(k * t, 3) if k <= 2 and 0.7 <= v / (k * t) <= 1.3 else v


def _median(xs: list[float], default: float = 0.0) -> float:
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else default


def _words(a: dict) -> list[list]:
    """All words [t0, t1, text], without Whisper's hallucinated loops (the same line over and over)."""
    tr = a.get("transcript") or []
    counts: dict[str, int] = {}
    for s in tr:
        k = re.sub(r"\W+", " ", s.get("text", "").lower()).strip()
        counts[k] = counts.get(k, 0) + 1
    out = []
    for s in tr:
        k = re.sub(r"\W+", " ", s.get("text", "").lower()).strip()
        if counts.get(k, 0) >= 3 and len(k.split()) <= 6:
            continue
        out += [w for w in s.get("words") or [] if w[1] > w[0] - 1e-3]
    return sorted(out)


def _talk_spans(words: list[list], dur: float) -> list[tuple[float, float, list]]:
    """Whole sentences: words → utterances (gap ≤ WORD_JOIN) → talk pieces (gap ≤ TALK_JOIN, ≤ TALK_MAX long,
    ≥ TALK_MIN_WORDS words). Cut points sit TALK_PAD outside the first/last word, never inside a neighbour."""
    utts: list[list] = []
    for w in words:
        if utts and w[0] - utts[-1][-1][1] <= WORD_JOIN:
            utts[-1].append(w)
        else:
            utts.append([w])
    groups: list[list] = []
    for u in utts:
        if groups and u[0][0] - groups[-1][-1][1] <= TALK_JOIN and u[-1][1] - groups[-1][0][0] <= TALK_MAX:
            groups[-1] += u
        else:
            groups.append(list(u))
    # whole sentences: a piece that runs on past its last full stop into a dangling fragment ("…there we go.
    # I") ends at the full stop; the fragment joins the next piece when that follows soon, else it is dropped
    for n, g in enumerate(groups):
        if g[-1][2].rstrip().endswith((".", "?", "!")):
            continue
        e = max((i for i, w in enumerate(g) if w[2].rstrip().endswith((".", "?", "!"))), default=-1)
        if e + 1 < TALK_MIN_WORDS:
            continue
        tail = g[e + 1:]
        groups[n] = g[:e + 1]
        if n + 1 < len(groups) and groups[n + 1][0][0] - tail[-1][1] <= TALK_JOIN:
            groups[n + 1] = tail + groups[n + 1]
    # ...and one that starts mid-sentence (the words before it trailed off without a full stop, moments ago)
    # starts after its first full stop instead, when enough is left
    for n, g in enumerate(groups):
        i = words.index(g[0])
        if i == 0 or words[i - 1][2].rstrip().endswith((".", "?", "!")) or g[0][0] - words[i - 1][1] > 15:
            continue
        e = next((k for k, w in enumerate(g) if w[2].rstrip().endswith((".", "?", "!"))), len(g))
        if len(g) - (e + 1) >= TALK_MIN_WORDS:
            groups[n] = g[e + 1:]
    out = []
    for g in groups:
        if len(g) < TALK_MIN_WORDS or g[-1][1] - g[0][0] < 1.0:
            continue
        i = words.index(g[0])
        j = words.index(g[-1])
        lo = words[i - 1][1] + 0.05 if i > 0 else 0.0
        hi = words[j + 1][0] - 0.05 if j + 1 < len(words) else dur
        t0 = max(0.0, lo, g[0][0] - TALK_PAD[0])
        t1 = min(dur, hi, g[-1][1] + TALK_PAD[1])
        if t1 > t0:
            out.append((round(t0, 3), round(t1, 3), g))
    return out


def _scene_cuts(a: dict, rs: list[dict]) -> list[float]:
    """Where the camera moved to another spot. `ai.scenes(a)` (shot segmentation from the per-sample visual
    signatures) when ai.py has it; else brightness jumps in the smoothed luma."""
    fn, sim = getattr(ai, "scenes", None), getattr(ai, "similar", None)
    if fn and a.get("sig"):
        # ai.scenes also starts a scene when someone enters or leaves, or talking starts: the empty stretches and
        # the talk are cut already, so only a change of *view* (the next scene doesn't look like this one) splits
        try:
            cuts, prev = [], None
            for sc in fn(a) or []:
                t0 = float(sc.get("start", sc.get("t0", 0)))
                if prev is not None and t0 > 0.5 and (not sim or not sc.get("sig") or not prev.get("sig")
                                                      or sim(prev["sig"], sc["sig"]) < SAME_VIEW):
                    cuts.append(t0)
                prev = sc
            return sorted(cuts)
        except Exception:
            pass
    if len(rs) < 9:
        return []
    lum = [r["luma"] for r in rs]
    sm = [_median(lum[max(0, i - 2): i + 3]) for i in range(len(lum))]
    cuts, last = [], -1e9
    for i in range(3, len(sm)):
        if abs(sm[i] - sm[i - 3]) > SCENE_LUMA_JUMP and rs[i]["t"] - last > 10:
            cuts.append(rs[i - 1]["t"])
            last = rs[i]["t"]
    return cuts


def _subtract(spans: list[tuple[float, float]], holes: list[tuple[float, float]]) -> list[tuple[float, float]]:
    for h0, h1 in holes:
        nxt = []
        for a0, a1 in spans:
            if h1 <= a0 or h0 >= a1:
                nxt.append((a0, a1))
                continue
            if h0 > a0:
                nxt.append((a0, h0))
            if h1 < a1:
                nxt.append((h1, a1))
        spans = nxt
    return spans


def _dark_runs(rs: list[dict], dur: float) -> list[tuple[float, float]]:
    out, i = [], 0
    while i < len(rs):
        if rs[i]["luma"] >= DARK:
            i += 1
            continue
        j = i
        while j + 1 < len(rs) and rs[j + 1]["luma"] < DARK:
            j += 1
        x0 = 0.0 if i == 0 else (rs[i - 1]["t"] + rs[i]["t"]) / 2
        x1 = dur if j == len(rs) - 1 else (rs[j]["t"] + rs[j + 1]["t"]) / 2
        if x1 - x0 >= 2.0:
            out.append((x0, x1))
        i = j + 1
    return out


def _stats(c: Cand, rs: list[dict], a: dict | None = None) -> None:
    win = [r for r in rs if c.in_ <= r["t"] <= c.out] or [min(rs, key=lambda r: abs(r["t"] - c.in_))] if rs else []
    if not win:
        return
    c.people = sum(1 for r in win if r["people"] > 0) / len(win)
    c.motion = _median([r["motion"] for r in win])
    c.luma = _median([r["luma"] for r in win], 0.5)
    c.handheld = c.motion > HANDHELD_MOTION and len(win) >= 3
    if a is not None and a.get("sig") and hasattr(ai, "sig_at"):
        try:
            c.sig = ai.sig_at(a, (c.in_ + c.out) / 2)
        except Exception:
            c.sig = None


def clip_cands(src: str, a: dict | None, shot: dt.datetime | None, duration: float, min_gap: float = 3.0,
               ids=None) -> list[Cand]:
    """One clip's candidates, in source order. `a` = its analysis (None: unknown, all of it is one work piece)."""
    ids = ids or (f"c{n}" for n in range(1, 10 ** 6))
    dur = float((a or {}).get("duration") or duration or 0)
    if dur < MIN_CLIP:
        return []
    at = (lambda t: shot + dt.timedelta(seconds=t)) if shot else (lambda t: None)
    if a is None:
        c = Cand(next(ids), src, 0.0, dur, "work", at(0), value=1.0)
        return [c]
    rs = ai.rows(a)
    words = _words(a)
    talks = _talk_spans(words, dur)
    empty = [tuple(e) for e in ai.empty_spans(a, min_gap)]
    dark = _dark_runs(rs, dur)
    out: list[Cand] = []
    for t0, t1, g in talks:
        said = " ".join(w[2] for w in g)
        c = Cand(next(ids), src, t0, t1, "talk", at(t0), said=said, words=len(g), fixed=True)
        _stats(c, rs, a)
        if c.luma < DARK and c.people == 0:
            continue                      # talking in the pocket: nothing to see (the narration covers it)
        out.append(c)
    # how much talking surrounds each talk piece: a remark to the camera in the middle of work stands out
    # (chatter ~0.1), a podcast, the TV or a long conversation is wall-to-wall words (~0.5+)
    for c in out:
        w0, w1 = max(0.0, c.in_ - TALK_AROUND), min(dur, c.out + TALK_AROUND)
        said = sum(max(0.0, min(w[1], w1) - max(w[0], w0)) for w in words)
        c.chatter = said / max(1.0, w1 - w0)
    # long unbroken talk (pieces ≤ TALK_JOIN apart for more than LONG_TALK seconds)
    run: list[Cand] = []
    for c in out + [None]:
        if c is not None and run and c.in_ - run[-1].out <= TALK_JOIN:
            run.append(c)
            continue
        if run and run[-1].out - run[0].in_ > LONG_TALK:
            for x in run:
                x.long_talk = True
        run = [c] if c is not None else []
    # work: what is left once talk, empty and dark stretches are out, split where the camera moved
    rest = _subtract([(0.0, dur)], [(t0, t1) for t0, t1, _ in talks] + empty + dark)
    cuts = _scene_cuts(a, rs)
    for r0, r1 in rest:
        bounds = [r0]
        for x in cuts:              # a view change splits only between two stretches worth a piece each
            if x - bounds[-1] >= MIN_SCENE and r1 - x >= MIN_SCENE:
                bounds.append(x)
        bounds.append(r1)
        for b0, b1 in zip(bounds, bounds[1:]):
            if b1 - b0 < MIN_WORK:
                continue
            c = Cand(next(ids), src, round(b0, 3), round(b1, 3), "work", at(b0))
            _stats(c, rs, a)
            if c.people == 0 and not any(b0 - 1 <= w[0] <= b1 + 1 for w in words):
                continue                  # the edges of the empty stretches
            out.append(c)
    # b-roll: a short clip with nobody in it but the camera looking around (the result, the view)
    if not out and dur <= 45 and rs:
        mo = _median([r["motion"] for r in rs])
        lu = _median([r["luma"] for r in rs], 0.5)
        if lu >= DARK and mo > 0.008:
            mid = dur / 2
            half = min(dur, BROLL_SECS) / 2
            c = Cand(next(ids), src, round(max(0, mid - half), 3), round(min(dur, mid + half), 3), "broll", at(mid - half))
            _stats(c, rs, a)
            out.append(c)
    return sorted(out, key=lambda c: c.in_)


def _sessions(cands: list[Cand], zone) -> None:
    """Group the work / b-roll candidates (in shooting order) into activities and give each candidate its
    natural speed, compressibility and value."""
    seq = [c for c in cands if c.role != "talk"]
    groups: list[list[Cand]] = []
    for c in seq:
        g = groups[-1] if groups else None
        p = g[-1] if g else None
        same = p is not None and c.role == p.role == "work" and c.handheld == p.handheld
        if same:
            if c.sig and p.sig and hasattr(ai, "similar"):
                same = ai.similar(c.sig, p.sig) >= SAME_PLACE      # the same place, by what the picture looks like
            else:
                same = abs(c.luma - p.luma) <= SCENE_LUMA_JUMP
        if same and c.shot and p.shot:
            gap = (c.shot - (p.shot + dt.timedelta(seconds=p.length))).total_seconds()
            same = -5 <= gap <= SESSION_GAP and c.shot.astimezone(zone).date() == p.shot.astimezone(zone).date()
        elif same:
            same = c.src == p.src
        if same:
            g.append(c)
        else:
            groups.append([c])
    for n, g in enumerate(groups):
        S = sum(c.length for c in g)
        v = _interp_speed(S)
        # a short activity resists the global squeeze (a 10-s action shot stays near real time)
        k = min(1.0, max(0.35, math.log10(max(S, 10) / 10) / math.log10(12)))
        for i, c in enumerate(g):
            c.session = n
            c.pos = "only" if len(g) == 1 else "first" if i == 0 else "last" if i == len(g) - 1 else "mid"
            c.k = k
            edge = c.pos in ("first", "last") and len(g) >= 3
            c.base = max(1.0, v / REVEAL) if edge else v
            dist = min(i, len(g) - 1 - i)
            val = 2.0 + min(2.0, c.motion * 40) + c.people
            if c.role == "broll":
                val = 1.2
            if edge:
                val *= REVEAL
            elif c.pos == "mid":
                val /= 1 + 0.15 * dist          # the middle of a long, repetitive activity goes first
            if c.handheld and c.role == "work":
                val *= 0.6
            c.value = val
    for c in cands:
        if c.role == "talk":
            c.base, c.k = 1.0, 0.0
            # a remark that stands out from silent work is worth most; then in frame; then how much is said
            c.value = 6.0 + 6.0 * max(0.0, 1.0 - 2.0 * c.chatter) + 2.0 * c.people + min(c.words, 40) / 10
            if c.long_talk:
                c.value = 2.5
        elif c.role == "broll":
            c.base, c.k = 1.0, 0.0


def _split_long(cands: list[Cand]) -> list[Cand]:
    """A single long work piece that is its whole activity gets a start, a middle and a finish: the start and
    the finish (the reveal) play slower than the middle."""
    out = []
    for c in cands:
        if c.role == "work" and c.pos == "only" and c.length > SPLIT_LONG:
            e = c.length * 0.12
            parts = [(c.in_, c.in_ + e, "first"), (c.in_ + e, c.out - e, "mid"), (c.out - e, c.out, "last")]
            for n, (a0, a1, pos) in enumerate(parts):
                d = Cand(**{**c.__dict__})
                d.id = c.id if n == 0 else f"{c.id}{'abc'[n]}"
                d.in_, d.out, d.pos = round(a0, 3), round(a1, 3), pos
                d.shot = c.shot + dt.timedelta(seconds=a0 - c.in_) if c.shot else None
                v = _interp_speed(c.length)
                d.base = max(1.0, v / REVEAL) if pos != "mid" else v * 1.15
                d.value = c.value * (REVEAL if pos != "mid" else 0.8)
                out.append(d)
        else:
            out.append(c)
    return out


# ------------------------------------------------------------------ fitting to the target
def _speed(c: Cand, comp: float) -> float:
    if c.fixed:
        return 1.0
    return snap_speed(c.base * comp ** c.k)


def _shown(c: Cand, comp: float) -> float:
    """Seconds on screen at compression `comp` (0 = left out: it would flash by)."""
    if c.role == "broll" and comp > BROLL_MAX_COMP:
        return 0.0
    s = c.length / _speed(c, comp)
    return s if (c.fixed or s >= MIN_OUT) else 0.0


def fit(cands: list[Cand], target: float, fixed_secs: float = 0.0) -> tuple[float, list[Cand], list[str]]:
    """Choose the global compression (and, only if needed, which pieces to leave out) so the cut lasts about
    `target` seconds. Returns (compression, kept candidates, notes for the warnings)."""
    pool = list(cands)
    notes: list[str] = []

    def total(comp, xs=None):
        return fixed_secs + sum(_shown(c, comp) for c in (pool if xs is None else xs))

    talks = sorted([c for c in pool if c.fixed], key=lambda c: c.value)
    talk_total = sum(c.length for c in talks)
    dropped = 0
    if talk_total > TALK_SHARE_MAX * target and len(talks) > 1:
        # too much talking for the length: keep the best of it, leave room for the work
        for c in talks[:-1]:
            if talk_total <= TALK_SHARE_MAX * target:
                break
            pool.remove(c)
            talk_total -= c.length
            dropped += 1
        if dropped:
            notes.append(f"left out {dropped} stretch{'es' if dropped > 1 else ''} of talking to fit the length")
    best_talk = max((c for c in pool if c.fixed), key=lambda c: c.value, default=None)
    n_drop = 0
    while total(C_MAX) > target * (1 + OVERSHOOT):
        live = [c for c in pool if c is not best_talk and _shown(c, C_MAX) > 0]
        if not live:
            break
        worst = min(live, key=lambda c: (c.value, -_shown(c, C_MAX)))
        pool.remove(worst)
        n_drop += 1
    if n_drop:
        notes.append(f"left out {n_drop} more piece{'s' if n_drop > 1 else ''} to fit the length")
    if total(C_MIN) <= target * (1 + OVERSHOOT):
        comp = C_MIN
    else:
        lo, hi = math.log(C_MIN), math.log(C_MAX)    # total(lo) too long, total(hi) fits
        for _ in range(40):
            mid = (lo + hi) / 2
            if total(math.exp(mid)) > target * (1 + OVERSHOOT):
                lo = mid
            else:
                hi = mid
        comp = math.exp(hi)
    kept = [c for c in pool if _shown(c, comp) > 0]
    return comp, kept, notes


# ------------------------------------------------------------------ helpers
def _check(cancel) -> None:
    if cancel is None:
        return
    hit = cancel.is_set() if hasattr(cancel, "is_set") else cancel()
    if hit:
        raise Cancelled("stopped")


def _say(progress, text: str) -> None:
    if progress:
        try:
            progress(text)
        except Exception:
            pass


def _clock(t: dt.datetime | None, zone) -> str:
    if not t:
        return ""
    lt = t.astimezone(zone)
    return lt.strftime("%I:%M %p").lstrip("0").lower()


def _dur_words(s: float) -> str:
    s = max(0.0, s)
    if s < 90:
        return f"{int(round(s))} s"
    if s < 3600:
        return f"{int(round(s / 60))} min"
    h, m = divmod(int(round(s / 60)), 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _mmss(t: float) -> str:
    t = int(max(0.0, t))
    return f"{t // 60}:{t % 60:02d}" if t < 3600 else f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}"


def _quote(said: str, n: int = 9) -> str:
    w = said.split()
    return " ".join(w[:n]) + ("…" if len(w) > n else "")


def _local_note(c: Cand, speed: float) -> str:
    if c.role == "talk":
        who = ("Long talk (a conversation, or the radio/TV?)" if c.long_talk else
               "Talking, in frame" if c.people >= 0.5 else "Talking, off camera")
        return f'{who}: "{_quote(c.said)}"'
    if c.role == "broll":
        return "A look around (nobody in frame)"
    what = {"first": "Starting", "last": "Finishing — show the result", "mid": "Working", "only": "Working"}[c.pos]
    cam = ", handheld" if c.handheld else ""
    if speed <= 1.01:
        return f"{what}{cam}, real time"
    return f"{what}{cam}: {_dur_words(c.length)} at {speed:g}×"


@dataclass
class _Footage:
    srcs: list[str]
    analyses: dict
    durations: dict
    shots: dict             # src -> UTC datetime | None
    zone: object
    warnings: list[str]


def _gather(folder: Path, srcs: list[str], cfg: Config, progress, cancel) -> _Footage:
    """Analyses (running the missing ones, one at a time), durations and shot times of the clips."""
    from .probe import probe
    folder = Path(folder)
    warnings: list[str] = []
    analyses, durations = {}, {}
    missing = [s for s in srcs if (folder / s).exists() and ai.load(folder / "cache", folder / s) is None]
    can = ai.available(cfg)["ok"] if missing else True
    many = getattr(ai, "analyze_many", None)
    if missing and can and many:
        # the batched analysis (when ai.py has it) keeps the GPU busy across clips; whatever it leaves undone
        # is picked up one by one below
        _say(progress, f"analyzing {len(missing)} clip{'s' if len(missing) > 1 else ''}")
        try:
            many(folder, missing, cfg=cfg, cancel=cancel if hasattr(cancel, "is_set") else None, errors={},
                 progress=lambda done, total, src=None, step=None: _say(
                     progress, f"analyzing {Path(src).name if src else ''} ({min(done + 1, total)} of {total})"))
        except Exception:
            pass
        _check(cancel)
        missing = [s for s in missing if ai.load(folder / "cache", folder / s) is None]
    for n, s in enumerate(srcs):
        _check(cancel)
        f = folder / s
        if not f.exists():
            warnings.append(f"{Path(s).name} is missing; left out")
            continue
        a = ai.load(folder / "cache", f)
        if a is None and can:
            _say(progress, f"analyzing {Path(s).name} ({missing.index(s) + 1 if s in missing else 1} of {len(missing)})")
            try:
                a = ai.analyze(folder, s, cfg=cfg)
            except Exception as e:            # one bad file should not sink the plan
                warnings.append(f"couldn't analyze {Path(s).name}: {str(e)[:120]}")
        if a is None and not can and n == 0:
            warnings.append("the footage analysis isn't available here, so clips are used whole")
        analyses[s] = a
        if a is not None:
            durations[s] = float(a.get("duration") or 0)
        else:
            try:
                durations[s] = float(probe(f, folder / "cache").duration)
            except Exception:
                durations[s] = 0.0
    sources = chrono.read_sources(folder)
    shots = {}
    for s in analyses:
        sh = chrono.clip_shot(folder, s, cfg, sources)
        shots[s] = chrono.utc_dt(sh["utc"]) if sh else None
    order = sorted(analyses, key=lambda s: (shots[s] or dt.datetime.max.replace(tzinfo=dt.timezone.utc), s))
    return _Footage(order, analyses, durations, shots, chrono.tz(cfg), warnings)


def _candidates(fo: _Footage, cfg: Config) -> list[Cand]:
    counter = iter(f"c{n}" for n in range(1, 10 ** 6))
    cands: list[Cand] = []
    for s in fo.srcs:
        cands += clip_cands(s, fo.analyses[s], fo.shots[s], fo.durations[s], cfg.ai_min_gap, counter)
    _sessions(cands, fo.zone)
    return _order(_split_long(cands))


def _order(cands):
    far = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    return sorted(cands, key=lambda c: (c.shot or far, c.src, c.in_))


def _days(fo: _Footage) -> list[dt.date]:
    return sorted({t.astimezone(fo.zone).date() for t in fo.shots.values() if t})


def _with_days(pieces: list[Piece], shots_of, zone, multi: bool) -> list[Piece]:
    """Put a day card ("Tuesday" / "Nov 25") in front of each day's first piece when the footage spans days."""
    if not multi:
        return pieces
    out, last = [], None
    for pc in pieces:
        t = shots_of(pc)
        day = t.astimezone(zone).date() if t else last
        if pc.kind == "title":
            out.append(pc)
            continue
        if day and day != last:
            if not (out and out[-1].kind == "title"):
                out.append(Piece(kind="title", text=day.strftime("%A"), subtitle=day.strftime("%b %-d"),
                                 duration=DAY_CARD, role="day", note=f"{day.strftime('%A, %b %-d')}"))
            last = day
        out.append(pc)
    return out


def _title_for(days: list[dt.date]) -> str:
    if not days:
        return "First cut"
    if len(days) == 1:
        return days[0].strftime("%A, %b %-d")
    a, b = days[0], days[-1]
    return f"{a.strftime('%b %-d')} – {b.strftime('%-d') if a.month == b.month else b.strftime('%b %-d')}"


def _summary(fo: _Footage, plan_pieces: list[Piece], total: float) -> str:
    foot = sum(fo.durations.values())
    clips = [p for p in plan_pieces if p.kind == "clip"]
    talk = sum(p.length for p in clips if p.role == "talk")
    lapses = [p.speed for p in clips if p.speed > 1.01]
    used = len({p.src for p in clips})
    s = (f"{_dur_words(foot)} of footage from {len(fo.srcs)} clip{'s' if len(fo.srcs) > 1 else ''}, cut to {_dur_words(total)} "
         f"using {used} of them: {_dur_words(talk)} of you talking")
    if lapses:
        rng = f"{min(lapses):g}×" if min(lapses) == max(lapses) else f"{min(lapses):g}–{max(lapses):g}×"
        s += f", {len(lapses)} sped-up stretch{'es' if len(lapses) > 1 else ''} ({rng})"
    return s + "."


# ------------------------------------------------------------------ the local engine
def local_plan(folder: Path, fo: _Footage, target: float, cfg: Config, prompt: str = "") -> Plan:
    t0 = time.time()
    cands = _candidates(fo, cfg)
    days = _days(fo)
    multi = len(days) > 1
    comp, kept, notes = fit(cands, target, DAY_CARD * len(days) if multi else 0.0)
    pieces = []
    for c in _order(kept):
        sp = _speed(c, comp)
        pieces.append(Piece(kind="clip", src=c.src, in_=c.in_, out=c.out, speed=sp, note=_local_note(c, sp),
                            mute=(not c.fixed and sp > MUTE_FASTER), role=c.role, cand=c.id,
                            when=_clock(c.shot, fo.zone)))
    by_cand = {c.id: c for c in cands}
    pieces = _with_days(pieces, lambda pc: by_cand[pc.cand].shot if pc.cand in by_cand else None, fo.zone, multi)
    total = sum(p.length for p in pieces)
    warnings = list(fo.warnings) + notes
    if total < 0.8 * target:
        warnings.append(f"there is only about {_dur_words(total)} worth keeping, less than the {_dur_words(target)} asked for")
    if prompt:
        warnings.append("the local planner can't follow written instructions; use the Claude engine for that")
    plan = Plan(pieces=pieces, engine="local", target=target, total=total, title=_title_for(days),
                summary="", warnings=warnings, srcs=list(fo.srcs), prompt=prompt,
                stats={"footage": round(sum(fo.durations.values()), 1), "clips": len(fo.srcs),
                       "candidates": len(cands), "compression": round(comp, 3), "secs": round(time.time() - t0, 3)})
    plan.summary = _summary(fo, pieces, total)
    return plan


# ------------------------------------------------------------------ the Claude engine
def claude_bin() -> str | None:
    for c in (os.environ.get("KRISVIDEOS_CLAUDE"), shutil.which("claude"), str(Path.home() / ".local/bin/claude")):
        if c and Path(c).exists() and os.access(c, os.X_OK):
            return c
    return None


def _activity_rows(a: dict, window: float) -> list[str]:
    """`ai.activity` in `window`-second rows, runs of the same silent state merged into one line."""
    rows = ai.activity(a, window)
    out: list[list] = []
    for r in rows:
        mo = "still" if r["motion"] < 0.012 else "some motion" if r["motion"] < 0.035 else "lots of motion"
        state = "dark" if r["dark"] else (f"{r['people']} person" + ("s" if r["people"] > 1 else "")) if r["people"] else "nobody"
        key = (state, mo if r["people"] else "")
        if out and not r["said"] and not out[-1][3] and out[-1][2] == key:
            out[-1][1] = r["t1"]
            continue
        out.append([r["t0"], r["t1"], key, r["said"]])
    lines = []
    for t0, t1, (state, mo), said in out:
        desc = state + (f", {mo}" if mo else "")
        lines.append(f"  {_mmss(t0)}–{_mmss(t1)} {desc}" + (f' — said: "{said}"' if said else ""))
    return lines


def _tile_times(a: dict | None, dur: float, n: int) -> list[float]:
    """Evenly spaced moments over the parts of a clip that are not empty (an empty stretch shows nothing new)."""
    spans = [(0.0, dur)]
    if a is not None:
        left = _subtract(spans, [tuple(e) for e in ai.empty_spans(a)])
        if sum(y - x for x, y in left) > 2:
            spans = left
    tot = sum(y - x for x, y in spans)
    ts = []
    for i in range(n):
        u = (i + 0.5) / n * tot
        for x, y in spans:
            if u <= y - x:
                ts.append(round(x + u, 2))
                break
            u -= y - x
    return ts


def _frame(src: Path, t: float, out: Path) -> bool:
    if out.exists():
        return True
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-skip_frame", "nokey", "-i", str(src),
                        "-frames:v", "1", "-vf", f"scale={TILE_W}:-2", "-q:v", "4", "-y", str(out)],
                       capture_output=True, timeout=120)
    if r.returncode or not out.exists():       # no keyframe after t (the very end): decode normally
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0, t - 1):.2f}", "-i", str(src),
                        "-frames:v", "1", "-vf", f"scale={TILE_W}:-2", "-q:v", "4", "-y", str(out)],
                       capture_output=True, timeout=120)
    return out.exists()


def contact_sheets(folder: Path, fo: _Footage, cands: list[Cand], workdir: Path, progress=None, cancel=None) -> dict[str, str]:
    """One JPEG grid of labelled frames per clip (short clips share a sheet); returns src → sheet file name.
    Frames are cached in cache/plan/frames so a re-plan ("make it 8 minutes") does not decode again."""
    from PIL import Image, ImageDraw, ImageFont
    frames_dir = Path(folder) / "cache" / "plan" / "frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    sheets_dir = workdir / "sheets"
    if sheets_dir.exists():
        shutil.rmtree(sheets_dir)
    sheets_dir.mkdir(parents=True)
    # frames per clip grow with the square root of its length, scaled to the overall budget
    want = {s: 4 + 3.0 * math.sqrt(max(fo.durations.get(s, 0), 1) / 60) for s in fo.srcs}
    k = min(1.0, TILE_BUDGET / max(1.0, sum(want.values())))
    n_of = {s: max(3, min(SHEET_MAX_TILES, int(round(w * k)))) for s, w in want.items()}
    jobs = []
    tiles: dict[str, list] = {}
    cand_at = {}
    for c in cands:
        cand_at.setdefault(c.src, []).append(c)
    for s in fo.srcs:
        ts = _tile_times(fo.analyses.get(s), fo.durations.get(s, 0), n_of[s])
        tiles[s] = []
        for t in ts:
            f = frames_dir / f"{Path(s).name}.{t:.2f}.jpg"
            cid = next((c.id for c in cand_at.get(s, []) if c.in_ <= t <= c.out), "")
            tiles[s].append((t, f, cid))
            jobs.append((Path(folder) / s, t, f))
    todo = [j for j in jobs if not j[2].exists()]
    if todo:
        _say(progress, f"pulling {len(todo)} frames for the contact sheets")
        done = 0
        with ThreadPoolExecutor(8) as ex:
            for _ in ex.map(lambda j: _frame(*j), todo):
                done += 1
                if done % 100 == 0:
                    _check(cancel)
                    _say(progress, f"pulling frames: {done} of {len(todo)}")
    try:
        font = ImageFont.truetype("DejaVuSans-Bold.ttf", 15)
    except OSError:
        font = ImageFont.load_default()
    # pack clips onto sheets: a clip never straddles two unless it alone has more tiles than a sheet holds
    sheets: list[list[str]] = []
    count = 0
    for s in fo.srcs:
        if not sheets or count + len(tiles[s]) > SHEET_MAX_TILES or len(sheets[-1]) >= 4:
            sheets.append([])
            count = 0
        sheets[-1].append(s)
        count += len(tiles[s])
    out = {}
    th = int(TILE_W * 9 / 16)
    for n, group in enumerate(sheets, 1):
        cells = [(s, t, f, cid) for s in group for (t, f, cid) in tiles[s]]
        rows = math.ceil(len(cells) / SHEET_COLS)
        sheet = Image.new("RGB", (SHEET_COLS * TILE_W, rows * (th + 22)), (16, 16, 20))
        d = ImageDraw.Draw(sheet)
        for i, (s, t, f, cid) in enumerate(cells):
            x, y = (i % SHEET_COLS) * TILE_W, (i // SHEET_COLS) * (th + 22)
            try:
                im = Image.open(f).convert("RGB")
                im.thumbnail((TILE_W, th))
                sheet.paste(im, (x + (TILE_W - im.width) // 2, y + 22 + (th - im.height) // 2))
            except OSError:
                pass
            d.text((x + 4, y + 3), f"{Path(s).stem} {_mmss(t)}" + (f" {cid}" if cid else ""), fill=(255, 220, 120), font=font)
        name = f"sheet{n:02d}.jpg"
        sheet.save(sheets_dir / name, quality=80)
        for s in group:
            out[s] = f"sheets/{name}"
    return out


def footage_log(fo: _Footage, cands: list[Cand], sheets: dict[str, str]) -> str:
    """The text Claude plans from: per clip its time, length, candidates and an activity table."""
    lines = []
    by_src: dict[str, list[Cand]] = {}
    for c in cands:
        by_src.setdefault(c.src, []).append(c)
    for s in fo.srcs:
        dur = fo.durations.get(s, 0)
        t = fo.shots.get(s)
        when = t.astimezone(fo.zone).strftime("%a %b %-d, ") + _clock(t, fo.zone) if t else "time unknown"
        lines.append(f"\n## {Path(s).name} — {when}, {_mmss(dur)} long — contact sheet {sheets.get(s, '-')}")
        cs = by_src.get(s, [])
        if not cs:
            lines.append("  (nothing usable found: empty, dark or too short)")
        for c in sorted(cs, key=lambda c: c.in_):
            extra = ((" [long unbroken talk: a conversation, or a podcast/TV in the background?]" if c.long_talk else "")
                     + f' "{c.said[:400]}"' if c.role == "talk" else
                     f" activity #{c.session} ({c.pos}), {c.people:.0%} with someone in frame, "
                     f"{'handheld' if c.handheld else 'steady'}, natural speed {snap_speed(c.base):g}×")
            lines.append(f"  {c.id} {c.role} {c.in_:.1f}–{c.out:.1f} s ({_mmss(c.length)}){extra}")
        a = fo.analyses.get(s)
        if a is not None:
            win = 5.0 if dur <= 180 else 10.0 if dur <= 1200 else 20.0
            lines.append(f"  activity ({win:g}-s rows):")
            lines += _activity_rows(a, win)
    return "\n".join(lines)


PLAN_SCHEMA = {
    "type": "object",
    "required": ["title", "summary", "pieces"],
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "pieces": {"type": "array", "items": {
            "type": "object",
            "required": ["kind", "note"],
            "properties": {
                "kind": {"type": "string", "enum": ["clip", "title"]},
                "cand": {"type": "string"},
                "clip": {"type": "string"},
                "in": {"type": "number"},
                "out": {"type": "number"},
                "speed": {"type": "number"},
                "note": {"type": "string"},
                "text": {"type": "string"},
                "priority": {"type": "integer", "minimum": 1, "maximum": 5},
            }}},
    },
}

CLAUDE_BRIEF = """You are the editor of Kris's YouTube vlog. Kris films himself on an iPhone, mostly on a tripod, \
working on projects (woodworking: table saw, building cabinets; house work; outdoor jobs), sometimes talking to \
the camera. Your job: the FIRST-PASS EDIT. He will record a voiceover over your cut afterwards, so the cut must \
show the work clearly and keep the story moving; it does not need its own sound except when he talks.

Target length: about {target} (going a little over is fine, much under is not). Footage: {footage} in {clips} clips.
{prompt}
How to cut:
- Stay in shooting order. Never reorder.
- Keep him talking (talk candidates) at speed 1, in whole sentences. Drop talk that is incidental or redundant.
- Long continuous work becomes timelapses: speed grows with length (20 s → 2×, 5 min → 16×, 1 h → ~60×). Use \
nice speeds: 1, 1.5, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 100, 150, 200, 300, 500, 1000. Keep the same speed \
across one activity, but give the start and especially the finish (the reveal of the result) a little more time.
- Short, lively moments (a cut on the saw, something finished) can stay at 1–2×.
- Skip shaky pocket footage, dark footage, near-identical repeats, and errands/driving unless asked otherwise.
- You may trim a candidate (in/out inside it) or take any range of a clip (seconds in that clip), but prefer \
candidates. Each piece shows (out-in)/speed seconds; no piece shorter than 1.5 s on screen.
- The vlog already opens with its own date card. {days}Other title cards ("kind": "title", "text", a few words) only \
for a real change of scene, sparingly; 2 s each.
- Every piece gets a "note" for the narrator: one short, concrete line saying what is on screen, from the \
contact sheets ("Cutting the cabinet sides to width on the table saw", "Painting the trim, 2nd coat"). For talk, \
summarize what he says.
- "priority" 1–5: how much the piece matters (5 = must keep). Used if the cut has to be shortened.
- "title": a short YouTube-style title for the vlog; "summary": 2–3 sentences on what happens.

The footage log is below. For each clip it lists the candidates (id, role, in–out seconds) and an activity table \
(people in frame, motion, what was said). The contact sheets in ./sheets/ show labelled frames ("IMG_7829 1:23 c12" \
= clip IMG_7829 at 1:23, inside candidate c12). LOOK AT EVERY CONTACT SHEET with the Read tool before deciding — \
the log alone can't tell a table saw from a lawn mower. Sheets: {sheets}.

Answer with the edit decision list as structured output: pieces in shooting order, each with "clip" (file name) \
or "cand", plus "in", "out" (seconds in the clip), "speed", "note", "priority".

# Footage log
{log}
"""


# Variables that could make the claude CLI bill per token (an API key, a gateway, a cloud provider) instead of
# using the claude.ai subscription it is logged in with: none of them reach it. Plus our own Claude Code session's
# variables, when the planner runs inside one.
_PAID_PREFIXES = ("ANTHROPIC", "CLAUDE", "AWS_", "GOOGLE", "GCLOUD", "CLOUDSDK", "VERTEX", "BEDROCK", "AZURE")
_KEEP = ("CLAUDE_CONFIG_DIR",)       # where the subscription login lives, if not ~/.claude


def _clean_env() -> dict:
    """The environment for every `claude` child: the subscription (OAuth) login is the only credential left, so it
    can never fall back to pay-per-token API billing (ANTHROPIC_API_KEY / _AUTH_TOKEN / _BASE_URL,
    CLAUDE_CODE_USE_BEDROCK / _VERTEX / _FOUNDRY, AWS / Google credentials are all removed)."""
    env = {k: v for k, v in os.environ.items()
           if k in _KEEP or not (k.upper().startswith(_PAID_PREFIXES) or k in ("AI_AGENT",))}
    env.setdefault("HOME", str(Path.home()))
    return env


def claude_subscription_ok() -> tuple[bool, str]:
    """(ok, why): may the Smart planner run? Only on this server's claude.ai *subscription* login, never API billing.
    Asks `claude auth status` (JSON) with the same cleaned environment the planner runs it with, and requires
    loggedIn, authMethod "claude.ai", apiProvider "firstParty" and a subscriptionType. Checked before every run."""
    exe = claude_bin()
    if not exe:
        return False, "the claude command isn't installed on this server"
    try:
        r = subprocess.run([exe, "auth", "status"], env=_clean_env(), capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        st = json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False, "couldn't check how claude is logged in"
    if not isinstance(st, dict) or st.get("loggedIn") is not True:
        return False, "claude isn't logged in on this server"
    if st.get("authMethod") != "claude.ai" or st.get("apiProvider") != "firstParty" or not st.get("subscriptionType"):
        return False, (f"claude is logged in with {st.get('authMethod') or '?'} / {st.get('apiProvider') or '?'}, "
                       "not a claude.ai subscription")
    return True, f"claude.ai {st.get('subscriptionType')} subscription"


def run_claude(workdir: Path, prompt_text: str, schema: dict, model: str = CLAUDE_MODEL, timeout: float = CLAUDE_TIMEOUT,
               progress=None, cancel=None) -> dict:
    """Run headless Claude Code in `workdir` with only the Read tool (no prompts can block it) and return its
    structured output. Raises RuntimeError on any failure."""
    exe = claude_bin()
    if not exe:
        raise RuntimeError("the claude command isn't installed")
    cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--json-schema", json.dumps(schema),
           "--model", model, "--safe-mode", "--strict-mcp-config", "--tools", "Read", "--allowedTools", "Read",
           "--permission-mode", "dontAsk", "--permission-prompts", "none", "--no-session-persistence",
           "--disable-slash-commands", "--add-dir", str(workdir)]
    proc = subprocess.Popen(cmd, cwd=str(workdir), env=_clean_env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    killer = threading.Timer(timeout, proc.kill)
    killer.start()
    err_lines: list[str] = []
    threading.Thread(target=lambda: err_lines.extend(proc.stderr or []), daemon=True).start()
    result = None
    reads = 0
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write(prompt_text)
        proc.stdin.close()
        for line in proc.stdout:
            if cancel is not None and (cancel.is_set() if hasattr(cancel, "is_set") else cancel()):
                proc.kill()
                raise Cancelled("stopped")
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "assistant":
                for blk in (ev.get("message") or {}).get("content") or []:
                    if blk.get("type") == "tool_use" and blk.get("name") == "Read":
                        reads += 1
                        f = Path(str((blk.get("input") or {}).get("file_path", ""))).name
                        _say(progress, f"Claude is looking at {f} ({reads})")
                    elif blk.get("type") == "tool_use" and blk.get("name") == "StructuredOutput":
                        _say(progress, "Claude is writing the edit")
            elif ev.get("type") == "result":
                result = ev
        proc.wait(timeout=30)
    finally:
        killer.cancel()
        if proc.poll() is None:
            proc.kill()
    if result is None:
        raise RuntimeError("Claude stopped without an answer" + (f": {''.join(err_lines)[-300:]}" if err_lines else
                                                                 " (timed out?)"))
    if result.get("is_error") or result.get("subtype") != "success":
        raise RuntimeError(f"Claude failed: {str(result.get('result') or result.get('subtype'))[:300]}")
    out = result.get("structured_output")
    if out is None:
        try:
            out = json.loads(result.get("result") or "")
        except ValueError:
            raise RuntimeError("Claude's answer wasn't an edit list")
    out["_meta"] = {"turns": result.get("num_turns"), "ms": result.get("duration_ms"), "reads": reads,
                    "model": next(iter(result.get("modelUsage") or {}), "")}   # (no cost: the subscription)
    return out


def _repair(raw: dict, fo: _Footage, cands: list[Cand], target: float) -> tuple[list[Piece], list[str], dict]:
    """Claude's pieces → valid Pieces in shooting order, re-fit to the target with the local fitter."""
    notes: list[str] = []
    by_id = {c.id: c for c in cands}
    by_name = {Path(s).name.lower(): s for s in fo.srcs} | {Path(s).stem.lower(): s for s in fo.srcs}
    items: list[tuple[Cand, str]] = []
    titles: list[tuple[dt.datetime | None, Piece]] = []
    last_shot = None
    bad = 0
    for x in raw.get("pieces") or []:
        if x.get("kind") == "title":
            text = str(x.get("text") or "").strip()
            if text:
                titles.append((last_shot, Piece(kind="title", text=text[:60], duration=DAY_CARD, note=str(x.get("note") or ""),
                                                role="title")))
            continue
        c0 = by_id.get(str(x.get("cand") or ""))
        src = by_name.get(str(x.get("clip") or "").strip().lower()) or by_name.get(Path(str(x.get("clip") or "")).stem.lower())
        src = src or (c0.src if c0 else None)
        if not src:
            bad += 1
            continue
        dur = fo.durations.get(src, 0)
        a_in = x.get("in", c0.in_ if c0 else None)
        a_out = x.get("out", c0.out if c0 else None)
        try:
            a_in, a_out = float(a_in), float(a_out)
        except (TypeError, ValueError):
            bad += 1
            continue
        a_in, a_out = max(0.0, min(a_in, dur)), max(0.0, min(a_out, dur))
        if a_out - a_in < 0.5:
            bad += 1
            continue
        try:
            sp = float(x.get("speed") or 1.0)
        except (TypeError, ValueError):
            sp = 1.0
        sp = min(MAX_SPEED, max(0.5, sp))
        # speech overlapping the piece at about 1× = talk (stays 1×); everything else may be re-squeezed
        base = c0 if (c0 and c0.src == src) else None
        talky = sp <= 1.05 and any(c.role == "talk" and c.src == src and c.in_ < a_out and c.out > a_in for c in cands)
        shot = fo.shots.get(src)
        c = Cand(id=(c0.id if base else f"x{len(items) + 1}"), src=src, in_=round(a_in, 3), out=round(a_out, 3),
                 role="talk" if talky else (base.role if base else "work"),
                 shot=shot + dt.timedelta(seconds=a_in) if shot else None, fixed=talky, base=sp,
                 k=0.0 if talky else 1.0, value=float(x.get("priority") or 3) * 2 + (6 if talky else 0))
        c.said = base.said if base else ""
        items.append((c, str(x.get("note") or "").strip()[:200]))
        last_shot = c.shot
    if bad:
        notes.append(f"{bad} of Claude's pieces pointed at nothing usable and were skipped")
    if not items:
        raise RuntimeError("Claude's edit had no usable clips")
    # shooting order; a piece overlapping the one before it in the same clip starts where that one ends
    items.sort(key=lambda it: (it[0].shot or dt.datetime.max.replace(tzinfo=dt.timezone.utc), it[0].src, it[0].in_))
    clean: list[tuple[Cand, str]] = []
    for c, note in items:
        prev = next((p for p, _ in reversed(clean) if p.src == c.src), None)
        if prev and c.in_ < prev.out:
            c.in_ = prev.out
            if c.out - c.in_ < 0.5:
                continue
        clean.append((c, note))
    note_of = {id(c): n for c, n in clean}
    cs = [c for c, _ in clean]
    # Claude picks good moments but sometimes squeezes them into flashes: slow such a piece down (never below 1×,
    # speeds stay on the nice ladder) until it lasts MIN_OUT on screen rather than losing the moment
    for c in cs:
        if not c.fixed and c.length / c.base < MIN_OUT:
            want = max(1.0, c.length / MIN_OUT)
            c.base = max([v for v in NICE_SPEEDS if v <= want] or [1.0])
    total = sum(c.length / c.base for c in cs) + sum(p.duration for _, p in titles)
    comp, kept = 1.0, cs
    if not (0.9 * target <= total <= 1.1 * target):
        # Claude's arithmetic is off: re-squeeze its choices with the same fitter as the local plan
        for c in cs:
            c.base = c.base if c.fixed else max(1.0, c.base)
        comp, kept, fit_notes = fit(cs, target, sum(p.duration for _, p in titles))
        notes += fit_notes
        notes.append(f"Claude's cut came to {_dur_words(total)}; speeds were adjusted to fit {_dur_words(target)}")
    pieces: list[Piece] = []
    for c in kept:
        sp = 1.0 if c.fixed else snap_speed(c.base * comp ** c.k) if comp != 1.0 else c.base
        note = note_of.get(id(c)) or _local_note(c, sp)
        pieces.append(Piece(kind="clip", src=c.src, in_=c.in_, out=c.out, speed=round(sp, 3), note=note,
                            mute=(not c.fixed and sp > MUTE_FASTER), role=c.role, cand=c.id, when=_clock(c.shot, fo.zone)))
    # titles go back in front of the first piece shot after the one they followed
    far = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    shot_of = {id(p): c.shot for p, c in zip(pieces, kept)}
    for after, tp in reversed(titles):
        i = next((n for n, p in enumerate(pieces) if p.kind == "clip" and (shot_of.get(id(p)) or far) > (after or dt.datetime.min.replace(tzinfo=dt.timezone.utc))), len(pieces))
        pieces.insert(i, tp)
    return pieces, notes, {"compression": round(comp, 3), "claude_total": round(total, 1)}


def claude_plan(folder: Path, fo: _Footage, target: float, cfg: Config, prompt: str = "", progress=None,
                cancel=None, model: str | None = None) -> Plan:
    t0 = time.time()
    cands = _candidates(fo, cfg)
    workdir = Path(folder) / "cache" / "plan" / "claude"
    workdir.mkdir(parents=True, exist_ok=True)
    _say(progress, "making contact sheets")
    sheets = contact_sheets(folder, fo, cands, workdir, progress, cancel)
    t_sheets = time.time() - t0
    log = footage_log(fo, cands, sheets)
    (workdir / "footage.md").write_text(log)
    names = sorted(set(sheets.values()))
    text = CLAUDE_BRIEF.format(
        target=_dur_words(target), footage=_dur_words(sum(fo.durations.values())), clips=len(fo.srcs),
        prompt=(f"\nKris's instructions for this cut (follow them): {prompt.strip()}\n" if prompt.strip() else ""),
        sheets=", ".join(names), log=log,
        days=("The footage spans several days: start each new day after the first with a title card naming the "
              "weekday (\"Tuesday\"). " if len(_days(fo)) > 1 else "All of this is one day: no day cards. "))
    (workdir / "prompt.md").write_text(text)
    _check(cancel)
    _say(progress, f"asking Claude ({len(names)} contact sheets, {len(cands)} candidates)")
    raw = run_claude(workdir, text, PLAN_SCHEMA, model=model or os.environ.get("KRISVIDEOS_PLAN_MODEL") or CLAUDE_MODEL,
                     progress=progress, cancel=cancel)
    (workdir / "answer.json").write_text(json.dumps(raw, indent=1))
    _say(progress, "checking Claude's edit")
    pieces, notes, st = _repair(raw, fo, cands, target)
    days = _days(fo)
    if len(days) > 1:              # every new day gets its card (Claude's own cards count)
        pieces = _with_days(pieces, lambda pc: (fo.shots.get(pc.src) + dt.timedelta(seconds=pc.in_)) if fo.shots.get(pc.src) else None,
                            fo.zone, True)
    while pieces and pieces[0].kind == "title" and len(days) <= 1:
        pieces.pop(0)              # the intro's date card already says which day it is
    total = sum(p.length for p in pieces)
    meta = raw.get("_meta") or {}
    return Plan(pieces=pieces, engine="claude", target=target, total=total,
                title=str(raw.get("title") or _title_for(days))[:120], summary=str(raw.get("summary") or "")[:1000],
                warnings=list(fo.warnings) + notes, srcs=list(fo.srcs), prompt=prompt,
                stats={"footage": round(sum(fo.durations.values()), 1), "clips": len(fo.srcs), "candidates": len(cands),
                       "sheets": len(names), "sheet_secs": round(t_sheets, 1), "secs": round(time.time() - t0, 1),
                       **st, **{f"claude_{k}": v for k, v in meta.items()}})


# ------------------------------------------------------------------ entry points
VIDEO_EXT = (".mov", ".mp4", ".m4v", ".webm", ".mkv", ".avi", ".mts")


def project_sources(p, every: bool = False) -> list[str]:
    """The clips a first pass plans from: the clips on the timeline plus those the last plan started from (so a
    re-plan — "make it 8 minutes" — can bring back a clip the previous cut left out); every video in clips/ when
    nothing is on the timeline yet, or with `every`."""
    files = sorted(f"clips/{f.name}" for f in p.clips_dir.iterdir()
                   if f.is_file() and f.suffix.lower() in VIDEO_EXT) if p.clips_dir.exists() else []
    if every:
        return files
    last = load_plan(p.folder)
    srcs = [s.src for s in p.timeline if s.kind == "clip" and s.src] + (last.srcs if last else [])
    srcs = [s for s in dict.fromkeys(srcs) if p.resolve(s).exists()]
    return srcs or files

def make_plan(folder: Path, srcs: list[str], target_secs: float, prompt: str = "", engine: str = "auto",
              cfg: Config | None = None, progress=None, cancel=None, model: str | None = None) -> Plan:
    """Plan a first cut of `srcs` (project-relative clip paths) about `target_secs` long.
    engine: local | auto (= local) | claude. Claude runs only when asked for by name, and only on this server's
    claude.ai subscription login (`claude_subscription_ok`, never API billing); otherwise, or when it fails, the
    local plan is used with a warning. `progress(text)` hears what it is doing; `cancel` is an Event or a callable."""
    cfg = cfg or Config.load()
    folder = Path(folder)
    target = max(10.0, float(target_secs))
    srcs = list(dict.fromkeys(srcs))
    _say(progress, "reading the footage")
    fo = _gather(folder, srcs, cfg, progress, cancel)
    if not fo.srcs:
        plan = Plan(pieces=[], engine="local", target=target, total=0.0, title="", summary="No clips to plan from.",
                    warnings=fo.warnings or ["no clips"], srcs=[], prompt=prompt)
        save_plan(folder, plan)
        return plan
    engine = (engine or "auto").lower()
    plan = None
    if engine == "claude":
        ok, why = claude_subscription_ok()          # right before the run: logins change
        if not ok:
            plan = local_plan(folder, fo, target, cfg, "")
            plan.warnings.insert(0, f"Smart needs this server's Claude subscription login ({why}); used Quick instead")
    if engine == "claude" and plan is None:
        try:
            plan = claude_plan(folder, fo, target, cfg, prompt, progress, cancel, model)
        except Cancelled:
            raise
        except Exception as e:
            _say(progress, "Claude didn't work out; making the plan locally")
            plan = local_plan(folder, fo, target, cfg, "")
            plan.warnings.insert(0, f"Claude couldn't plan this ({str(e)[:200]}); this is the local plan")
    if plan is None:
        _say(progress, "planning")
        plan = local_plan(folder, fo, target, cfg, prompt)
    save_plan(folder, plan)
    _say(progress, f"planned {len(plan.pieces)} pieces, {_dur_words(plan.total)}")
    return plan


def apply_plan(p, plan: Plan, keep_intro: bool = True) -> list[str]:
    """Replace the vlog's clips (and the cards between them) with the plan, after the intro cards (masthead,
    date card) when `keep_intro`. Voiceovers, pictures and music stay where they are. Returns the new segment
    ids. New ids never reuse an old one, so a music cue anchored to a removed clip doesn't jump onto a new one."""
    from .project import Segment
    intro, _units, _tail = chrono._units(p)
    keep = list(intro) if keep_intro else []
    used = {s.id for s in p.timeline} | {m.from_id for m in p.stings} | {m.to_id for m in p.stings}
    n = max([int(x[1:]) for x in used if re.fullmatch(r"s\d+", x or "")] + [0])

    def fresh() -> str:
        nonlocal n
        n += 1
        return f"s{n}"

    new = []
    for pc in plan.pieces:
        if pc.kind == "title":
            s = Segment(kind="title", id=fresh(), text=pc.text, subtitle=pc.subtitle, duration=max(0.5, float(pc.duration)),
                        note=pc.note)
        else:
            if not pc.src or pc.out - pc.in_ <= 0 or not p.resolve(pc.src).exists():
                continue
            s = Segment(kind="clip", id=fresh(), src=pc.src, in_=round(pc.in_, 3), out=round(pc.out, 3),
                        speed=quick_speed(p, pc.src, float(pc.speed or 1.0)), mute=bool(pc.mute), note=pc.note)
        new.append(s)
    p.timeline = keep + new
    ai.set_pending(p, [i for i in ai.pending(p) if any(s.id == i for s in p.timeline)])
    save_plan(p.folder, plan, applied=[s.id for s in new], applied_at=round(time.time(), 1))
    return [s.id for s in new]


def plan_text(plan: Plan) -> str:
    """The plan, readably: output time, clip, in → out, speed, length on screen, shot time, note."""
    lines = [f"{plan.title}  —  {plan.engine} plan, {_mmss(plan.total)} (target {_mmss(plan.target)})"]
    if plan.summary:
        lines.append(plan.summary)
    t = 0.0
    for pc in plan.pieces:
        if pc.kind == "title":
            lines.append(f"  {_mmss(t):>6}  TITLE  {pc.text}" + (f" / {pc.subtitle}" if pc.subtitle else ""))
        else:
            sp = "  1×" if pc.speed == 1 else f"{pc.speed:>4g}×"
            lines.append(f"  {_mmss(t):>6}  {Path(pc.src).stem:<10} {_mmss(pc.in_):>6}→{_mmss(pc.out):<6} {sp}"
                         f" {_mmss(pc.length):>5}  {pc.when:>8}  {pc.note}")
        t += pc.length
    for w in plan.warnings:
        lines.append(f"  note: {w}")
    return "\n".join(lines)
