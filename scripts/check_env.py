"""Check the local environment: Python, Chromium, Ollama, model and tool-calling capability."""

from __future__ import annotations

import json
import os
import sys
import urllib.request


def ok(msg: str) -> None:
    print(f"  [ok]   {msg}")


def bad(msg: str) -> None:
    print(f"  [FAIL] {msg}")


def main() -> int:
    failures = 0
    print("AgentPilot environment check")
    if sys.version_info >= (3, 11):  # noqa: UP036 - deliberate check for users on an old interpreter
        ok(f"Python {sys.version.split()[0]}")
    else:
        bad(f"Python {sys.version.split()[0]} (3.11+ required)")
        failures += 1
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch()
            b.close()
        ok("Playwright Chromium launches")
    except Exception as exc:  # noqa: BLE001
        bad(f"Chromium not usable ({exc}). Run: playwright install chromium")
        failures += 1
    base = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
    model = os.getenv("OLLAMA_MODEL", "qwen2.5:7b")
    try:
        if not base.startswith(("http://", "https://")):
            raise ValueError("OLLAMA_BASE_URL must be an http(s) URL")
        with urllib.request.urlopen(f"{base}/api/tags", timeout=5) as r:  # noqa: S310 - scheme checked above
            models = json.load(r).get("models", [])
        ok(f"Ollama reachable at {base}")
        entry = next((m for m in models if m.get("name") == model), None)
        if entry is None:
            bad(f"Model {model} not pulled. Run: ollama pull {model}")
            failures += 1
        else:
            caps = entry.get("capabilities") or []
            ok(f"Model {model} present" + (f" (capabilities: {', '.join(caps)})" if caps else ""))
            if caps and "tools" not in caps:
                print("  [warn] model does not advertise tool calling; AgentPilot will use JSON mode")
    except Exception as exc:  # noqa: BLE001
        bad(f"Ollama not reachable at {base} ({exc}). Start it with: ollama serve")
        failures += 1
    print("All checks passed." if not failures else f"{failures} check(s) failed.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
