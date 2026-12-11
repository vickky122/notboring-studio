#!/bin/bash
# Render the reel in chunks (PNG frames are ~3 MB each, so each chunk is encoded and deleted before the next).
# usage: samples/reels/scb_render.sh [total_frames]
set -euo pipefail
cd "$(dirname "$0")/../.."
JOB=jobs/reel_scb; FPS=30; PROCS=6; CHUNK=600
TOTAL=${1:-$(python3 -c "import json;d=json.load(open('$JOB/shots.json'));print(round(max(s['start']+s['seconds'] for s in d['shots'])*$FPS))")}
rm -rf $JOB/frames $JOB/parts; mkdir -p $JOB/parts
: > $JOB/parts/list.txt
for ((c=0; c<TOTAL; c+=CHUNK)); do
  end=$((c+CHUNK-1)); ((end>=TOTAL)) && end=$((TOTAL-1))
  n=$((end-c+1)); per=$(( (n+PROCS-1)/PROCS )); pids=()
  for ((p=0; p<PROCS; p++)); do
    a=$((c+p*per)); b=$((a+per-1)); ((b>end)) && b=$end; ((a>end)) && continue
    node studio/render/three_runner.mjs kits/reel_scb $JOB/shots.json $JOB/frames --from $a --to $b --fps $FPS --width 1080 --height 1920 > $JOB/parts/log_$a.txt 2>&1 & pids+=($!)
  done
  for pid in "${pids[@]}"; do wait $pid || { echo "render failed in chunk $c"; tail -3 $JOB/parts/log_*.txt; exit 1; }; done
  part=$(printf "%s/parts/p_%05d.mp4" $JOB $c)
  ffmpeg -v error -y -framerate $FPS -start_number $c -i $JOB/frames/%05d.png -frames:v $n -c:v libx264 -preset medium -crf 15 -pix_fmt yuv420p -r $FPS "$part"
  echo "file '$(basename "$part")'" >> $JOB/parts/list.txt
  rm -rf $JOB/frames; echo "chunk $c..$end done"
done
ffmpeg -v error -y -f concat -safe 0 -i $JOB/parts/list.txt -c copy $JOB/video.mp4
ffprobe -v error -show_entries format=duration -of csv=p=0 $JOB/video.mp4
