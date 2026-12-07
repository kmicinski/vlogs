"""`vlog` command line. Every command edits project.yaml and/or runs ffmpeg.

    vlog new [NAME] [--title T]              create ~/Vlogs/NAME (default: today)
    vlog rename PROJECT --today              forgot to make it that day: move it to today (date card, title, folder)
    vlog rename PROJECT --title "Lake day" [--date 2026-11-12] [--name NAME]
    vlog add PROJECT FILE...                 import clips (local files)
    vlog pull PROJECT [--date YYYY-MM-DD]    pull a day's videos from Immich
    vlog title PROJECT "Text" [--sub S] [--kicker K] [--image FILE] [--dur 3] [--at INDEX]
    vlog masthead PROJECT [--at INDEX]       insert the configured masthead image card
    vlog title-at PROJECT 0:32 "Text"        split the timeline at 0:32 and cut to a title card
    vlog cut PROJECT 0:12 0:15               cut out that stretch of the output timeline (closes the gap)
    vlog keep PROJECT 0:12 0:15              trim the clip(s) there so only that stretch remains
    vlog caption PROJECT SEG "Text"          lower-third over a segment (SEG = id like s3, or index)
    vlog trim PROJECT SEG --in 0:03 --out 0:14
    vlog calibrate "Anker PowerConf" photo1.jpg photo2.jpg ...   find the lens correction for a camera from photos of the printed checkerboard (vlog calibrate --pattern board.png prints it)
    vlog set PROJECT SEG key=value ...       e.g. mute=true speed=1.5 transition=fade lens=-0.12,0.02|off (speed: any number, 60 = a minute per second)
    vlog rm PROJECT SEG                      remove a segment
    vlog group PROJECT s3 s4 s5              select/move/delete these together in the GUI (vlog ungroup PROJECT s3)
    vlog unlink PROJECT s3                   the clip's sound becomes its own audio layer (vlog link PROJECT v2 puts it back)
    vlog move PROJECT SEG INDEX              reorder
    vlog music PROJECT FILE [--volume 0.18]
    vlog voiceover PROJECT FILE --at 0:12          narration layer at a timeline time (GUI can record these)
    vlog sting PROJECT song.mp3 --from s1 --to s3 [--start 0:06.5] [--loop] [--credit "Music: …"]   music over those segments
    vlog sting PROJECT song.mp3 --range 0:32 1:10    music over that stretch (the clips are split at both ends)
    vlog sting PROJECT song.mp3 --continue --from s5  pick the song up where its last cue stopped
    vlog sting PROJECT split --id m1 --at 0:45        split a cue at a timeline time (two pieces that play on)
    vlog frame PROJECT clip.mp4 --at 0:32 --layout full [--in 0:05 --out 0:20] [--speed 4] [--sound 0.3]   B-roll over the clip there (its sound carries on)
    vlog frame PROJECT clip.mp4 --at 0:32 [--pos br]   the same, in a small frame instead
    vlog image PROJECT pic.jpg --at 0:12 [--for 3] [--size full|large|half|small] [--pos tr]   picture over the video
    vlog analyze PROJECT [--force]           local AI: people in frame, motion, speech (cached per clip)
    vlog autocut PROJECT [sN...]             cut the stretches with nobody in frame and nothing said
    vlog firstpass PROJECT [--minutes 10] [--prompt "more of the cabinet"] [--engine auto|local|claude] [--dry-run] [--all] [--last]
                                             plan a first cut from the footage (talk at 1×, work as timelapses) and put it on the timeline
    vlog show PROJECT                        print the timeline
    vlog preview PROJECT [--open]            fast half-res render -> out/preview.mp4
    vlog render PROJECT [--open]             full-quality render -> out/<title>.mp4
    vlog serve [--open]                      start the GUI
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

from . import edits, media, render
from .config import Config
from .edits import title_at  # noqa: F401  (re-exported: older imports use cli.title_at)
from .project import Overlay, Project
from .timeutil import fmt_time, parse_time


def _project(cfg: Config, name: str | None) -> Project:
    if name and (Path(name).expanduser() / "project.yaml").exists():
        return Project.load(Path(name).expanduser())
    name = name or dt.date.today().isoformat()
    folder = cfg.vlogs_path / name
    if not (folder / "project.yaml").exists():
        sys.exit(f"no project at {folder} (run `vlog new {name}` first)")
    return Project.load(folder)


def _snapshot(p: Project) -> Project:
    from copy import deepcopy
    return deepcopy(p)


def _seg(p: Project, ref: str):
    """A segment by index or id — or an audio layer (v2) for `vlog set`, which shares the fields that make sense."""
    if ref.isdigit():
        return p.timeline[int(ref)]
    for v in [*p.voiceovers, *p.videos]:        # (bN: a video over the video)
        if v.id == ref:
            return v
    return p.timeline[p.index_of(ref)]


def _import(p: Project, path: Path) -> str:
    rel = media.import_file(p, path)
    media.prepare_async(p, rel)
    return rel


def new_project(cfg: Config, folder: Path, title: str | None, opening: bool = True) -> Project:
    """Create a project with the configured defaults and (optionally) the standard intro."""
    p = Project.new(folder, title=title or folder.name, date=folder.name if _is_date(folder.name) else "")   # a vlog named after its day is dated that day
    p.output.orientation = cfg.default_orientation
    p.style.font = cfg.font
    p.style.transition = cfg.default_transition
    p.style.title_bg, p.style.title_fg, p.style.title_accent = cfg.title_bg, cfg.title_fg, cfg.title_accent
    if cfg.default_music:
        p.music.file = cfg.default_music
    if opening:
        add_opening(p, cfg, title or _pretty_date(folder.name))
    return p


def masthead_rel(p: Project, cfg: Config) -> str | None:
    """Copy the configured masthead image into the project (assets/) and return its relative path."""
    import shutil
    if not cfg.masthead_image:
        return None
    src = Path(cfg.masthead_image).expanduser()
    if not src.exists():
        return None
    dst_dir = p.folder / "assets"
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / ("masthead" + src.suffix.lower())
    if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
        shutil.copy2(src, dst)
    return f"assets/{dst.name}"


INTRO_FADE_OUT = 1.0   # masthead -> black
INTRO_FADE_IN = 0.8    # black -> opening card


def move_project(p: Project, root: Path, new_name: str) -> Project:
    """Rename a project's folder (the vlog's name): everything inside (clips, cache, history) moves with
    it. Raises FileExistsError / ValueError."""
    new_name = new_name.strip()
    if not new_name or new_name in (".", "..") or "/" in new_name or "\\" in new_name or new_name.startswith("."):
        raise ValueError(f"not a valid vlog name: {new_name!r}")
    target = root / new_name
    if target.resolve() == p.folder.resolve():
        return p
    if target.exists():
        raise FileExistsError(f"a vlog named {new_name} already exists")
    p.save()
    import shutil
    shutil.move(str(p.folder), str(target))
    return Project.load(target)


def add_opening(p: Project, cfg: Config, title: str, at: int | None = None) -> None:
    """The standard intro: masthead image card -> fade to black (hold) -> opening date card.
    Without a masthead configured this is just the opening card."""
    idx = len(p.timeline) if at is None else at
    rel = masthead_rel(p, cfg)
    first = None
    if rel:
        first = p.add_title("", "", float(cfg.intro_masthead_seconds or 2.5), at=idx, image=rel)
        idx += 1
        hold = max(0.0, float(cfg.intro_black_hold))
        # the black card overlaps both fades (xfade eats into it), so pad it to leave `hold` seconds of pure black
        p.add_title("", "", round(hold + INTRO_FADE_OUT + INTRO_FADE_IN, 2), at=idx, bg="#000000", transition="fade",
                    transition_duration=INTRO_FADE_OUT, note="fade to black")
        idx += 1
    card = p.add_title(title, cfg.default_title_subtitle, float(cfg.intro_title_seconds or 2.0), at=idx,
                       kicker=cfg.default_title_kicker)
    if rel:
        card.transition, card.transition_duration = "fade", INTRO_FADE_IN
    sting = sting_rel(p, cfg)
    if sting:
        p.add_sting(sting, (first or card).id, card.id, start=float(cfg.intro_sting_start or 0),
                    volume=float(cfg.intro_sting_volume or 0.7), note="intro")


def sting_rel(p: Project, cfg: Config) -> str | None:
    """Copy the configured intro sting into the project (audio/) and return its relative path."""
    import shutil
    if not cfg.intro_sting:
        return None
    src = Path(cfg.intro_sting).expanduser()
    if not src.exists():
        return None
    p.ensure_dirs()
    dst = p.audio_dir / ("sting" + src.suffix.lower())
    if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
        shutil.copy2(src, dst)
    return f"audio/{dst.name}"


def cmd_new(cfg, a):
    name = a.name or dt.date.today().isoformat()
    folder = cfg.vlogs_path / name
    if (folder / "project.yaml").exists():
        sys.exit(f"project already exists: {folder}")
    p = new_project(cfg, folder, a.title, a.opening)
    p.save()
    print(f"created {p.path}")


def _pretty_date(name: str) -> str:
    return edits.pretty_date(name)


def _is_date(name: str) -> bool:
    try:
        dt.date.fromisoformat(name)
        return True
    except ValueError:
        return False


def cmd_rename(cfg, a):
    """Retitle a vlog and/or move it to another day (--today when it was made on the wrong date)."""
    p = _project(cfg, a.project)
    date = dt.date.today().isoformat() if a.today else a.date
    name = a.name
    if date:
        try:
            dt.date.fromisoformat(date)
        except ValueError:
            sys.exit(f"date must be YYYY-MM-DD, not {date!r}")
        if name is None and _is_date(p.name):     # a vlog named after its day keeps that convention
            name = date
        edits.redate(p, date, name)
    if a.title is not None:
        edits.retitle(p, a.title)
    p.save()
    if name and name != p.name:
        try:
            p = move_project(p, cfg.vlogs_path, name)
        except (FileExistsError, ValueError) as e:
            sys.exit(str(e))
    print(f"{p.name}: {p.title!r} dated {p.date}")


def cmd_add(cfg, a):
    p = _project(cfg, a.project)
    for f in a.files:
        rel = _import(p, Path(f))
        p.add_clip(rel)
        print(f"added {rel}")
    p.save()


def cmd_pull(cfg, a):
    from .immich import Immich
    p = _project(cfg, a.project)
    im = Immich(cfg.immich_url, cfg.immich_api_key)
    day = dt.date.fromisoformat(a.date) if a.date else (dt.date.fromisoformat(p.date) if p.date else dt.date.today())
    vids = im.videos_on(day)
    print(f"{len(vids)} videos on {day}")
    have = {s.src for s in p.timeline}
    for v in vids:
        path = im.download(v["id"], p.clips_dir, v["filename"])
        rel = f"clips/{path.name}"
        media.prepare_async(p, rel)
        if rel not in have and a.add:
            p.add_clip(rel)
        print(f"  {v['taken_at']}  {rel}")
    p.save()


def cmd_title(cfg, a):
    p = _project(cfg, a.project)
    image = None
    if a.image:
        import shutil
        src = Path(a.image).expanduser().resolve()
        if not src.exists():
            sys.exit(f"no such image: {src}")
        (p.folder / "assets").mkdir(parents=True, exist_ok=True)
        dst = p.folder / "assets" / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
        image = f"assets/{dst.name}"
    p.add_title(a.text, a.sub or "", a.dur, at=a.at, kicker=a.kicker or "", image=image)
    p.save()
    print("ok")


def cmd_masthead(cfg, a):
    p = _project(cfg, a.project)
    rel = masthead_rel(p, cfg)
    if not rel:
        sys.exit("no masthead image configured (vlog config masthead_image=/path/to/image.png)")
    p.add_title("", "", a.dur, at=a.at, image=rel)
    p.save()
    print("ok")


def cmd_title_at(cfg, a):
    p = _project(cfg, a.project)
    title_at(p, parse_time(a.time), a.text, a.sub or "", a.dur)
    p.save()
    cmd_show(cfg, a)


def cmd_cut(cfg, a):
    p = _project(cfg, a.project)
    removed = edits.cut_range(p, parse_time(a.start), parse_time(a.end), linked=not a.one_track)
    if removed <= 0:
        sys.exit("nothing to cut there")
    p.save()
    print(f"cut out {fmt_time(removed)}" + ("" if a.one_track else " of every track"))
    cmd_show(cfg, a)


def cmd_over(cfg, a):
    """Clips over the video (track V2): timeline clips are lifted off the main track, a file is added there;
    --down puts a V2 video into the main track."""
    p = _project(cfg, a.project)
    before = _snapshot(p)
    try:
        if a.down:
            for bid in a.what:
                seg = edits.drop_video(p, bid)
                print(f"{bid} -> {seg.id} in the main track")
        elif all(any(s.id == w for s in p.timeline) for w in a.what):
            made = edits.lift_segments(p, a.what, parse_time(a.at or 0))
            print("over the video: " + ", ".join(f"{b.id} at {fmt_time(b.at)}" for b in made))
        else:
            t = parse_time(a.at or 0)
            for w in a.what:
                src = _import(p, Path(w))
                b = p.add_video(src, t, src_in=parse_time(a.in_ or 0), src_out=parse_time(a.out) if a.out else None,
                                speed=a.speed or 1.0, volume=max(0.0, a.sound or 0.0))
                span = edits.video_span(p, b)
                print(f"{b.id}: {src} over the video from {fmt_time(b.at)}" + (f" to {fmt_time(span[1])}" if span else ""))
                t = span[1] if span else t
    except (ValueError, KeyError) as e:
        sys.exit(str(e))
    edits.follow_content(before, p)         # what is over the main track stays on its frames
    p.save()


def cmd_blip(cfg, a):
    """List the sync blips heard in files (a camera's recording): the code of the take each one starts, and when."""
    from . import blip
    for f in a.files:
        path = Path(f).expanduser()
        if not path.exists():
            sys.exit(f"not found: {f}")
        hits = blip.decode(path)
        print(f"{path.name}: " + (", ".join(f"{blip.code_str(b['code'])} at {fmt_time(b['at'])}" for b in hits) if hits else "no sync blip heard"))


def cmd_pair(cfg, a):
    """A camera that recorded on its own: find the takes made in the app that its file also recorded (by sound)
    and use its picture for them."""
    from . import pairing
    p = _project(cfg, a.project)
    src = a.file if p.resolve(a.file).exists() and not Path(a.file).is_absolute() else _import(p, Path(a.file))
    ms = pairing.find(p, src)
    if not ms:
        sys.exit(f"{src} has no sound in common with a take recorded here")
    for m in ms:
        drift = f", clock {((m.rate - 1) * 1e6):+.0f} ppm" if m.rate != 1 else ""
        how = "its sync blip" if m.how == "blip" else f"likeness {m.score:.2f}"
        print(f"  {m.ref}: starts {fmt_time(m.lag)} into {Path(src).name} ({fmt_time(m.common)} in common, {how}{drift}) -> {m.clips} clip(s), {m.layers} over the video")
    if a.dry_run:
        return
    before = _snapshot(p)
    pairing.apply(p, src, ms)
    edits.follow_content(before, p)
    p.save()
    print(f"paired: the picture now comes from {src}; the sound is still the take's own")


def cmd_split(cfg, a):
    p = _project(cfg, a.project)
    did = edits.split_all(p, parse_time(a.time))
    n = (1 if did["clip"] else 0) + len(did["sounds"]) + len(did["videos"])
    if not n:
        sys.exit("nothing to split there")
    p.save()
    print(f"split {n} track{'s' if n != 1 else ''} at {a.time}: " + ", ".join(x for x in [did['clip'], *did['sounds'], *did['videos']] if x))


def cmd_keep(cfg, a):
    p = _project(cfg, a.project)
    removed, _ = edits.keep_range(p, parse_time(a.start), parse_time(a.end))
    if removed <= 0:
        sys.exit("nothing to trim there (the range must be inside a clip)")
    p.save()
    print(f"trimmed {fmt_time(removed)}")
    cmd_show(cfg, a)


def cmd_caption(cfg, a):
    p = _project(cfg, a.project)
    s = _seg(p, a.seg)
    if a.at is None and a.dur is None:
        s.caption = a.text
    else:
        s.overlays.append(Overlay(text=a.text, at=parse_time(a.at or 0), duration=a.dur, position=a.position))
    p.save()
    print("ok")


def cmd_trim(cfg, a):
    p = _project(cfg, a.project)
    before = _snapshot(p)
    s = _seg(p, a.seg)
    if a.in_ is not None:
        edits.set_in(s, parse_time(a.in_))
    if a.out is not None:
        s.out = None if a.out in ("end", "none") else parse_time(a.out)
    edits.follow_content(before, p)
    p.save()
    print("ok")


def cmd_set(cfg, a):
    p = _project(cfg, a.project)
    if a.seg in ("audio", "output", "style"):        # project-wide settings: audio polish=on denoise=10 · output hdr=true codec=hevc · style transition=fade
        sect = getattr(p, a.seg)
        for kv in a.pairs:
            k, _, v = kv.partition("=")
            if not hasattr(sect, k):
                sys.exit(f"unknown {a.seg} setting {k}")
            cur = getattr(sect, k)
            setattr(sect, k, v.lower() in ("1", "true", "yes", "on") if isinstance(cur, bool) else (type(cur)(v) if cur is not None else v))
        p.save()
        print("ok")
        return
    s = _seg(p, a.seg)
    is_layer = hasattr(s, "src_in")        # an audio layer (narration / unlinked sound) rather than a segment
    for kv in a.pairs:
        k, _, v = kv.partition("=")
        k = ({"in": "src_in", "out": "src_out"} if is_layer else {"in": "in_", "title": "text"}).get(k, k)
        if not hasattr(s, k):
            sys.exit(f"unknown field {k}")
        if k == "polish":
            from .project import polish_value
            from . import media
            if polish_value(v) == "on" and media.good_mic(getattr(s, "mic", ""), cfg.good_mics) and not a.force:
                sys.exit(f"{s.id} was recorded with {s.mic}, a good mic, and is kept as recorded. Add --force to clean it up anyway.")
            setattr(s, k, polish_value(v))
            continue
        cur = getattr(s, k)
        if isinstance(cur, bool):
            v = v.lower() in ("1", "true", "yes", "on")
        elif k in ("in_", "out", "src_in", "src_out", "at", "duration", "transition_duration"):
            v = None if v in ("none", "end", "") else parse_time(v)
        elif k == "image":
            v = None if v in ("none", "") else v
        elif k == "channel":
            from .project import CHANNELS
            if v not in CHANNELS:
                sys.exit(f"channel must be one of {', '.join(CHANNELS)}")
        elif k == "lens":           # lens=-0.12,0.02 (this clip's own correction) | off | auto (the camera's configured one)
            from .project import lens_value
            try:
                v = lens_value(v)
            except ValueError as e:
                sys.exit(str(e))
        elif isinstance(cur, float):
            v = float(v)
        setattr(s, k, v)
    p.save()
    print("ok")


def cmd_pip(cfg, a):
    """Picture in picture: a second clip in a box over a clip (the camera over a screen recording)."""
    from .probe import probe
    from .project import Pip, box4
    p = _project(cfg, a.project)
    s = _seg(p, a.seg)
    if s.kind != "clip":
        sys.exit("insets go on clips")
    if a.rm:
        s.pip = None
        s.box = None
    else:
        if a.file:
            s.pip = Pip(src=_import(p, Path(a.file)), offset=parse_time(a.offset) if a.offset else 0.0)
        if s.pip is None:
            sys.exit(f"{s.id} has no inset: give it a clip file")
        if a.offset and not a.file:
            s.pip.offset = parse_time(a.offset)
        if a.speed:
            s.pip.speed = max(0.01, float(a.speed))
        if a.sound is not None:
            s.pip.volume = max(0.0, float(a.sound))
        if a.in_ is not None:          # where in its file the inset is at the clip's in point
            s.pip.offset = round(parse_time(a.in_) - s.pip.speed * s.in_, 3) + 0.0
        if a.swap:
            edits.swap_pip(s)
        if a.shape:
            s.pip.shape = a.shape
        if a.box:
            s.pip.box = box4([float(x) if x not in ("", "none") else None for x in a.box.split(",")]) or s.pip.box
        if a.layout or a.pos:
            layout = render.compute_layout(p)
            try:
                pi = probe(p.resolve(s.pip.src), p.cache_dir)
                aspect = pi.height / pi.width if pi.width and pi.height else 9 / 16
            except Exception:
                aspect = 9 / 16
            name = a.layout or ("corner" if s.pip.box[3] is None and not s.pip.hidden else "corner")
            edits.pip_layout(s, name, (layout.width, layout.height), aspect, a.pos)
    p.save()
    print("ok")


def cmd_rm(cfg, a):
    p = _project(cfg, a.project)
    before = _snapshot(p)
    s = _seg(p, a.seg)
    p.remove(s.id)
    edits.follow_content(before, p)
    p.save()
    print("ok")


def cmd_group(cfg, a):
    p = _project(cfg, a.project)
    ids = [_seg(p, x).id for x in a.segs]
    try:
        if a.cmd == "merge":        # vlog merge PROJ s3 s4: the pieces become one clip again
            s = edits.merge_segments(p, ids)
            p.save()
            print(f"merged into {s.id} ({fmt_time(s.in_)} - {fmt_time(s.out)})")
            return
        tag = edits.ungroup(p, ids) if a.cmd == "ungroup" else edits.group(p, ids)
    except ValueError as e:
        sys.exit(str(e))
    p.save()
    print("ok" if a.cmd == "ungroup" else f"grouped as {tag}")


def cmd_link(cfg, a):
    p = _project(cfg, a.project)
    if a.cmd == "unlink":
        s = _seg(p, a.item)
        try:
            v = edits.detach_audio(p, s.id)
        except ValueError as e:
            sys.exit(str(e))
        p.save()
        print(f"{v.id}: the sound of {s.id} now plays on its own at {fmt_time(v.at)} (vlog link {p.name} {v.id} puts it back)")
    else:
        try:
            s = edits.relink_audio(p, a.item)
        except (ValueError, KeyError) as e:
            sys.exit(str(e))
        if s is None:
            sys.exit(f"the clip {a.item} came from is gone; the layer stays as it is")
        p.save()
        print(f"{s.id} plays its own sound again")


def cmd_move(cfg, a):
    p = _project(cfg, a.project)
    before = _snapshot(p)
    s = _seg(p, a.seg)
    p.move(s.id, a.index)
    edits.follow_content(before, p)
    p.save()
    print("ok")


def cmd_music(cfg, a):
    p = _project(cfg, a.project)
    if a.file in ("none", "off"):
        p.music.file = ""
    else:
        p.music.file = str(Path(a.file).expanduser().resolve())
        if a.volume is not None:
            p.music.volume = a.volume
    p.save()
    print("ok")


def cmd_voiceover(cfg, a):
    import shutil
    p = _project(cfg, a.project)
    if a.file in ("rm", "remove") and (a.id or a.at):
        p.voiceovers = [v for v in p.voiceovers if v.id != (a.id or a.at)]
    elif a.file == "split":      # vlog voiceover PROJ split --id v2 --at 0:45
        if not a.id or not a.at:
            sys.exit("vlog voiceover PROJ split --id v2 --at 0:45")
        v = p.voiceover(a.id)
        try:
            v2 = edits.split_voiceover(p, v, parse_time(a.at), _file_duration(p, v.file))
        except ValueError as e:
            sys.exit(str(e))
        p.save()
        print(f"split {v.id} → {v.id} + {v2.id}")
        return
    else:
        src = Path(a.file).expanduser().resolve()
        p.ensure_dirs()
        dst = p.audio_dir / src.name
        if not dst.exists():
            shutil.copy2(src, dst)
        media.measure_loudness(dst, p.cache_dir)
        vo = p.add_voiceover(f"audio/{dst.name}", parse_time(a.at or 0))
        if a.volume is not None:
            vo.volume = a.volume
    p.save()
    print("ok")


def _file_duration(p: Project, rel: str) -> float | None:
    from .probe import probe
    try:
        return probe(p.resolve(rel), p.cache_dir).duration
    except Exception:
        return None


def cmd_sting(cfg, a):
    import shutil
    p = _project(cfg, a.project)
    if a.file in ("rm", "remove"):
        if not a.id:
            sys.exit("vlog sting PROJ rm --id m1")
        p.stings = [m for m in p.stings if m.id != a.id]
    elif a.file == "split":
        if not a.id or not a.at:
            sys.exit("vlog sting PROJ split --id m1 --at 0:45")
        m = p.sting(a.id)
        try:
            m2 = edits.split_sting(p, m, parse_time(a.at), _file_duration(p, m.file))
        except ValueError as e:
            sys.exit(str(e))
        print(f"split {m.id} → {m.id} + {m2.id}")
    else:
        if a.file == "intro":
            rel = sting_rel(p, cfg)
            if not rel:
                sys.exit("no intro sting configured (vlog config intro_sting=/path/to/song.mp3)")
        elif not Path(a.file).expanduser().is_absolute() and p.resolve(a.file).exists():
            rel = a.file                                  # a song already in the project (audio/…)
        else:
            src = Path(a.file).expanduser().resolve()
            if not src.exists():
                sys.exit(f"no such file: {src}")
            p.ensure_dirs()
            dst = p.audio_dir / src.name
            if not dst.exists():
                shutil.copy2(src, dst)
            rel = f"audio/{dst.name}"
        if not p.timeline:
            sys.exit("timeline is empty")
        if a.range:
            t0, t1 = sorted(parse_time(x) for x in a.range)
            ia = edits.insert_index_at(p, t0)
            ib = edits.insert_index_at(p, t1)
            if ib <= ia:
                ib = ia + 1
            frm, to = p.timeline[ia], p.timeline[min(ib, len(p.timeline)) - 1]
        elif a.whole:
            frm, to = p.timeline[0], p.timeline[-1]
        else:
            frm = _seg(p, a.from_seg) if a.from_seg else p.timeline[0]
            to = _seg(p, a.to_seg) if a.to_seg else frm
        kw = {}
        if a.start is not None:
            kw["start"] = parse_time(a.start)
        if a.volume is not None:
            kw["volume"] = a.volume
        if a.no_duck:
            kw["duck"] = False
        if a.loop:
            kw["loop"] = True
        if a.credit:
            kw["credit"] = a.credit
        if a.credit_pos:
            kw["credit_pos"] = a.credit_pos
        if getattr(a, "cont", False) and "start" not in kw:
            prev = edits.last_cue_with(p, rel, frm.id)
            if prev is None:
                sys.exit(f"no earlier music cue uses {rel}")
            m = edits.continue_sting(p, prev, frm.id, to.id, _file_duration(p, rel))
            for k, v in kw.items():
                setattr(m, k, v)
        else:
            m = p.add_sting(rel, frm.id, to.id, **kw)
        print(f"{m.id}: {rel} over {m.from_id}..{m.to_id}")
    p.save()
    print("ok")


def cmd_frame(cfg, a):
    """A video in a frame (picture in picture) over the clip at a timeline time, for the length of
    its in→out part at the given speed."""
    from .probe import probe
    p = _project(cfg, a.project)
    src = _import(p, Path(a.file))
    try:
        pi = probe(p.resolve(src), p.cache_dir)
        aspect = pi.height / pi.width if pi.width and pi.height else 9 / 16
    except Exception:
        aspect = 9 / 16
    if (a.layout or "corner") == "full":       # B-roll over the whole picture is a video on the track above (V2)
        b = p.add_video(src, parse_time(a.at or 0), src_in=parse_time(a.in_ or 0), src_out=parse_time(a.out) if a.out else None,
                        speed=a.speed or 1.0, volume=max(0.0, float(a.sound or 0.0)))
        p.save()
        print(f"{b.id}: {src} over the video from {fmt_time(b.at)}" + (f" at x{a.speed:g}" if a.speed and a.speed != 1 else ""))
        return
    try:
        seg = edits.insert_pip(p, parse_time(a.at or 0), src, parse_time(a.in_ or 0), parse_time(a.out) if a.out else None,
                               a.speed or 1.0, a.layout or "corner", a.pos, aspect)
    except ValueError as e:
        sys.exit(str(e))
    if a.sound is not None and seg.pip:
        seg.pip.volume = max(0.0, float(a.sound))
    p.save()
    print(f"{seg.id}: {src} {'over' if (a.layout or 'corner') == 'full' else 'in a frame over'} {seg.src}" + (f" at x{a.speed:g}" if a.speed and a.speed != 1 else ""))


SIZES = {"full": None, "large": 0.8, "half": 0.5, "small": 0.32}
POSITIONS = {"tl": (0, 0), "t": (1, 0), "tr": (2, 0), "l": (0, 1), "c": (1, 1), "center": (1, 1), "r": (2, 1),
             "bl": (0, 2), "b": (1, 2), "br": (2, 2)}


def image_box(size, pos: str, frame_w: int, frame_h: int, img_w: int, img_h: int, margin: float = 0.05):
    """(x, y, w) for a picture of the given size (fraction of the frame width) at one of 9 anchors."""
    if size is None:
        return None
    w = float(size)
    hf = w * frame_w / frame_h * (img_h / max(1, img_w))      # its height as a fraction of the frame height
    col, row = POSITIONS.get(pos, (1, 1))
    x = [margin + w / 2, 0.5, 1 - margin - w / 2][col]
    y = [margin + hf / 2, 0.5, 1 - margin - hf / 2][row]
    return (round(x, 4), round(y, 4), round(w, 4))


def cmd_image(cfg, a):
    import shutil
    from PIL import Image
    p = _project(cfg, a.project)
    if a.file in ("rm", "remove"):
        if not a.id:
            sys.exit("vlog image PROJ rm --id i1")
        p.images = [m for m in p.images if m.id != a.id]
        p.save()
        print("ok")
        return
    src = Path(a.file).expanduser().resolve()
    if not src.exists():
        sys.exit(f"no such file: {src}")
    (p.folder / "assets").mkdir(parents=True, exist_ok=True)
    dst = p.folder / "assets" / src.name
    if not dst.exists():
        shutil.copy2(src, dst)
    size = SIZES[a.size] if a.size in SIZES else float(a.size)
    layout = render.compute_layout(p)
    from .titles import image_size
    box = image_box(size, a.pos, layout.width, layout.height, *image_size(dst))
    m = p.add_image(f"assets/{dst.name}", parse_time(a.at or 0), a.dur, box=box)
    p.save()
    print(f"added {m.id}")


def cmd_undo(cfg, a, redo=False):
    from .server import HISTORY
    p = _project(cfg, a.project)
    ok = HISTORY.redo(p) if redo else HISTORY.undo(p)
    print("ok" if ok else "nothing to " + ("redo" if redo else "undo"))


def cmd_analyze(cfg, a):
    """Run the local AI over every clip on the timeline (people, motion, words) and say what it found."""
    from . import ai
    p = _project(cfg, a.project)
    av = ai.available(cfg)
    if not av["ok"]:
        raise SystemExit(f"AI unavailable: {av['why']}")
    srcs = sorted({s.src for s in p.timeline if s.kind == "clip"})
    for i, rel in enumerate(srcs):
        t0 = __import__("time").time()
        res = ai.analyze(p.folder, rel, cfg=cfg, force=a.force)
        sm = ai.summary(res, cfg.ai_min_gap)
        print(f"[{i + 1}/{len(srcs)}] {rel}  {fmt_time(sm['duration'])}  people {sm['people']:.0%}  speech {sm['speech']:.0%}"
              f"  empty {fmt_time(sm['empty_total'])}  {len(ai.scenes(res))} scene(s)  ({__import__('time').time() - t0:.1f}s)")


def cmd_autocut(cfg, a):
    """Cut the stretches with nobody in frame and nothing said out of the clips on the timeline."""
    from . import ai
    from .server import HISTORY
    p = _project(cfg, a.project)
    before = p.path.read_text()
    ids = [s.id for s in p.timeline if s.kind == "clip" and (not a.ids or s.id in a.ids)]
    cfg.ai_autocut = True
    reports = ai.autocut_new(p, ids, cfg)
    for r in reports:
        ai.log_event(p, r)
        print(f"{r['seg']} {r['src']}: cut {fmt_time(r['removed'])}" + (" (nobody in it: removed)" if r["gone"] else f" -> {', '.join(r['pieces'])}"))
    waiting = [i for i in ai.pending(p) if i in ids]
    if waiting:
        print(f"{len(waiting)} clip(s) not analyzed yet (vlog analyze): they are cut when they are")
    p.save()
    if reports:
        HISTORY.push(p, before)
    print(f"cut {fmt_time(sum(r['removed'] for r in reports))} in all" if reports else "nothing to cut")


def cmd_firstpass(cfg, a):
    """The first-pass edit (planner.py): the clips on the timeline (plus those the last plan used; every clip in
    clips/ when the timeline has none, or with --all) are analyzed, planned to about --minutes, printed, and put
    on the timeline after the intro cards as one undo step (unless --dry-run)."""
    from . import planner
    from .server import HISTORY
    p = _project(cfg, a.project)
    t0 = __import__("time").time()
    if a.last:
        plan = planner.load_plan(p.folder)
        if not plan:
            sys.exit("this vlog has no plan yet (run vlog firstpass without --last)")
    else:
        srcs = planner.project_sources(p, every=a.all)
        if not srcs:
            sys.exit("no clips in this vlog yet")
        plan = planner.make_plan(p.folder, srcs, a.minutes * 60, prompt=a.prompt or "", engine=a.engine, cfg=cfg,
                                 progress=lambda s: print(f"  … {s}", flush=True), model=a.model)
    print(planner.plan_text(plan))
    print(f"({plan.engine} plan in {__import__('time').time() - t0:.1f}s)")
    if a.dry_run:
        print("dry run: the timeline is unchanged (the plan is in cache/plan.json)")
        return
    p = Project.load(p.folder)            # the analysis may have taken a while: start from what is on disk now
    before = p.path.read_text()
    ids = planner.apply_plan(p, plan)
    p.save()
    HISTORY.push(p, before)
    print(f"put {len(ids)} pieces on the timeline (vlog undo {p.name} takes it back)")


def cmd_show(cfg, a):
    p = _project(cfg, a.project)
    layout = render.compute_layout(p)
    print(f"{p.title}  [{layout.width}x{layout.height} @ {layout.fps}fps]  total {fmt_time(layout.total)}"
          f"  voices {'polished (denoise ' + format(p.audio.denoise, 'g') + ')' if p.audio.polish else 'as recorded'}")
    for pl in layout.placed:
        s = pl.seg
        tr = "" if pl.transition == "cut" else f" ({pl.transition} {pl.transition_duration}s)"
        if s.kind == "title":
            desc = ("IMAGE  " if s.image and not s.text else "TITLE  ") + (f"{s.text!r}" if s.text else "") + (f" / {s.subtitle!r}" if s.subtitle else "")
            if s.kicker:
                desc += f"  kicker={s.kicker!r}"
            if s.image:
                desc += f"  image={s.image}"
            if s.bg == "#000000" and not s.text and not s.image:
                desc = "BLACK  "
        else:
            desc = f"CLIP   {s.src}  [{fmt_time(pl.src_in)} - {fmt_time(pl.src_out)}]"
            if s.speed != 1:
                desc += f" x{s.speed}"
            if s.mute:
                desc += " muted"
            ch = media.effective_channel(p.resolve(s.src), p.cache_dir, s.channel, compute=False)
            if s.channel != "auto" or ch != "stereo":
                desc += f"  audio={s.channel}" + (f"→{ch} to both ears" if ch in ("left", "right") else "→mono" if ch == "mix" else "")
            if s.polish != "auto":
                desc += f"  voice={'polished' if s.polish == 'on' else 'as recorded'}"
            if getattr(s, "mic", ""):
                desc += f"  mic={s.mic}"
            if s.mute and any(v.kind == "clip" and v.from_seg == s.id for v in p.voiceovers):
                desc += "  (sound unlinked)"
            if s.cam:
                desc += f"  cam={s.cam!r}"
            lk = render.lens_params(s.lens, s.cam, cfg.lenses)
            if s.lens == "off":
                desc += "  lens=off"
            elif lk:
                desc += f"  lens={lk[0]:+.3f},{lk[1]:+.3f}" + (" (this clip)" if isinstance(s.lens, tuple) else " (camera)")
            if s.caption:
                desc += f"  caption={s.caption!r}"
            for ov in s.overlays:
                desc += f"  overlay@{fmt_time(ov.at)}={ov.text!r}"
            mk = [pl.start + (x - pl.src_in) / (s.speed or 1.0) for x in s.markers if pl.src_in - 1e-3 <= x <= pl.src_out + 1e-3]
            if mk:
                desc += "  markers@" + ",".join(fmt_time(t) for t in mk)
            if s.box:
                desc += f"  box x={s.box[0]:.2f} y={s.box[1]:.2f} w={s.box[2]:.2f}" + (f" h={s.box[3]:.2f}" if s.box[3] is not None else "")
            if s.pip:
                b = s.pip.box
                desc += f"  pip={s.pip.src}" + (" (hidden)" if s.pip.hidden else f" box x={b[0]:.2f} y={b[1]:.2f} w={b[2]:.2f}" + (f" h={b[3]:.2f}" if b[3] is not None else "") + (f" {s.pip.shape}" if s.pip.shape != "round" else ""))
                if s.pip.offset:
                    desc += f" offset={s.pip.offset:+.3f}"
                if s.pip.speed != 1:
                    desc += f" x{s.pip.speed:g}"
                if s.pip.volume:
                    desc += f" sound={s.pip.volume:g}"
        if s.group:
            desc += f"  group={s.group}"
        print(f"  {s.id:>4}  {fmt_time(pl.start):>7} - {fmt_time(pl.end):<7} {desc}{tr}")
    for v in p.voiceovers:
        if v.kind == "clip":
            spd = f" x{v.speed:g}" if v.speed != 1 else ""
            print(f"  {v.id:>4}  {fmt_time(v.at):>7}          SOUND  {v.file} [{fmt_time(v.src_in)} - {fmt_time(v.src_out) if v.src_out is not None else 'end'}]{spd} vol={v.volume}  (unlinked from {v.from_seg})")
            continue
        part = f" [{fmt_time(v.src_in)} - {fmt_time(v.src_out) if v.src_out is not None else 'end'}]" if v.src_in or v.src_out is not None else ""
        ch = media.effective_channel(p.resolve(v.file), p.cache_dir, v.channel, compute=False) if p.resolve(v.file).exists() else "stereo"
        aud = f"  audio={v.channel}" + (f"→{ch} to both ears" if ch in ("left", "right") else "→mono" if ch == "mix" else "") if v.channel != "auto" or ch != "stereo" else ""
        print(f"  {v.id:>4}  {fmt_time(v.at):>7}          VOICE  {v.file}{part} vol={v.volume}{'' if v.duck_clips else ' no-duck'}{'' if v.polish == 'auto' else '  voice=' + ('polished' if v.polish == 'on' else 'as recorded')}{aud}")
    for b in p.videos:
        span = edits.video_span(p, b)
        spd = f" x{b.speed:g}" if b.speed != 1 else ""
        print(f"  {b.id:>4}  {fmt_time(b.at):>7} - {fmt_time(span[1]) if span else '?':<7} OVER   {b.file} [{fmt_time(b.src_in)} - {fmt_time(b.src_out) if b.src_out is not None else 'end'}]{spd}" + (f" sound={b.volume:g}" if b.volume else "") + (f" dissolve={b.fade:g}" if b.fade else ""))
    for m in p.images:
        where = "full screen" if not m.box else f"box x={m.box[0]:.2f} y={m.box[1]:.2f} w={m.box[2]:.2f}"
        print(f"  {m.id:>4}  {fmt_time(m.at):>7} - {fmt_time(m.at + m.duration):<7} IMAGE  {m.file}  {where}")
    for m in p.stings:
        span = render.sting_span(layout, m)
        when = f"{fmt_time(span[0]):>7} - {fmt_time(span[1]):<7}" if span else "   (segments gone)   "
        print(f"  {m.id:>4}  {when} MUSIC  {m.file} @{fmt_time(m.start)} over {m.from_id}..{m.to_id} vol={m.volume}{'' if m.duck else ' no-duck'}{' loop' if m.loop else ''}{' credit=' + repr(m.credit.splitlines()[0]) if m.credit else ''}")
    if p.music.file:
        print(f"  music: {p.music.file} vol={p.music.volume} duck={p.music.duck}")


def _progress(frac, secs):
    bar = "#" * int(frac * 30)
    print(f"\r  [{bar:<30}] {frac * 100:5.1f}%  {fmt_time(secs)}", end="", flush=True)


def cmd_render(cfg, a, mode):
    p = _project(cfg, a.project)
    if getattr(a, "hdr", False):        # this run in HDR (the setting itself: vlog set PROJ output hdr=true)
        p.output.hdr = True
    plan = render.build_plan(p, mode=mode)
    if a.dry_run:
        print(render.cmd_string(plan))
        return
    print(f"{mode}: {plan.layout.width}x{plan.layout.height}, {fmt_time(plan.layout.total)} -> {plan.output}")
    plan = render.render(p, mode=mode, progress=_progress, workers=a.workers if a.workers is not None else cfg.render_workers)
    print()
    for w in plan.warnings:
        print("warning:", w)
    print(f"wrote {plan.output}")
    if a.open:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(plan.output)])


def cmd_serve(cfg, a):
    from .server import serve
    serve(cfg, port=a.port or cfg.port, open_browser=a.open, host=a.host)


def cmd_calibrate(cfg, a):
    """Lens correction for a camera from photos/frames of the printed checkerboard (see calib.py)."""
    from . import calib
    if a.pattern:
        Path(a.pattern).write_bytes(calib.pattern_png(paper=a.paper))
        print(f"wrote {a.pattern}: print it landscape at 100 % and tape it to something flat")
        if not a.images:
            return
    if not a.cam or not a.images:
        sys.exit("usage: vlog calibrate CAMERA_LABEL image.jpg ...   (frames or photos of the checkerboard, held in different parts of the picture)")
    boards = []
    for im in a.images:
        b = calib.find_board(Path(im).read_bytes())
        print(f"  {im}: {'board found' if b else 'no complete board'}" + (f", {sum(b.coverage())}/9 areas" if b else ""))
        if b:
            boards.append(b)
    if len(boards) < 3:
        sys.exit("need the board in at least three images")
    f = calib.fit(boards)
    d = f.to_dict()
    print(f"k1={d['k1']:+.4f} k2={d['k2']:+.4f}: lines were {d['rms_before']:.2f} px off straight, now {d['rms_after']:.2f} px ({d['improvement']*100:.0f}% straighter, {d['boards']} boards)")
    if not all(d["coverage"]):
        print("  note: " + calib.coverage_hint(d["coverage"]) + " — the edges decide the fit")
    if a.dry_run:
        return
    e = calib.save_lens(cfg, a.cam, f.k1, f.k2)
    print(f"saved for cameras matching {e['match']!r} (vlog config shows it; the export and the player apply it to their takes)")


def cmd_config(cfg, a):
    if a.pairs:
        for kv in a.pairs:
            k, _, v = kv.partition("=")
            if not hasattr(cfg, k):
                sys.exit(f"unknown setting {k}")
            if k == "lenses":       # lenses='[{match: Anker, k1: -0.12, k2: 0.02}]' (YAML/JSON)
                import yaml
                from .config import clean_lenses
                setattr(cfg, k, clean_lenses(yaml.safe_load(v) or []))
            else:
                setattr(cfg, k, type(getattr(cfg, k))(v))
        cfg.save()
    for k, v in cfg.public().items():
        print(f"{k}: {v}")


def cmd_import_mac(cfg, a):
    """Merge what scripts/mac-push-settings.sh sent from the Mac: settings, masthead, intro song, songs."""
    from . import library
    stage = Path(a.dir).expanduser() if a.dir else cfg.vlogs_path / ".from-mac"
    try:
        rep = library.import_mac(stage, Config.load() if a.dry_run else cfg, dry=a.dry_run)
    except FileNotFoundError as e:
        sys.exit(str(e))
    print(("would change:" if a.dry_run else "changed:"))
    print(library.report_text(rep))
    if not a.dry_run:
        print(f"songs are in {cfg.music_path}; restart the server to pick the settings up (systemctl --user restart krisvideos)")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vlog", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("new"); s.add_argument("name", nargs="?"); s.add_argument("--title"); s.add_argument("--no-opening", dest="opening", action="store_false"); s.set_defaults(fn=cmd_new)
    s = sub.add_parser("rename", help="retitle a vlog, move it to another day (--today), or rename its folder"); s.add_argument("project"); s.add_argument("--title"); s.add_argument("--date", help="YYYY-MM-DD"); s.add_argument("--today", action="store_true", help="move it to today (made on the wrong day)"); s.add_argument("--name", help="new folder name (default: follows the date when the vlog is named after its day)"); s.set_defaults(fn=cmd_rename)
    s = sub.add_parser("add"); s.add_argument("project"); s.add_argument("files", nargs="+"); s.set_defaults(fn=cmd_add)
    s = sub.add_parser("pull"); s.add_argument("project"); s.add_argument("--date"); s.add_argument("--no-add", dest="add", action="store_false"); s.set_defaults(fn=cmd_pull)
    s = sub.add_parser("title"); s.add_argument("project"); s.add_argument("text"); s.add_argument("--sub"); s.add_argument("--kicker"); s.add_argument("--image"); s.add_argument("--dur", type=float, default=3.0); s.add_argument("--at", type=int); s.set_defaults(fn=cmd_title)
    s = sub.add_parser("masthead"); s.add_argument("project"); s.add_argument("--dur", type=float, default=3.0); s.add_argument("--at", type=int); s.set_defaults(fn=cmd_masthead)
    s = sub.add_parser("title-at"); s.add_argument("project"); s.add_argument("time"); s.add_argument("text"); s.add_argument("--sub"); s.add_argument("--dur", type=float, default=3.0); s.set_defaults(fn=cmd_title_at)
    s = sub.add_parser("cut", help="remove a stretch of the output timeline and close the gap"); s.add_argument("project"); s.add_argument("start"); s.add_argument("end"); s.add_argument("--one-track", action="store_true", help="only the clips: narration and videos over them keep their length (the default cuts the stretch out of every track)"); s.set_defaults(fn=cmd_cut)
    s = sub.add_parser("over", help="put clips over the video (track V2): the main track's sound carries on"); s.add_argument("project"); s.add_argument("what", nargs="+", help="clips on the timeline (s4 s5: they leave the main track), a video file (added over the video), or with --down a V2 video (b2: into the main track)"); s.add_argument("--at", help="timeline time they start at (default 0:00)"); s.add_argument("--in", dest="in_", help="file: start in the video"); s.add_argument("--out", help="file: end in the video"); s.add_argument("--speed", type=float); s.add_argument("--sound", type=float, help="its own sound, 0 (off, default) to 1"); s.add_argument("--down", action="store_true", help="put the V2 video(s) into the main track instead"); s.set_defaults(fn=cmd_over)
    s = sub.add_parser("blip", help="list the sync blips heard in a file (which take each one starts, and when): checking a camera's recording"); s.add_argument("files", nargs="+"); s.set_defaults(fn=cmd_blip)
    s = sub.add_parser("pair", help="use a separately recorded camera's picture for the takes made in the app (matched by sound)"); s.add_argument("project"); s.add_argument("file", help="the camera's file (a path, or clips/NAME already in the vlog)"); s.add_argument("--dry-run", action="store_true", help="only say what matches"); s.set_defaults(fn=cmd_pair)
    s = sub.add_parser("split", help="split every track at a timeline time (the clip, narration, sounds, videos over the video)"); s.add_argument("project"); s.add_argument("time"); s.set_defaults(fn=cmd_split)
    s = sub.add_parser("keep", help="trim the clip(s) there to just that stretch"); s.add_argument("project"); s.add_argument("start"); s.add_argument("end"); s.set_defaults(fn=cmd_keep)
    s = sub.add_parser("caption"); s.add_argument("project"); s.add_argument("seg"); s.add_argument("text"); s.add_argument("--at"); s.add_argument("--dur", type=float); s.add_argument("--position", default="bottom"); s.set_defaults(fn=cmd_caption)
    s = sub.add_parser("trim"); s.add_argument("project"); s.add_argument("seg"); s.add_argument("--in", dest="in_"); s.add_argument("--out"); s.set_defaults(fn=cmd_trim)
    s = sub.add_parser("set"); s.add_argument("project"); s.add_argument("seg"); s.add_argument("pairs", nargs="+"); s.add_argument("--force", action="store_true", help="polish=on even on a take from a good mic"); s.set_defaults(fn=cmd_set)
    s = sub.add_parser("rm"); s.add_argument("project"); s.add_argument("seg"); s.set_defaults(fn=cmd_rm)
    for nm in ("group", "ungroup", "merge"):
        s = sub.add_parser(nm, help="segments the GUI selects, moves and deletes together"); s.add_argument("project"); s.add_argument("segs", nargs="+"); s.set_defaults(fn=cmd_group)
    s = sub.add_parser("unlink", help="a clip's sound becomes its own audio layer (the clip goes silent)"); s.add_argument("project"); s.add_argument("item", help="segment id"); s.set_defaults(fn=cmd_link)
    s = sub.add_parser("link", help="put an unlinked sound back on its clip"); s.add_argument("project"); s.add_argument("item", help="audio layer id (v2)"); s.set_defaults(fn=cmd_link)
    s = sub.add_parser("pip", help="a second clip in a box over a clip (camera over a screen recording)"); s.add_argument("project"); s.add_argument("seg"); s.add_argument("file", nargs="?", help="the inset's clip (omit to change an existing inset)"); s.add_argument("--layout", choices=list(edits.PIP_LAYOUTS), help="corner | corner-large | stacked | full (B-roll over the picture) | hidden"); s.add_argument("--pos", choices=list(edits.PIP_POSITIONS), help="corner for the corner layouts"); s.add_argument("--shape", choices=["round", "rect", "circle"]); s.add_argument("--box", help="x,y,w[,h] fractions of the frame (centre and size)"); s.add_argument("--offset", help="inset time = offset + speed × clip source time"); s.add_argument("--speed", type=float, help="the inset's own speed (4 = a 4x timelapse in the frame)"); s.add_argument("--sound", type=float, help="the inset's own sound, 0 (off, the default) to 1"); s.add_argument("--in", dest="in_", help="where in its file the inset is when the clip starts"); s.add_argument("--swap", action="store_true", help="exchange the clip and its inset"); s.add_argument("--rm", action="store_true", help="remove the inset"); s.set_defaults(fn=cmd_pip)
    s = sub.add_parser("move"); s.add_argument("project"); s.add_argument("seg"); s.add_argument("index", type=int); s.set_defaults(fn=cmd_move)
    s = sub.add_parser("music"); s.add_argument("project"); s.add_argument("file"); s.add_argument("--volume", type=float); s.set_defaults(fn=cmd_music)
    s = sub.add_parser("voiceover"); s.add_argument("project"); s.add_argument("file", help="audio file, 'rm' with --id, or 'split' with --id/--at"); s.add_argument("--at", help="timeline time (or voiceover id with rm)"); s.add_argument("--id", help="the layer (rm, split)"); s.add_argument("--volume", type=float); s.set_defaults(fn=cmd_voiceover)
    s = sub.add_parser("sting", help="music over segments (anchored to them, splits with them)"); s.add_argument("project"); s.add_argument("file", help="audio file, 'intro' for the configured one, 'split' with --id/--at, or 'rm' with --id"); s.add_argument("--from", dest="from_seg"); s.add_argument("--to", dest="to_seg"); s.add_argument("--range", nargs=2, metavar=("START", "END"), help="timeline times: the clips are split there"); s.add_argument("--whole", action="store_true", help="over the whole vlog"); s.add_argument("--start", help="offset into the file"); s.add_argument("--continue", dest="cont", action="store_true", help="start where the last cue with this song stopped"); s.add_argument("--volume", type=float); s.add_argument("--no-duck", action="store_true", help="don't lower it under speech"); s.add_argument("--loop", action="store_true", help="repeat the song if the segments run longer"); s.add_argument("--credit", help="attribution shown in a corner when it starts"); s.add_argument("--credit-pos", dest="credit_pos", choices=["tl", "tr", "bl", "br"]); s.add_argument("--at", help="with split: the timeline time"); s.add_argument("--id"); s.set_defaults(fn=cmd_sting)
    s = sub.add_parser("frame", help="a video in a frame (picture in picture) over the clip at a timeline time"); s.add_argument("project"); s.add_argument("file"); s.add_argument("--at", help="timeline time (default 0:00)"); s.add_argument("--in", dest="in_", help="start in the video"); s.add_argument("--out", help="end in the video (the frame goes away when it ends)"); s.add_argument("--speed", type=float, help="play the framed video at this speed (4 = 4x)"); s.add_argument("--sound", type=float, help="its own sound, 0 (off: the clip's sound carries on) to 1"); s.add_argument("--layout", choices=list(edits.PIP_LAYOUTS), help="full = B-roll over the whole picture; corner (default) = in a frame"); s.add_argument("--pos", choices=list(edits.PIP_POSITIONS), help="corner"); s.set_defaults(fn=cmd_frame)
    s = sub.add_parser("image", help="a picture over the video for a few seconds"); s.add_argument("project"); s.add_argument("file", help="image file, or 'rm' with --id"); s.add_argument("--at", help="timeline time"); s.add_argument("--for", dest="dur", type=float, default=3.0); s.add_argument("--size", default="full", help="full | large | half | small | a fraction of the frame width"); s.add_argument("--pos", default="c", help="tl t tr l c r bl b br"); s.add_argument("--id"); s.set_defaults(fn=cmd_image)
    s = sub.add_parser("undo"); s.add_argument("project", nargs="?"); s.set_defaults(fn=cmd_undo)
    s = sub.add_parser("redo"); s.add_argument("project", nargs="?"); s.set_defaults(fn=lambda c, a: cmd_undo(c, a, True))
    s = sub.add_parser("show"); s.add_argument("project", nargs="?"); s.set_defaults(fn=cmd_show)
    s = sub.add_parser("firstpass", help="plan a first cut from the footage: talk kept, work timelapsed, about --minutes long"); s.add_argument("project", nargs="?"); s.add_argument("--minutes", type=float, default=10.0); s.add_argument("--prompt", help="what to focus on, for the Claude engine (\"more of the cabinet, less driving\")"); s.add_argument("--engine", choices=["auto", "local", "claude"], default="local", help="local (default; auto = local) or claude (this server's Claude subscription, never API billing)"); s.add_argument("--model", help="Claude model (default opus)"); s.add_argument("--all", action="store_true", help="plan from every clip in clips/, not just the timeline's"); s.add_argument("--dry-run", action="store_true", help="print the plan, leave the timeline alone"); s.add_argument("--last", action="store_true", help="put the last plan (cache/plan.json) on the timeline again instead of planning"); s.set_defaults(fn=cmd_firstpass)
    s = sub.add_parser("analyze", help="local AI: who is in frame, what is said"); s.add_argument("project", nargs="?"); s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_analyze)
    s = sub.add_parser("autocut", help="cut the stretches with nobody in frame"); s.add_argument("project", nargs="?"); s.add_argument("ids", nargs="*"); s.set_defaults(fn=cmd_autocut)
    for name, mode in (("preview", "preview"), ("render", "final")):
        s = sub.add_parser(name); s.add_argument("project", nargs="?"); s.add_argument("--open", action="store_true"); s.add_argument("--dry-run", action="store_true"); s.add_argument("--workers", type=int, default=None, help="ffmpegs at once (default: one per core; 1 = single pass)"); s.add_argument("--hdr", action="store_true", help="HDR export (HLG 10-bit HEVC): iPhone HDR clips keep their look")
        s.set_defaults(fn=lambda cfg, a, m=mode: cmd_render(cfg, a, m))
    s = sub.add_parser("serve"); s.add_argument("--port", type=int); s.add_argument("--host", default=None, help="address to listen on (default 127.0.0.1; KRISVIDEOS_HOST)"); s.add_argument("--open", action="store_true"); s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("config"); s.add_argument("pairs", nargs="*"); s.set_defaults(fn=cmd_config)
    s = sub.add_parser("import-mac", help="merge the settings + music scripts/mac-push-settings.sh sent from the Mac"); s.add_argument("dir", nargs="?"); s.add_argument("--dry-run", action="store_true"); s.set_defaults(fn=cmd_import_mac)
    s = sub.add_parser("calibrate", help="lens correction for a camera from photos of the checkerboard"); s.add_argument("cam", nargs="?", help="camera label (as the recorder shows it)"); s.add_argument("images", nargs="*")
    s.add_argument("--pattern", help="write the printable checkerboard PNG here"); s.add_argument("--paper", default="letter", choices=["letter", "a4"]); s.add_argument("--dry-run", action="store_true"); s.set_defaults(fn=cmd_calibrate)

    a = ap.parse_args(argv)
    cfg = Config.load()
    a.fn(cfg, a)


if __name__ == "__main__":
    main()
