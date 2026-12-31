# Session hosts

How to open, talk to, watch, and close another agent session in each tool ("host") that can hold one.
`delegate-work`, `hand-off-session`, and `resume-session` decide **what** to do; the folders here are the only place that says **how** a host does it.
Linked to `~/.agents/session-hosts` by `setup.sh`. This is not a skill: do not add a `SKILL.md`.

- `detect.sh`: prints the current host's folder name, or `none`
- `<host>/guide.md`: the host's instructions, read by the skills after detection
- `<host>/*.sh`: scripts the guide calls, when the host has a CLI worth wrapping
- `lib/`: code the scripts share, including every difference between agent CLIs (approval flags, prompt arguments, resume commands, refused bypass flags)
- `tests/`: unit tests with fake host commands, run by `scripts/check.sh`

## What a guide must cover

The contract is the text of `guide.md`, not script arguments. A host driven by MCP tools can satisfy it with prose alone.
Use these section names, because the skills refer to them:

| Section | Must explain |
|---|---|
| 開く (open) | Start a session for each purpose: `brief` (do what a file says; its contents must be visible to the user in the new session), `handoff` (start from a file's contents), `resume` (reopen a past session). Which identifier to keep and report, where it can open, and how to tell "not created" from "created but failed" |
| 送る (send) | Send text to a session that is waiting for input, and confirm it was accepted |
| 状態と画面 (inspect) | Read the state and the latest output, and find a session whose identifier was lost |
| 見張る (watch) | How the caller learns that a turn ended: a command to run in the background, or the host's own notification |
| 閉じる (close) | Close only what was opened, without touching anything else |

Rules for every host:

- If a purpose or operation is not available, say so and say what to do instead (for example, show a link).
- If the brief needs extra lines (for example, "report back to this thread"), put them under 開く. Skills read the guide before writing the brief.
- Never act on the caller's own session, and never close or resend after a failure without checking the state.
- Refuse flags that bypass approvals or the sandbox.
- Report watch results as `done`, `idle`, `blocked`, `error`, `gone`, `not_found`, or `timeout`. Report `gone` only when the session really ended, not when a lookup failed.
- Leave general CLI usage to the tool's own skill or `--help`.

## Adding or removing a host

1. Add `<host>/guide.md`, plus scripts only if they save work. Source `lib/` when starting agent CLIs from a shell.
2. Add one branch to `detect.sh`, in priority order.
3. Add `tests/test_<host>.py` for scripts and detection.

To remove a host, delete those three. The skills' descriptions also name hosts as trigger words; update them if the name should trigger the skill.
