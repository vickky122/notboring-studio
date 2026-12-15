# kits/world

Places outside the office and the shop (T-060): a snowy hill viewpoint, a busy Indian street, a living room, the sky with weather, a park and a railway platform. Built because a film about "enjoying snowfall in Manali" was drawn with a chai stall: the studio had no other places.

Same contract as `kits/office` and `kits/hackathon`: `window.ready`, `setup(shot, {width, height})`, deterministic `renderAt(t)`, `window.KIT`, `KIT.presetPose`, `figureScreenBox`, `camera_offset`, the shared vendor import map (`../_template/vendor`), the headline band with `*amber*` words, the post chain (bloom, vignette, grain, handheld) and a fill light between camera and subject. Figures are the office kit's jointed figure with clothes (jacket, beanie or cap, scarf, backpack, steaming cup) and walk, jog and sit cycles. They are generic and faceless. Shop signs are plain words ("TAILOR", "SWEETS"). There are no brands and no real people.

## Files
- `scene.html`: the kit.
- `demo_shots.json`: 36 shots of 2.5 s, every scene with every camera it supports (90 s). It validates against `studio/schemas/shots.json` except that `target_seconds` is set to the schema maximum of 65. `location` is `free`: the schema has no world value and the kit does not read it.
- `contact_sheet.jpg`: start, middle and end frame of all 36 demo shots (rendered at t = 0, 1.0 and 2.0 s).

## When to use which scene (for the Director)
- `mountain_snow`: snow, snowfall, hills, mountains, winter trips, cold, Manali, Shimla, Kashmir, trekking, a hill station, hot chai in the cold, a snowman, a viewpoint.
- `city_street`: a busy Indian street or market, shops, traffic, an auto-rickshaw, a scooter, commuting, rush hour, a traffic signal, street lights, city rain at night, small business, crowds.
- `home_room`: at home, a living room, a sofa, watching TV, news or a match on the screen, a lazy Sunday, rain or snow seen through the window, making tea, a kettle, family time, staying in.
- `sky_weather`: science lines about weather with no people: how clouds form, why it rains, one raindrop, one snowflake, the sun, sunrise or sunset, the water cycle, monsoon, climate.
- `park_day`: a park, a garden, morning walk, jogging, fitness, a bench, fresh air, trees, a kite, birds, a picnic, a free day outdoors.
- `travel`: a railway station or platform, a train arriving, waiting, luggage, a departure board, a journey starting or ending, holidays, going home, delays.
- `space_moon`: the Moon, a landing, a lander or spacecraft, a satellite, a rocket, orbit, Chandrayaan, ISRO, NASA, planets. No figures.

No scene fits (a beach, a hospital, a classroom)? Pick the nearest one by mood, or use another engine. Do not ask for a scene id that is not in this list: it is an error.

## Picking a scene
Use only the existing kit_params keys: `time_of_day`, `props_on`, `props_off`, `screen_text`, `screen_sub`, `notes`. The scene and the weather come from the notes, as `key: value` pairs separated by `;`:

```json
"kit_params": { "time_of_day": "dusk", "props_on": null, "props_off": ["snowman"], "screen_text": null, "notes": "scene: mountain_snow; weather: snow" }
```

With no scene the kit shows `mountain_snow`.

### Notes keys
| key | values | default |
| --- | --- | --- |
| `scene` | `mountain_snow`, `city_street`, `home_room`, `sky_weather`, `park_day`, `travel`, `space_moon` | `mountain_snow` |
| `weather` | `snow`, `rain`, `clear`, `fog` | per scene, see the table below |

### time_of_day
`day`, `golden_hour`, `dusk`, `night`, in every scene. `null` means `day`. It sets the sky gradient, the sun or moon, fog colour, bloom, and how strongly the lamps glow (lanterns, street lights, shop fronts, lit windows, train headlights). Weather is separate, so `night` + `rain` or `dusk` + `snow` work.

### Weather
- `snow`: grey-white sky, falling snow, thicker haze.
- `rain`: dark grey sky, rain streaks, weak sun.
- `clear`: blue or coloured sky, sun disc and glow, drifting clouds, floating dust.
- `fog`: heavy haze, pale sky.

In `home_room` the weather is outside the window. In `sky_weather` it also picks the large falling subject (raindrop or snowflake) and the cloud colour. The ground turns white with `snow` in `mountain_snow` (always), `sky_weather`, `park_day` and outside the `home_room` window; it does not in `city_street` or `travel`.

## Scenes
| scene | what it is | default weather | cameras | screen_text / screen_sub |
| --- | --- | --- | --- | --- |
| `mountain_snow` | a hill viewpoint: snow ground, snow-capped pines, a wooden railing over a forested valley, distant peaks, a wooden chai stall with a lantern, a kettle and steam, a lamp post, a snowman, a snowy bench. A figure in a red jacket, yellow beanie and scarf holds a steaming cup. The stall keeper stands behind the counter. A walker with a backpack passes at the railing | `snow` | wide, closeup, overhead, low, tracking, pushin | not used |
| `city_street` | a street running away from the camera: shopfronts with shutters or open shelves, sign boards, awnings, crates of fruit, lit windows at night, electricity poles and wires, street lights, a traffic signal that cycles, a zebra crossing, a yellow auto-rickshaw driving toward the camera, a parked scooter, 5 figures (3 walking, one on the phone at the crossing, one with a cup at a shop) | `clear` | wide, closeup, overhead, low, tracking, pushin | not used |
| `home_room` | a living room: sofa with a figure sitting, TV on a console, rug, coffee table with a steaming cup, a window with curtains and a yard, trees and houses outside, a kitchen counter with a kettle and steam, fridge, floor lamp, picture frames, a plant, a second figure standing with a mug | `rain` | wide, closeup, overhead, low, tracking, pushin | `screen_text` = the TV screen (default `NOW PLAYING`, up to 2 lines). `screen_sub` = the red strip under it |
| `sky_weather` | no figures. Clouds made of soft round forms that grow during the shot and drift, the sun, low green hills and trees, birds. With `rain`, one large raindrop falls slowly; with `snow`, one large six-armed snowflake | `clear` | wide, closeup, low, tracking, pushin | not used |
| `park_day` | grass, a sand path, trees, flower bushes, a bench with a figure holding a cup, a jogger on the path, a walker, a figure flying a kite on a string, birds, a picnic blanket with a basket, a lamp post, green hills | `clear` | wide, closeup, overhead, low, tracking, pushin | not used |
| `travel` | a railway platform: tiled floor with a yellow line, tracks, a train with a red front rolling in and slowing, a canopy on columns with hanging lamps, a departure board, a clock, a yellow station name board, benches, suitcases and boxes, masts and overhead wires, 4 figures (one standing with a suitcase, one sitting, one walking, one pointing) | `clear` | wide, closeup, overhead, low, tracking, pushin | `screen_text` = the departure board, amber on black; use ` \| ` to split up to 3 rows (default `12951 \| CITY EXPRESS \| PF 3  ON TIME`). `screen_sub` = the station name board (default `CITY JUNCTION`) |
| `space_moon` | no figures. The Moon's grey surface with craters and rocks, a black sky of stars, the Earth above the horizon, a lunar lander descending on its engine plume and touching down in a ring of dust at the end of the shot, a satellite crossing the sky. The lander and satellite are NASA's models (Apollo Lunar Module, TDRS) when fetched with `python -m studio.assets prefetch`, else procedural stand-ins | `clear` (always) | wide, closeup, overhead, low, tracking, pushin | not used |

An unsupported camera (`overhead` in `sky_weather`, `pov` anywhere) is an error.

## Cameras
The headline zone is 0.17–0.24 of the frame height and the caption zone 0.76–0.82.

| scene | camera | what it shows |
| --- | --- | --- |
| mountain_snow | `wide` | stall on the left, the figure with the cup in the middle, pines, railing, snowman, peaks above |
| mountain_snow | `closeup` | the figure from the knees up with the steaming cup; head at about 0.37 |
| mountain_snow | `overhead` | top-down: stall roof, figure, walker, railing on white ground |
| mountain_snow | `low` | from the snow up to the figure, the stall and the peaks; the sun sits in frame at `golden_hour` and `dusk` |
| mountain_snow | `tracking` | lateral move past the stall and the figure |
| mountain_snow | `pushin` | from the wide view in to the figure |
| city_street | `wide` | down the street: both rows of shops, wires, the auto-rickshaw coming, zebra crossing in front |
| city_street | `closeup` | the figure on the phone at the crossing, scooter in the corner, shop shelves behind |
| city_street | `overhead` | the zebra crossing top-down; the auto-rickshaw enters at the end |
| city_street | `low` | road level: the auto-rickshaw drives at the camera, scooter at the right edge |
| city_street | `tracking` | along the footpath past the shopfronts, the figure with a cup, the scooter in front |
| city_street | `pushin` | down the street toward the traffic signal |
| home_room | `wide` | sofa and sitter on the left, TV, window, plant |
| home_room | `closeup` | the TV screen, readable, between the bands |
| home_room | `overhead` | sofa, sitter, rug and coffee table top-down |
| home_room | `low` | across the floor: sofa corner, TV, window |
| home_room | `tracking` | the standing figure with a mug at the kitchen counter, kettle steam, the window behind |
| home_room | `pushin` | past the standing figure up to the window and the weather outside |
| sky_weather | `wide` | the main cloud, smaller clouds, sun glow above, hills at the bottom |
| sky_weather | `closeup` | follows the large raindrop (`rain`) or snowflake (`snow`) as it falls; with `clear` or `fog` it frames the main cloud |
| sky_weather | `low` | looking up into the main cloud; with `rain` the streaks fall toward the camera |
| sky_weather | `tracking` | lateral move past the main cloud |
| sky_weather | `pushin` | toward the sun; best at `golden_hour` and `dusk` |
| park_day | `wide` | path, bench and sitter, jogger crossing, trees, kite at the top, picnic in the corner |
| park_day | `closeup` | the figure on the bench with a steaming cup |
| park_day | `overhead` | path, bench, picnic blanket top-down; the jogger crosses |
| park_day | `low` | over the grass to the bench; the jogger passes at the end |
| park_day | `tracking` | follows the jogger along the path |
| park_day | `pushin` | rises from the path to the kite above the trees |
| travel | `wide` | the platform: board and clock above, the figure with the suitcase, the train coming in on the left |
| travel | `closeup` | the departure board, readable at about 0.4, the platform and train below |
| travel | `overhead` | the platform edge, yellow line, tracks, the figure and suitcase top-down |
| travel | `low` | floor level past the suitcase and the standing figure, the board above, lamps receding |
| travel | `tracking` | lateral move along the platform as the train rolls in |
| travel | `pushin` | along the platform under the lamps to the board |
| space_moon | `wide` | the lander descending over the craters, plume firing, the Earth in the sky |
| space_moon | `closeup` | the lander's legs, ladder and engine, the plume hitting the ground |
| space_moon | `overhead` | top-down on the lander, its shadow and the dust ring growing |
| space_moon | `low` | from the ground up at the lander coming down, stars behind |
| space_moon | `tracking` | lateral move past the descending lander |
| space_moon | `pushin` | from far out in to the lander as it touches down, the Earth above |

`kit_params.camera` (a fixed pose) and `camera_offset` (dolly, height, pan, fov_delta) work as in `kits/_template`.

## Prop ids (`props_on` / `props_off`)
Everything is on by default, except `drop` and `flake`, which follow the weather.

| scene | ids |
| --- | --- |
| `mountain_snow` | `peaks`, `trees`, `railing`, `stall` (with the keeper), `steam` (kettle), `lamp`, `snowman`, `bench`, `walker`, `figures` |
| `city_street` | `zebra`, `signs`, `awnings`, `wires`, `lamps`, `signal`, `auto`, `scooter`, `figures` |
| `home_room` | `window`, `curtains`, `tv`, `sofa`, `rug`, `table`, `kitchen`, `steam` (kettle), `lamp`, `frames`, `plant`, `sitter`, `stander`, `figures` |
| `sky_weather` | `hills`, `clouds`, `birds`, `drop` (on with `rain`), `flake` (on with `snow`); `props_on` forces either one in any weather |
| `park_day` | `trees`, `flowers`, `bench`, `lamp`, `picnic`, `kite` (with its flyer), `birds`, `jogger`, `figures` |
| `travel` | `train`, `board`, `clock`, `nameboard`, `canopy`, `lamps`, `benches`, `luggage`, `wires`, `figures` |
| `space_moon` | `lander`, `plume`, `dust`, `satellite`, `earth`, `rocks` |

`figures` off hides every figure of the scene.

## Errors
A `console.error`, which makes the runner exit 1: an unknown scene, a camera the scene does not support, an unknown `time_of_day`, an unknown `weather`, a prop id that no scene has, an unknown `camera_offset` key. A prop id that belongs to another scene is a `console.warn` and is ignored. Unknown top-level kit_params keys are a `console.warn`.

## Determinism and speed
All motion is a function of t: falling snow and rain (positions wrap in a world-anchored box), dust, walking and jogging legs, steam puffs, drifting and growing clouds, the kite and its tail, birds, the auto-rickshaw, the traffic signal, the train, the clock. Randomness is seeded mulberry32 and `Math.random` is replaced. The canvases that are redrawn per shot (TV, departure board, station name, headline) are created with `willReadFrequently`.

Measured on an M4 Pro at 720x1280, 24 fps: 11.6 frames/sec for the full 2160-frame demo in one process (14.2 on the mountain shots alone). A re-render of 248 frames across 8 ranges, each started mid-shot, was byte-identical to the full render.

Transparent draw order is fixed by hand: weather particles have `renderOrder` 2 and glass (the window, the auto-rickshaw windshield) has `renderOrder` 5 with no depth write. Without this the rain behind the window appeared or vanished depending on which scene was rendered before.

## Known limits
- `mountain_snow` `overhead` is white on white: the stall's snowy roof barely separates from the ground.
- Standing figures in `wide`, `low` and `tracking` have their feet in or below the caption zone. Heads and hands stay between the bands.
- `home_room`: the sofa figure is seen from behind or from the side (it faces the TV). On `closeup` only the TV is in frame.
- `city_street`: the open shops are flat shelf pictures, large in `closeup` and `tracking`. Shop signs are readable only near the camera. Far towers are plain blocks. The road does not get wet or snowy.
- `sky_weather` clouds are clusters of round forms, a clay look rather than real vapour. `pushin` needs a low sun (`golden_hour` or `dusk`) to show the disc.
- `park_day` `pushin` ends on the kite with tree crowns filling the lower half.
- `travel`: the train has no visible passengers and does not stop fully inside 5 s. `overhead` shows the platform without the canopy roof (it is one-sided), only its beams.
- Figures hold a cup but no phone or kite reel; the phone pose is a raised hand.
- Night scenes are lit mainly by their lamps; areas far from a lamp are dark blue rather than black.
