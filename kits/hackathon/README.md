# kits/hackathon

The set for the film about the hackathon itself (T-052): the event floor by night and by day, the canteen, DJ night, the judging stage and a trophy scene. It is used only by storyboard films (T-053). It is **not** registered in the live KITS list.

Same contract as `kits/office`: `window.ready`, `setup(shot, {width, height})`, deterministic `renderAt(t)`, `window.KIT`, `KIT.presetPose`, `figureScreenBox`, `camera_offset`, the shared vendor import map (`../_template/vendor`), the headline band with `*amber*` words, the post chain (bloom, vignette, grain, handheld) and a fill light between camera and subject. Figures are built from the office kit's jointed figure, turned into a factory: generic, faceless, varied by shirt colour and pose. Brand feel is colour only (blue `#007CFF`, pink `#FF507E`, navy `#001333`, yellow `#FFD43F`). There are no logos and no real people.

## Files
- `scene.html`: the kit.
- `demo_shots.json`: 34 shots of 2.5 s, one per scene and camera (85 s at 24 fps = 2040 frames). It validates against `studio/schemas/shots.json`; `target_seconds` is set to the schema maximum of 65 although the demo is longer.
- `contact_sheet.jpg`: start, middle and end frame of all 34 demo shots.

## Picking a scene
Use only the existing kit_params keys: `time_of_day`, `props_on`, `props_off`, `screen_text`, `screen_sub`, `notes`. The scene comes from the notes: `"notes": "scene: stage"`. Notes are `key: value` pairs separated by `;`, for example `"scene: stage; judges: Judge 1 | Judge 2 | Judge 3; pens: moving"`. With no scene the kit shows `floor_night`. `location` is not read by the kit (the schema has no hackathon value; the demo uses `office`).

| scene | what it is | cameras | time_of_day | screen_text / screen_sub | notes keys |
| --- | --- | --- | --- | --- | --- |
| `floor_night` | open office floor at night: 5 desk clusters, 13 figures at glowing laptops, one asleep, one at the whiteboard, energy drinks, sticky notes, 2 desk lamps, bunting, wall clock, countdown screen, city lights in the window | wide, closeup, overhead, low, tracking, pushin | `night` (default), `dusk`, `golden_hour`, `day` | `screen_text` = the countdown wall screen (default `06:42:10`). `HH:MM:SS` counts down with t; any other text is shown as is. `screen_sub` = the small label above it (default `Time left`) | `clock: HH:MM` sets the wall clock (default 02:10). `laptop: <text>` puts a text block on the coder's laptop |
| `floor_day` | the same floor in morning light, coffee cups in place of energy drinks | same six | `day` (default), others as above | as above (default `00:59:30`) | as above (clock default 09:40) |
| `canteen` | buffet counter with 3 chafing dishes and steam, plate stack, bread, chai urn with cups, pendant lamps, menu chalkboard, a server, a queue of 4, cafe tables | wide, closeup, overhead, low, tracking, pushin | follows the meal; `night` forces the night look, any other value the day look | not used | none |
| `dj_night` | the floor with the desks cleared: DJ booth with decks, mixer, laptop and LED bars, 2 speakers on stands, a DJ, 6 dancers with raised arms, the typing dancer, a disco ball, 4 moving coloured spots with beams | wide, closeup, low, tracking, pushin | ignored | `screen_text` still drives the countdown screen on the back wall | `clock: HH:MM` |
| `stage` | hall with a stage: presenter beside a big screen, 3 judges seated in the foreground seen from behind, each with a name card, a scorecard and a pen, audience silhouettes | wide, closeup, overhead, low, tracking, pushin | ignored | `screen_text` = the big screen (default `DEMO DAY`, up to 3 lines). `screen_sub` with ` \| ` in it = judge names, if there is no `judges:` note | `judges: A \| B \| C` = name cards (default `Judge 1..3`). `pens: moving` = all 3 judges write, pens wobble |
| `trophy` | the same hall: gold cup on a plinth, 3 cheering figures, confetti | wide, closeup, low, tracking, pushin | ignored | `screen_text` = the winner line under "WINNER" (default `Team No Cap`) | none |

An unsupported camera (`overhead` in `dj_night` or `trophy`, `pov` anywhere) is an error.

## Prop ids (`props_on` / `props_off`)
Everything is on by default except the four marked "off".

| id | scene | default | what it does |
| --- | --- | --- | --- |
| `breakfast`, `lunch`, `dinner`, `pizza` | canteen | `lunch` | the meal, in `props_on` only: food colours, toast or roti or pizza boxes, the menu board text, and day (breakfast, lunch) or night (dinner, pizza) light |
| `untouched` | canteen | off | a dining table with 3 full plates, glasses and an open laptop where the queue stood; the queue is hidden. `overhead` then frames this table |
| `napkin` | floor, canteen | off | a napkin with a pen sketch of boxes and arrows, and a pen: on the front desk (floor) or on the `untouched` table (canteen, needs `untouched`) |
| `white_screen` | floor | off | the coder's laptop shows a blank white screen (the crash) |
| `error_screen` | floor | off | the coder's laptop shows one red block reading `ERROR` (or the `laptop:` note text) |
| `sleeper` | floor | on | the figure asleep on the front desk |
| `countdown` | floor, dj_night | on | the wall screen |
| `clock`, `whiteboard`, `sticky`, `bunting` | floor, dj_night | on | wall clock, whiteboard, sticky notes, bunting |
| `cans` | floor | on at night, off by day | energy-drink cans and the crate |
| `coffee` | floor | on by day, off at night | paper coffee cups |
| `typing_dancer` | dj_night | on | the coder at a high table, one arm up, the other hand on a laptop |
| `discoball` | dj_night | on | the disco ball |
| `queue` | canteen | on | the 4 queue figures |
| `steam`, `urn`, `menu` | canteen | on | steam puffs, chai urn, menu chalkboard |
| `namecards`, `scorecards`, `audience` | stage | on | tent name cards, scorecard sheets with pens, audience silhouettes |
| `trophy`, `confetti` | trophy | on | the cup, the confetti |
| `figures` | all | on | every figure of the scene |

The scorecards carry empty boxes and grey bars only: no scores, no text.

## The three protagonists
They keep their shirt colour in every scene:
- **Coder, blue**: the near seat of the front desk cluster on the floor, back to the camera, with his laptop screen toward it. He is the typing dancer in `dj_night`, the presenter on the `stage`, and first in the canteen queue.
- **Designer, pink**: the far seat of the front cluster, facing the camera. A dancer in `dj_night`, third in the canteen queue.
- **Optimist, yellow**: stands beside the front cluster holding a yellow mug. A dancer in `dj_night`, second in the canteen queue.

No other floor figure wears those three colours.

## Cameras
Figure box = top and bottom of all visible figures as frame fractions at mid-shot (`figureScreenBox`, joint centres). The headline zone is 0.17–0.24 and the caption zone 0.76–0.82.

| scene | camera | what it shows | figure box (y) |
| --- | --- | --- | --- |
| floor | `wide` | the whole floor from a high angle; clock, countdown, whiteboard and window sit at 0.27–0.43 | 0.37–0.85 |
| floor | `closeup` | over the coder's shoulder onto his laptop screen, the sleeper beside it, the designer behind | fills the frame |
| floor | `overhead` | the front cluster from above: coder, designer, sleeper, lamp, napkin | 0.22–0.77 |
| floor | `low` | low angle past the coder along the front desk | 0.31–0.91 |
| floor | `tracking` | lateral move across the floor | 0.34–0.89 |
| floor | `pushin` | over the desks to the countdown screen, which fills the frame at the end | 0.50–0.98, none at the end |
| canteen | `wide` | counter, steam, queue, urn, menu | 0.37–0.79 |
| canteen | `closeup` | the chafing dishes with steam, hands reaching in | hands only |
| canteen | `overhead` | the counter top-down, or the `untouched` table | arms only |
| canteen | `low` | low angle along the counter and queue | 0.23–0.86 |
| canteen | `tracking` | lateral move at the urn end of the counter | 0.36–0.88 |
| canteen | `pushin` | in to the chai urn and cups | 0.31–0.74 |
| dj_night | `wide` | booth, speakers, dancers, lights, disco ball | 0.38–0.86 |
| dj_night | `closeup` | the DJ at the decks and laptop | 0.29–1.0 |
| dj_night | `low` | the typing dancer and his laptop in the foreground, dancers behind | 0.20–0.90 |
| dj_night | `tracking` | lateral move behind the dancers | 0.37–0.97 |
| dj_night | `pushin` | toward the booth through the crowd | 0.39–0.98 |
| stage | `wide` | screen 0.31–0.48, presenter 0.42–0.58, judges 0.60–0.74, audience heads below 0.84 | 0.42–0.80 |
| stage | `closeup` | the 3 judges from behind with all 3 name cards readable at 0.50–0.56; the screen is at the top, partly under the headline | 0.15–0.72 |
| stage | `overhead` | the judges' table top-down: scorecards, pens, name cards | 0.44–0.61 |
| stage | `low` | low angle past the right-hand judge to the screen and presenter | 0.34–0.85 |
| stage | `tracking` | lateral move behind the judges | 0.42–0.86 |
| stage | `pushin` | over the judges to the screen and presenter | 0.49–0.77 |
| trophy | `wide` | screen, cup on the plinth, winners, confetti | 0.46–0.93 |
| trophy | `closeup` | the cup | cup only |
| trophy | `low`, `tracking`, `pushin` | the plinth and cup with the winners | 0.26–0.95 |

`kit_params.camera` (a fixed pose) and `camera_offset` (dolly, height, pan, fov_delta) work as in `kits/_template`, but they are not in the storyboard schema's key list for every runner, so prefer the presets.

## Errors
A `console.error`, which makes the runner exit 1: an unknown scene, a camera the scene does not support, an unknown `time_of_day`, an unknown prop id, a meal id outside the canteen, an unknown `camera_offset` key. Unknown top-level kit_params keys are a `console.warn`.

## Determinism and speed
All motion is a function of t: typing hands, breathing, the dance loop at 120 bpm, DJ spots and beams, LED bars, disco specks, steam, confetti, pen wobble, the clock's second hand, the countdown. Randomness is seeded mulberry32 and `Math.random` is replaced. The canvases that are redrawn (countdown, laptop, menu, big screen, name cards, headline) are created with `willReadFrequently`, because Chrome otherwise moves a canvas from GPU to CPU raster after a few uploads and the text then differs by 1 LSB depending on how many frames came before.

Measured on an M4 Pro at 720x1280, 24 fps: 10.3 frames/sec for one process, 9.2–9.3 each for two in parallel. A re-render of 114 frames across 10 ranges, started mid-shot, was byte-identical to the full render.

## Known limits
- Standing figures in `wide`, `low` and `tracking` have their feet in or below the caption zone. Heads and hands stay between the bands.
- `closeup` on the floor crops the designer's head under the headline; the laptop screen is the subject.
- The presenter stands and gestures. He does not walk.
- Only the coder's laptop changes (`white_screen`, `error_screen`, `laptop:`). The whiteboard drawing is fixed.
- `dj_night` walls stay fairly bright under the moving spots.
- `stage` `low` over-lights the nearest name card.
- The canteen `closeup` is hazy at the bottom from steam near the lens.
