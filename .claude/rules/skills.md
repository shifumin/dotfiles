# Skill Tooling & Quirks (Claude Code)

- Use `skill-creator` only when creating a new skill from scratch or running trigger/benchmark evals; use `audit-agent-config` to audit or redesign existing skills, and apply small `k` tweaks directly.
- If an invoked slash-command skill misbehaves around positional args or `awk` fields, read `SKILL.md` on disk and scan for `\$[0-9]` (slash-command rendering strips `$0`–`$9` before the prompt reaches the model).
- `skill-creator` eval scripts: `run_eval.py` recall (`should_trigger`) false-fails when the real skill is already installed (trust `should_not_trigger` precision and test recall directly); `aggregate_benchmark.py` only matches `eval-N/<config>/run-N/grading.json` (`eval-*` and `run-*` names mandatory) and requires `summary: {pass_rate, passed, failed, total}` alongside `expectations`.
