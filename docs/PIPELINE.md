# The film pipeline

This is the method behind the phone-charging v2, Magenta Line, challan and Hotstar episodes (source notes: `../AI Video Editor/references/production-notes.md`). The studio automates each step in this order. Do not reorder.

| Step | What happens | Studio agent | Gate before moving on |
| --- | --- | --- | --- |
| 1. Script | Five-beat hook (below), 12–14 lines, ~60 s, one idea per line | Writer | Line count 12–14; estimated length ≤ 65 s |
| 2. Voice first | One audio file per line at natural speed; measure each; build the timeline with gaps (0.26 s default, 0.4–0.8 s at scene breaks) | Voice | No overlaps; total ≤ 65 s, else back to step 1 |
| 3. Shot list | Shots cut to the measured audio, 2.5–5 s each, a different location or angle every cut, first frame shows the hook's subject | Director | Every shot 2.5–5 s; shot boundaries sum to audio length |
| 4. Build scenes | Three.js kit with renderAt(t), Hyperframes motion graphics, or a generated clip | Scene builder | Scene loads and renders frame 0 |
| 5. Contact-sheet QC | Start, middle, end frame of every shot into sheets; Critic reviews; numeric checks run | Critic | All shots pass, or retry cap hit (flagged) |
| 6. Render | All frames, N processes splitting the frame range (N from T-008 benchmark) | Editor | Frame count == duration × fps |
| 7. Assemble | ffmpeg: frame-blend motion blur, CRF 20, voice dry, captions, AI label, watermark, loudnorm | Editor | Final MP4 plays; 60–65 s (or the sample's target) |
| 8. Verify | ~20 frames from the finished MP4; overlaps, LUFS on the final file, no cut mid-word | Reviewer | Report says pass |

## Five-beat hook (the Writer must produce this)
1. **Beat 1 (0–2 s), the meme, not the fact.** A relatable comparison that makes someone smile before they understand the topic. Good: "Tatkal seat and your crush's reply. Same success rate." Bad: "Tatkal opened and the seats were gone in 3 seconds" (a headline, not a hook). Best kind: an idiom that IS the mechanism.
2. **Beat 2 (2–9 s), the sting.** Show the painful moment itself (the error, the bill, the SMS).
3. **Beat 3 (~10 s), the open loop.** The obvious explanation is wrong and the real one is surprising. Don't say it yet.
4. **Beat 4 (~50 %), the gag.** One joke inside the explanation that illustrates the mechanism, built as a real prop.
5. **Beat 5 (~70 %), second open loop.** Tease the numbers/rules before giving them.
Then the CTA question, then an optional ~2.5 s silent punchline card. Max three jokes. Never a joke in the middle of a factual claim. Comment question in the first 10 s AND at the end. No copyrighted meme templates.

## Commands the Editor wraps
```bash
# step 2: measure each voice line
for f in jobs/$ID/audio/*.wav; do ffprobe -v error -show_entries format=duration -of csv=p=0 "$f"; done

# step 6: render halves in parallel (N processes from T-008)
node studio/render/three_runner.mjs kits/$KIT jobs/$ID/shots.json jobs/$ID/frames --from 0 --to 899 &
node studio/render/three_runner.mjs kits/$KIT jobs/$ID/shots.json jobs/$ID/frames --from 900 --to 1799 &
wait

# step 7a: video only
ffmpeg -framerate 30 -i jobs/$ID/frames/%05d.png \
  -vf "tmix=frames=3,eq=contrast=1.04:saturation=1.06,ass=jobs/$ID/captions.ass" \
  -c:v libx264 -preset veryfast -crf 20 -pix_fmt yuv420p jobs/$ID/video.mp4
# step 7b: two-pass loudnorm on the voice (limiter first), then attach with -c:v copy
ffmpeg -i jobs/$ID/video.mp4 -i jobs/$ID/voice_norm.wav -c:v copy -c:a aac -b:a 192k -shortest jobs/$ID/final.mp4
# step 8: loudness of the FINISHED file
ffmpeg -i jobs/$ID/final.mp4 -af ebur128 -f null - 2>&1 | grep -A1 "Integrated loudness"
```
Why 7a and 7b are separate: a combined render+mux command once lost 3 dB silently (Mon challan episode). Mux with `-c:v copy` and re-measure the final file.

## Composition rules the Critic checks on every frame (9:16)
- Headline text in the top 17–24 %, captions at 76–82 %. Subject between them, never under text.
- Nothing important cropped at the edges.
- No flat shapes standing in for real things, no empty dark voids.
- Top-down shots: hide headlight cones, they look wrong from above.
- After any rewrite of the shot list, spot-check frames from every shot: a new camera path can clip through a prop.

## Checks that need no listening (Reviewer runs all of them)
- Overlaps: each line's start vs the previous line's end. Must be zero.
- Loudness: EBU R128 on the final MP4. -15.3 LUFS ± 0.5.
- Cut quality: cut times vs the speech envelope. No cut mid-word.
- Shot durations: all 2.5–5 s.
- Framing: look at the contact sheets.
