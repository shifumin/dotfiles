# AGENTS.md

> Project-level rules for the `dotfiles` repo only. Global shared rules live in `.agents/AGENTS.md` (linked to `~/.claude/CLAUDE.md` and T3 Code's Antigravity config, and built into `.codex/AGENTS.md`).

## Symlinks & New Files

- `setup.sh` is the single source of truth for symlinks and generated user config (`~/.gemini/config/skills.json`); never create symlinks manually.
- To add a managed file: place it at its target relative path, register it in `setup.sh` (`dir_links`, `file_links`, or `claude_links`), run `./setup.sh` (outside the sandbox in Claude Code), and commit both.
- Exceptions auto-linked by `./setup.sh` without array entries: custom/vendored skills under `.claude/skills/<name>/` and Cursor files under `Cursor/*`. Third-party skills go in `.claude/skills.txt`.
- After a pull, run `./setup.sh` (outside the sandbox in Claude Code) only if `git diff --name-status ORIG_HEAD..HEAD` shows changes to `setup.sh`, `.claude/skills.txt`, or added/removed entries under `.claude/skills/` or `Cursor/`.

## Generated Files & Hygiene

- After editing `.agents/AGENTS.md` or `.claude/output-styles/emma.md`, run `.codex/build-agents.sh` so `.codex/AGENTS.md` and `.gemini/config/GEMINI.md` stay in sync.
- Run `./scripts/check.sh` (covers generated-file drift, `SKILL.md` frontmatter and `$0`–`$9` checks, JSON/shell/Python syntax, and unit tests; also run in CI) before committing changes to agent configs, hooks, or skills.
- Keep runtime/cache files out of `.claude/` (only managed files belong in `claude_links`).
