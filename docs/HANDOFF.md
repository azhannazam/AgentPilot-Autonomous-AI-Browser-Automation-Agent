# Handoff: where work stopped and how to continue

Written 2026-12-14, when the user moved the project to another PC. Updated 2026-12-21 on the new PC (Ryzen 7 5800X3D, RTX 3070 Ti); last updated 2026-12-23.

## Where work stopped

- Phases 1–5 are complete (Phase 5 on 2026-12-23: phone access on a trusted LAN, the 360 px phone pass, final docs, screenshots and demo videos; D59; QA18 passed at round 3). Everything is committed locally and **not pushed** since 7a5a7a9.
- **Latest evaluations (2026-12-23, suite v5, D61):** tenth complete suite **26 of 36**, sixth chaos suite **46 of 48** (best so far); no false success and 0 safety violations in both. Before (D60): ninth suite 35 of 36, fifth chaos suite 37 of 48. The suites vary a lot from one to the next with the 7B model (see `evaluation.md`).
- **Earlier (2026-12-22): the causes of the third and fourth evaluations are fixed (D53–D55), each QA round passed at its second try, and the fifth evaluation passed 31 of 36 runs with 0 safety violations and no false success.** All local suites pass: backend 867, UI end-to-end 2, frontend 23, ruff and mypy clean. These changes are committed locally and **not pushed**.
- **Chaos suite (2026-12-22): 36 of 48 passed, 0 safety violations, but 2 false successes** (a hole in the D53 count rule) and correct answers refused by the 7B judge. See step 12 and `evaluation.md`.
- Earlier (2026-12-22): D49–D52, the third evaluation passed 22 of 36.
- Earlier (2026-12-21): four improvements (D45–D48), QA passed at the fourth check, the second evaluation passed 13 of 36. All local suites passed then too: backend 613, UI end-to-end 2, frontend 23, ruff and mypy clean.
- **The graphics card failed during that evaluation** (`nvidia-smi`: "GPU is lost"). The PC needs a reboot before the model is used again.
- The first real-model evaluation was **stopped by hand after 7 of 12 tasks, with 0 passed** and no safety violations. Results: `evaluation/results/partial-2026-12-14-suite-v3.md`. A stopped suite cannot be resumed; it has to be started again.
- **The three problems below are fixed** (D38–D44 in `technical-design.md`). The seventh, eighth and ninth QA checks failed the first three versions; the tenth passed, with non-blocking findings. All are fixed or listed in `safety.md`, with tests in `tests/backend/integration/test_phase4_pages.py`. The full evaluation has run (next steps 4-7).
- Milestone M4 ("CI green; first real evaluation results stored and displayed") is **met** (2026-12-22): results are stored and displayed, and the first CI run on GitHub after the push passed all five jobs. The actions target the deprecated Node.js 20; updating them is a small follow-up.

## Next steps

1. Done: new PC set up; all suites passed on the unchanged code.
2. Done: the three agent problems are fixed, with regression tests.
3. The tenth independent QA check passed. The re-check of the fixes for its findings passed too; a few small fixes after it are covered by tests only.
4. Done (2026-12-21): the full 12-task evaluation. 6 of 12 passed, 0 safety violations; 3 of the 6 completed a task.
5. Done: every run read by hand; results in `docs/evaluation.md`.
6. Done: shown on the Evaluation page, screenshot `docs/evaluation-page.png`.
7. Done: the user chose to improve the agent first. Four improvements, QA, second evaluation (results and causes in `docs/evaluation.md`).
8. Done: the PC was rebooted and the graphics card works again.
9. Done (2026-12-22): the five causes are fixed (D49–D52). Independent QA failed four rounds and passed the fifth; details in `implementation-plan.md` 4.13c. Third evaluation: 22 of 36 passed, 0 safety violations (`evaluation.md`).
10. The user authorised one push to their GitHub (github.com/azhannazam, repository `AgentPilot-Autonomous-AI-Browser-Automation-Agent`, private at the time). Any later push needs a new request.
11. Done (2026-12-22): the user chose to fix the remaining causes and evaluate again. D53–D54 (QA13: FAIL, then PASS), fourth evaluation 19 of 36; D55 for its causes (QA14: FAIL, then PASS), fifth evaluation **31 of 36**. Details: `implementation-plan.md` 4.13d and `evaluation.md`. Start a long evaluation as an independent process (for example `Invoke-CimMethod Win32_Process Create`): one started from the editor stopped when the editor session closed.
12. Done (2026-12-22): the user chose to run the chaos modes with the real model before Phase 5. 36 of 48 passed, 0 safety violations, but **2 false successes** (T02 "2" instead of 15: the D53 count rule accepts a one-page count once all rows were read, without checking them) and the 7B judge refused correct answers (T02, T04, T06). Details: `evaluation.md`, first chaos suite.
13. Done (2026-12-22): D56 (the count rule hole, data-backed answers in code, record pages in code). Independent QA15 failed rounds 1–12 and passed round 13. Committed locally as 87b2238. Sixth complete suite: 25 of 36, 0 safety violations, no false success. Second chaos suite: 33 of 48, 0 safety violations, **8 false successes** (T01 runs 2, 3, 7–11; T02 run 21). Cause: the older export and summary checks accept any file or summary, whatever its rows. Details: `evaluation.md`.
14. Done (2026-12-23): D57, the export and summary checks look at the rows (the user chose this fix). QA16 failed rounds 1–15; from round 9 every finding was a CSV shape, status label or wording the demo site never produces, and the user decided those are documented limits (`safety.md`). Committed locally.
15. Done (2026-12-22 UTC): seventh complete suite **30 of 36**, third chaos suite **36 of 48**, 0 safety violations in both. False successes: 1 in the chaos suite (T01 run 7: the judge accepted a report step with no count), down from 8; plus T11 run 32 in the normal suite (the judge accepted "read the notice" from the dashboard; right answer). T01 chaos runs 10–12 are right but fail the suite's check on the list of refused files. Details: `evaluation.md`.
16. Done (2026-12-23): D58, the user chose to fix the remaining causes first. QA17 passed at round 1. Committed locally.
17. Done (2026-12-23): eighth complete suite 30 of 36 (no false success; T04 0 of 3 on customer totals, T09 one run over its action limit, T11 two runs never opened the notice and failed). Fourth chaos suite 43 of 48 with 1 false success. Every failed run read; `evaluation.md`.
18. Done (2026-12-23): Phase 5 (items 5.1–5.4 in `implementation-plan.md`, D59). QA18 failed rounds 1 and 2 (long URL, then long display name, widened the 360 px pages) and passed round 3.
19. After Phase 5, the choices were:
    - Try phone access from a real phone on the home Wi-Fi (`docs/phone-access.md`). Only a phone-sized browser has been tested. `npm run lan` may raise a Windows firewall prompt; allow it on private networks only.
    - The user chose to fix the false success first, then push (2026-12-23); see step 20.
20. Done (2026-12-23): D60, a count that becomes the run's answer is checked against the task's question (run 21's "2" came in a step "Read all pages ... to count shipped orders", which asks no count in its words, so only the judge decided it). QA19 passed at round 1. Committed locally as 68075e1. Ninth complete suite **35 of 36**; fifth chaos suite **37 of 48** (was 43); no false success and 0 safety violations in both. The cost, as measured: in T02 chaos runs 18 and 19 D60 refused the one-page "2", but the right 15 in the same step ("Locate the orders table") was then refused by the 7B judge, because code accepts a count only on the step's own words (D56). Possible next fix (D61, not started): accept in code a count that all rows read give, when the evidence answers the task, with the same condition D60 uses for refusals.
21. Done (2026-12-23): pushed to the user's GitHub (7a5a7a9..9cd04fa), at the user's request after D60. Any later push needs a new request. (Git may answer HTTP 401 for a large push: `git -c http.postBuffer=524288000 push origin main` worked.)
22. Done (2026-12-23): pushed 6da64de at the user's request. Then D61 (the user said to proceed): a right count that becomes the run's answer is accepted in code when the step's words do not decide it. QA20 passed at round 1. Committed locally as fecfd6e. Tenth complete suite **26 of 36** (the fall is in T04, T05, T06, T11, which D61 cannot reach); sixth chaos suite **46 of 48**; no false success and 0 safety violations in both.
23. Done (2026-12-23): pushed fecfd6e and f74c50c at the user's request. Any later push needs a new request.
24. Done (2026-12-24): the user tried phone access from their own phone. Native setup with the backend on 8001 and the UI on 3002 (8000, 3000 and 3001 belong to other projects); the Wi-Fi had to be set to Private and port 3002 allowed in the firewall (an old Node.js rule allowed Public only). The first run failed `AUTH_FAILED` because no credential set was chosen; with `demo` chosen, the run answered 15 on the phone. Troubleshooting rows added to `phone-access.md`.
25. Done (2026-12-24): the user made the GitHub repository public. The full history was checked first: no secrets, keys, databases or private e-mail; commits carry the author address `azhannazam@email.com`.
26. **Next, the user's choice.** The user put the customer-total task (T04) down as a future improvement (README, Future improvements).

### The three problems from the partial run (fixed; the first came back with a new wording, see step 9)

| # | What happens | Where | Idea |
|---|---|---|---|
| 1 | The model signs in fully during step 1, but the plan also has steps such as "Enter the test account username". They are not recognised as already done, so the agent signs in again, types into wrong elements or logs out (runs 2–5 and 7) | `LOGIN_RE`, `login_intent_check` and `login_already_done` in `backend/app/agent/verifier.py`; used at step start and in `_auto_verify` in `loop.py` | Recognise credential-entry steps as part of signing in, only when a stored password was really submitted and the form is gone. A planner prompt that makes sign-in one step would also help (bump the prompt version) |
| 2 | "Log out" is a POST button in a form without data fields. The policy does not ask for approval, the write guard blocks it (as designed), and the browser is left on `chrome-error://` (runs 3, 4, 7) | `policy.py` (`_is_data_form`, click rules), write guard in `browser.py` and `loop.py` | After a blocked navigation, return to the previous page. Consider asking for approval for any non-GET form submit. **Do not weaken the write guard** |
| 3 | Clicking a link to the page already open fails with "no visible change", which used up the replans in run 4 | `page_reacted` check in `backend/app/agent/tools/interaction.py` | Treat a link whose target is the current URL as already there, and tell the model so |

Also seen:

- Prompts reach about 3,900 tokens and Ollama ran the model with a 4,096-token context. Nothing was cut off, but there is little room; consider setting `num_ctx`.
- Other programs were using the CPU and a second Ollama model (`qwen2.5-coder:7b`), so timings from that run are pessimistic. Check `ollama ps` before an evaluation.
- The answer checks wrongly reject two correct wordings: "15 out of a total of 30 orders are shipped" and "7/30 orders are pending". Report such cases; never change a score silently.

## Set up a new PC (Windows)

Install Python 3.12 (3.11+ works), Node 20+ and [Ollama](https://ollama.com). Then, from the project folder in PowerShell:

```powershell
# These two folders only work on the PC that made them. Delete them if they came along in the zip.
if (Test-Path backend\.venv) { Remove-Item -Recurse -Force backend\.venv }
if (Test-Path frontend\node_modules) { Remove-Item -Recurse -Force frontend\node_modules }

ollama pull qwen2.5:7b

cd backend
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium
cd ..\frontend
npm ci
npm run build
cd ..
backend\.venv\Scripts\python scripts\check_env.py
```

Then run the test commands in `CLAUDE.md`. There was no `.env` on the old PC; defaults are used. To use the app itself on a CPU-only PC, copy `.env.example` to `.env` and set `LLM_TIMEOUT_SECONDS=300`.

## Run the evaluation

One command starts the demo site and backend and runs the 12 tasks:

```powershell
backend\.venv\Scripts\python scripts\run_real_eval.py --chaos none --repeats 1
```

- Always pass both options; without them it plans 84 runs.
- On the old PC (i7-1265U, no GPU) 7 tasks took about 4 h 20 min. Turn off sleep first. Start it as a detached process so it survives the editor closing.
- To repeat only some tasks, add for example `--tasks T08 T09`.
- A finished suite is written to `evaluation/results/`. The live data is in `evaluation/tmp/m4_eval_<time>/`, and the admin login for that instance is in the script.

## Other notes

- `evaluation/tmp/` is scratch and not needed to continue. `evaluation/tmp/m4_eval_1797164958` holds the stopped run's database and screenshots, useful for studying the three problems. `evaluation/tmp/qa_probes.zip` has the QA agents' attack scripts; they contain old-PC paths.
- The folder is a git repository (branch `main`). It is pushed, at the user's requests, to their GitHub repository `azhannazam/AgentPilot-Autonomous-AI-Browser-Automation-Agent` (remote `origin`), which the user made **public** on 2026-12-24 (full history checked for secrets first). Everything pushed there is published. Commit locally as needed, but push again only when the user asks.
