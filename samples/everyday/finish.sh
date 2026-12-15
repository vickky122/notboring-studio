#!/bin/bash
# Build, sound effects, render, mix, loudness for one everyday episode (copy of samples/puzzle/finish.sh with KIT and build path changed).
# usage: samples/everyday/finish.sh <job> <build script in samples/everyday> <out name> <vo dir> <speed>
set -euo pipefail
cd "$(dirname "$0")/../.."
J=${1:-puzzle01}; BUILD=${2:-p01_build.py}; NAME=${3:-Puzzle01}; VO=${4:-vo}; SPEED=${5:-1.0}
JOB=jobs/$J; PY=.venv/bin/python; FPS=30; PROCS=${PROCS:-6}; CHUNK=600; KIT=${KIT:-kits/outage}
bash $KIT/build.sh
$PY samples/everyday/$BUILD $VO $SPEED
$PY samples/puzzle/sfx.py $JOB
DUR=$(python3 -c "import json;d=json.load(open('$JOB/shots.json'));print(max(s['start']+s['seconds'] for s in d['shots']))")
ffmpeg -v error -y -i $JOB/$VO/voice.wav -af "atempo=$SPEED,highpass=f=70" -ar 48000 -ac 1 $JOB/$VO/voice_fast.wav
ffmpeg -v error -y -i $JOB/$VO/voice_fast.wav -i $JOB/sfx.wav -filter_complex "[0:a]apad=whole_dur=$DUR,asplit=2[v][sc];[1:a]volume=-8dB[s];[s][sc]sidechaincompress=threshold=0.05:ratio=5:attack=15:release=250[sd];[v][sd]amix=inputs=2:normalize=0:duration=longest,loudnorm=I=-15.3:TP=-1.2:LRA=9[m]" -map "[m]" -ar 48000 -ac 1 -t $DUR $JOB/mix.wav
I0=$(ffmpeg -hide_banner -nostats -i $JOB/mix.wav -af ebur128 -f null - 2>&1 | grep -E "^\s+I:" | tail -1 | awk '{print $2}')
G=$(python3 -c "print(round(-15.3-($I0)+0.6,2))")      # second pass: loudnorm alone lands ~1.5 dB short; +0.6 for the limiter
ffmpeg -v error -y -i $JOB/mix.wav -af "volume=${G}dB,alimiter=limit=0.89:level=false" -ar 48000 $JOB/mix2.wav && mv $JOB/mix2.wav $JOB/mix.wav
TOTAL=$(python3 -c "print(round($DUR*$FPS))")
rm -rf $JOB/frames $JOB/parts; mkdir -p $JOB/parts $JOB/out; : > $JOB/parts/list.txt
for ((c=0; c<TOTAL; c+=CHUNK)); do
  end=$((c+CHUNK-1)); ((end>=TOTAL)) && end=$((TOTAL-1))
  n=$((end-c+1)); per=$(( (n+PROCS-1)/PROCS )); pids=()
  for ((p=0; p<PROCS; p++)); do
    a=$((c+p*per)); b=$((a+per-1)); ((b>end)) && b=$end; ((a>end)) && continue
    node studio/render/three_runner.mjs $KIT $JOB/shots.json $JOB/frames --from $a --to $b --fps $FPS --width 1080 --height 1920 > $JOB/parts/log_$a.txt 2>&1 & pids+=($!)
  done
  for pid in "${pids[@]}"; do wait $pid || { echo "render failed in chunk $c"; tail -3 $JOB/parts/log_*.txt; exit 1; }; done
  part=$(printf "%s/parts/p_%05d.mp4" $JOB $c)
  ffmpeg -v error -y -framerate $FPS -start_number $c -i $JOB/frames/%05d.png -frames:v $n -c:v libx264 -preset medium -crf 18 -pix_fmt yuv420p -r $FPS "$part"
  echo "file '$(basename "$part")'" >> $JOB/parts/list.txt
  rm -rf $JOB/frames; echo "chunk $c..$end done"
done
ffmpeg -v error -y -f concat -safe 0 -i $JOB/parts/list.txt -c copy $JOB/video.mp4
ffmpeg -v error -y -i $JOB/video.mp4 -i $JOB/mix.wav -map 0:v -map 1:a -c:v copy -c:a aac -b:a 192k -ar 48000 -ac 2 -shortest -movflags +faststart $JOB/out/$NAME.mp4
rm -rf $JOB/video.mp4 $JOB/parts
echo "$NAME $(ffmpeg -hide_banner -nostats -i $JOB/out/$NAME.mp4 -af ebur128 -f null - 2>&1 | grep -E '^\s+I:' | tail -1) $(ffprobe -v error -show_entries format=duration -of csv=p=0 $JOB/out/$NAME.mp4) s"
