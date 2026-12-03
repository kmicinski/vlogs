"""Local web GUI: FastAPI backend (this package) + static single-page frontend in ../web.

core.py holds what the routes share (the app, the settings, load / commit and the undo history, the project as
JSON, jobs); each other module is one area's routes, registered on `core.app` when the module is imported."""
from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path

from fastapi import FastAPI

from .. import ai, media, pairing
from ..config import Config
from . import core
from .core import HISTORY, REMOTE, app
from . import footage, projects, timeline, record, sound, calibration    # each registers its routes as it is imported, in this order

__all__ = ["HISTORY", "REMOTE", "app", "create_app", "serve",      # HISTORY: cli.py's undo steps
           "footage", "projects", "timeline", "record", "sound", "calibration"]


def create_app(cfg: Config | None = None) -> FastAPI:
    """The app, ready to serve. Its routes exist once the modules above are imported; this adds what a running
    server needs: the caller's settings (copied over the ones core.py loaded, which every route reads), the vlogs
    folder, and the hooks that pair cameras and run the AI when a clip lands (not at import: the CLI imports this
    package for HISTORY and must not get them)."""
    if cfg is not None and cfg is not core.cfg:
        vars(core.cfg).update(vars(cfg))
    cfg = core.cfg
    cfg.vlogs_path.mkdir(parents=True, exist_ok=True)
    if not getattr(pairing, "_server_hooked", False):
        media.ON_LAND.append(lambda p, rel: media._later.submit(record.pair_check, p.folder, rel))
        pairing._server_hooked = True
    if not getattr(ai, "_server_hooked", False):
        media.ON_LAND.append(lambda p, rel: ai.analyze_async(p.folder, rel, cfg))   # not after prepare: no proxy wait
        ai.AFTER.append(footage.on_analyzed)
        ai._server_hooked = True
    return app


PID_DIR = (Path.home() / "Library" / "Application Support" / "krisvideos" if sys.platform == "darwin"
           else Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "krisvideos")


def serve(cfg: Config | None = None, port: int = 8765, open_browser: bool = False, host: str | None = None):
    import uvicorn
    app = create_app(cfg)
    cfg = core.cfg
    try:  # the .app launcher uses this to restart a server running stale code
        PID_DIR.mkdir(parents=True, exist_ok=True)
        (PID_DIR / f"server-{port}.pid").write_text(f"{os.getpid()}\n")
    except OSError:
        pass
    host = host or os.environ.get("KRISVIDEOS_HOST") or "127.0.0.1"
    url = f"http://127.0.0.1:{port}"
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"krisvideos GUI at {url}  (vlogs in {cfg.vlogs_path})")
    uvicorn.run(app, host=host, port=port, log_level="warning")
