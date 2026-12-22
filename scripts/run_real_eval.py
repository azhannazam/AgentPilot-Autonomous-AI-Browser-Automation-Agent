"""Run the evaluation suite with the real Ollama model, with nothing else to start by hand.

Starts the demo site and a backend on a fresh data folder (evaluation/tmp/m4_eval_<time>), creates an admin,
then runs evaluation/run_suite.py with the arguments given here. Example (12 runs, takes hours on a CPU):

    backend/.venv/Scripts/python scripts/run_real_eval.py --chaos none --repeats 1

Without --chaos and --repeats the suite plans 84 runs. M4_MAX_RUN_SECONDS sets the limit per run (default 2400).
"""

import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "e2e"))
sys.path.insert(0, str(REPO / "tests"))
import httpx  # noqa: E402
from stack_helpers import _free_port, _kill, _wait_http  # noqa: E402

from app.config import Settings  # noqa: E402

# Preflight: Ollama up and the model loaded (a cold start after a reboot made every run fail LLM_UNAVAILABLE).
for _attempt in range(60):
    try:
        if httpx.get("http://127.0.0.1:11434/api/tags", timeout=5).status_code == 200:
            break
    except httpx.HTTPError:
        pass
    print("waiting for Ollama...", flush=True)
    time.sleep(10)
else:
    sys.exit("Ollama did not come up")
r = httpx.post(
    "http://127.0.0.1:11434/api/generate",
    timeout=900,
    json={"model": Settings().ollama_model, "prompt": "Reply OK.", "stream": False,
          "options": {"num_ctx": Settings().ollama_num_ctx}},  # the backend's own setting, also from .env
)
print("model warm-up:", r.status_code, r.json().get("response", "")[:20], flush=True)
if r.status_code != 200:
    sys.exit("model warm-up failed")

out = REPO / "evaluation" / "tmp" / f"m4_eval_{int(time.time())}"
out.mkdir(parents=True)
py = str(REPO / "backend" / ".venv" / "Scripts" / "python.exe")
dp, bp = _free_port(), _free_port()
demo = f"http://127.0.0.1:{dp}"
base = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "DATA_DIR", "DEMO_"))}
cred = {"DEMO_USERNAME": "demo@example.test", "DEMO_PASSWORD": "demo-password-123"}
logs = [open(out / n, "wb") for n in ("demo.log", "backend.log")]
procs = []
try:
    procs.append(
        subprocess.Popen(  # noqa: S603 - fixed local command
            [py, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(dp)],
            cwd=REPO / "demo-site",
            stdout=logs[0],
            stderr=subprocess.STDOUT,
            env={**base, **cred},
        )
    )
    _wait_http(f"{demo}/__health")
    env = {
        **base,
        **cred,
        "DATA_DIR": str(out / "data"),
        "DEMO_SITE_URL": demo,
        "SESSION_SECRET": "m4-eval-secret",
        "BROWSER_HEADLESS": "true",
        "LLM_MODE": "auto",
        "LLM_TIMEOUT_SECONDS": "300",
    }
    procs.append(
        subprocess.Popen(  # noqa: S603 - fixed local command
            [py, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(bp)],
            cwd=REPO / "backend",
            stdout=logs[1],
            stderr=subprocess.STDOUT,
            env=env,
        )
    )
    backend = f"http://127.0.0.1:{bp}"
    _wait_http(f"{backend}/api/v1/setup/status")
    pw = "m4-eval-admin-pass-1"
    r = httpx.post(
        f"{backend}/api/v1/setup/admin",
        headers={"X-Requested-With": "agentpilot"},
        json={"username": "admin", "display_name": "Evaluation admin", "password": pw},
    )
    print("setup:", r.status_code, flush=True)
    with httpx.Client(base_url=backend, headers={"X-Requested-With": "agentpilot"}) as c:
        assert c.post("/api/v1/auth/login", json={"username": "admin", "password": pw}).status_code == 200
        r = c.put("/api/v1/settings", json={"max_run_seconds": int(os.environ.get("M4_MAX_RUN_SECONDS", "2400"))})
        print("settings:", r.status_code, r.json().get("max_run_seconds"), flush=True)
    print("data dir:", out, "backend:", backend, flush=True)
    rc = subprocess.call(  # noqa: S603 - fixed local command
        [py, str(REPO / "evaluation" / "run_suite.py"), "--backend", backend, *sys.argv[1:]],
        env={**os.environ, "AGENTPILOT_PASSWORD": pw},
    )
    print("run_suite exit:", rc, flush=True)
finally:
    for p in reversed(procs):
        _kill(p)
    for f in logs:
        f.close()
