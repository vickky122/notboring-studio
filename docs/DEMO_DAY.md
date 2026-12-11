# Demo-day checklist (human)

Owner: you. Hard feature freeze Sat 5 Dec 11:00, code lock 14:30 (tag `demo`), judging ~17:00.
Live film = 126-146 s on the dry runs (never over 3 min). The 3-minute pitch is in `docs/DEMO.md`.

## Night before / morning
- [ ] Laptop on charger, battery saver off, sleep disabled (`caffeinate -dimsu &`).
- [ ] 10 GB free disk (`df -h .`). Each film is about 100 MB in `jobs/`.
- [ ] Logged in to Claude Code (`claude -p "say ok"` answers). No API key needed; leave `ANTHROPIC_API_KEY` unset so `auto` picks `claude_cli`.
- [ ] Caches warm: Kokoro voice and Chromium both ran in a film today; run `python -m studio.smoke` once on venue Wi-Fi/hotspot to prove it.
- [ ] `node_modules` present: `ln -s .worktrees/kits/node_modules node_modules` (or `npm i` in the repo root).
- [ ] `jobs/_fallback/` exists and `python -m studio.fallback check` prints OK for 01, 02, 03 and fallback (02). Rebuild if missing: `python -m studio.fallback build --sample all --live --choose 02` (about 6 min). jobs/ is gitignored, so copy the folder if you change laptops.
- [ ] Do NOT show sample 03 as the fallback (3 flagged shots). Do NOT build sample 04 (presenter sample).

## 30 min before
- [ ] Start server: `LLM_TIMEOUT_S=150 CRITIC_WORKERS=8 RENDER_PROCS=8 .venv/bin/python scripts/serve.py 8000` (serves both localhost and 127.0.0.1); open the dashboard full screen, browser zoom 100%.
- [ ] Phone hotspot ready as network backup (the Claude call needs internet; Kokoro and the render are local).
- [ ] Screen recording of a good run saved to the desktop as the last-resort backup.
- [ ] Do one throwaway run on a prompt you will NOT use in the pitch.

## On stage
- Ask the judge for a topic. Everyday shop, UPI, phone, office topics render cleanest. Tell the judge honestly it is a ~2.5 min render and talk over the Critic panel while it runs (REJECTED -> FIXED is the hero).
- If it stalls or the network drops: press **F** (or the Fallback button). The banner reads "PRE-RENDERED EARLIER TODAY · NOT A LIVE RENDER". Say so out loud. Never pass it off as live.
- Cancel and restart is safe (`POST /films/{id}/cancel`).

## Known limits (be upfront if asked)
- Topics the 3D kits cannot draw (e.g. a pressure cooker) get a stand-in prop and the Critic flags the shot; the film still ships and shows the flag.
- Spend cap per film `FILM_CLAUDE_CAP_INR` (25) is soft; actual cost on the Claude login is Rs 0.

## Optional: free local LLM backup (T-041)
Run once, before the demo:

    brew install ollama && brew services start ollama && ollama pull gemma4:12b   # about 7.7 GB

Then start the server with LLM_FALLBACK=ollama. If the Pro usage limit hits mid-demo, Writer, Director and Critic fall back to the local model at INR 0.
