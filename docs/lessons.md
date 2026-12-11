# Lessons

One lesson per mistake: what broke, why, the rule. Newest at the top. Seeded from the Reels episodes (Nov 2026).

- **Conflict loop matched nothing (zsh, 4 Dec).** `for f in $U` does not word-split in zsh, so the whole file list was one string and every case missed. Rule: iterate with `git diff --name-only --diff-filter=U | while read f; do ...; done`.

- **Conflict markers committed to main (decisions.md, 4 Dec).** A merge conflicted in STATUS.md and decisions.md; only STATUS.md was resolved, then `git add -A` committed the markers. Rule: before every merge commit run `git diff --cached --check` (it flags conflict markers) and stop if it reports anything.

- **Loudness lost after mux.** Pre-mux wav measured -15.3 LUFS; final MP4 measured -18.3. Cause: one combined render+mux command. Rule: mux with `-c:v copy` + fresh `-c:a aac -b:a 192k`, then measure LUFS on the final MP4.
- **SFX transients capped loudnorm gain.** Rule: limiter before two-pass loudnorm.
- **Ambience bed under the voice made speech hard to hear.** Rule: voice stays dry; any texture is ducked with sidechaincompress or left out.
- **Lines squeezed into fixed slots sounded like overlap.** Rule: voice at natural speed, measure, cut video to audio.
- **Episodes ran 73–88 s and retention died.** Rule: 12–14 lines, 65 s hard cap, check total before rendering.
- **Many angles on one location read as one scene.** Rule: the Director picks genuinely different places matching the line.
- **English voice reading Roman Hinglish sounded wrong** ("gaadi" heard as "Gotti"). Rule: Hindi TTS reads Devanagari; live demo stays English.
- **Shot looked right but broke pacing when held past 5 s.** Rule: check durations numerically, not by eye.
- **Subject went black at night.** Rule: fill light between camera and subject.
- **A headline hook isn't a hook.** Rule: the joke lands before the information.
- **A topic the kit has no prop for gets a stand-in that QC flags every attempt.** (T-025 dry runs: "pressure cooker" became a kettle, "tap your card at a pump" became a phone by a QR standee; kettle `subject_area` was 0.0 on all attempts, so shots 1/5/10 shipped flagged.) Rule: the Director names a subject the kit can draw, or uses a motion card. The Critic cannot fix a missing prop. Demo advice: judges' prompts about everyday UPI/shop/phone/office topics render cleanest; pick the pitch prompt from those.
- **The phone showing a long quoted string is the commonest flagged shot** (shop closeup with `screen_text` such as 'Comment below' or 'Permission asked'). Rule: keep phone screen text to 1-3 short words.
- **Dry-run timing is stable.** Live Draft film = 126-146 s end to end on claude_cli with Kokoro, 4-9 Critic rejects, 0 fallbacks. Budget about 2.5 min plus the pitch talking over it.
