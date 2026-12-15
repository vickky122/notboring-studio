# No Cap Studios

📲 **Watch the reels on Instagram: [@notboring.vicky](https://www.instagram.com/notboring.vicky/)** (Everyday System Design: 3D Hinglish system-design explainers and interview puzzles made with this engine)

An AI film studio: one prompt in, one finished 9:16 short film out. A team of agents (Writer, Voice, Director,
Scene builder, Critic, Editor) makes the film; the Critic rejects weak shots and the Scene builder re-renders them
with the Critic's fix note, live on a dashboard.

![Frames rendered by the engine: snow, rain, a chai shop, a UPI payment, an office, a train platform, a living room, and a room built from fetched CC0 assets](docs/img/gallery.jpg)

![The dashboard: the Critic rejects shot 1 and the Scene builder re-renders it](web/screenshot_critic_reject.png)

## How a film is made
```
prompt -> Writer -> Voice -> Director -> Scene builder -> Critic -> Editor -> MP4
                     (audio first:        3D kit | motion card    rejects weak shots,
                      shots are cut       | generated clip        max 2 retries each)
                      to measured voice)
```
- **Voice before pictures.** Every line is voiced and measured first; shots are timed to the real audio.
- **3D scenes in the browser.** Three.js kits render each frame deterministically (`renderAt(t)`) in headless Chrome.
- **A separate Critic.** It sees only the spec, the line and a contact sheet, never the builder's reasoning.
- **Free assets on demand.** `python -m studio.assets` searches and fetches CC0 models, HDRIs, textures and stock
  video, and logs every licence and credit ([docs/ASSETS.md](docs/ASSETS.md)).
- **Offline by default.** Kokoro voice and open-weight engines; paid providers are opt-in and budget-capped.

Built for an AI-native hackathon (track: The Creator), Dec 2026. The same engine now makes the reels on the
Instagram page above: Hinglish voice, 3D scenes, captions and the final mix.

## Setup
```bash
brew install ffmpeg python@3.11          # Node 22+ also needed
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
npm i && npx playwright install chromium
cp .env.example .env                     # add keys; only ANTHROPIC_API_KEY is needed for a Draft film
uvicorn studio.main:app --reload         # dashboard on http://localhost:8000
```

## Useful commands
```bash
pytest -q                                                    # tests
python -m studio.smoke                                       # a 20 s smoke film
node studio/render/three_runner.mjs kits/world kits/world/demo_shots.json /tmp/frames --fps 1
python studio/render/sheet.py /tmp/frames /tmp/sheet.jpg     # contact sheet
python -m studio.assets search "office chair"                # free 3D assets
```

## Where things are
- `CLAUDE.md`: the rules every agent follows (film rules, engineering rules)
- `PLAN.md`: phases and gates
- `docs/PIPELINE.md`: the film method step by step
- `docs/LOOPS.md`: retry caps, escalation, gates
- `docs/ASSETS.md`: fetching free 3D assets and stock video
- `docs/PRICING.md`: cost per film by tier
- `docs/lessons.md`: what went wrong and what we changed
- `studio/`: the orchestrator, agents, providers and renderer
- `kits/`: the Three.js scene kits (office, shop, world, motion, puzzle, outage, ...)
- `samples/`: sample briefs, reel scripts and build scripts

## Credits
3D assets: Powered by [Poly Haven](https://polyhaven.com) (CC0). Textures: [ambientCG](https://ambientcg.com) (CC0).
3D engine: [three.js](https://threejs.org) (MIT). Full per-file credits: `kits/_assets/MANIFEST.json`.

## Licence
Code: [MIT](LICENSE). The reels themselves (videos, voice) are not part of this repo and are not licensed for reuse.

Repo: https://github.com/vickky122/notboring-studio
