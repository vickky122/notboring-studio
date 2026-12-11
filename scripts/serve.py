"""Start the studio for the demo on both loopback addresses, so http://localhost:8000 and
http://127.0.0.1:8000 both work (Chrome may resolve localhost to ::1). Never listens on the LAN.

    LLM_TIMEOUT_S=150 CRITIC_WORKERS=8 RENDER_PROCS=8 .venv/bin/python scripts/serve.py [port]
"""
import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)                      # jobs/, web/ and studio.db are found relative to the repo root
sys.path.insert(0, str(ROOT))

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    uvicorn.run("studio.main:app", host=["127.0.0.1", "::1"], port=port)
