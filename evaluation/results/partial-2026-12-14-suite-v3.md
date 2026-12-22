# PARTIAL evaluation result, 2026-12-14 (suite v3, before the fixes)

Stopped by hand on 2026-12-14 at the user's request (project moved to another PC). 7 of 12 planned runs finished. T08 was running when stopped and is not counted; T09-T12 never ran. Not a complete suite result.

- Model: qwen2.5:7b, prompt agent-v7; no chaos, 1 repeat
- Limits: 2400 s per run, 300 s per model call
- Machine: Windows 11, Intel Core i7-1265U, 32 GB RAM, Ollama 0.40.22, CPU only. Other programs were using the CPU and a second Ollama model during the run.
- **Finished 7 of 12; passed 0 of 7**

| Task | Passed | Failure code | Actions | Replans | Duration (s) | Model calls | Mean call (s) |
|---|---|---|---|---|---|---|---|
| T01 | no | LLM_TIMEOUT | 0 | 0 | 839 | 3 | 279.0 |
| T02 | no | MAX_DURATION | 11 | 1 | 2404 | 18 | 132.9 |
| T03 | no | MAX_DURATION | 11 | 2 | 2446 | 22 | 110.7 |
| T04 | no | MAX_REPLANS | 24 | 3 | 2269 | 33 | 68.4 |
| T05 | no | MAX_DURATION | 24 | 2 | 2536 | 31 | 81.4 |
| T06 | no | MAX_DURATION | 8 | 3 | 2573 | 21 | 122.0 |
| T07 | no | MAX_DURATION | 21 | 2 | 2421 | 34 | 70.4 |

T02 produced the correct answer (15 shipped orders) but ran out of time before finishing, so it counts as failed.

Causes: see `docs/HANDOFF.md`. Full details are in the JSON file beside this one.
