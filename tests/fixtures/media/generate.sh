#!/usr/bin/env bash
# Regenerate the small video files used by the tests.
#
# Requires ffmpeg with the libopenh264, libvpx and libsvtav1 encoders
# (Fedora's ffmpeg-free has all three). The clips are tiny (128x72, 2 s,
# 8 fps) so they can be committed. Metadata and encoder tags are stripped,
# so re-running the script with the same ffmpeg gives identical files.
#
# Usage: tests/fixtures/media/generate.sh
set -euo pipefail

cd "$(dirname "$0")"

source_args=(-f lavfi -i "testsrc2=size=128x72:rate=8:duration=2")
common_args=(-y -loglevel error -an -map_metadata -1 -fflags +bitexact)

ffmpeg "${source_args[@]}" "${common_args[@]}" \
    -c:v libopenh264 -pix_fmt yuv420p -f mp4 h264.mp4
ffmpeg "${source_args[@]}" "${common_args[@]}" \
    -c:v libopenh264 -pix_fmt yuv420p -f mov h264.mov
ffmpeg "${source_args[@]}" "${common_args[@]}" \
    -c:v libvpx-vp9 -b:v 0 -crf 50 -f matroska vp9.mkv
ffmpeg "${source_args[@]}" "${common_args[@]}" \
    -c:v libvpx-vp9 -b:v 0 -crf 50 -f webm vp9.webm

# Qt's bundled FFmpeg has no software AV1 decoder: it "plays" this file
# without ever producing a frame (used to test that silent failure).
SVT_LOG=1 ffmpeg "${source_args[@]}" "${common_args[@]}" \
    -c:v libsvtav1 -preset 12 -crf 60 -f matroska av1.mkv

# An MP4 with only a sound track (no video to make a thumbnail from).
ffmpeg -f lavfi -i "sine=frequency=440:duration=2" -y -loglevel error \
    -map_metadata -1 -fflags +bitexact -c:a aac -b:a 16k -f mp4 audio-only.mp4

ls -l h264.mp4 h264.mov vp9.mkv vp9.webm av1.mkv audio-only.mp4
