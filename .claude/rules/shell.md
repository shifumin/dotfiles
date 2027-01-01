# Shell Pitfalls (Bash tool)

- **User's zsh settings**: The Bash tool loads them. `noclobber` is on, so overwrite with `>|`. `rm`, `cp`, and `mv` are aliased with `-i` and skip the operation without waiting for an answer (`rm` and `mv` still exit 0), so use `command rm -f` / `command cp -f` / `command mv -f`.
- **Sandbox `diff`**: `diff` fails with `Operation not permitted` on `<(...)` and piped stdin (`... | diff -`); compare temp files or `$(...)` output instead. `<(...)` works with other commands.
- **Sandbox git**: Run `git push` / `pull` / `fetch` as a standalone call in the repo (no `cd`, `&&`, or `git -C`); `sandbox.excludedCommands` then runs it outside the sandbox, where SSH works. Run `git ls-remote` and network commands with `git -C <dir>` outside the sandbox yourself. Run other git in the sandbox first; if it fails with `Operation not permitted`, check `git status` for a half-applied change before retrying outside.
