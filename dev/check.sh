#!/usr/bin/env bash
# dev/check.sh [BASE_REF]  — did my change alter behavior?
# Runs the same recorded session against BASE_REF (default HEAD) and the working tree, on a sandbox copy of the
# real vlogs (project.yaml + cache metadata copied, media symlinked; nothing real is written), and prints what differs:
# read views, ~50 API edits, the CLI, render plans, routes, and the page in headless Chromium.
# Identical = a refactor is safe. For a feature, the diff is the behavior you changed. Takes ~8 min; ports 8791 and 8792.
# Media are only ever written in a vlog golden.py makes inside the sandbox (the shadow vlogs link to the real files).
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd); DEV=$REPO/dev; BASE=${1:-HEAD}
K=${KV_CHECK:-/tmp/kv-check}; PY=${KV_PY:-$HOME/projects/vlogs/.venv/bin/python}
PW=${KV_PW:-/mnt/nvme2tb/kmicinski/kv-dev/pw}; CONF=${KV_CONF:-$HOME/.config/krisvideos/config.yaml}
export PATH=$HOME/.local/opt/ffmpeg/bin:$PATH KRISVIDEOS_CONFIG_DIR=$K/box PYTHONDONTWRITEBYTECODE=1
REAL=$(sed -nE 's/^vlogs_dir: *//p' "$CONF"); REAL=${REAL/#\~/$HOME}

fresh=0; [ -d "$K/box" ] || fresh=1
mkdir -p "$K/box/vlogs" "$K/box/music"
{ grep -vE '^(vlogs_dir|music_dir):' "$CONF"; echo "vlogs_dir: $K/box/vlogs"; echo "music_dir: $K/box/music"; } > "$K/box/config.yaml"
shadow() {  # a project the sandbox can edit: its yaml and cache metadata are copies, its media are links
  local src=$1 dst=$K/box/vlogs/$(basename "$1")
  if [ ! -d "$dst" ]; then
    mkdir -p "$dst/cache" "$dst/out"
    for e in "$src"/*; do case $(basename "$e") in project.yaml|cache|out) ;; *) ln -s "$e" "$dst/";; esac; done
    for e in "$src"/cache/*; do b=$(basename "$e")
      if [ -d "$e" ]; then mkdir -p "$dst/cache/$b"
      elif [[ $b == history.json || $b == *.part ]]; then :
      elif [[ $b == *.json ]]; then cp "$e" "$dst/cache/"
      else ln -s "$e" "$dst/cache/"; fi
    done
  fi
  cp "$src/project.yaml" "$dst/"; rm -f "$dst/cache/history.json" "$dst/cache/plan.json"
  if [ -f "$src/cache/plan.json" ]; then cp "$src/cache/plan.json" "$dst/cache/"; fi
}
reset() { for d in "$REAL"/*/ ${KV_EXTRA:-/mnt/nvme2tb/kmicinski/kv-dev/vlogs}/*/; do if [ -f "$d/project.yaml" ]; then shadow "${d%/}"; fi; done; }

rm -rf "$K/base" "$K/out"; mkdir -p "$K/base" "$K/out"
git -C "$REPO" archive "$BASE" src | tar -x -C "$K/base"
if [ $fresh = 1 ]; then   # a new sandbox has cold caches (loudness, analyses): fill them before anything is compared
  reset; echo "== warming the new sandbox's caches"
  (cd "$K" && PYTHONPATH=$K/base/src "$PY" "$DEV/golden.py" "$K/out/warm") >/dev/null 2>&1 || true; rm -rf "$K/out/warm"
fi
port=8790
for side in base new; do
  tree=$K/base; [ $side = new ] && tree=$REPO
  reset; echo "== $side: API + CLI ($tree)"
  (cd "$K" && PYTHONPATH=$tree/src "$PY" "$DEV/golden.py" "$K/out/$side") 2>&1 | tail -3
  if [ -x "$PW/.venv/bin/python" ]; then
    reset; echo "== $side: browser"; port=$((port + 1))
    PLAYWRIGHT_BROWSERS_PATH=$PW/browsers KV_PY=$PY "$PW/.venv/bin/python" "$DEV/ui_check.py" "$tree" $port "$K/out/$side/ui.json" | tail -3
  fi
done
"$PY" "$DEV/compare.py" "$K/out/base" "$K/out/new"
