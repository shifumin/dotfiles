---
name: agent-browser
description: Browser automation CLI (Rust + CDP). Use to interact with websites - navigate, fill forms, click, take screenshots, extract data, or automate any browser task. Check this before defaulting to playwright-cli or claude-in-chrome.
allowed-tools: Bash(agent-browser:*)
---

# agent-browser

Browser automation CLI (Rust + CDP). Load the version-matched docs bundled in the installed CLI instead of guessing syntax from memory:

```bash
agent-browser skills get core         # session isolation, snapshot/ref loop, common workflows
agent-browser skills get core --full  # full command reference, auth, eval, troubleshooting
agent-browser skills list             # specialized skills (electron, slack, dogfood, vercel, ...)
```

## Local Safety Rule

- **Never pass a repository-internal path to `--profile <dir>`.** It is a real Chrome `user-data-dir` (cookies, tokens, login data, storage) that background auto-commit tools (e.g. Obsidian Git) can commit before you add it to `.gitignore`. For persistent login state, use `--session <id> --restore` (stored under `~/.agent-browser/sessions/`) or an external path outside git repositories.

## Attaching to the User's Chrome (`--auto-connect`)

- **Dedicated session & filtered tab list**: Attach with `--session <name> --auto-connect` (later commands in that session only need `--session <name>`). Pipe `tab list` through `grep` for the target site so unrelated open tabs do not enter context.
- **Leave existing tabs intact**: Never navigate or close tabs the user already had open (`open <url>` navigates the active shared tab). Switch with `tab <id>` only to read an existing tab; open your own tab with `tab new <url>` to navigate elsewhere.
- **Clean up**: Close only tabs you opened (`tab close <id>`), then run `agent-browser --session <name> close` (stops the session daemon and leaves Chrome running).
- **Sandbox & discovery**: Sandboxed commands can fail with `Operation not permitted` on `~/.agent-browser/<name>.lock`; rerun outside the sandbox. If Chrome is not discovered, ask the user to check `chrome://inspect/#remote-debugging` ("Allow remote debugging for this browser instance") — never relaunch their Chrome.
