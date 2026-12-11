#!/usr/bin/env bash
# Parallel render benchmark (T-030 item 6, was T-008).
# Renders a 960-frame film (40 s at 24 fps, 720x1280, kits/_template, 10 shots x 4 s cycling the presets)
# with N parallel three_runner.mjs processes, each taking a contiguous frame range, and reports
# wall-clock frames/sec per N.
# usage: scripts/bench_render.sh [procs...]      default: 1 2 4 6
# env:   KIT=kits/_template  FRAMES=960  FPS=24  W=720  H=1280  KEEP=1 (keep frames)
# Output goes to jobs/_bench/ (git-ignored).
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
KIT=${KIT:-kits/_template}; FRAMES=${FRAMES:-960}; FPS=${FPS:-24}; W=${W:-720}; H=${H:-1280}
PROCS=("$@"); [ ${#PROCS[@]} -eq 0 ] && PROCS=(1 2 4 6)
OUT=jobs/_bench; mkdir -p "$OUT"
SPEC=$OUT/bench_shots.json
SECS=$(awk "BEGIN{print $FRAMES/$FPS}")
node -e '
const [secs, out] = [parseFloat(process.argv[1]), process.argv[2]];
const cams = ["wide","overhead","pov","closeup","low","tracking","pushin"], tods = ["night","night","dusk","night","day"];
const n = Math.ceil(secs / 4), shots = [];
for (let i = 0; i < n; i++) {
  const start = i * 4, seconds = Math.min(4, secs - start);
  shots.push({ id: i + 1, line_id: i + 1, engine: "3d", location: "bench", camera: cams[i % cams.length], start, seconds,
    subject: "bench", prompt: "bench", kit_params: { time_of_day: tods[i % tods.length] }, ref_image: null,
    headline: i % 2 ? null : "Bench shot *" + (i + 1) + "*" });
}
require("fs").writeFileSync(out, JSON.stringify({ film: { title: "bench", aspect: "9:16", target_seconds: secs, tier: "draft" }, shots }));
' "$SECS" "$SPEC"

echo "| procs | frames | wall s | frames/sec | x realtime |"
echo "| --- | --- | --- | --- | --- |"
for N in "${PROCS[@]}"; do
  DIR=$OUT/p$N; rm -rf "$DIR"; mkdir -p "$DIR"
  CHUNK=$(( (FRAMES + N - 1) / N ))
  t0=$(python3 -c 'import time; print(time.time())')
  pids=()
  for ((i = 0; i < N; i++)); do
    a=$(( i * CHUNK )); b=$(( a + CHUNK - 1 )); [ $b -ge $FRAMES ] && b=$(( FRAMES - 1 ))
    [ $a -gt $b ] && continue
    node studio/render/three_runner.mjs "$KIT" "$SPEC" "$DIR" --from $a --to $b --fps "$FPS" --width "$W" --height "$H" > "$DIR/log_$i.txt" 2>&1 &
    pids+=($!)
  done
  fail=0; for p in "${pids[@]}"; do wait "$p" || fail=1; done
  t1=$(python3 -c 'import time; print(time.time())')
  got=$(ls "$DIR" | grep -c '^[0-9]*\.png$' || true)
  if [ $fail -ne 0 ] || [ "$got" -ne "$FRAMES" ]; then echo "| $N | $got | FAILED (see $DIR/log_*.txt) | | |"; continue; fi
  python3 -c "w=$t1-$t0; print(f'| $N | $FRAMES | {w:.1f} | {$FRAMES/w:.1f} | {($FRAMES/$FPS)/w:.2f} |')"
  [ "${KEEP:-0}" = 1 ] || rm -f "$DIR"/*.png
done
