# kits/shop

An Indian kirana / chai-stall counter at night, seen from the street (T-022). It is copied from `kits/_template` and keeps the same contract (`window.ready`, `setup`, `renderAt`, `KIT`, `KIT.presetPose`, `figureScreenBox`, `camera_offset`, seeded determinism) and the same lighting rig and post chain (practical lights, fill light between camera and subject, exp fog, bloom, vignette, grain, handheld). There is no `vendor/` folder: the import map points at `../_template/vendor`.

## The set
- **Hero prop: a UPI QR standee** (`qr`) on the counter, angled toward the customer. It is a real object: a black base, a back leg, a white plate with an acrylic face, and a canvas texture with "SCAN & PAY", a seeded QR-style matrix with finder squares, a "UPI" badge and `ramuchai@upi`. The plate is 14 x 20 cm, about the size of a phone scan target.
- **Shopkeeper** (`shopkeeper`): a standing jointed figure behind the counter in a kurta, with grey hair, a moustache and a red check gamchha on his shoulder. He leans on the counter and holds out a glass of chai.
- **Customer** (`customer`): a standing jointed figure in front of the counter in a teal hoodie and jeans, with a backpack. They hold a phone up to the QR plate. The phone's screen faces their eyes and its camera faces the plate.
- **Phone** (`phone`): a payment-success screen. `screen_text` (default `Paid Rs 20`) is the big line and `screen_sub` (default `to Ramu Chai Stall`) is the line under it. Under that: a receipt card (UPI Ref No., Time `9:41 PM`, From; no calendar date) or, when `screen_text` is `main | notification` (T-040), a notification card with the part after the first ` | ` (`Title: body` split into bold title and body) in place of the receipt.
- **Shelves** (`shelves`): seeded packets, glass jars, bottles and soap boxes. Sachet strips hang on the left wall and a rate-list chalkboard sits above the shelves (`menu`).
- **Counter**: a blue painted body with yellow stripes, a wooden top, sachet strips clipped to the front and a "UPI ACCEPTED" sticker. On top: biscuit jars (`jars`), a stove with a blue flame and an aluminium kettle (`kettle`), and a tray of cutting-chai glasses (`glasses`).
- **Practical lights**: a hanging green-shade bulb over the counter (the shadow-casting key) and two strings of warm bulbs (`lights`), one under the signboard and one along the top shelf, each backed by point lights. The stove flame and the phone also glow.
- **Front**: the signboard "RAMU CHAI & GENERAL STORE" (`sign`), a rolled-up shutter drum, pillars, and two neighbouring shops with their shutters down. Out on the street there is a wooden bench and a red crate of soda bottles (`bench`).

## Differences from the template
| | _template | shop |
| --- | --- | --- |
| figures | 1 seated | 2 standing: `shopkeeper`, `customer` |
| prop ids | figure, laptop, mug, books, plant, lamp, notebook, phone | shopkeeper, customer, figure (switches both people), qr, phone, shelves, jars, kettle, glasses, lights, sign, menu, bench |
| screen_text / screen_sub default | `11:48` / none (no date, no card) | `Paid Rs 20` / `to Ramu Chai Stall` |
| key practical | desk lamp | hanging bulb over the counter, plus string lights |
| `figureScreenBox(which)` | no argument | `'shopkeeper'`, `'customer'` or nothing (the union of both). The shopkeeper's body below the counter top is skipped when the camera is on the street side, because the solid counter hides it. |
| seed default | 1337 | 2024 |

Prop ids are free strings in `studio/schemas/shots.json` (`props_on`/`props_off` are string arrays), so all of them validate. `screen_sub` is not in the schema's kit_params, so the Director can only set `screen_text`; the kit default fills in the sub line.

## Camera presets (re-aimed with figureScreenBox, 720x1280)
Layout: the counter top is at y = 0.95 and its front face at z = -0.3. The QR plate centre QF is about (-0.15, 1.065, -0.42). The shopkeeper stands at (0.14, 0, -1.2) and the customer at (-0.44, 0, 0.2), facing the plate.

| preset | what it shows | figure box (y fraction) |
| --- | --- | --- |
| `wide` | the shop front from the street: sign, string lights, shopkeeper, customer scanning, bench | shopkeeper 0.35–0.50, customer 0.35–0.74 |
| `overhead` | high angle along the counter: jars, QR plate, the phone from the left, the chai hand from the right | **fails QC**, see below |
| `pov` | the customer's eyes: the "Paid Rs 20" phone screen with the QR plate behind it | customer hand 0.52–0.69. The shopkeeper's torso is background and crosses the headline zone. |
| `closeup` | the QR standee, centred, with the shelves out of focus behind it | the shopkeeper's chai hand is only an edge sliver, 0.31–0.49 |
| `low` | low angle up at the counter and string lights | **fails QC**, see below |
| `tracking` | a lateral truck along the counter, shopkeeper with the kettle | shopkeeper 0.31–0.55. At the end, a sliver of the customer appears at the left edge. |
| `pushin` | from a medium shot of the shopkeeper to a tight shot of the QR plate. The path swings 0.6 m right and the aim lifts 0.2 m mid-move, so his head stays below the headline zone. | 0.25–0.74 all through the move |

A standing customer's whole body (1.75 m) cannot fit inside 24–76 % at counter distance. So `low`, `tracking` and `pushin` keep the customer out of frame, and only `wide` shows them full length.

## Open QC issues (T-022 is BLOCKED after 3 fix rounds)
- `overhead`: the bottom third is a white haze. Cause: the glass tray (`glasses`) is right under the camera; the haze clears with `props_off: ["glasses"]`. Also, the QR plate is seen edge-on from this angle. Proposed fix: move the tray to x ≈ 0.65 or out of this view, and re-aim from above the customer's side so the plate face reads.
- `low`: the camera at (1.25, 0.35, 0.75) sits on top of the soda crate, so huge bottle caps fill the lower half. Proposed fix: go back to the round-2 pose (`pos (0.8, 0.3, 1.7)`, `target (0.15, 1.25, -0.9)`), which looked clean, or move the crate to the left pillar.

## Rendering
```bash
node studio/render/three_runner.mjs kits/shop kits/shop/demo_shots.json <out> --width 720 --height 1280
python studio/render/sheet.py <out> kits/shop/contact_sheet.jpg
```
`demo_shots.json` has 7 shots of 3 s each, one per preset (location `shop`, engine `3d`). It validates against `studio/schemas/shots.json`. At draft 24 fps that is 504 frames, which render in about 41 s at 12 fps on an M4 Pro.
