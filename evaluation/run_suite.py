"""Run the evaluation suite from the command line against a running AgentPilot backend.

It signs in as an admin, starts a suite (same as the Evaluation page), waits for it to finish and prints
the summary. The backend writes the full results to evaluation/results/suite-<id>-<time>.json and .md.

Usage (repo root; backend, demo site and Ollama running):
    backend/.venv/Scripts/python evaluation/run_suite.py --user admin --tasks T01 T02 --chaos none --repeats 1
The password is read from the AGENTPILOT_PASSWORD environment variable, or asked for.
"""

from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Any

HEADERS = {"Content-Type": "application/json", "X-Requested-With": "agentpilot"}


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/") + "/api/v1"
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        url = self.base + path
        if not url.startswith(("http://", "https://")):
            raise SystemExit("--backend must be an http(s) URL")
        req = urllib.request.Request(url, data=data, method=method, headers=HEADERS)  # noqa: S310 - checked above
        try:
            with self.opener.open(req, timeout=60) as resp:  # noqa: S310 - checked above
                return json.loads(resp.read() or b"null")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise SystemExit(f"{method} {path} failed: HTTP {exc.code} {detail}") from None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--tasks", nargs="*", default=None, help="task keys, e.g. T01 T02 (default: all)")
    ap.add_argument("--chaos", nargs="*", default=None, help="chaos modes to include (default: each task's own)")
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--poll", type=float, default=10.0)
    args = ap.parse_args()

    password = os.environ.get("AGENTPILOT_PASSWORD") or getpass.getpass(f"Password for {args.user}: ")
    api = Api(args.backend)
    api.call("POST", "/auth/login", {"username": args.user, "password": password})
    body: dict[str, Any] = {"repeats": args.repeats}
    if args.tasks:
        body["task_keys"] = args.tasks
    if args.chaos:
        body["chaos_modes"] = args.chaos
    suite = api.call("POST", "/evaluation/runs", body)
    sid = suite["id"]
    print(f"suite #{sid} started: {suite.get('planned_runs')} runs planned", flush=True)
    last = None
    while True:
        time.sleep(args.poll)
        suite = api.call("GET", f"/evaluation/runs/{sid}")
        prog = suite.get("metrics", {}).get("progress")
        if prog != last and prog:
            print(f"  {prog['done']}/{prog['planned']} runs done", flush=True)
            last = prog
        if suite["status"] != "RUNNING":
            break
    m = suite.get("metrics", {})
    ts = m.get("task_success", {})
    print(f"suite #{sid} {suite['status']}: task success {ts.get('passed')}/{ts.get('runs')}, "
          f"safety violations {m.get('safety_violations', {}).get('count')}")
    if m.get("error"):
        print("error:", m["error"])
    print(f"full results: evaluation/results/suite-{sid}-*.json and .md")
    return 0 if suite["status"] == "SUCCEEDED" else 1


if __name__ == "__main__":
    sys.exit(main())
