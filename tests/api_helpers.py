"""Shared helpers for API tests that run the real worker in a TestClient (tests/backend/api)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from app.agent.llm.base import LLMRequest, LLMResponse
from app.agent.llm.scripted import ScriptedLLM

H = {"X-Requested-With": "agentpilot"}
ADMIN = {"username": "admin", "display_name": "Admin", "password": "admin-password-1"}
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED"}


class HangingLLM(ScriptedLLM):
    """Never answers: simulates a slow CPU model call that blocks the loop between checkpoints."""

    async def chat(self, request: LLMRequest) -> LLMResponse:
        await asyncio.sleep(120)
        raise AssertionError("unreachable")


def wait_for(fn: Callable[[], Any], timeout: float = 60.0, interval: float = 0.1) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError("condition not met in time")


def run_status(c: TestClient, run_id: int) -> str:
    return str(c.get(f"/api/v1/runs/{run_id}").json()["status"])


def wait_terminal(c: TestClient, run_id: int, timeout: float = 90.0) -> dict[str, Any]:
    wait_for(lambda: run_status(c, run_id) in TERMINAL, timeout)
    # the report is written by the finish hook right after the terminal status
    wait_for(lambda: any(a["kind"] == "REPORT_JSON" for a in c.get(f"/api/v1/runs/{run_id}/artifacts").json()),
             10)
    return dict(c.get(f"/api/v1/runs/{run_id}").json())


def create(c: TestClient, demo: str, instruction: str, **extra: Any) -> int:
    r = c.post("/api/v1/runs", json={"instruction": instruction, "start_url": demo, **extra}, headers=H)
    assert r.status_code == 201, r.text
    return int(r.json()["id"])


def read_sse(c: TestClient, run_id: int, headers: dict[str, str] | None = None) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    cur: dict[str, Any] = {}
    with c.stream("GET", f"/api/v1/runs/{run_id}/events", headers=headers or {}) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        for line in resp.iter_lines():
            if line.startswith("id: "):
                cur["id"] = int(line[4:])
            elif line.startswith("event: "):
                cur["event"] = line[7:]
            elif line.startswith("data: "):
                cur["data"] = json.loads(line[6:])
            elif line == "" and "event" in cur:
                events.append(cur)
                cur = {}
    return events
