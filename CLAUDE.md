# AgentPilot: instructions for Claude

**Start here: read [docs/HANDOFF.md](docs/HANDOFF.md) before doing anything.** It says where work stopped, what to do next and how to set up a new PC. If the user says "continue", follow its "Next steps". Update it whenever work stops.

## User's standing rules

- **Never push to GitHub unless the user asks.** That covers `git push`, creating remotes, PRs and releases. The user's words: "remember dont push to any github unless i ask to". Prepare things locally, then stop and ask.
- **Every phase gets its own independent QA tester** (a separate subagent) before its report. The user's words: "make sure each phase got their own QA tester to test and verify". Brief it with the spec section, the claims to verify and the commands to run. It changes no files. Fix what it confirms and put its verdict in the phase report.
- Follow `Project_2_Technical_Specification.md` strictly. Use a real agent loop, not LangChain or LangGraph.
- Security is mandatory and tests are compulsory. Never invent or embellish results: report failures as measured.
- Everything stays free and local (Ollama). Never commit secrets. Ask before destructive operations.
- Keep docs and the checkboxes in `docs/implementation-plan.md` current. End each phase with a progress report that says where development stopped.

## Commands (Windows)

- Backend tests, **from the repo root** (from `backend/` pytest collects nothing): `backend/.venv/Scripts/python -m pytest -q -p no:cacheprovider`
- UI end-to-end, from the repo root: `backend/.venv/Scripts/python -m pytest tests/e2e -m e2e` (needs `npm --prefix frontend run build` first)
- Lint and types, from `backend/`: `.venv/Scripts/ruff check app ../tests ../demo-site ../scripts ../evaluation` and `.venv/Scripts/mypy app`
- Frontend, from `frontend/`: `npx vitest run`
- Real-model evaluation (hours): `backend/.venv/Scripts/python scripts/run_real_eval.py --chaos none --repeats 1`

## Where things are

- Progress, test results, known issues: `docs/implementation-plan.md`
- Design and numbered decisions (D1–D52): `docs/technical-design.md`
- Safety model and known limits: `docs/safety.md`
- Evaluation suite and results: `docs/evaluation.md`, `evaluation/results/`
