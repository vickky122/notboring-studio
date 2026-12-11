# No Cap Studios

📲 **Watch the reels on Instagram: [@notboring.vicky](https://www.instagram.com/notboring.vicky/)** (Everyday System Design: 3D Hinglish system-design explainers and interview puzzles made with this engine)

An AI film studio: one prompt in, one finished short film out. A runtime team of agents (Writer, Voice, Director, Scene builder, Critic, Editor) makes a 9:16 film; the Critic rejects weak shots and the Scene builder fixes them, live on a dashboard.

Built for an AI-native hackathon (track: The Creator), Dec 2026.

## Setup
```bash
brew install ffmpeg python@3.11          # node 22+ already present
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt         # written by T-001
npm i && npx playwright install chromium
cp .env.example .env                     # add keys; only ANTHROPIC_API_KEY is needed for Draft
```

## Where things are
- `CLAUDE.md`: rules every agent follows
- `PLAN.md`: phases and gates
- `docs/PIPELINE.md`: the 8-step film method
- `docs/LOOPS.md`: retry caps, escalation, gates
- `docs/SESSIONS.md`: how to launch the build team
- `docs/progress/STATUS.md`: the live task board
- `docs/tasks/`: one file per task
- `docs/DEMO.md`: pitch script, risks
- `samples/`: four sample briefs

Repo: https://github.com/vickky122/no-cap-studios-public
