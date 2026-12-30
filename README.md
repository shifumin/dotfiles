# dotfiles

Personal macOS (Apple Silicon) dotfiles and coding-agent configuration, managed with symlinks.

## Setup

Install the tools that the shell and Git configuration call:

```bash
brew install eza fzf gh ghq git-delta jq mise neovim sheldon tig zoxide k1low/tap/git-wt
```

Then clone and link:

```bash
ghq get shifumin/dotfiles
cd ~/ghq/github.com/shifumin/dotfiles
./setup.sh
```

`setup.sh` is safe to run again. It:

- links each managed file into `~` and moves an existing file to `<name>.bak`
- generates the agent instruction files and the Antigravity `skills.json`
- installs and syncs agent skills

Some tools need [one more step per Mac](#per-mac-steps).

## Contents

This is an overview. `setup.sh` is the full list of what is linked and where.

### Shell, Git, and editors

| Path | Purpose |
|---|---|
| `.zshrc*`, `.zprofile` | Zsh |
| `.config/sheldon/` | Zsh plugins ([Sheldon](https://sheldon.cli.rs/)); update with `sheldon lock --update` |
| `.gitconfig`, `.config/git/ignore`, `.tigrc` | Git and tig |
| `.config/git/hooks/` | Global Git hooks: run each repository's own hooks, and scan for secrets before a push |
| `.config/nvim/` | Neovim |
| `Cursor/` | Cursor |
| `.obsidian.vimrc` | Obsidian Vim mode |
| `.pryrc`, `.gemrc`, `.rspec` | Ruby |
| `.default-gems`, `.default-npm-packages` | Packages that mise installs with each new Ruby or Node.js |

### Terminal and macOS apps

| Path | Purpose |
|---|---|
| `.config/ghostty/` | Ghostty |
| `.config/rex/init.lua` | Rex |
| `.config/herdr/config.toml` | Herdr, a terminal multiplexer for coding agents |
| `Library/LaunchAgents/` | launchd jobs, such as the headless Herdr server |
| `.config/karabiner/` | Karabiner-Elements key remapping |
| `.config/tinycast/settings.json` | Tinycast launcher |
| `.local/bin/cf-md` | `cf-md <URL>` prints a page as Markdown through Cloudflare Browser Run |

### Coding agents

Claude Code, Codex, and Antigravity share one set of rules, one persona, and one set of skills.

| Path | Purpose | Linked to |
|---|---|---|
| `.agents/AGENTS.md` | Global rules | `~/.claude/CLAUDE.md`, `~/.gemini/config/AGENTS.md` |
| `.claude/output-styles/emma.md` | Persona | `~/.claude/output-styles/` |
| `.codex/AGENTS.md` | **Generated**: global rules and persona | `~/.codex/AGENTS.md` |
| `.gemini/config/GEMINI.md` | **Generated**: persona | `~/.gemini/config/GEMINI.md` |
| `.claude/skills/` | Custom and vendored skills | `~/.claude/skills/`, `~/.agents/skills/` |
| `.claude/skills.txt` | Third-party skills to install | not linked |
| `.agents/session-hosts/` | How to run agent sessions in each terminal tool ([README](.agents/session-hosts/README.md)) | `~/.agents/session-hosts` |
| Other files in `.claude/` | Claude Code only | `~/.claude/` |

Never edit the generated files. Edit `.agents/AGENTS.md` or `emma.md`, run `.codex/build-agents.sh`, and commit the result.

The root `AGENTS.md` is not global: it holds the rules for working in this repository.

## Making changes

- **Edit a managed file**: edit it in the repository. The symlink applies the change right away.
- **Add a file**: put it at the same path relative to `~`, add it to `setup.sh`, and run `./setup.sh`.
- **Update another Mac**: run `git pull`, then `./setup.sh` if links or skills changed.
- **Before committing agent configs, hooks, skills, or scripts**: run `./scripts/check.sh`. GitHub Actions runs it too.

## Per-Mac steps

### Herdr server

`setup.sh` links the launchd job but does not load it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.shifumin.herdr.plist
```

Do this only when no Herdr server is running. If one already holds `~/.config/herdr/herdr.sock`, the new job keeps failing and retrying, and stopping the running server kills every pane under it.

### Tinycast

Run `./setup.sh` first, then turn on Settings → Backup → Sync settings file. When Tinycast asks about the existing file, choose Import: Replace overwrites the repository copy with that Mac's settings.

The file does not hold custom commands, quicklinks, or snippets. To move those, export them as a `.tinycast` file from Settings → Backup and import it on the other Mac. Custom commands use absolute script paths, so clone their repositories with `ghq get` first. Extensions and API keys are never exported: reinstall and sign in again.

### cf-md

`cf-md` needs the `cf` npm package and Cloudflare credentials in `~/.config/cf-md/env`. The comments at the top of the script name the variables. To keep them in 1Password, write the file once with `op inject`.

### Claude Code plugins

`.claude/settings.json` applies to every Mac, and Claude Code has no user-wide local override. To turn off a plugin on one Mac, create `/Library/Application Support/ClaudeCode/managed-settings.json` with `sudo`:

```json
{
  "channelsEnabled": true,
  "enabledPlugins": { "slack@claude-plugins-official": false }
}
```

`channelsEnabled` keeps Discord channels working once a managed settings file exists.
