# AgentPilot developer commands. Windows users: run the commands from README directly, or use Git Bash.
PY ?= backend/.venv/bin/python

.PHONY: install test lint typecheck test-ollama frontend-test check-env reset-demo

install:
	cd backend && python -m venv .venv && .venv/bin/pip install -e ".[dev]" && .venv/bin/python -m playwright install chromium
	cd frontend && npm install

test:            ## unit + component + integration + API tests with the scripted LLM (no model needed)
	$(PY) -m pytest

test-ollama:     ## real-model planner test (needs Ollama + OLLAMA_MODEL)
	$(PY) -m pytest -m ollama -s

lint:
	cd backend && .venv/bin/ruff check app ../tests ../demo-site ../scripts
	cd frontend && npm run lint

typecheck:
	cd backend && .venv/bin/mypy app
	cd frontend && npm run typecheck

frontend-test:
	cd frontend && npm test

check-env:
	$(PY) scripts/check_env.py

reset-demo:
	$(PY) scripts/reset_demo.py
