"""When a clip was shot, as one absolute time, whatever made it; which clips earlier vlogs already used;
and keeping the timeline in shooting order.

Sources disagree about time, so `shot_at` asks them in order of trust:
  immich    the asset's fileCreatedAt, recorded when the clip came from Immich (true UTC)
  apple     com.apple.quicktime.creationdate, local time *with* its offset (iPhone, Mac)
  filename  a date + time in the name (REC_20261127-003710, IMG_20261125_131401, PXL_…, VID_…,
            "Screen Recording 2026-11-25 at 1.28.25 PM"): local wall time in `cfg.timezone`
  metadata  the container's creation_time: UTC by the spec, except that action cameras (GoPro, DJI,
            Insta360…) write their local wall clock there, so theirs is read as local time
  file      the file's modification time (an upload or copy: least trusted)
A camera whose clock is simply wrong gets a correction in config `clock_offsets` ({device: seconds}),
added to every clip it made.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config

LOCAL_CLOCK_MAKERS = ("gopro", "dji", "insta360", "akaso", "sjcam", "osmo")
SOURCES_FILE = "sources.json"      # <project>/cache/sources.json: what we know about each clip's origin


def tz(cfg: Config | None = None) -> dt.tzinfo:
    name = (cfg or Config.load()).timezone
    if name:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    # this machine's zone *by name* (America/New_York), so a summer clip gets daylight time: the
    # fixed offset of datetime.now().astimezone() would put it an hour off
    try:
        target = str(Path("/etc/localtime").resolve())
        if "zoneinfo/" in target:
            return ZoneInfo(target.split("zoneinfo/", 1)[1])
    except Exception:
        pass
    return dt.datetime.now().astimezone().tzinfo or dt.timezone.utc


# ------------------------------------------------------------------ where a clip came from
def read_sources(folder: Path) -> dict:
    try:
        return json.loads((Path(folder) / "cache" / SOURCES_FILE).read_text())
    except (OSError, ValueError):
        return {}


def note_source(folder: Path, rel: str, **info) -> None:
    """Remember a clip's origin (immich id, its shot time, device, size) next to the project."""
    f = Path(folder) / "cache" / SOURCES_FILE
    data = read_sources(folder)
    data[rel] = {**data.get(rel, {}), **{k: v for k, v in info.items() if v not in (None, "")}}
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(f)


# ------------------------------------------------------------------ shot time
_FN_PATTERNS = [
    # REC_20261127-003710, IMG_20261125_131401, PXL_20261125_131401123, VID_20261125_131401, 20261125_131401
    (re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)[_-]?(\d\d)(\d\d)(\d\d)"), None),
    # 2026-11-25 13.28.25 / 2026-11-25_13-28-25 / 2026-11-25T13:28:25
    (re.compile(r"(20\d\d)-(\d\d)-(\d\d)[ T_](\d\d)[.:-](\d\d)[.:-](\d\d)"), None),
    # macOS: "Screen Recording 2026-11-25 at 1.28.25 PM"
    (re.compile(r"(20\d\d)-(\d\d)-(\d\d) at (\d{1,2})\.(\d\d)\.(\d\d)\s*([AP]M)?", re.I), "ampm"),
]


def time_from_filename(name: str) -> dt.datetime | None:
    """A local wall time written in a file name (naive), or None."""
    for rx, kind in _FN_PATTERNS:
        m = rx.search(name)
        if not m:
            continue
        y, mo, d, h, mi, s = (int(x) for x in m.groups()[:6])
        if kind == "ampm" and m.group(7):
            h = h % 12 + (12 if m.group(7).upper() == "PM" else 0)
        try:
            return dt.datetime(y, mo, d, h, mi, s)
        except ValueError:
            continue
    return None


def _tags(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags:stream_tags", "-of", "json", str(path)],
                       capture_output=True, text=True)
    try:
        d = json.loads(r.stdout or "{}")
    except ValueError:
        return {}
    tags = {k.lower(): v for k, v in ((d.get("format") or {}).get("tags") or {}).items()}
    for st in d.get("streams") or []:
        for k, v in (st.get("tags") or {}).items():
            tags.setdefault(k.lower(), v)
    return tags


def _device(tags: dict) -> str:
    make = tags.get("com.apple.quicktime.make") or tags.get("make") or ""
    model = tags.get("com.apple.quicktime.model") or tags.get("model") or ""
    if not make:
        enc = f"{tags.get('encoder', '')} {tags.get('handler_name', '')}".lower()
        make = next((m.title() for m in LOCAL_CLOCK_MAKERS if m in enc), "")
    return " ".join(x for x in (make.strip(), model.strip()) if x)


def _parse_iso(s: str) -> dt.datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    s = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", s.replace("Z", "+00:00"))
    try:
        return dt.datetime.fromisoformat(s)
    except ValueError:
        return None


def shot_at(path: Path, cache_dir: Path | None = None, known: dict | None = None, cfg: Config | None = None) -> dict:
    """{utc: ISO 8601 UTC, how: immich|apple|filename|metadata|file, device} for a clip file.
    `known` is its sources.json entry (an Immich clip's true time). Cached per file in cache_dir."""
    cfg = cfg or Config.load()
    path = Path(path)
    st = path.stat()
    key = {"size": st.st_size, "mtime": int(st.st_mtime)}
    cf = (cache_dir / f"{path.name}.shot.json") if cache_dir else None
    res = None
    if cf and cf.exists():
        try:
            c = json.loads(cf.read_text())
            if c.get("key") == key:
                res = c["res"]
        except (OSError, ValueError, KeyError):
            res = None
    if res is None:
        res = _shot_at(path, st, cfg)
        if cf:
            try:
                cf.parent.mkdir(parents=True, exist_ok=True)
                cf.write_text(json.dumps({"key": key, "res": res}))
            except OSError:
                pass
    if known and known.get("shot"):
        res = {"utc": known["shot"], "how": known.get("how") or "immich", "device": known.get("device") or res.get("device", "")}
        if known.get("paired_from"):
            res["paired_from"] = known["paired_from"]
    return _corrected(res, cfg)


def _shot_at(path: Path, st, cfg: Config) -> dict:
    zone = tz(cfg)
    tags = _tags(path)
    device = _device(tags)
    t = _parse_iso(tags.get("com.apple.quicktime.creationdate", ""))
    if t and t.tzinfo:
        return {"utc": _utc(t), "how": "apple", "device": device}
    t = time_from_filename(path.name)
    if t:
        return {"utc": _utc(t.replace(tzinfo=zone)), "how": "filename", "device": device}
    t = _parse_iso(tags.get("creation_time", ""))
    if t and t.year > 1990:
        if any(m in device.lower() for m in LOCAL_CLOCK_MAKERS):
            t = t.replace(tzinfo=zone)          # an action camera's local clock, labelled UTC
        elif not t.tzinfo:
            t = t.replace(tzinfo=dt.timezone.utc)
        if _clock_unset(t.astimezone(zone)):
            return {"utc": _utc(t), "how": "clock", "device": device}      # the camera's clock was never set (Jan 1, just after midnight)
        return {"utc": _utc(t), "how": "metadata", "device": device}
    return {"utc": _utc(dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc)), "how": "file", "device": device}


def _clock_unset(t: dt.datetime) -> bool:
    """A camera that lost its clock starts again at midnight on January 1 (Kris's Sony on 2026-12-07 said 2026-01-01
    00:02); anything before 2015 is the same story."""
    return t.year < 2015 or (t.month == 1 and t.day == 1 and t.hour < 6)


def _utc(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _corrected(res: dict, cfg: Config) -> dict:
    off = (cfg.clock_offsets or {}).get(res.get("device") or "", 0)
    if not off:
        return res
    t = _parse_iso(res["utc"])
    if not t:
        return res
    return {**res, "utc": _utc(t + dt.timedelta(seconds=float(off))), "offset": float(off)}


def utc_dt(s: str) -> dt.datetime:
    return _parse_iso(s) or dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)


def clip_shot(folder: Path, rel: str, cfg: Config | None = None, sources: dict | None = None) -> dict | None:
    folder = Path(folder)
    path = Path(rel) if Path(rel).is_absolute() else folder / rel
    if not path.exists():
        return None
    srcs = read_sources(folder) if sources is None else sources
    return shot_at(path, folder / "cache", srcs.get(rel), cfg)


# ------------------------------------------------------------------ which vlogs used which clips
_used_cache: dict[str, tuple[float, set]] = {}


def clip_keys(name: str, size: int | None, immich_id: str | None = None) -> set:
    """Identities a clip is known by across vlogs: its Immich asset and (file name, size)."""
    keys = set()
    if immich_id:
        keys.add(f"immich:{immich_id}")
    if name and size:
        keys.add(f"file:{Path(name).name.lower()}:{int(size)}")
    return keys


def _project_keys(folder: Path) -> set:
    """Every clip a vlog's timeline uses (main pictures, insets, unlinked sound), by identity."""
    import yaml
    f = folder / "project.yaml"
    mt = f.stat().st_mtime
    hit = _used_cache.get(str(folder))
    if hit and hit[0] == mt:
        return hit[1]
    try:
        data = yaml.safe_load(f.read_text()) or {}
    except Exception:
        return set()
    refs = set()
    for s in data.get("timeline") or []:
        if s.get("clip") or s.get("src"):
            refs.add(str(s.get("clip") or s.get("src")))
        pip = s.get("pip") or {}
        if isinstance(pip, dict) and (pip.get("clip") or pip.get("src")):
            refs.add(str(pip.get("clip") or pip.get("src")))
    for v in data.get("voiceovers") or []:
        if v.get("kind") == "clip" and v.get("file"):
            refs.add(str(v["file"]))
    for b in data.get("videos") or []:          # videos over the video (V2)
        if isinstance(b, dict) and (b.get("clip") or b.get("file")):
            refs.add(str(b.get("clip") or b.get("file")))
    srcs = read_sources(folder)
    keys = set()
    for rel in refs:
        p = Path(rel) if Path(rel).is_absolute() else folder / rel
        try:
            size = p.stat().st_size
        except OSError:
            size = (srcs.get(rel) or {}).get("size")
        keys |= clip_keys(p.name, size, (srcs.get(rel) or {}).get("immich"))
    _used_cache[str(folder)] = (mt, keys)
    return keys


def used_index(root: Path, exclude: str | None = None) -> dict[str, list[str]]:
    """identity key -> names of the vlogs (other than `exclude`) whose timelines use that clip."""
    out: dict[str, list[str]] = {}
    root = Path(root)
    if not root.exists():
        return out
    for d in sorted(root.iterdir()):
        if d.name.startswith(".") or d.name == exclude or not (d / "project.yaml").exists():
            continue
        for k in _project_keys(d):
            out.setdefault(k, []).append(d.name)
    return out


# ------------------------------------------------------------------ the timeline in shooting order
def _seg_key(p, s, cfg, sources) -> dt.datetime | None:
    if s.kind != "clip" or not s.src:
        return None
    sh = clip_shot(p.folder, s.src, cfg, sources)
    if not sh:
        return None
    return utc_dt(sh["utc"]) + dt.timedelta(seconds=s.in_ or 0)


def _units(p) -> tuple[list, list, list]:
    """(intro, units, tail): the leading run of cards before any clip, then each clip with the cards that
    lead into it (a "Lunch" card before the lunch clip), then the cards after the last clip."""
    intro, units, cur = [], [], []
    seen_clip = False
    for s in p.timeline:
        if s.kind == "clip":
            if not seen_clip:
                intro, cur = cur, []
                seen_clip = True
            units.append(cur + [s])
            cur = []
        else:
            cur.append(s)
    if not seen_clip:
        return cur, [], []
    return intro, units, cur


def insert_index(p, when: dt.datetime, cfg: Config | None = None, sources: dict | None = None) -> int:
    """Where a clip shot at `when` goes so the clips stay in shooting order: before the first later clip
    (and before the cards leading into it), after the intro."""
    cfg = cfg or Config.load()
    sources = read_sources(p.folder) if sources is None else sources
    intro, units, _tail = _units(p)
    i = len(intro)
    for u in units:
        k = _seg_key(p, u[-1], cfg, sources)
        if k is not None and k > when:
            return i
        i += len(u)
    return i


def sort_timeline(p, cfg: Config | None = None) -> bool:
    """Put the clips in shooting order (each keeps the cards leading into it; the intro stays first, the
    closing cards last). A clip whose time is unknown stays after the clip it followed. True if it moved."""
    cfg = cfg or Config.load()
    sources = read_sources(p.folder)
    intro, units, tail = _units(p)
    keyed, last = [], dt.datetime.min.replace(tzinfo=dt.timezone.utc)
    for n, u in enumerate(units):
        k = _seg_key(p, u[-1], cfg, sources)
        last = k if k is not None else last
        keyed.append((last, n, u))
    keyed.sort(key=lambda x: (x[0], x[1]))
    new = intro + [s for _, _, u in keyed for s in u] + tail
    moved = [s.id for s in new] != [s.id for s in p.timeline]
    p.timeline = new
    return moved
