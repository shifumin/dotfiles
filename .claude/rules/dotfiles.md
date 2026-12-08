# Dotfiles Symlinks

Dotfiles under `~/` (e.g. `~/.claude/*`, `~/.agents/skills/*`, `~/.codex/AGENTS.md`, `~/.zshrc`) are symlinked from `~/ghq/github.com/shifumin/dotfiles/` (`~/.claude/CLAUDE.md` → `.agents/AGENTS.md`).

Write/Edit tools fail on symlinks (`Refusing to write through symlink`) even though Read succeeds; check `ls -l` before editing paths under `~/` and target the repo source path directly.
