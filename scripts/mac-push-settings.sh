#!/bin/bash
# Run ON THE MAC that used to run KrisVideos. Sends its settings and music to sonic, where
# `vlog import-mac` (or Claude) merges them into the server's config:
#   - ~/.config/krisvideos/config.yaml (+ rnnoise.rnnn if there)
#   - the masthead image, the intro song and the default music the config points at
#   - every song in <vlogs>/*/audio/ (not the VO_* narration takes), once each
#   - each vlog's project.yaml (small; it says where each song started, how loud, its credit line)
# Nothing on the Mac is changed. From the Mac:
#   ssh -p 2222 kmicinski@ssh.kmicinski.com 'cat ~/projects/vlogs/scripts/mac-push-settings.sh' | bash
set -euo pipefail
main() {
HOST="${SONIC:-kmicinski@ssh.kmicinski.com}"
PORT="${SONIC_PORT:-2222}"
DEST="${SONIC_DEST:-/mnt/nvme2tb/kmicinski/Vlogs/.from-mac}"
CDIR="${KRISVIDEOS_CONFIG_DIR:-$HOME/.config/krisvideos}"
CFG="$CDIR/config.yaml"
[ -f "$CFG" ] || { echo "no settings at $CFG — is this the Mac that ran KrisVideos?" >&2; exit 1; }

val() {  # val key -> the value of a top-level `key: value` line (a long one may be folded over lines), unquoted, ~ expanded
  local v
  v=$(awk -v k="$1" 'f && /^[[:space:]]+[^-[:space:]]/ { sub(/^[[:space:]]+/, ""); v = v " " $0; next }
                     f { exit }
                     index($0, k ":") == 1 { v = substr($0, length(k) + 2); sub(/^[[:space:]]+/, "", v); f = 1 }
                     END { print v }' "$CFG" | sed -e "s/^['\"]//" -e "s/['\"][[:space:]]*\$//")
  case "$v" in "~"*) v="$HOME${v#\~}";; esac
  printf '%s' "$v"
}

stage=$(mktemp -d)
trap "rm -rf '$stage'" EXIT
mkdir -p "$stage/files" "$stage/music" "$stage/projects"
cp "$CFG" "$stage/config.yaml"
[ -f "$CDIR/rnnoise.rnnn" ] && cp "$CDIR/rnnoise.rnnn" "$stage/"
: > "$stage/files/INDEX.tsv"
for key in masthead_image intro_sting default_music; do
  f=$(val "$key")
  if [ -n "$f" ] && [ -f "$f" ]; then
    cp "$f" "$stage/files/"
    printf '%s\t%s\t%s\n' "$key" "$(basename "$f")" "$f" >> "$stage/files/INDEX.tsv"
    echo "  $key: $f"
  elif [ -n "$f" ]; then
    echo "  $key: $f  (file is gone, skipped)"
  fi
done

VLOGS=$(val vlogs_dir); [ -n "$VLOGS" ] || VLOGS="$HOME/Vlogs"
echo "  vlogs: $VLOGS"
: > "$stage/music/INDEX.tsv"
n=0
if [ -d "$VLOGS" ]; then
  for proj in "$VLOGS"/*/; do
    name=$(basename "$proj")
    [ -f "$proj/project.yaml" ] || continue
    mkdir -p "$stage/projects/$name"
    cp "$proj/project.yaml" "$stage/projects/$name/"
    [ -d "$proj/audio" ] || continue
    while IFS= read -r -d '' f; do
      base=$(basename "$f")
      size=$(stat -f %z "$f")
      out="$base"
      if [ -f "$stage/music/$base" ]; then
        # same name: the same song again (skip), or a different file (keep both)
        [ "$(stat -f %z "$stage/music/$base")" = "$size" ] && { printf '%s\t%s\t%s\n' "$out" "$name" "$base" >> "$stage/music/INDEX.tsv"; continue; }
        out="${base%.*}-$name.${base##*.}"
      fi
      cp "$f" "$stage/music/$out"
      printf '%s\t%s\t%s\n' "$out" "$name" "$base" >> "$stage/music/INDEX.tsv"
      n=$((n + 1))
    done < <(find "$proj/audio" -maxdepth 1 -type f ! -name 'VO_*' ! -name '.*' \
               \( -iname '*.mp3' -o -iname '*.m4a' -o -iname '*.aac' -o -iname '*.wav' -o -iname '*.aif' \
                  -o -iname '*.aiff' -o -iname '*.flac' -o -iname '*.ogg' -o -iname '*.opus' \) -print0)
  done
fi
echo "  $n songs, $(ls "$stage/projects" | wc -l | tr -d ' ') vlogs' project files, $(du -sh "$stage" | cut -f1) in all"
echo "sending to $HOST:$DEST …"
COPYFILE_DISABLE=1 tar -C "$stage" -czf - . | ssh -p "$PORT" "$HOST" "rm -rf '$DEST' && mkdir -p '$DEST' && tar --warning=no-unknown-keyword -xzf - -C '$DEST'"
echo "done. Tell Claude it has landed (or on sonic: vlog import-mac)."
}
main "$@" < /dev/null
