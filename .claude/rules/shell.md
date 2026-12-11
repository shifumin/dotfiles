# Shell Pitfalls (Bash tool)

- **zsh shell**: The `Bash` tool executes `zsh` (see global `Shell Commands`), not `bash`.
- **Non-ASCII scripts**: Passing Japanese via stdin (`python3 - <<'PY'`) fails with `Non-UTF-8 code`; write to a scratchpad file and run `mise exec -- ruby <file>` or `python3 -I <file>`.
- **Sandbox `/dev/fd`**: Process substitution `<(...)` and `... | diff -` fail because `/dev/fd` is blocked; use temp files or `$(...)` comparisons.
- **Sandbox git writes**: Run git in the sandbox first. If it fails with `Operation not permitted` on a read-only path (`.claude/skills`, `.git/config`, `.npmrc`), check `git status` for a half-applied change before retrying outside the sandbox.
