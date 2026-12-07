"""Timeline edits in output-timeline time: what the user sees on the timeline and under the playhead.

Every function mutates the Project in place; callers save (CLI) or commit (server, for undo).
Times are output-timeline seconds unless a name says `src_` (source-clip seconds).
"""
from __future__ import annotations

from copy import deepcopy

from . import render
from .project import Overlay, Pip, Project, Segment, Sting, VideoLayer, Voiceover

MIN_PIECE = 0.1     # leftovers shorter than this (seconds) are dropped instead of kept as slivers
MIN_TITLE = 0.3     # a title card shortened below this is removed


def _fresh_ids(p: Project) -> None:
    for s in p.timeline:
        if not s.id:
            s.id = p.next_id()


def _overlays_before(seg: Segment, off: float) -> list:
    """Overlays that start before `off` (the part of the clip that is kept up to `off`)."""
    return [o for o in seg.overlays if o.at < off]


def _overlays_after(seg: Segment, off: float) -> list:
    """Copies of the overlays that start at/after `off`, re-based so `off` becomes 0."""
    out = []
    for o in seg.overlays:
        if o.at >= off:
            o2 = deepcopy(o)
            o2.at = round(o.at - off, 3)
            out.append(o2)
    return out


def _drop_head(seg: Segment, off: float) -> None:
    """The first `off` output-seconds of a clip were removed: move its overlays so they stay on
    the same frames (and drop the ones that only covered the removed part)."""
    kept = []
    for o in seg.overlays:
        end = None if o.duration is None else o.at + o.duration
        if end is not None and end <= off + 0.05:
            continue
        o.at = round(max(0.0, o.at - off), 3)
        if end is not None:
            o.duration = round(end - off - o.at, 3)
        kept.append(o)
    seg.overlays = kept


def set_in(seg: Segment, new_in: float) -> None:
    """Move a clip's in point, keeping its text overlays on the same frames."""
    new_in = max(0.0, float(new_in))
    delta = (new_in - seg.in_) / (seg.speed or 1.0)      # output seconds removed (+) or added (-) at the head
    if delta > 1e-6:
        _drop_head(seg, delta)
    elif delta < -1e-6:
        for o in seg.overlays:
            o.at = round(o.at - delta, 3)
    seg.in_ = new_in


def _new_vo_id(p: Project) -> str:
    ids = {x.id for x in p.voiceovers}
    n = len(p.voiceovers) + 1
    while f"v{n}" in ids:
        n += 1
    return f"v{n}"


def _music_follows_cut(p: Project, old_ids: list[str]) -> None:
    """After segments were removed, a music cue re-anchors to what is left of its span (first and last
    surviving segment); a cue whose whole span is gone goes with it."""
    alive = [s.id for s in p.timeline]
    keep = []
    for m in p.stings:
        ids = (m.from_id, m.to_id or m.from_id)
        if all(i in alive for i in ids):
            keep.append(m)
            continue
        try:
            i0, i1 = sorted(old_ids.index(i) for i in ids if i in old_ids)
        except ValueError:                        # anchored to ids this function never saw: leave it alone
            keep.append(m)
            continue
        span = [i for i in old_ids[i0:i1 + 1] if i in alive]
        if m.to_id in alive and m.to_id not in span:      # the tail piece of a split (new id) already took the end
            span.append(m.to_id)
        if not span:
            continue
        m.from_id, m.to_id = span[0], span[-1]
        keep.append(m)
    p.stings = keep


def _remap_voiceovers(p: Project, spans: list[tuple[float, float]]) -> None:
    """Keep narration and pictures-over-the-video on their pictures after the (old-timeline,
    non-overlapping) `spans` were removed. One that started inside a removed span lands where the
    span was."""
    for v in [*p.voiceovers, *p.images]:
        shift = 0.0
        for a, b in spans:
            if v.at >= b:
                shift += b - a
            elif v.at > a:
                shift += v.at - a
        v.at = round(max(0.0, v.at - shift), 3)


def time_map(old: "render.Layout", new: "render.Layout"):
    """A function taking a time on the `old` timeline to where the same frame is on the `new` one (the same
    piece of the same clip, or a piece split off it; a moment that was trimmed away lands on the nearest edge
    of what is left, one whose segment is gone where whatever followed it now starts)."""
    old_ids = {pl.seg.id for pl in old.placed}
    new_by_id = {pl.seg.id: pl for pl in new.placed}

    def where(t: float) -> float:
        pl, off = render.locate(old, t)
        if pl is None:
            return t
        npl = new_by_id.get(pl.seg.id)
        if pl.seg.kind == "clip":
            src_t = pl.src_in + off * (pl.seg.speed or 1.0)
            # the same piece of the same clip, or a piece split off it, that still shows src_t
            for q in ([npl] if npl else []) + [q for q in new.placed if q.seg.id not in old_ids]:
                if q.seg.kind == "clip" and q.seg.src == pl.seg.src and q.src_in - 1e-3 <= src_t <= q.src_out + 1e-3:
                    return q.start + (src_t - q.src_in) / (q.seg.speed or 1.0)
            if npl is not None:                  # that moment was trimmed away: nearest edge of what is left
                return npl.start if src_t < npl.src_in else max(npl.start, npl.end - 0.05)
        elif npl is not None:
            return npl.start + min(off, npl.duration)
        for later in old.placed[pl.index + 1:]:  # the segment is gone: where whatever followed it now starts
            q = new_by_id.get(later.seg.id)
            if q is not None:
                return q.start
        return new.total
    return where


def follow_content(before: Project, p: Project) -> None:
    """After any edit to the clips (trim, delete, move, split, insert, speed), move the items placed
    in timeline time (pictures and videos over the video, voiceovers) so they stay on the frames they were
    over. Items whose own time the edit changed are left alone."""
    if not (p.images or p.voiceovers or p.videos) or not before.timeline:
        return
    try:
        old, new = render.compute_layout(before), render.compute_layout(p)
    except Exception:
        return
    if not old.placed:
        return
    where = time_map(old, new)
    before_at = ({("i", m.id): m.at for m in before.images} | {("v", v.id): v.at for v in before.voiceovers}
                 | {("b", b.id): b.at for b in before.videos})
    extra, drop = [], []
    for kind, items in (("i", p.images), ("v", p.voiceovers), ("b", p.videos)):
        for m in items:
            t0 = before_at.get((kind, m.id))
            if t0 is None or abs(t0 - m.at) >= 1e-6:
                continue
            if kind == "v" and m.kind == "clip":
                # a clip's sound unlinked from its picture (a camera take's sound under the camera's picture, after
                # pairing) follows every stretch of picture it was under, piece by piece: see _sound_pieces
                pieces = _sound_pieces(p, old, new, m, t0)
                if pieces is not None:
                    if not pieces:
                        drop.append(m)
                        continue
                    at, a, b, sp = pieces[0]
                    m.at, m.src_in, m.src_out, m.speed = round(at, 3), round(a, 3), round(b, 3), round(sp, 4)
                    for at, a, b, sp in pieces[1:]:
                        extra.append(Voiceover(file=m.file, at=round(at, 3), volume=m.volume, duck_clips=m.duck_clips, polish=m.polish,
                                               kind="clip", src_in=round(a, 3), src_out=round(b, 3), speed=round(sp, 4), channel=m.channel,
                                               mic=m.mic, from_seg=m.from_seg, id=_fresh_vo_id(p, extra), note=m.note))
                    continue
            m.at = round(max(0.0, where(m.at)), 3)
    if drop or extra:
        p.voiceovers = [v for v in p.voiceovers if v not in drop] + extra
        p.voiceovers.sort(key=lambda x: x.at)


def _fresh_vo_id(p: Project, more=()) -> str:
    ids = {x.id for x in p.voiceovers} | {x.id for x in more}
    n = len(p.voiceovers) + len(more) + 1
    while f"v{n}" in ids:
        n += 1
    return f"v{n}"


def _sound_pieces(p: Project, old: "render.Layout", new: "render.Layout", v: Voiceover, t0: float):
    """Where the pieces of a clip's unlinked sound `v` (at `t0` on the old timeline) belong on the new one:
    [(at, src_in, src_out, speed)], one per stretch of picture it was under that is still there, in timeline
    order, adjoining pieces merged. The sound stays with its pictures through anything done to them: a clip
    under it split, trimmed, moved, slowed, sped up or deleted (that stretch of sound goes with it), a card put
    in between. Kris's camera take (2026-12-07): a frame piece in the middle of the clip was slowed to 0.5×
    and the one long sound layer, anchored at its start only, ran 2.9 s ahead of the picture for the rest of
    the vlog. None: the layer lay past the pictures, or its file cannot be read — the caller keeps the old
    behaviour (its start follows the frame it was on)."""
    speed = v.speed or 1.0
    end = v.src_out
    if end is None:
        try:
            from .probe import probe
            end = probe(p.resolve(v.file), p.cache_dir).duration
        except Exception:
            return None
    length = (end - v.src_in) / speed
    if length <= 0.01:
        return None
    t1 = t0 + length
    old_ids = {pl.seg.id for pl in old.placed}
    new_by_id = {pl.seg.id: pl for pl in new.placed}
    fresh = [q for q in new.placed if q.seg.kind == "clip" and q.seg.id not in old_ids]     # pieces split off / re-made
    pieces: list[tuple[float, float, float, float]] = []
    covered = False
    for pl in old.placed:
        x, y = max(t0, pl.start), min(t1, pl.end)
        if y - x <= 1e-3:
            continue
        covered = True
        ls0 = v.src_in + (x - t0) * speed                 # the layer's own time where this stretch of picture began
        if pl.seg.kind == "clip":
            osp = pl.seg.speed or 1.0
            U0, U1 = pl.src_in + (x - pl.start) * osp, pl.src_in + (y - pl.start) * osp      # the clip's source range under it
            same = [new_by_id[pl.seg.id]] if pl.seg.id in new_by_id else []
            for q in same + fresh:
                if q.seg.kind != "clip" or q.seg.src != pl.seg.src or q.src_in >= U1 - 1e-3 or q.src_out <= U0 + 1e-3:
                    continue
                nsp = q.seg.speed or 1.0
                u0, u1 = max(U0, q.src_in), min(U1, q.src_out)
                if u1 - u0 <= 1e-3:
                    continue
                pieces.append((q.start + (u0 - q.src_in) / nsp, ls0 + (u0 - U0) / osp * speed, ls0 + (u1 - U0) / osp * speed,
                               speed * nsp / osp))
        else:
            q = new_by_id.get(pl.seg.id)                  # a card: the sound under it stays under it
            if q is not None:
                off0 = x - pl.start
                d = min(y - x, max(0.0, q.duration - off0))
                if d > 1e-3:
                    pieces.append((q.start + off0, ls0, ls0 + d * speed, speed))
    if not covered:
        return None
    pieces.sort()
    merged: list[tuple[float, float, float, float]] = []
    for at, a, b, sp in pieces:
        if merged:
            pat, pa, pb, psp = merged[-1]
            if abs(sp - psp) < 1e-6 and abs(at - (pat + (pb - pa) / psp)) < 2e-3 and abs(a - pb) < 2e-3:
                merged[-1] = (pat, pa, b, psp)             # the same sound carries straight on: one piece
                continue
        merged.append((at, a, b, sp))
    return merged


def swap_pip(seg: Segment) -> None:
    """Exchange a clip and its inset: the inset's file becomes the main picture and vice versa. The
    in/out points and markers move through the sync mapping (inset time = offset + speed * clip time)
    so the same moments stay on screen and the piece keeps its length on the timeline; the boxes
    stay where they are (the big region stays big, the small one small)."""
    pip = seg.pip
    if pip is None:
        return
    off, r = pip.offset, pip.speed or 1.0
    seg.src, pip.src = pip.src, seg.src
    seg.in_ = max(0.0, off + r * seg.in_)
    if seg.out is not None:
        seg.out = max(seg.in_, off + r * seg.out)
    seg.markers = sorted(round(max(0.0, off + r * m), 3) for m in seg.markers)
    pip.offset = round(-off / r, 3) + 0.0      # (+ 0.0: never -0.0)
    pip.speed = round(1 / r, 4)
    seg.speed = round((seg.speed or 1.0) * r, 4)
    seg.channel = "auto"                  # the audio now comes from the other file
    seg.cam, pip.cam = pip.cam, seg.cam   # the lens correction follows the camera's picture
    seg.lens = None


def insert_pip(p: Project, t: float, src: str, in_: float = 0.0, out: float | None = None, speed: float = 1.0,
               layout: str = "corner", pos: str | None = None, pip_aspect: float = 9 / 16) -> Segment:
    """Put a video over the clip at output time `t` (layout "full": B-roll covering the picture while the
    clip's sound carries on; "corner"…: in a frame): the clip is split there so the inset
    comes in at `t`, and split again where the inset's part ends (out - in, at its `speed`) so the
    frame goes away after it. `in_`/`out` are the inset file's own times. Returns the clip segment
    that now carries the inset (the caller sets the layout size/corner from the canvas)."""
    speed = max(0.01, float(speed or 1.0))
    layout_ = render.compute_layout(p)
    pl, off = render.locate(layout_, t)
    if pl is None:
        raise ValueError("nothing on the timeline there")
    if pl.seg.kind != "clip" or pl.duration - off < 0.25:
        # a title card, or the very end of a clip: the frame goes over whatever comes next
        nxt = next((q for q in layout_.placed[pl.index + 1:] if q.seg.kind == "clip"), None)
        if nxt is None:
            raise ValueError("put the frame over a clip (there is no clip at or after that time)")
        pl, off = nxt, 0.0
    main = pl.seg if off < 0.25 else split_segment(p, pl, off)
    layout_ = render.compute_layout(p)
    mpl = next(q for q in layout_.placed if q.seg is main)
    if out is None:                                     # the whole file: the frame still ends when its footage does
        try:
            from .probe import probe
            out = probe(p.resolve(src), p.cache_dir).duration or None
        except Exception:
            out = None
    if out is not None and out > in_:
        length = (out - in_) / speed                    # output seconds the inset has footage for
        if mpl.duration - length >= 0.25 and length >= 0.25:
            split_segment(p, mpl, length)               # the frame ends with the inset's footage
    main.pip = Pip(src=src, offset=round(in_ - speed * main.in_, 3) + 0.0, speed=speed)
    pip_layout(main, layout, (layout_.width, layout_.height), pip_aspect, pos)
    return main


PIP_LAYOUTS = ("corner", "corner-large", "stacked", "full", "hidden")
PIP_POSITIONS = ("tl", "t", "tr", "l", "c", "r", "bl", "b", "br")


def pip_layout(seg: Segment, name: str, canvas: tuple[int, int], pip_aspect: float = 9 / 16, pos: str | None = None) -> None:
    """Arrange a clip and its inset in one of the standard layouts (fractions of a W×H canvas).
    corner / corner-large: the clip fills the frame, the inset sits in a corner (`pos`: tl … br).
    stacked: on a portrait canvas the inset is a square across the top and the clip sits below it;
    on a landscape canvas the inset is a tall column on the left and the clip fills the right.
    full: the inset covers the whole frame (B-roll over the clip: its picture replaces the clip's while
    the clip's sound carries on).
    hidden: the clip fills the frame and the inset is kept but not shown."""
    pip = seg.pip
    if pip is None:
        return
    W, H = canvas
    portrait = H > W
    if name == "hidden":
        pip.hidden = True
        seg.box = None
        return
    pip.hidden = False
    if name == "full":
        seg.box = None
        pip.box, pip.fit, pip.shape = (0.5, 0.5, 1.0, 1.0), "cover", "rect"
        return
    if name == "stacked":
        if portrait:
            hc = round(W / H, 4)                       # a square: as tall (in frame fractions) as it is wide
            pip.box = (0.5, round(hc / 2, 4), 1.0, hc)
            seg.box = (0.5, round((1 + hc) / 2, 4), 1.0, round(1 - hc, 4))
        else:
            pip.box = (0.19, 0.5, 0.38, 1.0)
            seg.box = (0.69, 0.5, 0.62, 1.0)
        pip.fit, pip.shape = "cover", "rect"
        return
    w = {"corner": 0.42 if portrait else 0.3, "corner-large": 0.6 if portrait else 0.45}.get(name)
    if w is None:
        raise ValueError(f"unknown layout {name!r} (one of {', '.join(PIP_LAYOUTS)})")
    seg.box = None
    pip.fit = "cover"
    if pip.shape == "rect":
        pip.shape = "round"
    pos = pos or pip_anchor(pip.box, pip_aspect, canvas) or "br"
    pip.box = pip_anchor_box(w, pos, pip_aspect, canvas)


def pip_anchor_box(w: float, pos: str, pip_aspect: float, canvas: tuple[int, int], margin: float = 0.04) -> tuple:
    """The box (x, y, w, None) that puts an inset of width `w` at a 3×3 grid position with a margin."""
    W, H = canvas
    hf = w * W / H * pip_aspect                        # its height as a fraction of the frame height
    i = max(0, PIP_POSITIONS.index(pos) if pos in PIP_POSITIONS else 8)
    col, row = i % 3, i // 3
    x = (margin + w / 2, 0.5, 1 - margin - w / 2)[col]
    y = (margin + hf / 2, 0.5, 1 - margin - hf / 2)[row]
    return (round(x, 4), round(y, 4), round(w, 4), None)


def pip_anchor(box: tuple, pip_aspect: float, canvas: tuple[int, int]) -> str | None:
    """Which grid position (if any) an inset box is currently anchored at."""
    if not box or box[3] is not None:
        return None
    for pos in PIP_POSITIONS:
        bx, by, _, _ = pip_anchor_box(box[2], pos, pip_aspect, canvas)
        if abs(bx - box[0]) < 0.01 and abs(by - box[1]) < 0.01:
            return pos
    return None


def _music_follows_split(p: Project, seg_id: str, tail_id: str) -> None:
    """A clip was split (or cut in the middle): music cues that ended on it now end on the tail, so
    the song keeps playing over both pieces."""
    for m in p.stings:
        if (m.to_id or m.from_id) == seg_id:
            m.to_id = tail_id


def split_segment(p: Project, pl: render.Placed, off: float) -> Segment:
    """Split the clip `pl` at `off` output-seconds into it. The first half keeps the id (and the
    caption); returns the new second half, which follows with a plain cut. Music cues over the clip
    keep playing over both halves."""
    seg = pl.seg
    cut = pl.src_in + off * (seg.speed or 1.0)
    tail = deepcopy(seg)
    tail.id = ""
    tail.in_, tail.out = cut, pl.src_out
    tail.caption = None
    tail.transition = tail.transition_duration = None
    tail.overlays = _overlays_after(seg, off)
    seg.out = cut
    seg.overlays = _overlays_before(seg, off)
    p.timeline.insert(pl.index + 1, tail)
    _fresh_ids(p)
    _music_follows_split(p, seg.id, tail.id)
    return tail


def _boundary_at(p: Project, t: float) -> int:
    """Timeline index of the first segment that starts at output time `t`, splitting the clip under
    `t` when `t` is inside one (near an edge, or on a title card, the nearest edge is used)."""
    return insert_index_at(p, t)


def split_sting(p: Project, m: Sting, t: float, file_duration: float | None = None) -> Sting:
    """Split a music cue at output time `t` into two cues that play on seamlessly (the second picks
    up in the song where the first stops): the clip under `t` is split there if need be. Either
    piece can then be faded, moved or deleted on its own. Returns the new second cue."""
    layout = render.compute_layout(p)
    span = render.sting_span(layout, m)
    if span is None:
        raise ValueError("the cue's segments are gone")
    a, b = span
    if not (a + 0.1 < t < b - 0.1):
        raise ValueError("the playhead is not inside that music")
    idx = _boundary_at(p, t)
    layout = render.compute_layout(p)
    if idx <= 0 or idx >= len(layout.placed):
        raise ValueError("nothing to split there")
    left_last, right_first = layout.placed[idx - 1], layout.placed[idx]
    by_id = {pl.seg.id: pl for pl in layout.placed}
    first, last = by_id.get(m.from_id), by_id.get(m.to_id or m.from_id)
    first, last = first or last, last or first
    if first.index > last.index:
        first, last = last, first
    played = right_first.start - first.start
    start2 = m.start + played
    if m.loop and file_duration and file_duration > 0:
        start2 = start2 % file_duration
    m2 = p.add_sting(m.file, right_first.seg.id, last.seg.id, start=round(start2, 3), volume=m.volume,
                     fade_in=None, fade_out=m.fade_out, duck=m.duck, loop=m.loop, note=m.note)
    m.from_id, m.to_id = first.seg.id, left_last.seg.id
    m.fade_out = None        # automatic: none while the pieces touch, the usual fade again if one is moved away
    # keep the cues in timeline order
    order = {pl.seg.id: pl.index for pl in layout.placed}
    p.stings.sort(key=lambda x: order.get(x.from_id, 10 ** 6))
    return m2


def continue_sting(p: Project, m: Sting, from_id: str, to_id: str | None = None, file_duration: float | None = None,
                   fade_in: float | None = None, fade_out: float | None = None) -> Sting:
    """A new cue with the same song over `from_id`..`to_id`, starting in the song where `m` left off."""
    layout = render.compute_layout(p)
    span = render.sting_span(layout, m)
    played = (span[1] - span[0]) if span else 0.0
    start = m.start + played
    if m.loop and file_duration and file_duration > 0:
        start = start % file_duration
    return p.add_sting(m.file, from_id, to_id or from_id, start=round(start, 3), volume=m.volume,
                       fade_in=m.fade_in if fade_in is None else fade_in, fade_out=m.fade_out if fade_out is None else fade_out,
                       duck=m.duck, loop=m.loop)


def last_cue_with(p: Project, file: str, before_id: str | None = None) -> Sting | None:
    """The cue using `file` that ends last before segment `before_id` starts (or last overall)."""
    layout = render.compute_layout(p)
    limit = None
    if before_id:
        pl = next((q for q in layout.placed if q.seg.id == before_id), None)
        limit = pl.start + 0.01 if pl else None
    best, best_end = None, -1.0
    for m in p.stings:
        if m.file != file:
            continue
        span = render.sting_span(layout, m)
        if span is None or (limit is not None and span[1] > limit):
            continue
        if span[1] > best_end:
            best, best_end = m, span[1]
    return best


def insert_index_at(p: Project, t: float) -> int:
    """Timeline index where something inserted at output time `t` goes. If `t` is inside a clip,
    the clip is split there first. Near an edge (or on a title card) it goes before/after."""
    layout = render.compute_layout(p)
    pl, off = render.locate(layout, t)
    if pl is None or t >= layout.total - 1e-6:
        return len(p.timeline)
    if pl.seg.kind == "title":
        return pl.index if off < pl.duration / 2 else pl.index + 1
    if off < 0.25:
        return pl.index
    if pl.duration - off < 0.25:
        return pl.index + 1
    split_segment(p, pl, off)
    return pl.index + 1


def pretty_date(iso: str) -> str:
    """'2026-11-10' → 'Monday, November 10' (anything else is returned as is)."""
    import datetime as dt
    try:
        return dt.date.fromisoformat(iso).strftime("%A, %B %-d")
    except (ValueError, TypeError):
        return iso


def retitle(p: Project, title: str) -> list[Segment]:
    """Give the vlog a new title; title cards that showed the old title (the opening card made with
    `--title`) show the new one. Returns the cards changed."""
    old = p.title
    p.title = title
    changed = []
    for s in p.timeline:
        if s.kind == "title" and old and s.text == old:
            s.text = title
            changed.append(s)
    return changed


def redate(p: Project, date: str, new_name: str | None = None) -> list[Segment]:
    """Move the vlog to another day (e.g. today, when it was made on the wrong date): sets `date`, moves the
    opening date card ("Monday, November 10") to the new day, and when the title was just the date / the
    folder name it follows too (to `new_name` if given). Returns the cards changed."""
    old_date = p.date or p.name
    olds = {old_date, pretty_date(old_date), p.name, pretty_date(p.name)}
    changed = []
    for s in p.timeline:
        if s.kind == "title" and s.text in olds:
            s.text = pretty_date(date)
            changed.append(s)
    if p.title in olds or not p.title:
        p.title = pretty_date(date) if p.title == pretty_date(old_date) or p.title == pretty_date(p.name) else (new_name or date)
    p.date = date
    return changed


def title_at(p: Project, t: float, text: str, subtitle: str = "", duration: float = 3.0) -> Segment:
    """Split the timeline at output time `t` (if that is inside a clip) and insert a title card."""
    return p.add_title(text, subtitle, duration, at=insert_index_at(p, t))


def cut_range(p: Project, a: float, b: float, linked: bool = False) -> float:
    """Ripple delete: remove output-timeline [a, b) and close the gap. Clips are trimmed (or split
    when the range is inside one), title cards shortened or removed, music cues re-anchor to what is left
    of their span (`_music_follows_cut`), narration after the cut moves up with its pictures. `linked`: the
    same stretch is cut out of every other track too (narration, unlinked sound, videos and pictures over the
    video: ripple_layers), as a razor through all tracks would. Returns the seconds removed (0 when there was
    nothing to remove)."""
    a, b = sorted((max(0.0, float(a)), max(0.0, float(b))))
    layout = render.compute_layout(p)
    if b - a < 0.02 or not layout.placed or a >= layout.total:
        return 0.0
    b = min(b, layout.total)
    old_ids = [pl.seg.id for pl in layout.placed]
    new: list[Segment] = []
    for pl in layout.placed:
        s = pl.seg
        lo, hi = max(a, pl.start), min(b, pl.end)
        if hi - lo <= 1e-6:                       # not touched
            new.append(s)
            continue
        off_a, off_b = lo - pl.start, hi - pl.start
        head = off_a if off_a >= MIN_PIECE else 0.0                     # kept before the cut
        tail = pl.duration - off_b if pl.duration - off_b >= MIN_PIECE else 0.0   # kept after it
        if s.kind == "title":
            if head + tail >= MIN_TITLE:
                s.duration = round(head + tail, 3)
                new.append(s)
            continue
        spd = s.speed or 1.0
        if head and tail:                         # cut out of the middle: two pieces, jump cut
            second = deepcopy(s)
            second.id = ""
            second.in_, second.out = pl.src_in + off_b * spd, pl.src_out
            second.caption = None
            second.transition = second.transition_duration = None
            second.overlays = _overlays_after(s, off_b)
            s.out = pl.src_in + off_a * spd
            s.overlays = _overlays_before(s, off_a)
            new += [s, second]
            second.id = p.next_id()
            _music_follows_split(p, s.id, second.id)
        elif head:                                # cut the end off
            s.out = pl.src_in + off_a * spd
            s.overlays = _overlays_before(s, off_a)
            new.append(s)
        elif tail:                                # cut the start off
            s.in_ = pl.src_in + off_b * spd
            _drop_head(s, off_b)
            new.append(s)
        # neither: the whole segment was inside the range
    p.timeline = new
    _fresh_ids(p)
    _music_follows_cut(p, old_ids)
    removed = max(0.0, layout.total - render.compute_layout(p).total)
    span = (a, a + removed) if abs(removed - (b - a)) > 0.01 else (a, b)
    if linked:
        ripple_layers(p, *span)
    else:
        _remap_voiceovers(p, [span])
    return removed


def keep_range(p: Project, a: float, b: float) -> tuple[float, float]:
    """Trim the clip(s) under [a, b) so only that part of them remains: the clip at `a` loses what
    comes before `a`, the clip at `b` loses what comes after `b`. Title cards and segments outside
    the range are left alone. Returns (seconds removed, new timeline time of the kept part's start)."""
    a, b = sorted((max(0.0, float(a)), max(0.0, float(b))))
    layout = render.compute_layout(p)
    if b - a < 0.05 or not layout.placed or a >= layout.total:
        return 0.0, a
    b = min(b, layout.total)
    pa, off_a = render.locate(layout, a)
    pb, _ = render.locate(layout, max(a, b - 1e-3))
    spans: list[tuple[float, float]] = []
    if pb is not None and pb.seg.kind == "clip":            # the end first: it doesn't move the start
        ob = b - pb.start
        if pb.duration - ob >= 0.02:
            pb.seg.out = pb.src_in + ob * (pb.seg.speed or 1.0)
            pb.seg.overlays = _overlays_before(pb.seg, ob)
            spans.append((b, pb.end))
    head = 0.0
    if pa is not None and pa.seg.kind == "clip" and off_a >= 0.02:
        pa.seg.in_ = pa.src_in + off_a * (pa.seg.speed or 1.0)
        _drop_head(pa.seg, off_a)
        spans.insert(0, (pa.start, a))
        head = off_a
    if not spans:
        return 0.0, a
    _remap_voiceovers(p, spans)
    return sum(y - x for x, y in spans), a - head


# --------------------------------------------------------------------------- groups and unlinked sound

def group(p: Project, ids: list[str]) -> str:
    """Tag the segments so the GUI selects (moves, deletes, mutes...) them together. Joining a selection
    that already holds a grouped segment widens that group. Returns the tag."""
    segs = [s for s in p.timeline if s.id in set(ids)]
    if len(segs) < 2:
        raise ValueError("a group needs at least two segments")
    tag = next((s.group for s in segs if s.group), "") or p.next_group()
    for s in segs:
        s.group = tag
    return tag


def merge_segments(p: Project, ids: list[str]) -> Segment:
    """Join adjacent pieces of the same clip back into one seamless clip (the pieces of a split, or takes cut
    from one recording): consecutive clip segments with the same file and speed where each piece starts in
    the file where the previous one ended. The first piece keeps its id; the others' captions and overlays
    move onto it on their frames, markers are united, and music cues or unlinked sound anchored to a dropped
    piece follow the merged clip. Raises ValueError with the reason when they cannot be joined."""
    want = set(ids)
    run = [s for s in p.timeline if s.id in want]
    if len(run) < 2:
        raise ValueError("select two or more pieces of the same clip")
    idx = [p.index_of(s.id) for s in run]
    if idx != list(range(idx[0], idx[0] + len(run))):
        raise ValueError("the pieces must be next to each other on the timeline")
    first = run[0]
    if first.kind != "clip":
        raise ValueError(f"{first.id} is a title card")
    for s in run[1:]:
        if s.kind != "clip":
            raise ValueError(f"{s.id} is a title card")
        if s.src != first.src:
            raise ValueError(f"{s.id} comes from a different file than {first.id}")
        if abs((s.speed or 1.0) - (first.speed or 1.0)) > 1e-6:
            raise ValueError(f"{s.id} runs at {s.speed:g}× and {first.id} at {first.speed:g}×: set them the same first")
        if first.out is None:
            raise ValueError(f"{first.id} already runs to the end of the file")
        gap = s.in_ - first.out
        if abs(gap) > 0.02:
            what = f"{abs(gap):.1f} s of the file {'was cut out between' if gap > 0 else 'is in both of'} them"
            raise ValueError(f"{s.id} does not continue {first.id}: {what}")
        off = (first.out - first.in_) / (first.speed or 1.0)        # output seconds of the merged clip so far
        if s.caption:                                             # a caption covered its whole piece: keep it over that part
            first.overlays.append(Overlay(text=s.caption, at=round(off, 3),
                                          duration=round(((s.out if s.out is not None else first.out) - s.in_) / (s.speed or 1.0), 3)))
        for o in s.overlays:
            o2 = deepcopy(o)
            o2.at = round(o.at + off, 3)
            first.overlays.append(o2)
        first.markers = sorted(set(first.markers) | set(s.markers))
        first.out = s.out
        for m in p.stings:                                        # music hung on the dropped piece plays over the merged clip
            if m.from_id == s.id:
                m.from_id = first.id
            if m.to_id == s.id:
                m.to_id = first.id
        for v in p.voiceovers:
            if v.from_seg == s.id:
                v.from_seg = first.id
    gone = {s.id for s in run[1:]}
    p.timeline = [s for s in p.timeline if s.id not in gone]
    return first


def ungroup(p: Project, ids: list[str]) -> None:
    """Take the segments out of their groups (whole groups go when a member is named)."""
    tags = {s.group for s in p.timeline if s.id in set(ids) and s.group}
    for s in p.timeline:
        if s.id in set(ids) or s.group in tags:
            s.group = ""


def detach_audio(p: Project, seg_id: str, layout: render.Layout | None = None) -> Voiceover:
    """Unlink a clip's sound from its picture: it becomes an audio layer (`kind: clip`) at the same place
    on the timeline, with the clip's trim, speed, channel, polish and mic, and the clip itself goes
    silent. The layer can then be moved, trimmed or deleted on its own, and linked back."""
    layout = layout or render.compute_layout(p)
    pl = next((x for x in layout.placed if x.seg.id == seg_id), None)
    if pl is None or pl.seg.kind != "clip":
        raise ValueError(f"{seg_id} is not a clip")
    s = pl.seg
    if any(v.from_seg == s.id for v in p.voiceovers):
        raise ValueError(f"the sound of {seg_id} is already unlinked")
    ids = {v.id for v in p.voiceovers}
    n = len(p.voiceovers) + 1
    while f"v{n}" in ids:
        n += 1
    v = Voiceover(file=s.src, at=round(pl.start, 3), volume=s.volume, duck_clips=False, polish=s.polish, kind="clip",
                  src_in=round(pl.src_in, 3), src_out=round(pl.src_out, 3), speed=s.speed, channel=s.channel, mic=s.mic,
                  from_seg=s.id, id=f"v{n}")
    p.voiceovers.append(v)
    p.voiceovers.sort(key=lambda x: x.at)
    s.mute = True
    return v


def split_voiceover(p: Project, v: Voiceover, t: float, file_duration: float | None = None) -> Voiceover:
    """Split an audio layer (narration, or a clip's unlinked sound) at output time `t` into two that play
    on seamlessly: the first ends at that moment of the file and the second starts there, with the same
    settings. Either can then be moved, trimmed or deleted on its own. Returns the new second piece."""
    end = v.src_out if v.src_out is not None else file_duration
    if end is None:
        raise ValueError(f"cannot read {v.file}")
    length = (end - v.src_in) / v.speed
    off = t - v.at
    if not (0.1 < off < length - 0.1):
        raise ValueError("the playhead is not inside that sound")
    cut = round(v.src_in + off * v.speed, 3)
    ids = {x.id for x in p.voiceovers}
    n = len(p.voiceovers) + 1
    while f"v{n}" in ids:
        n += 1
    v2 = Voiceover(file=v.file, at=round(t, 3), volume=v.volume, duck_clips=v.duck_clips, polish=v.polish, kind=v.kind,
                   src_in=cut, src_out=v.src_out, speed=v.speed, channel=v.channel, mic=v.mic, from_seg=v.from_seg,
                   id=f"v{n}", note=v.note)
    v.src_out = cut
    p.voiceovers.append(v2)
    p.voiceovers.sort(key=lambda x: x.at)
    return v2


def relink_audio(p: Project, vid: str) -> Segment | None:
    """Link an unlinked clip sound back to its picture: the clip plays its own sound again (with the
    layer's volume and polish) and the layer goes. Returns the clip, or None when it is gone (then the
    layer simply stays as it is)."""
    v = p.voiceover(vid)
    if v.kind != "clip":
        raise ValueError(f"{vid} is narration, not a clip's sound")
    s = next((x for x in p.timeline if x.id == v.from_seg), None)
    if s is None:
        return None
    s.mute = False
    s.volume = v.volume
    s.polish = v.polish
    # every piece of that clip's sound goes (it may have been split): the clip plays the whole of it again
    p.voiceovers = [x for x in p.voiceovers if not (x.kind == "clip" and x.from_seg == v.from_seg)]
    return s


def remove_many(p: Project, ids: list[str], linked: bool = False) -> int:
    """Delete segments (sN), audio layers (vN) and videos over the video (bN) in one go. `linked`: what lies
    over a deleted segment on the other tracks goes with it (its stretch is cut out of every track:
    ripple_layers), so everything after stays in step. Returns how many went."""
    want = set(ids)
    n0 = len(p.timeline) + len(p.voiceovers) + len(p.videos)
    p.voiceovers = [v for v in p.voiceovers if v.id not in want]
    p.videos = [b for b in p.videos if b.id not in want]
    gone = [s.id for s in p.timeline if s.id in want]
    n = n0 - len(p.timeline) - len(p.voiceovers) - len(p.videos) + len(gone)
    if not gone:
        return n
    if not linked:
        p.timeline = [s for s in p.timeline if s.id not in want]
        return n
    order = [s.id for s in p.timeline]
    for sid in reversed(gone):                  # last first: the earlier spans stay where they are
        layout = render.compute_layout(p)
        pl = next(q for q in layout.placed if q.seg.id == sid)
        p.timeline = [s for s in p.timeline if s.id != sid]
        removed = layout.total - (render.compute_layout(p).total if p.timeline else 0.0)
        if removed > 1e-3:
            ripple_layers(p, max(0.0, pl.start), max(0.0, pl.start) + removed)
    _reanchor_music(p, order)
    return n


def _reanchor_music(p: Project, order: list[str]) -> None:
    """Segments left the main track (`order` = the ids as they were): a music cue that started or ended on
    one of them now starts on the next one that is still there / ends on the one before; a cue with nothing
    left under it goes."""
    here = {s.id for s in p.timeline}
    pos = {sid: i for i, sid in enumerate(order)}
    keep = []
    for m in p.stings:
        a, b = pos.get(m.from_id), pos.get(m.to_id or m.from_id)
        if a is None or b is None:
            keep.append(m)
            continue
        while a <= b and order[a] not in here:
            a += 1
        while b >= a and order[b] not in here:
            b -= 1
        if a > b:
            continue
        m.from_id, m.to_id = order[a], order[b]
        keep.append(m)
    p.stings = keep


# ------------------------------------------------------------------ the track above (V2) and edits through every track
def _file_len(p: Project, rel: str) -> float | None:
    try:
        from .probe import probe
        return probe(p.resolve(rel), p.cache_dir).duration or None
    except Exception:
        return None


def video_span(p: Project, b: VideoLayer) -> tuple[float, float] | None:
    """Where a video over the video plays on the timeline: (start, end); None when its file cannot be read."""
    end = b.src_out if b.src_out is not None else _file_len(p, b.file)
    if end is None:
        return None
    return b.at, b.at + max(0.0, end - b.src_in) / (b.speed or 1.0)


def split_video(p: Project, b: VideoLayer, t: float) -> VideoLayer:
    """Split a video over the video at output time `t` into two that play on seamlessly. Returns the second."""
    span = video_span(p, b)
    if span is None:
        raise ValueError(f"cannot read {b.file}")
    if not (span[0] + MIN_PIECE < t < span[1] - MIN_PIECE):
        raise ValueError("the playhead is not inside that video")
    cut = round(b.src_in + (t - b.at) * b.speed, 3)
    b2 = deepcopy(b)
    b2.id = Project._free_id("b", {x.id for x in p.videos})
    b2.at, b2.src_in = round(t, 3), cut
    b2.src_out = b.src_out if b.src_out is not None else round(b.src_in + (span[1] - b.at) * b.speed, 3)
    b.src_out = cut
    p.videos.append(b2)
    p.videos.sort(key=lambda x: x.at)
    return b2


def split_all(p: Project, t: float) -> dict:
    """The razor through every track at output time `t`: the clip on the main track, every sound (narration,
    unlinked clip sound) and every video over the video that the time is inside are each split in two there, so
    the pieces on either side can be moved or deleted together. Returns {clip: new id | None, sounds: [new
    ids], videos: [new ids]}."""
    out: dict = {"clip": None, "sounds": [], "videos": []}
    layout = render.compute_layout(p)
    pl, off = render.locate(layout, t)
    if pl is not None and pl.seg.kind == "clip" and off >= MIN_PIECE and pl.duration - off >= MIN_PIECE:
        out["clip"] = split_segment(p, pl, off).id
    for v in list(p.voiceovers):
        fd = _file_len(p, v.file)
        span = layer_span(v, fd)
        if span and span[0] + MIN_PIECE < t < span[1] - MIN_PIECE:
            out["sounds"].append(split_voiceover(p, v, t, fd).id)
    for b in list(p.videos):
        span = video_span(p, b)
        if span and span[0] + MIN_PIECE < t < span[1] - MIN_PIECE:
            out["videos"].append(split_video(p, b, t).id)
    return out


def ripple_layers(p: Project, a: float, b: float) -> dict:
    """Output time [a, b) was removed from the main track: take the same stretch out of every other track.
    A sound or a video over the video that plays through it loses that part (trimmed at either end, split in
    two around it, or removed when nothing but a sliver is left), a picture is shortened, and everything
    after moves up by the length removed, so all tracks stay in step. Returns {removed: [ids], trimmed:
    [ids], split: [[id, new id]]}."""
    out: dict = {"removed": [], "trimmed": [], "split": []}
    gap = b - a
    if gap <= 1e-3:
        return out

    def cut(items: list, span_of, split) -> list:
        keep = []
        for x in list(items):
            span = span_of(x)
            if span is None:                               # unreadable file: just keep it in step
                if x.at >= b:
                    x.at = round(x.at - gap, 3)
                elif x.at > a:
                    x.at = round(a, 3)
                keep.append(x)
                continue
            s0, s1 = span
            spd = x.speed or 1.0
            if s1 <= a + 1e-3:
                keep.append(x)
            elif s0 >= b - 1e-3:
                x.at = round(x.at - gap, 3)
                keep.append(x)
            else:
                left, right = a - s0, s1 - b
                if left <= MIN_PIECE and right <= MIN_PIECE:
                    out["removed"].append(x.id)
                elif left > MIN_PIECE and right > MIN_PIECE:
                    x2 = split(x, b)                       # (appended to the list by the split)
                    x.src_out = round(x.src_in + left * spd, 3)
                    x2.at = round(a, 3)
                    keep += [x, x2]
                    out["split"].append([x.id, x2.id])
                elif left > MIN_PIECE:
                    x.src_out = round(x.src_in + left * spd, 3)
                    keep.append(x)
                    out["trimmed"].append(x.id)
                else:
                    x.src_in = round(x.src_in + (b - s0) * spd, 3)
                    x.at = round(a, 3)
                    keep.append(x)
                    out["trimmed"].append(x.id)
        keep.sort(key=lambda x: x.at)
        return keep

    p.voiceovers = cut(p.voiceovers, lambda v: layer_span(v, _file_len(p, v.file)),
                       lambda v, t: split_voiceover(p, v, t, _file_len(p, v.file)))
    p.videos = cut(p.videos, lambda v: video_span(p, v), lambda v, t: split_video(p, v, t))
    imgs = []
    for m in p.images:
        s0, s1 = m.at, m.at + m.duration
        if s1 <= a:
            imgs.append(m)
        elif s0 >= b:
            m.at = round(m.at - gap, 3)
            imgs.append(m)
        else:
            left = max(0.0, a - s0) + max(0.0, s1 - b)
            if left < 0.2:
                out["removed"].append(m.id)
                continue
            m.at, m.duration = round(min(s0, a), 3), round(left, 3)
            imgs.append(m)
            out["trimmed"].append(m.id)
    p.images = imgs
    return out


def lift_segments(p: Project, ids: list[str], at: float) -> list[VideoLayer]:
    """Move clips from the main track to the track above: they leave the main track (which closes up) and
    play over the video one after another from output time `at` (a time on the timeline as it was before
    they left; it follows its frame). Their own sound is off there — the main track's carries on — until
    the layer's volume is raised. Returns the new layers."""
    layout = render.compute_layout(p)
    moving = [pl for pl in layout.placed if pl.seg.id in set(ids) and pl.seg.kind == "clip"]
    if not moving:
        raise ValueError("select one or more clips to put over the video")
    if any(pl.seg.pip is not None for pl in moving):
        raise ValueError("a clip that has a frame over it cannot go over the video itself; take its frame off first")
    gone = {pl.seg.id for pl in moving}
    if all(s.id in gone for s in p.timeline):
        raise ValueError("something has to stay on the main track for these to play over")
    order = [s.id for s in p.timeline]
    p.timeline = [s for s in p.timeline if s.id not in gone]
    new = render.compute_layout(p)
    inside = next((pl for pl in moving if pl.start - 1e-6 <= at < pl.end), None)
    t = max(0.0, time_map(layout, new)(inside.start if inside else float(at)))
    t = round(min(t, max(0.0, new.total - 0.1)), 3)
    made = []
    for pl in moving:
        s = pl.seg
        b = p.add_video(s.src, t, src_in=round(pl.src_in, 3), src_out=round(pl.src_out, 3), speed=s.speed, fit=s.fit,
                        channel=s.channel, polish=s.polish, mic=s.mic, cam=s.cam, lens=s.lens, note=s.note)
        made.append(b)
        t = round(t + pl.duration, 3)
    _reanchor_music(p, order)
    return made


def drop_video(p: Project, bid: str) -> Segment:
    """Put a video that plays over the video into the main track instead, at the time it starts (the clip
    under it is split there and what follows moves later): a cutaway with its own sound. Returns the clip."""
    b = p.video(bid)
    idx = insert_index_at(p, b.at)
    seg = p.add_clip(b.file, at=idx, in_=b.src_in, out=b.src_out, speed=b.speed, fit=b.fit, volume=b.volume or 1.0,
                     channel=b.channel, polish=b.polish, mic=b.mic, cam=b.cam, lens=b.lens, note=b.note)
    p.videos = [x for x in p.videos if x.id != bid]
    return seg


# ------------------------------------------------------------------ narration punch-in (narration mode)
def layer_span(v: Voiceover, file_duration: float | None) -> tuple[float, float] | None:
    """Where an audio layer plays on the timeline: (start, end), or None when its file's length is unknown."""
    end = v.src_out if v.src_out is not None else file_duration
    if end is None:
        return None
    return v.at, v.at + max(0.0, end - v.src_in) / (v.speed or 1.0)


def punch_in(p: Project, a: float, b: float, keep: str = "", file_duration=lambda rel: None) -> dict:
    """A narration take recorded over timeline [a, b] replaces the narration that was there: every other
    narration layer (`kind: voice`; a clip's unlinked sound is never touched) that overlaps the stretch is
    trimmed to end at `a`, to start at `b` (its file advanced to match), split in two around it
    (`split_voiceover`), or removed when nothing (or only a sliver < MIN_PIECE) is left outside it.
    `keep` is the new take's own id; `file_duration(rel)` gives a file's length for layers that play to
    the end of their file. Returns {removed: [ids], trimmed: [ids], split: [[id, new_id]], seconds}."""
    out: dict = {"removed": [], "trimmed": [], "split": [], "seconds": 0.0}
    if b - a <= 1e-3:
        return out
    for v in list(p.voiceovers):
        if v.kind != "voice" or v.id == keep:
            continue
        fd = file_duration(v.file)
        span = layer_span(v, fd)
        if span is None:
            continue
        v0, v1 = span
        if v1 <= a + 1e-3 or v0 >= b - 1e-3:
            continue                                          # no overlap
        out["seconds"] += min(v1, b) - max(v0, a)
        left, right = a - v0, v1 - b                          # what survives on either side
        spd = v.speed or 1.0
        if left <= MIN_PIECE and right <= MIN_PIECE:
            p.voiceovers = [x for x in p.voiceovers if x.id != v.id]
            out["removed"].append(v.id)
        elif left > MIN_PIECE and right > MIN_PIECE:          # the take sits inside it: two pieces around it
            v2 = split_voiceover(p, v, b, fd)
            v.src_out = round(v.src_in + left * spd, 3)
            out["split"].append([v.id, v2.id])
        elif left > MIN_PIECE:                                # it ran on into the take: it now ends where the take starts
            v.src_out = round(v.src_in + left * spd, 3)
            out["trimmed"].append(v.id)
        else:                                                 # it started inside the take: it now starts where the take ends
            v.src_in = round(v.src_in + (b - v0) * spd, 3)
            v.at = round(b, 3)
            out["trimmed"].append(v.id)
    p.voiceovers.sort(key=lambda x: x.at)
    out["seconds"] = round(out["seconds"], 3)
    return out


def drop_take(p: Project, file: str, keep: str = "") -> list[str]:
    """Redoing a narration take: every narration layer that plays `file` (the earlier take, in however many
    pieces later takes or splits left it) is removed, with the pictures of him it made: videos over the video,
    and the stretch of main track a take that ran past the end of the vlog added. Returns the removed ids."""
    if not file:
        return []
    gone = [v.id for v in p.voiceovers if v.kind == "voice" and v.file == file and v.id != keep]
    p.voiceovers = [v for v in p.voiceovers if v.id not in gone]
    p.videos = [b for b in p.videos if b.take != file]         # ... and the pictures of him recorded with it
    tail = [s.id for s in p.timeline if s.take == file]        # ... and what it added to the end of the vlog
    if tail:
        order = [s.id for s in p.timeline]
        p.timeline = [s for s in p.timeline if s.take != file]
        _reanchor_music(p, order)
    return gone + tail


def punch_videos(p: Project, a: float, b: float) -> int:
    """A narration take recorded over timeline [a, b] also replaces the camera pictures of earlier takes there
    (video layers with a `take`: Kris on screen while he said the words that are now gone): each is trimmed to
    end at `a` / start at `b`, split around the stretch, or removed. Other videos over the video are not touched.
    Returns how many were changed."""
    n = 0
    if b - a <= 1e-3:
        return n
    for x in list(p.videos):
        if not x.take:
            continue
        span = video_span(p, x)
        if span is None or span[1] <= a + 1e-3 or span[0] >= b - 1e-3:
            continue
        n += 1
        left, right = a - span[0], span[1] - b
        spd = x.speed or 1.0
        if left <= MIN_PIECE and right <= MIN_PIECE:
            p.videos = [y for y in p.videos if y.id != x.id]
        elif left > MIN_PIECE and right > MIN_PIECE:
            split_video(p, x, b)
            x.src_out = round(x.src_in + left * spd, 3)
        elif left > MIN_PIECE:
            x.src_out = round(x.src_in + left * spd, 3)
        else:
            x.src_in = round(x.src_in + (b - span[0]) * spd, 3)
            x.at = round(b, 3)
    p.videos.sort(key=lambda y: y.at)
    return n
