# kits/office

An after-hours open-plan office desk (T-007), copied from `kits/_template`. A seated jointed figure in an office shirt works at a desk: a monitor and a phone on a stand both show `screen_text`, with a keyboard and mouse, a mug, a water bottle, a legal pad, a paper tray and an LED desk lamp. Around the desk: a fabric cubicle partition with sticky notes and a pinned calendar, a whiteboard ("Q4 PLAN", a bar chart, "9 AM!"), a filing cabinet with binders and a small plant, a ceiling LED panel, a mesh office chair on casters, carpet tiles, and a big mullioned window with a roller blind and a city skyline that changes with `time_of_day`.

The kit contract, `camera_offset`, the rendering commands and the fail-loudly rules are the same as in `kits/_template/README.md`. This kit has no `vendor/` folder of its own: the import map points at `../_template/vendor`.

## Files
- `scene.html`: the kit.
- `demo_shots.json`: 3 shots of 5 s each (wide, closeup on the phone, overhead desk), `location: "office"`, 15 s, draft. Validates against `studio/schemas/shots.json`.
- `qc_shots.json`: 7 shots of 3 s each, one per camera preset, at mixed times of day (night, dusk, day, golden hour) and with different screen texts. Also validates.
- `contact_sheet.jpg`: the QC sheet of `qc_shots.json` (all 7 presets: start, middle and end of each).
- `demo_sheet.jpg`: the QC sheet of `demo_shots.json`.

```bash
node studio/render/three_runner.mjs kits/office kits/office/qc_shots.json <out> --width 720 --height 1280
python studio/render/sheet.py <out> sheet.jpg
```

## What differs from _template
| | _template (living room) | office |
| --- | --- | --- |
| Set | plaster walls, wood floor, rug, book shelf, framed print, floor plant | painted walls, carpet tiles, acoustic ceiling tiles, cubicle partition, whiteboard, filing cabinet + binders, plant on the cabinet |
| Window | 1.3 x 1.0 m, one city texture tinted per time of day | 1.85 x 1.5 m with mullions, transom, sill, glass sheen and a roller blind. One seeded skyline drawn three ways: night (lit windows, red beacons, moon), dusk (used for dusk and golden hour: low sun, warm haze), day (blue sky, clouds, glass towers) |
| Desk | wood desk, hanging drawer | grey-oak laminate top on metal T-legs, modesty panel, drawer pedestal on castors |
| Screens | laptop shows code; the phone shows `screen_text` | monitor (an inbox: `screen_text` large, `screen_sub` in amber) and phone lock screen both show `screen_text`. Auto-fit: 1 to 2 lines on the monitor, 1 to 3 on the phone, so 60-character texts stay legible |
| Practical lights | lamp spot + bounce, phone glow, moonlight | the same, plus a monitor glow and a ceiling LED panel with a soft down-light (dimmed at night: x0.45). The lamp spot is 1.3 (template 2.0) because the desk is lighter than the template's wood |
| Chair | four-leg wooden chair | five-star base on casters, gas lift, see-through mesh mid-back, armrests |
| Figure | yellow sweater, bare forearms, both hands by the phone | blue long-sleeve shirt, dark trousers, brown shoes; left hand by the phone, right hand on the keyboard |

### kit_params differences
- `screen_text` default: `Deadline: 9 AM`, with the sub line `Q4 report, 3 slides left`. When a shot sets `screen_text` but no `screen_sub`, there is no sub line (no date: it goes stale). `screen_text` may be `main | notification` (T-040): the phone draws a notification card with the part after the first ` | ` (`Title: body` becomes a bold title and body; up to 2 lines of body), and the monitor and phone big text use only the first part. No second part, no card. Nothing is hard-coded on the phone any more.
- Prop ids (`props`, `props_on`, `props_off`): `figure, monitor, phone, mug, bottle, lamp, notebook, keyboard, books, plant, cabinet, whiteboard, partition, panel`. `laptop` is accepted as an alias of `monitor`, so every `_template` prop id is accepted and a shot list written for `_template` still renders. `books` = the binders, `notebook` = the legal pad and paper tray, `panel` = the ceiling light. Hiding `cabinet` also hides the binders and the plant on top of it. Unknown ids are still a `console.error` (the runner exits 1).

### Camera presets (re-aimed with `figureScreenBox()`)
Numbers come from `figureScreenBox()` and `window.propScreenBox(id)`, an office-kit QC helper that returns a prop's UNCLIPPED screen box (values below 0 or above 1 mean the prop is cropped). The room, desk, chair, phone and head positions match the template, so `pov`, `low` and `tracking` keep the template's poses. Changes:
| preset | change | figure in frame (y fraction) |
| --- | --- | --- |
| `wide` | target y 0.98 -> 0.86 | 0.38-0.75 (template 0.41-0.78: the shoes touched the caption zone) |
| `overhead` | camera y 2.62 -> 2.74, centred 0.28 m nearer the chair, fov 52 -> 72 | 0.32-0.64 (template 0.42-0.87); lamp x 0.01-0.32 and monitor x 0.40-0.94 fully in frame, the monitor's text line at about y 0.12, above the headline zone |
| `closeup` | fov 32 -> 40, aimed 1 cm below the screen centre | figure out of frame; phone + glowing base 0.26-0.74 |
| `low` | unchanged | 0.27-0.71 |
| `tracking` | unchanged | 0.26-0.72 |
| `pushin` | rises 0.6 m mid-move; end pose (0.80, 1.30, -1.12), fov 50 -> 29, aimed 2 cm above the phone | start 0.26-0.74; end: phone 0.35-0.76, only a sleeve at 0.81 and below |

Known limit, same as the template's but smaller: in the middle of `pushin` (u 0.35-0.8) the camera passes beside the figure, so its legs or forearm cross the caption zone for about 1 s (lowest point 0.87, template 0.93). The start and end frames are clean.
