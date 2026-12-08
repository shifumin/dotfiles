# Shell Pitfalls (Bash tool)

- **zsh shell**: The `Bash` tool executes `zsh` (see global `Shell Commands`), not `bash`.
- **Non-ASCII scripts**: Passing Japanese via stdin (`python3 - <<'PY'`) fails with `Non-UTF-8 code`; write to a scratchpad file and run `mise exec -- ruby <file>` or `python3 -I <file>`.
- **Sandbox `/dev/fd`**: Process substitution `<(...)` and `... | diff -` fail because `/dev/fd` is blocked; use temp files or `$(...)` comparisons.
- **Sandbox git writes**: Run working-tree or `.git` write commands (`switch`, `checkout`, `reset`, `stash`, `pull`, `rebase`, `branch <name> <remote-ref>`, and `add`/`commit` in a linked worktree) with `dangerouslyDisableSandbox: true` from the start so read-only paths (`.npmrc`, `.claude/skills`, `.git/worktrees/*`, `.git/config`) do not abort partway. Keep `Operation not permitted` visible in output, and check `git status` before retrying.
