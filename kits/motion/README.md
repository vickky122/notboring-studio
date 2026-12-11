# kits/motion

Motion cards for `engine: "motion"` shots (T-013). It uses the same contract as `kits/_template` and the same runner (`studio/render/three_runner.mjs`), and needs no new install. All layout is drawn on a 2D canvas, so the type stays crisp. Three.js (from the vendored `../_template/vendor`) only runs the final grade pass: vignette and film grain.

Brand look: dark navy gradient, amber accent, big bold type, two drifting light pools, slow dust motes and a drifting dot grid. Something moves in every frame; the content never holds still for more than 1 s.

## Layouts
| layout | what it draws | text source |
| --- | --- | --- |
| `kinetic` (default) | Word-by-word pop-in (ease-out-back), reveal over ≤60 % of the shot, then a slow push-in. `*word*` and any word with a digit show in amber with an underline sweep. | `kit_params.screen_text` > a quoted phrase in `prompt` > a quoted phrase in `subject` > `headline` (shown big in the body, and the headline band is skipped). `prompt` and `subject` are briefs and are never shown verbatim. With none of these, a generic **mark** card is drawn: pulsing amber rings and a sweeping amber line. Long hyphenated words may break after a hyphen; any word still wider than the frame shrinks to fit. |
| `countup` | A big amber number counts from 0 (ease-out-expo over ~55 % of the shot) inside a progress ring with an orbiting spark and rotating ticks, then pulses. A long unit (`crore`) sits under the number, a short one (`s`, `%`) beside it. The rest of the text becomes a label under the ring. | The first number found in `screen_text`, a quoted phrase in `prompt`, `prompt`, `headline`, then `subject`. Handles `₹`/`Rs`/`$`, comma grouping (en-IN), decimals and units. Ranges (`2-5 days`, `2 to 5 days`, `10–20%`) render as `2–5` with only the first number counting. The label is one line only: it shrinks, then ellipsizes, so it never reaches the caption band. With no number, it falls back to `kinetic`. |
| `steps` | 2–4 labelled nodes stacked vertically with numbered badges and flowing dashed connectors. An amber envelope packet travels down the connectors (never over a label), lights each node it passes, flashes on arrival and loops. | `screen_text` split on `->`, `→`, `=>`, `>` or `\|` (for example `App -> NPCI -> Bank -> Shop`). Default: App, NPCI, Bank, Shop. |

### How a shot picks a layout
1. `layout: <kinetic|countup|steps>` (or `layout=...`) in `kit_params.notes`.
2. The same tag in `shot.prompt`.
3. `steps` if `kit_params.screen_text` contains an arrow (`->`, `→`, `=>`). Bare words like "flow" or "step" do not switch layouts.
4. Otherwise `kinetic`. The fixture prompts ("Kinetic type layout; ...") land here.

`kit_params` may be `null` (as the schema expects for motion shots). The kit then reads `prompt` and `subject` only.

## Contract notes
- `window.ready`, `window.setup(shot, {width, height})` (returns `{layout, width, height}`), `window.renderAt(t)`, `window.KIT = {name:'motion', layouts}`. It is deterministic: everything is a pure function of `t` plus a seeded RNG (`kit_params.seed`, default 1337, also used when it is not a finite number, + shot id). Out-of-order frames are pixel-identical to sequential ones.
- `shot.camera` is ignored. Every layout has its own gentle motion (push-in, drift, ring spin), so a preset adds nothing here.
- Zones (film rule 5): `shot.headline` is drawn in 17–24 % on a navy plate (same style as the template, `*word*` = amber). The subject stays inside 27–73 %. 76–82 % stays empty for the Editor's captions. The first frame already shows the subject: the first word, all nodes, and the ring with its label.
- The "AI-generated" label and the watermark (film rule 8) are left to the Editor, which burns them on every shot.
- Debug: `scene.html?layout=steps&text=A->B->C&headline=Hi&guides=1`.

## Rendering
```bash
node studio/render/three_runner.mjs kits/motion kits/motion/demo_shots.json <out> --tier draft
python studio/render/sheet.py <out> kits/motion/contact_sheet.jpg --cols 5 --tile 260
```
`demo_shots.json` has 6 shots (21.5 s), including a range countup `2-5 days for the refund`. The original 5 are: kinetic with `screen_text` and highlights, countup `₹470 crore stuck every day`, steps `App -> NPCI -> Bank -> Shop`, countup from a quoted prompt (`"2 s to send the message"`, `kit_params: null`), and a fixture-style shot with no text (generic mark card). `contact_sheet_fixture.jpg` shows the 7 motion shots from `tests/fixtures/shots_valid.json`. It validates against `studio/schemas/shots.json`. Speed on an M4 Pro: about 14 frames/sec at 720x1280. The draft tier now renders at 24 fps.
