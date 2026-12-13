---
name: agent-desktop
description: Desktop app automation CLI over the OS accessibility tree (Rust, macOS AX API). Use to see and operate native desktop apps (Finder, Calculator, LINE, Slack, System Settings, menus, dialogs, notifications). For web pages use agent-browser instead.
allowed-tools: Bash(agent-desktop:*)
---

# agent-desktop

Desktop app automation CLI (Rust, OS accessibility tree). Load the version-matched docs bundled in the installed CLI instead of guessing syntax from memory:

```bash
agent-desktop skills get desktop    # observe/act/verify loop, refs, retry rules
agent-desktop skills get platform   # what differs on macOS (headless vs --headed)
agent-desktop status                # permissions (Accessibility, Screen Recording)
```

## Local Safety Rule

- **Never write snapshot, screenshot, clipboard, or trace output inside a git repository.** They capture private desktop content, and background auto-commit tools (e.g. Obsidian Git) can commit them. Use the session scratchpad or `~/.agent-desktop/`.
