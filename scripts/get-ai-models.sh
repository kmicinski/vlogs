#!/bin/sh
# Server only: fetch the local AI models (free, run on the GPU) into one folder:
#   yolo11s.pt                 person detector (ultralytics, GitHub release asset, ~19 MB)
#   whisper-large-v3-turbo/    speech-to-text (faster-whisper / CTranslate2, Hugging Face, ~1.6 GB)
# Then point the config at the folder:  vlog config ai_models_dir=<dir>
#   sh scripts/get-ai-models.sh [dir]      (default /mnt/nvme2tb/kmicinski/krisvideos-models)
set -e
DIR="${1:-/mnt/nvme2tb/kmicinski/krisvideos-models}"
HERE="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$DIR"
if [ ! -s "$DIR/yolo11s.pt" ]; then
  echo "downloading yolo11s.pt"
  curl -fSL --progress-bar https://github.com/ultralytics/assets/releases/download/v8.3.0/yolo11s.pt -o "$DIR/yolo11s.pt.part"
  mv "$DIR/yolo11s.pt.part" "$DIR/yolo11s.pt"
fi
if [ ! -s "$DIR/whisper-large-v3-turbo/model.bin" ]; then
  echo "downloading whisper large-v3-turbo"
  "$HERE/.venv/bin/python" -c "from faster_whisper import download_model; download_model('large-v3-turbo', output_dir='$DIR/whisper-large-v3-turbo')"
fi
ls -la "$DIR" "$DIR/whisper-large-v3-turbo"
"$HERE/.venv/bin/vlog" config ai_models_dir="$DIR" >/dev/null && echo "config: ai_models_dir=$DIR"
