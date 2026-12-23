# Shell Pitfalls (Bash tool)

- **Sandbox `diff`**: `diff` fails with `Operation not permitted` on `<(...)` and piped stdin (`... | diff -`); compare temp files or `$(...)` output instead. `<(...)` works with other commands.
- **Sandbox git**: Run `git push` / `pull` / `fetch` as a standalone call (no `cd`, `&&`, or `git -C`) so `sandbox.excludedCommands` runs it outside the sandbox; otherwise SSH fails. The exclusion does not match `git -C <dir> fetch` (some skills use it for another clone) or `git ls-remote`; run those outside the sandbox. Run other git in the sandbox first. If it fails with `Operation not permitted` on a read-only path (`.claude/skills`, `.git/config`, `.npmrc`), check `git status` for a half-applied change before retrying outside the sandbox.
