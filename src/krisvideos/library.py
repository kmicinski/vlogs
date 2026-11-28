"""The music library: songs kept on the server so any vlog can use them, and bringing settings + music over
from the Mac that used to run KrisVideos.

Songs live in `cfg.music_path` (default `<vlogs>/.music/`); `library.yaml` next to them remembers what each
was last used with (`credit` text, `volume`, `start`), so a licence line is typed once. A song picked from the
library is copied into the vlog's `audio/` like any other (projects stay self-contained)."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import yaml

from .config import CONFIG_DIR, Config

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".aif", ".aiff", ".flac", ".ogg", ".opus"}
INTRO_RE = re.compile(r"sting\.[a-z0-9]+$", re.I)      # a project's copy of the intro song (cli.sting_rel)
META = "library.yaml"
# settings that describe the machine, not Kris's taste: never taken from another computer
MACHINE_KEYS = {"vlogs_dir", "music_dir", "immich_url", "immich_api_key", "port", "render_workers",
                "ai_enabled", "ai_autocut", "ai_models_dir", "ai_language", "ai_min_gap"}
PATH_KEYS = ("masthead_image", "intro_sting", "default_music")


def song_name(stem: str) -> str:
    return re.sub(r"[_-]+", " ", stem).strip()


def load_meta(cfg: Config) -> dict:
    f = cfg.music_path / META
    try:
        d = yaml.safe_load(f.read_text()) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return {str(k): v for k, v in d.items() if isinstance(v, dict)}


def save_meta(cfg: Config, meta: dict) -> None:
    cfg.music_path.mkdir(parents=True, exist_ok=True)
    tmp = cfg.music_path / (META + ".tmp")
    tmp.write_text(yaml.safe_dump(meta, sort_keys=True, allow_unicode=True))
    tmp.replace(cfg.music_path / META)


def remember(cfg: Config, name: str, **kw) -> None:
    """Note what a library song was used with (credit / volume / start); only for songs in the library."""
    if not (cfg.music_path / name).is_file():
        return
    meta = load_meta(cfg)
    e = dict(meta.get(name) or {})
    for k, v in kw.items():
        if v not in (None, ""):
            e[k] = v
    if e != (meta.get(name) or {}):
        meta[name] = e
        save_meta(cfg, meta)


def songs(cfg: Config) -> list[dict]:
    """Every song in the library: {path, file (its name), name, size, credit, volume, start}."""
    d = cfg.music_path
    if not d.is_dir():
        return []
    meta = load_meta(cfg)
    out = []
    for f in sorted(d.iterdir(), key=lambda x: x.name.lower()):
        if f.is_file() and f.suffix.lower() in AUDIO_EXT and not f.name.startswith("."):
            m = meta.get(f.name) or {}
            out.append({"path": str(f), "file": f.name, "name": m.get("name") or song_name(f.stem),
                        "size": f.stat().st_size, "credit": m.get("credit") or "",
                        "volume": m.get("volume"), "start": m.get("start")})
    return out


def _same(a: Path, b: Path) -> bool:
    return a.stat().st_size == b.stat().st_size


def add(cfg: Config, src: Path, name: str | None = None) -> Path:
    """Copy a song into the library (the same file again is not copied twice; a different file with the
    same name gets a number). Returns where it is."""
    src = Path(src)
    d = cfg.music_path
    d.mkdir(parents=True, exist_ok=True)
    name = name or src.name
    dst = d / name
    n = 2
    while dst.exists() and not _same(dst, src):
        dst = d / f"{Path(name).stem} {n}{Path(name).suffix}"
        n += 1
    if not dst.exists():
        shutil.copy2(src, dst)
    return dst


def import_mac(stage: Path, cfg: Config, dry: bool = False) -> dict:
    """Merge what `scripts/mac-push-settings.sh` sent (`stage`) into this machine: settings (not the
    machine's own: MACHINE_KEYS), the files the settings point at (→ <config>/assets/), the denoiser
    model, and the songs (→ the library, with the credit / volume / start each was last used with)."""
    stage = Path(stage)
    rep: dict = {"settings": {}, "files": {}, "songs": [], "kept": [], "notes": []}
    src_cfg = stage / "config.yaml"
    if not src_cfg.exists():
        raise FileNotFoundError(f"nothing from the Mac in {stage} (run scripts/mac-push-settings.sh there)")
    data = yaml.safe_load(src_cfg.read_text()) or {}
    sent = {}                                   # key -> the file's name in stage/files
    idx = stage / "files" / "INDEX.tsv"
    if idx.exists():
        for line in idx.read_text().splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                sent[parts[0]] = parts[1]
    assets = CONFIG_DIR / "assets"
    for k, v in data.items():
        if not hasattr(cfg, k) or v is None or k in MACHINE_KEYS:
            continue
        if k in PATH_KEYS:
            if k in sent and (stage / "files" / sent[k]).is_file():
                dst = assets / sent[k]
                if not dry:
                    assets.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(stage / "files" / sent[k], dst)
                v = str(dst)
                rep["files"][k] = v
            elif v:
                rep["notes"].append(f"{k}: the Mac's file ({v}) was not sent; kept this machine's setting")
                continue
            else:
                continue
        if getattr(cfg, k) != v:
            rep["settings"][k] = [getattr(cfg, k), v]
            setattr(cfg, k, v)
        else:
            rep["kept"].append(k)
    if (stage / "rnnoise.rnnn").is_file():
        rep["files"]["rnnoise.rnnn"] = str(CONFIG_DIR / "rnnoise.rnnn")
        if not dry:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stage / "rnnoise.rnnn", CONFIG_DIR / "rnnoise.rnnn")

    # songs: which vlogs used each (INDEX.tsv: name in the stage, vlog, name in that vlog's audio/)
    uses: dict[str, list[tuple[str, str]]] = {}
    midx = stage / "music" / "INDEX.tsv"
    if midx.exists():
        for line in midx.read_text().splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                uses.setdefault(parts[0], []).append((parts[1], parts[2]))
    # what each vlog did with its songs (newest vlog wins: names sort by date)
    used_with: dict[tuple[str, str], dict] = {}
    for py in sorted((stage / "projects").glob("*/project.yaml")):
        try:
            pd = yaml.safe_load(py.read_text()) or {}
        except yaml.YAMLError:
            continue
        for m in pd.get("stings") or []:        # (the old background loop's level is on another scale: not taken)
            if isinstance(m, dict) and m.get("file"):
                e = used_with.setdefault((py.parent.name, Path(str(m["file"])).name), {})
                for k in ("credit", "volume", "start"):
                    if m.get(k) not in (None, "") and k not in e:
                        e[k] = m[k]
    intro = sent.get("intro_sting")
    intro_size = (stage / "files" / intro).stat().st_size if intro and (stage / "files" / intro).is_file() else None
    meta = load_meta(cfg) if not dry else {}
    for f in sorted((stage / "music").glob("*")):
        if not f.is_file() or f.suffix.lower() not in AUDIO_EXT:
            continue
        if INTRO_RE.match(f.name) and (intro_size is None or f.stat().st_size == intro_size):
            continue                            # a vlog's copy of the intro song: Settings has it
        info: dict = {}
        vlogs = []
        for proj, base in sorted(uses.get(f.name, []), reverse=True):
            vlogs.append(proj)
            for k, v in (used_with.get((proj, base)) or {}).items():
                info.setdefault(k, v)
        name = f.name
        if not dry:
            name = add(cfg, f).name
            if info:
                meta[name] = {**info, **(meta.get(name) or {})}
        rep["songs"].append({"file": name, "size": f.stat().st_size, "vlogs": sorted(vlogs), **info})
    if not dry:
        if rep["songs"]:
            save_meta(cfg, meta)
        cfg.save()
    return rep


def report_text(rep: dict) -> str:
    out = []
    for k, (old, new) in rep["settings"].items():
        out.append(f"  {k}: {old!r} -> {new!r}")
    if not rep["settings"]:
        out.append("  (no setting differs)")
    for k, v in rep["files"].items():
        out.append(f"  file  {k} -> {v}")
    for s in rep["songs"]:
        extra = "  credit: " + s["credit"].splitlines()[0] if s.get("credit") else ""
        out.append(f"  song  {s['file']}  ({s['size'] / 1e6:.1f} MB, {len(s['vlogs'])} vlog(s)){extra}")
    out += [f"  note  {n}" for n in rep["notes"]]
    return "\n".join(out)
