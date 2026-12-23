---
paths:
  - "**/skills/**/evals/**"
  - "**/skills/**/*-workspace/**"
---

# skill-creator Eval Scripts

- `run_eval.py`: recall (`should_trigger`) false-fails when the real skill is already installed; trust `should_not_trigger` precision and test recall directly.
- `aggregate_benchmark.py`: only matches `eval-N/<config>/run-N/grading.json` (`eval-*` and `run-*` names mandatory) and requires `summary: {pass_rate, passed, failed, total}` alongside `expectations`.
