#!/usr/bin/env bash
# dev/ui/run.sh [suite …]  — the browser and API suites, against this tree, on the test sandbox.
# Serves the working tree on port 8799 from the sandbox (never the live app or the real vlogs), resets the test
# vlogs, runs each suite in headless Chromium (fake camera + microphone) and prints one line per suite.
# Suites: music v2 api scenes pair tail make (default: all). ~6 minutes for all of them.
#
# The sandbox ($KV_UI, default /mnt/nvme2tb/kmicinski/kv-dev/ui) holds the fixtures, which are not in git:
#   cfg/config.yaml · vlogs/t1…t8 (clips/ with test patterns: h264 for t1 t2 t4 t5 t6, VP9 for t3 t7, since the
#   headless Chromium has no H.264 and only VP9 clips show pictures) · pair/in/CAM_0001.mp4 · intro.mp3 · vo.m4a
set -uo pipefail
REPO=$(cd "$(dirname "$0")/../.." && pwd); HERE=$REPO/dev/ui
export KV_UI=${KV_UI:-/mnt/nvme2tb/kmicinski/kv-dev/ui} S=${KV_UI:-/mnt/nvme2tb/kmicinski/kv-dev/ui}
PY=${KV_PY:-$HOME/projects/vlogs/.venv/bin/python}; PW=${KV_PW:-/mnt/nvme2tb/kmicinski/kv-dev/pw}
export PATH=$HOME/.local/opt/ffmpeg/bin:$PATH PLAYWRIGHT_BROWSERS_PATH=$PW/browsers PYTHONDONTWRITEBYTECODE=1
PORT=8799; OUT=$KV_UI/out; mkdir -p "$OUT"
[ -f "$KV_UI/cfg/config.yaml" ] || { echo "no sandbox at $KV_UI (see the header of this file)"; exit 2; }

stop() { ss -ltnpH "sport = :$PORT" | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u | xargs -r kill 2>/dev/null; }
stop; sleep 0.5
(cd "$KV_UI" && KRISVIDEOS_CONFIG_DIR=$KV_UI/cfg PYTHONPATH=$REPO/src nohup "$PY" -c "from krisvideos.cli import main; main(['serve', '--port', '$PORT'])" > "$OUT/serve.log" 2>&1 &)
for _ in $(seq 60); do curl -s -o /dev/null "http://127.0.0.1:$PORT/api/settings" && break; sleep 0.5; done
curl -s -o /dev/null "http://127.0.0.1:$PORT/api/settings" || { echo "the server did not start:"; tail -20 "$OUT/serve.log"; exit 2; }
trap stop EXIT

pw() { "$PW/.venv/bin/python" "$@"; }
reset() { for t in "$@"; do bash "$HERE/reset_$t.sh"; done; }
suite_music()  { pw "$HERE/ui_music.py" "$OUT"; }
suite_v2()     { reset t3; pw "$HERE/ui_v2.py" "$OUT"; }
suite_api()    { cp "$KV_UI/vlogs/t1/project.yaml" "$KV_UI/vlogs/t2/project.yaml"; sed -i 's/^title: t1/title: t2/' "$KV_UI/vlogs/t2/project.yaml"; rm -f "$KV_UI/vlogs/t2/cache/history.json"; "$PY" "$HERE/api_check.py"; }
suite_scenes() { reset t3; pw "$HERE/ui_scenes.py" "$OUT"; }
suite_pair()   { reset t7; pw "$HERE/ui_pair.py" "$KV_UI/pair/in/CAM_0001.mp4" "$OUT"; }
suite_tail()   { reset t3 t8; pw "$HERE/ui_tail.py" "$OUT" "$HERE/reset_t3.sh"; }
suite_make()   { reset t8; pw "$HERE/ui_make.py" "$OUT"; }

bad=0
for s in ${@:-music v2 api scenes pair tail make}; do
  log=$OUT/$s.log
  if ! declare -F "suite_$s" > /dev/null; then echo "$s: no such suite"; bad=1; continue; fi
  "suite_$s" > "$log" 2>&1; rc=$?
  line=$(grep -E '[0-9]+ (ok|passed), [0-9]+ failed' "$log" | tail -1)
  fails=$(grep -c '^FAIL' "$log")
  if [ $rc -ne 0 ] || [ -z "$line" ] || [ "$fails" -gt 0 ]; then bad=1; echo "$s: FAILED  ${line:-no result (exit $rc)}  → $log"; grep '^FAIL' "$log" | head -8; [ -z "$line" ] && tail -5 "$log"
  else echo "$s: $line"; fi
done
exit $bad
