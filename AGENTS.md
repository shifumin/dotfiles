# AGENTS.md

> Rules for the `dotfiles` repo only. Global shared rules live in `.agents/AGENTS.md`.

## Symlinks & New Files

- `setup.sh` is the single source of truth for symlinks and generated user config; never create symlinks manually. In Claude Code, run it outside the sandbox.
- To add a managed file: place it at its target relative path, register it in `setup.sh`, and run `./setup.sh`.
- No registration needed: custom/vendored skills under `.claude/skills/<name>/` and Cursor files under `Cursor/`. Third-party skills go in `.claude/skills.txt`.
- After a pull, run `./setup.sh` only if `git diff --name-status ORIG_HEAD..HEAD` shows changes to `setup.sh`, `.claude/skills.txt`, or added/removed entries under `.claude/skills/` or `Cursor/`.

## Checks

- Run `./scripts/check.sh` before committing changes to agent configs, hooks, skills, or scripts.
