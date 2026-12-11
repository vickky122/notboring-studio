#!/bin/bash
# After a (re)voicing: cut, sound effects, render, mix, loudness. usage: samples/reels/scb_finish.sh <voice folder> <version tag>
set -euo pipefail
cd "$(dirname "$0")/../.."
VO=${1:-vo2}; TAG=${2:-v3}; BUILD=${3:-scb_build.py}; JOB=jobs/reel_scb; PY=.venv/bin/python
$PY samples/reels/$BUILD
$PY samples/reels/scb_sfx.py
DUR=$(python3 -c "import json;d=json.load(open('$JOB/shots.json'));print(max(s['start']+s['seconds'] for s in d['shots']))")
ffmpeg -v error -y -i $JOB/$VO/voice.wav -af "atempo=1.08,highpass=f=70" -ar 48000 -ac 1 $JOB/$VO/voice_fast.wav
I0=$(ffmpeg -hide_banner -nostats -i $JOB/$VO/voice_fast.wav -af ebur128 -f null - 2>&1 | grep -E "^\s+I:" | tail -1 | awk '{print $2}')
G=$(python3 -c "print(round(-15.3-($I0)+1.4,2))")     # +1.4 dB: what the limiter takes back
ffmpeg -v error -y -i $JOB/$VO/voice_fast.wav -i $JOB/sfx.wav -filter_complex "[0:a]volume=${G}dB,apad=whole_dur=$DUR,asplit=2[v][sc];[1:a]volume=-9dB[s];[s][sc]sidechaincompress=threshold=0.05:ratio=6:attack=15:release=250[sd];[v][sd]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.84:level=false[m]" -map "[m]" -ar 48000 -ac 1 -t $DUR $JOB/mix.wav
ffmpeg -v error -y -i $JOB/mix.wav -af volume=3dB,alimiter=limit=0.89:level=false $JOB/mix_loud.wav
samples/reels/scb_render.sh
ffmpeg -v error -y -i $JOB/video.mp4 -c:v libx264 -preset medium -crf 21 -pix_fmt yuv420p $JOB/video_small.mp4 && rm -rf $JOB/video.mp4 $JOB/parts
for pair in "mix.wav:$TAG" "mix_loud.wav:${TAG}_louder"; do
  a=${pair%%:*}; t=${pair##*:}
  ffmpeg -v error -y -i $JOB/video_small.mp4 -i $JOB/$a -map 0:v -map 1:a -c:v copy -c:a aac -b:a 192k -ar 48000 -ac 2 -shortest -movflags +faststart $JOB/out/SCB_FailClosed_$t.mp4
  echo "$t $(ffmpeg -hide_banner -nostats -i $JOB/out/SCB_FailClosed_$t.mp4 -af ebur128 -f null - 2>&1 | grep -E '^\s+I:' | tail -1) $(ffprobe -v error -show_entries format=duration -of csv=p=0 $JOB/out/SCB_FailClosed_$t.mp4) s"
done
ffmpeg -v error -y -i $JOB/mix.wav -c:a aac -b:a 192k $JOB/out/SCB_audio_only.m4a
