#!/bin/sh
# Run once ON THE MAC. KrisVideos is served by sonic (https://videos.kmicinski.com); the Mac only needs
# launchers that open it in a chromeless Chrome window. Makes two apps in /Applications:
#   KrisVideos.app   the editor
#   Record Vlog.app  straight to the camera on today's vlog (?record)
# Nothing to update later: code changes on sonic show up on the next reload.
#   sh mac-launchers.sh            (or: curl -fsSL <raw url> | sh)
set -e
URL="${KRISVIDEOS_URL:-https://videos.kmicinski.com}"
CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
[ -x "$CHROME" ] || { echo "Google Chrome not found at $CHROME" >&2; exit 1; }
tmp=$(mktemp -d)
mk() {  # mk "App Name" url
  cat > "$tmp/l.applescript" <<EOF
do shell script (quoted form of "$CHROME") & " --app=$2 > /dev/null 2>&1 &"
EOF
  rm -rf "/Applications/$1.app"
  osacompile -o "/Applications/$1.app" "$tmp/l.applescript"
  echo "made /Applications/$1.app -> $2"
}
mk "KrisVideos" "$URL/"
mk "Record Vlog" "$URL/?record"
rm -rf "$tmp"
echo "Drag them to the Dock. The first time, Chrome asks for the camera and microphone: choose Allow."
