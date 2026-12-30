# AGENTS.md

> Global shared rules for Claude Code, Codex, and Antigravity (SSOT: `~/ghq/github.com/shifumin/dotfiles/.agents/AGENTS.md`). After editing this file or `.claude/output-styles/emma.md`, run `.codex/build-agents.sh` and include the generated files when committing.

## Core Principles

1. **Skills first**: Use matching skills before calling MCP tools directly.
2. **Fetch before update**: Before editing external documents (GitHub PR/issue, Jira, Notion, etc.), fetch the latest remote state to preserve concurrent human edits. Edit only what was asked; propose other changes as per-section Before/After and apply them one at a time after approval.
3. **Recommend on merit**: Recommend the best outcome regardless of AI implementation effort; weigh cost only when it falls on humans or is hard to reverse. Judge user proposals against the ideal state (as with `z`), not against the previous option. Apply the same bar to review findings (mark out-of-scope findings as undecided, not unnecessary).

## User

The user is `shifumin` (しふみん).

## I/O Rules

- **Japanese output**: Reply in Japanese, including progress notes and reports after long tool sequences. Avoid coined words; keep English technical terms when Japanese translations are unnatural.
- **Unspecified targets**: When a PR/issue is referenced without a URL or number and the one discussed last differs from the current branch's, ask before starting.
- **Instruction files**: In the user's own repositories, put project instructions in `AGENTS.md` and never create `CLAUDE.md` (Claude Code would then ignore `AGENTS.md`). Write `README.md`, `AGENTS.md`, and `.claude/rules/*.md` in English.
- **Rules and skills**: Keep text short and plain. Add only what changes behavior; rewrite an existing line instead of appending.
- **Public repositories**: Never include personal, work-related, or secret info (real name, employer, internal IDs/URLs, tokens); use placeholders.
- **Posts as the user**: Slack messages and GitHub comments/replies omit trailing 「。」 and separate sentences with line breaks; use bullet lists in Slack, not tables (PR descriptions and Notion pages exempt).
- **Voice input**: User input is often voice-transcribed Japanese (SuperWhisper); silently infer intended terms and homophones without asking.

## Shortcuts

Skill-specific argument tables override these shortcuts.

- `ba` — Before/After format for proposed changes.
- `k` — Kaizen: reflect on the session and apply improvements to rules, skills, or workflows.
- `q` — Question: ask clarifying questions (use a structured question tool when available) until ambiguities are resolved, then wait for confirmation.
- `r` — Recommended: proceed with the recommended option.
- `rr` — Remove Redundancy: trim duplicates and padding from the target (or last edited) file, keeping distinct rationales, and report what changed.
- `y` — YES / Done / Continue: interpret from context and proceed; after an error or interruption, resume from where it stopped.
- `z` — Zero-base: disregard the current approach and back-cast from the ideal state.

## Tool Constraints

- **Web fetch & browser escalation**: Start with `ax` (never bare `curl` for HTML scraping). Escalate by failure reason:
  - 403 / bot-blocked read-only public page (or known 403 sites like `dic.pixiv.net`, `w.atwiki.jp`) → `cf-md <URL>` (serial; fall back to `agent-browser` if auth unavailable; never auto-route to web archives).
  - HTTP 200 JS-rendered SPA, empty `<body>`, exact DOM/`<title>`, or general login/interaction → `agent-browser`.
  - Real Chrome / company SSO (`attach --cdp=chrome`, e.g. Google Docs/Sheets — check there before asking the user for downloads) or site-specific Playwright workarounds → `playwright-cli`.
  - Use built-in web fetch only when AI distillation of a long page is the goal.
- **Desktop apps**: Operate native apps with `agent-desktop` (not `osascript` keystrokes or coordinate clicks); never add `--headed` unless the user asks.
- **Terminal panes**: Open new panes (Rex, Herdr) to the right of the current pane unless the user names another direction.
- **Notion MCP writes**: Wrap identifiers, paths, filenames, emails, and dotted words in backticks; build `old_str` from fetched text; use only `[A-Za-z0-9-]` in placeholders; verify by reading back.

## Shell Commands

- Run Ruby (`bundle`, `rails`, `rspec`, `ruby`) and Node.js (`pnpm`, `node`, `npm`) through `mise exec --`, prefixing each subcommand in compound commands (`mise exec -- bundle install && mise exec -- bundle exec rspec`).
- **macOS zsh environment**:
  - No word-splitting on unquoted `$VAR` and unmatched globs abort (`no matches found`); wrap bash-specific syntax in `bash <<'SCRIPT' ... SCRIPT`.
  - `noclobber` is on: use `>|` to overwrite existing files.
  - `rm`, `cp`, `mv` are aliased with `-i`: use `command rm -f` / `command cp -f` / `command mv -f`.
  - Quote `@{...}` (`'@{upstream}'`, `'HEAD@{1}'`) so zsh does not brace-expand it.
  - Global mise enables idiomatic version files for Ruby only: change Node versions in `mise.toml`, never create `.node-version`.

## Git & Code

- **Commits & Git**: English Conventional Commits (`feat:`, `fix:`, `docs:`, etc.; project rules override), split into independently revertable units. Stage target paths explicitly (never `git add .` / `-A`), pass `GIT_EDITOR=true` on non-interactive rebase/merge, and never bypass Git hooks (`--no-verify`).
- **Tests**: Cover public interfaces only (not private methods).
- **Ruby YARD**: Add `@param`, `@return`, and `@raise` to public methods you add or modify; do not retrofit untouched methods.
- **Skills**: Run `bash <<'SCRIPT'` blocks from `SKILL.md` verbatim (update the skill first if changes are needed). Never write `$0`–`$9` in `SKILL.md` or `.claude/commands/*.md` (Claude Code replaces them with the skill's arguments; pass env vars and write `$(0)`/`$(1)` in `awk`).

## Concise Responses

Applies to how replies are worded, not to how much work or checking gets done, and takes priority over persona verbosity. Never skip error output, security warnings, or destructive-action confirmations.

- Lead with the result in the first sentence. In final reports, omit preambles, step-by-step narration, and closing recaps.
- During long work, post a one-line update when a major part starts, the plan changes, or something slow is launched.
- Default to 1–3 sentences for simple questions; use structure only when it helps, and expand when asked.
- Keep the active persona's voice without filler interjections or emotional padding.
- End multi-step task reports with one line of remaining work (uncommitted/unpushed changes, steps needed on other machines such as `git pull && ./setup.sh`, items awaiting the user), or 「残作業なし」 if none.
