"""Shared E2E stack: demo site + backend (scripted or real model) + built frontend via ``vite preview``."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest

REPO = Path(__file__).resolve().parents[2]
REAL = os.getenv("E2E_REAL_MODEL") == "1"
DEMO_PASSWORD = "demo-password-123"
ADMIN_PASSWORD = "e2e-admin-password"
TERMINAL = ("SUCCEEDED", "FAILED", "CANCELLED")
CSRF = {"X-Requested-With": "agentpilot"}


def _free_port() -> int:
    while True:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if port > 10080:  # Chromium refuses to open some lower ports (6000, 6667, 10080, ...)
            return port


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, check=False)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:  # pragma: no cover
        proc.kill()


def _wait_http(url: str, timeout: float = 60.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"{url} did not come up")


def make_out_dir(name: str) -> Path:
    d = REPO / "evaluation" / "tmp" / f"e2e_{name}_{'real' if REAL else 'scripted'}_{int(time.time())}"
    d.mkdir(parents=True, exist_ok=True)
    return d


@contextmanager
def start_stack(out_dir: Path, script: Any, real: bool = False) -> Iterator[dict[str, str]]:
    """Start the three servers. ``script(demo_url)`` builds the scripted-LLM scenario (unused when real)."""
    dist = REPO / "frontend" / "dist" / "index.html"
    if not dist.exists():
        pytest.skip("frontend/dist is missing: run 'npm --prefix frontend run build' first")
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    demo_port, backend_port, front_port = _free_port(), _free_port(), _free_port()
    demo_url = f"http://127.0.0.1:{demo_port}"
    procs: list[subprocess.Popen[bytes]] = []
    logs = [open(out_dir / f"{n}.log", "wb") for n in ("demo", "backend", "frontend")]  # noqa: SIM115
    try:
        base_env = {k: v for k, v in os.environ.items() if not k.startswith(("LLM_", "DATA_DIR", "DEMO_"))}
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(demo_port)],
            cwd=REPO / "demo-site", stdout=logs[0], stderr=subprocess.STDOUT,
            env={**base_env, "DEMO_USERNAME": "demo@example.test", "DEMO_PASSWORD": DEMO_PASSWORD}))
        _wait_http(f"{demo_url}/__health")

        env = {**base_env, "DATA_DIR": str(out_dir / "data"), "DEMO_SITE_URL": demo_url,
               "DEMO_USERNAME": "demo@example.test", "DEMO_PASSWORD": DEMO_PASSWORD,
               "SESSION_SECRET": "e2e-session-secret", "BROWSER_HEADLESS": "true", "LOG_LEVEL": "INFO"}
        if real:
            env.update({"LLM_MODE": "auto", "LLM_TIMEOUT_SECONDS": os.getenv("LLM_TIMEOUT_SECONDS", "300")})
        else:
            scenario = out_dir / "scenario.json"
            scenario.write_text(json.dumps(script(demo_url)), encoding="utf-8")
            env.update({"LLM_MODE": "scripted", "SCRIPTED_LLM_SCENARIO": str(scenario)})
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(backend_port)],
            cwd=REPO / "backend", stdout=logs[1], stderr=subprocess.STDOUT, env=env))
        _wait_http(f"http://127.0.0.1:{backend_port}/api/v1/setup/status")

        procs.append(subprocess.Popen(
            [node, "node_modules/vite/bin/vite.js", "preview", "--host", "127.0.0.1", "--port", str(front_port),
             "--strictPort"], cwd=REPO / "frontend", stdout=logs[2], stderr=subprocess.STDOUT,
            env={**os.environ, "BACKEND_URL": f"http://127.0.0.1:{backend_port}"}))
        front = f"http://127.0.0.1:{front_port}"
        _wait_http(f"{front}/api/v1/setup/status")
        yield {"front": front, "demo": demo_url}
    finally:
        for p in reversed(procs):
            _kill(p)
        for f in logs:
            f.close()


def run_status(page: Any, front: str, run_id: int) -> str:
    """The run's status from the API (ground truth for when to stop waiting)."""
    return str(page.request.get(f"{front}/api/v1/runs/{run_id}").json()["status"])
