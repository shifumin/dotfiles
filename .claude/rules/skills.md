# Skill Tooling & Quirks (Claude Code)

- Use `skill-creator` when creating a new skill from scratch or running trigger/benchmark evals; apply small `k` tweaks directly and use `audit-agent-config` to audit or redesign existing skills.
- If an invoked slash-command skill misbehaves around positional args or `awk` fields, read `SKILL.md` on disk and scan for `\$[0-9]` (slash-command rendering strips `$0`–`$9` before the prompt reaches the model).

## `skill-creator` script quirks

- `run_eval.py` recall (`should_trigger`) false-fails when the real skill is already installed; trust precision (`should_not_trigger`) and test recall directly.
- `aggregate_benchmark.py` only matches `eval-N/<config>/run-N/grading.json` (`eval-*` and `run-*` names mandatory, despite `SKILL.md` suggesting descriptive eval dir names) and requires `summary: {pass_rate, passed, failed, total}` alongside `expectations`.
