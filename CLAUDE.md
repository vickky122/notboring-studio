# No Cap Studios, an AI film studio

One prompt in, one finished short film out. Hackathon build (an AI-native hackathon, Creator track, Dec 2026). Demo beats polish: a live film made from a judge's prompt, with the Critic visibly rejecting and fixing a shot, is the goal.

Read before any work (after `git pull --rebase` if your branch tracks origin): this file, `PLAN.md`, `docs/PIPELINE.md`, `docs/LOOPS.md`, `docs/lessons.md`, `docs/decisions.md`, `docs/progress/STATUS.md`, your task file in `docs/tasks/`, your log in `docs/progress/<role>.md`.

## Working rules (every session)
- Reels/content work: read `private/VIDEO_PLAYBOOK.md` and `private/REPO_WORKFLOW.md` first. Plans and research go in `private/` (private repo only); the public repo is synced only via `scripts/export_public.sh`.
- Update your task file (State + Log) and your progress log after every task and every milestone, and before you stop or run low on context. The log ends with "Next 3 actions".
- `docs/progress/STATUS.md` is generated: run `scripts/status.sh --write`. Never hand-edit it.
- Commit to your `feat/*` branch after every task; the orchestrator pushes it to origin. Workers never push. Never read `.env`.
- Max 3 fix rounds per task. Same test, same message twice -> stop and write `BLOCKED: task | tried | failing | need` in the task file.
- Stay inside the files your task lists. Decisions another session needs go in `docs/decisions.md`.

## What the product does
Prompt -> Writer -> Voice -> Director -> Scene builder (3D kit | motion graphics | generated clip) -> Critic -> Editor.
Voice runs BEFORE the Director, because shots are cut to measured audio. The Critic rejects weak shots; the Scene builder re-renders with the Critic's fix note. Max 2 retries per shot, then the best attempt ships, flagged.

## Stack
- Orchestrator: Python 3.11 (not 3.13+, Kokoro needs <3.13), FastAPI, one process, asyncio tasks. SQLite + `jobs/<id>/` folder per film.
- Agent brain: Claude API, model `claude-sonnet-5-5`. Read `docs/CLAUDE_API_NOTES.md` before writing any API call — several older patterns now return 400.
- 3D shots: Three.js scene with `renderAt(t)`, Playwright + headless Chrome, Node 22+ (installed: Node 26).
- Motion graphics (titles, captions, charts, kinetic type): Hyperframes (Apache 2.0).
- Generated clips: fal.ai (Wan 2.2 / LTX on Standard tier; Veo / Kling on Hero only).
- Voice: Kokoro (default, free, local). ElevenLabs is the Hero upgrade.
- Assembly: ffmpeg.
- Dashboard: one HTML page + server-sent events, no build step.

## Providers
Every external engine sits behind a provider interface in `studio/providers/`. Default providers must work offline or with open weights. Paid providers are opt-in via `.env`.
- voice: `kokoro` (default) | `myvoice` (opt-in, the presenter's own voice, consent-gated; T-049) | `indicf5` | `cartesia` | `azure` | `sarvam` | `elevenlabs`
- clip: `none` (default) | `fal_wan` | `fal_ltx` | `fal_veo` | `fal_kling`
Every paid provider checks `jobs/_cache/spend.json` against `BUDGET_INR` and the film's tier cap, and refuses once it is passed.

## Tiers
Every film has a tier (`studio/tiers.json`). Render Draft first. Never exceed the tier's `cap_inr`. Hero needs the human's approval recorded in `jobs/<id>/approval.txt` before any premium call.

## Commands
- Run server: `uvicorn studio.main:app --reload`
- Tests: `pytest -q`
- Smoke film (20 s): `python -m studio.smoke`
- Render a kit shot range: `node studio/render/three_runner.mjs kits/<kit> jobs/<id>/shots.json jobs/<id>/frames --from 0 --to 899`
- Contact sheet: `python studio/render/sheet.py <frames_dir> <out.jpg>`
- Run one task unattended: `scripts/loop.sh T-001 pipeline-dev`

## Film rules (from the Reels standard; the Critic and Reviewer enforce these)
1. Hook first. The joke or relatable comparison lands BEFORE any information, then the payoff and a direct question to the viewer, all in the first ~3 s. No scene-setting. Full five-beat hook structure in `docs/PIPELINE.md`.
2. Length: the live Draft demo film is 30–40 s with 8–10 lines (PLAN rev 2). A full film targets 60 s (65 s hard maximum) with 12 to 14 lines. Check the total after Voice, BEFORE rendering anything. If over 65 s, the Writer cuts middle lines (never the hook) and Voice regenerates.
3. Cinematic: genuinely different LOCATIONS that match what the voice says at that moment (many angles on one place still reads as one scene). Varied angles. Hard cuts. Every shot 2.5 to 5 s, average ~3.5 s. Check durations explicitly.
4. The first frame shows the subject the hook line talks about.
5. 9:16 frame: headline text in the top 17–24 %, captions at 76–82 %, the subject between them and never under text.
6. Voice: one file per line at natural speed, measured, then video timed to the audio. Gaps: 0.26 s default, 0.4–0.8 s at scene breaks. Never squeeze a line into a slot. Voice stays dry (no reverb, no ambience under it). Loudness -15.3 LUFS measured on the FINAL muxed MP4, not the pre-mux wav.
7. Numbers in English digits; everyday words. Live demo language: English. Hindi films are shown pre-made.
8. Every film carries an on-screen "AI-generated" label and a watermark. Never clone a real person's voice or face. One exception (T-049): the presenter may opt in to narration in their OWN voice, enrolled live from the microphone with a recorded consent file that the code checks; such films are labelled "AI voice, cloned with consent".
9. Realism comes from lighting, not model detail: practical lights, bloom, fog, depth, vignette, grain. Keep a fill light between camera and subject at night. No flat shapes standing in for real objects. Every idea is a physical prop.

## Engineering rules
- Every agent returns JSON that validates against `studio/schemas/*.json`. On invalid JSON, retry once with the validation error, then fail the step.
- The Critic is a separate call with its own prompt. It sees only the spec, the voice line and the contact sheet, never the builder's reasoning.
- Every external call (Claude, fal, ElevenLabs, Kokoro) goes through a cache in `jobs/_cache/` keyed by a hash of its input. A network failure must never blank the demo.
- Log cost (INR) and wall time per step to `jobs/<id>/cost.json`.
- One process. No auth, no migrations, no queue server, no Docker.
- Never commit `.env`. Never hard-code keys. Never read `.env` from an agent session.

## Definition of done for any task
Tests pass, schemas validate, the task's acceptance list is met, and (from Phase 1 on) `python -m studio.smoke` renders a film with the change in place. Only the reviewer sets a task to `done`.
