#!/bin/sh
# Linux server only: install a current static ffmpeg (FFmpeg-Builds, formerly BtbN; NVENC/CUDA, zscale) into
# ~/.local/opt/ffmpeg. The krisvideos service puts ~/.local/opt/ffmpeg/bin first on its PATH.
# Ubuntu 22.04's ffmpeg 4.4 is too old (no -fps_mode, anlmdn options the voice polish uses).
set -e
VER=${1:-8.1}   # 9.x needs NVIDIA driver >= 610 for NVENC; sonic has 595, so 8.1
NAME=ffmpeg-n$VER-latest-linux64-gpl-$VER
URL=https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/latest/$NAME.tar.xz
mkdir -p ~/.local/opt
cd ~/.local/opt
echo "downloading $URL"
curl -fSL --progress-bar "$URL" -o "$NAME.tar.xz"
rm -rf "$NAME" ffmpeg
tar xf "$NAME.tar.xz"
mv "$NAME" ffmpeg
rm "$NAME.tar.xz"
ffmpeg/bin/ffmpeg -hide_banner -version | head -1
