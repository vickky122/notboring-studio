# kits/_template

The base every kit copies (built by T-004). A night desk corner: a seated jointed figure, a phone on a stand as the hero prop, a desk lamp, a laptop, a mug, books, a plant, and a window with a night city. It proves the lighting standard: PBR materials, shadow maps, practical lights (lamp spot + bounce, phone glow, moonlight through the window), a fill light between camera and subject, exp fog, bloom, vignette, film grain and handheld micro-movement.

The original Reels engine files were not available, so this was built from scratch.

## Files
- `scene.html`: the kit (Three.js r187, ES modules, no build step).
- `vendor/`: Three.js plus the addons it uses, copied from `node_modules/three` (MIT). There is no CDN, so renders work offline. Kits copied from here keep the import map `../_template/vendor/...`, which means they share this vendor folder.
- `demo_shots.json`: 7 shots of 3 s each, one per camera preset (21 s, draft tier = 24 fps = 504 frames). Validates against `studio/schemas/shots.json`.
- `contact_sheet.jpg`: the QC sheet of the demo (start, middle and end of every shot).

## Kit contract
- `window.ready`: a Promise that resolves (with `{ok, renderer}`) once the scene is built. It is defined before any module code runs.
- `window.setup(shot, {width, height}?)`: configures the scene for one shot from `shots.json` (camera preset, kit_params, headline). It can also resize the canvas. Call it whenever the shot changes.
- `window.renderAt(t)`: draws the frame at local time `t` seconds into the shot. It is deterministic: the same shot and t give the same pixels. Randomness is seeded (mulberry32, and `Math.random` is replaced by a seeded generator). There is no wall clock and no requestAnimationFrame.
- `window.KIT`: `{name, presets, timeOfDay}`.
- Resolution: the query params `?w=720&h=1280` (Draft) or `?w=1080&h=1920` (Standard/Hero), or `setup(shot, {width, height})`. `?guides=1` draws the text-zone lines, for debugging only.
- Camera presets (`shot.camera`): `wide`, `overhead`, `pov`, `closeup`, `low`, `tracking`, `pushin`. Moves run over `shot.seconds`. Handheld micro-movement is applied to all of them, with amplitude scaled by distance to the subject. An unknown preset falls back to `wide`.
- Headline: `shot.headline` is drawn in the canvas, centred in the 17–24 % zone on a soft navy plate, with auto-fit to 1 or 2 lines. Wrap words in `*...*` to show them in amber (e.g. `"Battery: *1%*"`). The 76–82 % zone stays empty because the Editor burns captions in there.

### kit_params (all optional)
| key | values | default |
| --- | --- | --- |
| `time_of_day` | `night` \| `dusk` \| `golden_hour` \| `day` (null = default) | `night` |
| `props` | `{figure, laptop, mug, books, plant, lamp, notebook, phone: bool}` | all true |
| `props_on`, `props_off` | lists of the same prop ids (the `studio/schemas/shots.json` form) | none |
| `screen_text`, `screen_sub` | text on the phone lock screen. `screen_text` is `main` or `main \| notification`: the part after the first ` \| ` becomes a notification card (`Title: body` is split into a bold title and body, up to 2 lines), no second part means no card. `screen_sub` is a small line under the main text, drawn only when set. No date is ever drawn (T-040) | `11:48`, no sub, no card |
| `camera` | `{pos:[x,y,z], target:[x,y,z], fov, up?}`: replaces the preset (static) | none |
| `camera_offset` | `{dolly, height, pan, fov_delta}`: relative nudge on top of the preset, see below | none |
| `seed` | int (handheld, figure motion, grain) | 1337 |
| `notes` | free text, ignored by the kit | none |

Fail loudly: an unknown `time_of_day`, an unknown prop id (in `props`, `props_on` or `props_off`) or an unknown `camera_offset` key is a `console.error`, and the runner exits 1 on any console error. Unknown top-level kit_params keys and unknown camera presets are a `console.warn` (the preset falls back to `wide`).

### camera_offset (the Critic's one-param fix)
Applied every frame on top of the preset pose (or `camera`), so the preset's move is kept. Each fix_note maps to ONE key:
| key | unit | meaning | fix_note |
| --- | --- | --- | --- |
| `dolly` | metres | along the view line; `+` = closer to the target, `-` = further back (never closer than 0.12 m) | "closer" `+0.3`, "further back" `-0.5` |
| `height` | metres | added to camera y; the target stays put, so the camera tilts to keep the subject | "lower" `-0.2`, "higher" `+0.2` |
| `pan` | degrees | turns the aim about the camera's up axis; `+` = aim further right, `-` = left | "subject too far left" `-5` |
| `fov_delta` | degrees | added to fov (clamped 12..100); `+` = wider, `-` = tighter | "wider" `+8`, "tighter" `-6` |

`window.KIT.presetPose(name, u, offset?)` returns the pose for a preset at normalised time u, with an optional offset, so a builder can check a nudge without rendering. `window.figureScreenBox()` returns the figure's screen box `{x0,x1,y0,y1}` (frame fractions, y from the top; null if not in frame) for the last `renderAt`: a cheap check that the subject is clear of the 17–24 % and 76–82 % zones.

### Preset default poses (metres, world space; u = 0 -> u = 1 over the shot)
Room: floor y = 0, back wall z = -2.2, desk top y = 0.785, phone focus P = (0.17, 0.875, -1.6), chair (0.15, 0, -0.83), head about (0.15, 1.22, -1.01).
| preset | pos (u=0 -> u=1) | target (u=0 -> u=1) | fov | figure in frame (y fraction) |
| --- | --- | --- | --- | --- |
| `wide` | (1.90, 1.55, 1.57) -> (1.78, 1.55, 1.57) | (0.00, 0.98, -1.53) | 56 | 0.41–0.78 (shoes touch the caption zone) |
| `overhead` | (0.19, 2.62, -1.40) -> (0.19, 2.62, -1.35), up = -z | (0.17, 0.785, -1.40) | 52 | 0.42–0.87 (top-down; arms reach the phone) |
| `pov` | (0.15, 1.22, -1.05) -> (0.15, 1.22, -1.07), head hidden | (0.17, 0.835, -1.58) | 46 | out of frame |
| `closeup` | (0.29, 0.985, -1.10) -> (0.26, 0.985, -1.10) | (0.17, 0.86, -1.60) | 32 | out of frame |
| `low` | (1.95, 0.22, 1.09) | (0.10, 0.63, -1.10) -> (0.10, 0.66, -1.10) | 58 | 0.27–0.71 |
| `tracking` | (1.80, 1.20, 1.97) -> (0.70, 1.20, 1.97) | (0.27, 0.68, -1.20) -> (0.03, 0.68, -1.20) | 48 | 0.27–0.72 |
| `pushin` | (1.65, 1.35, 1.17) -> (0.90, 1.30, -1.00), eased, swings 1.3 m right mid-move | (0.25, 0.70, -1.25) -> (0.17, 0.905, -1.60) | 50 -> 24 | start 0.25–0.74, end only a hand below 0.88 |

`low`, `tracking` and `pushin` were re-aimed in T-030 so the figure stays clear of the caption zone. Known limit: in the middle of `pushin` the camera passes beside the figure, so its legs cross the lower third for about 1 s (start and end frames are clean).

## Rendering
```bash
node studio/render/three_runner.mjs kits/_template kits/_template/demo_shots.json <out> --from 0 --to 629 [--fps 30] [--width 720 --height 1280 | --tier draft]
python studio/render/sheet.py <out> sheet.jpg            # uses <out>/manifest_*.json written by the runner
python studio/render/sheet.py --shots shots.json --frames <out> sheet.jpg   # fallback when there is no manifest
```
The runner serves the `kits/` folder on a local port, opens a single headless Chromium page (GPU via ANGLE/Metal), maps each global frame f to time f/fps and then to the shot that contains it (first frame of a shot = ceil(start*fps - 1e-9)), calls `setup` when the shot changes, then `renderAt(local t)`, and writes `<out>/%05d.png` numbered by global frame. fps: `--fps`, else the tier's fps from `studio/tiers.json` (draft 24), else 30. Any page error or `console.error` fails the run (exit 1), right after the `setup` that caused it; if the kit never becomes ready, the collected page errors are printed. Speed measured on an M4 Pro: about 12 frames/sec at 720x1280 and about 7 frames/sec at 1080x1920 per process; run several processes on split frame ranges (`scripts/bench_render.sh`, RENDER_PROCS in docs/decisions.md).

## Making a new kit
1. Run `cp -r kits/_template kits/<name>`. Leave `vendor/` out of the copy: the import map already points at `../_template/vendor`.
2. Replace the set and props, but keep the contract, the lighting rig (practical lights, fill light, fog, bloom, grade) and the presets. Re-aim the presets at your subject.
3. Render all 7 presets, build a contact sheet, open it and look at it, then fix dark or empty frames, cropping, occlusion and text collisions before you hand the kit over.
