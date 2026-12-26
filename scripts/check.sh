#!/bin/bash
# Unified fast verification suite for dotfiles (local macOS, cloud sessions, and Ubuntu CI).
#
# Checks:
#   1. Generated agent instruction files are in sync (.codex/build-agents.sh --check)
#   2. Tracked JSON config files parse cleanly
#   3. Custom SKILL.md YAML frontmatter passes strict validation
#   4. Custom SKILL.md files do not contain unescaped $0-$9 slash-command pitfalls
#   5. Shell scripts and hooks have executable permissions and valid syntax
#   6. Python scripts and tests pass AST syntax checks
#   7. All unit test suites (hooks + session hosts + skills) pass

set -uo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT_DIR" || exit 1

failures=()

run_step() {
  local name="$1"
  shift
  printf '==> %s\n' "$name"
  if "$@"; then
    printf '    OK: %s\n' "$name"
  else
    printf '    FAIL: %s\n' "$name" >&2
    failures+=("$name")
  fi
}

check_build_agents() {
  ./.codex/build-agents.sh --check
}

check_json_configs() {
  /usr/bin/env python3 -B -I - <<'PY'
import json
import subprocess
import sys
from pathlib import Path

files = subprocess.check_output(
    ["git", "ls-files", "-co", "--exclude-standard", "--", "*.json"],
    text=True,
).splitlines()
errors = 0
for rel in files:
    if not rel:
        continue
    p = Path(rel)
    if not p.is_file():
        continue
    try:
        json.loads(p.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"JSON ERROR: {rel}: {exc}", file=sys.stderr)
        errors += 1
sys.exit(1 if errors else 0)
PY
}

check_skill_frontmatter() {
  if command -v mise >/dev/null 2>&1 && mise which ruby >/dev/null 2>&1; then
    mise exec -- ./scripts/validate-skill-frontmatter.sh
  else
    ./scripts/validate-skill-frontmatter.sh
  fi
}

check_skill_slash_args() {
  /usr/bin/env python3 -B -I - <<'PY'
import re
import sys
from pathlib import Path

# Vendored skills synced from upstream binaries are excluded (matching audit-agent-config).
VENDORED = {"herdr"}
SLASH_ARG_RE = re.compile(r"\$[0-9](?![0-9])")

errors = 0
for skill_md in sorted(Path(".claude/skills").glob("*/SKILL.md")):
    if skill_md.parent.name in VENDORED or skill_md.parent.is_symlink():
        continue
    text = skill_md.read_text(encoding="utf-8")
    hits = sorted(set(SLASH_ARG_RE.findall(text)))
    if hits:
        print(
            f"SLASH ARG ERROR: {skill_md}: contains {', '.join(hits)} "
            "(stripped by Claude Code slash-command expansion)",
            file=sys.stderr,
        )
        errors += 1
sys.exit(1 if errors else 0)
PY
}

check_shell_scripts() {
  local err=0
  local f first_line
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    [ -f "$f" ] || continue
    if [ ! -x "$f" ]; then
      printf 'SHELL PERM ERROR: %s is not executable (chmod +x required)\n' "$f" >&2
      err=1
    fi
    IFS= read -r first_line < "$f" || first_line=""
    case "$first_line" in
      '#!/bin/sh'*)
        sh -n "$f" || err=1
        ;;
      *)
        bash -n "$f" || err=1
        ;;
    esac
  done < <(
    git ls-files -co --exclude-standard -- \
      '*.sh' \
      '.config/git/hooks/*' \
      '.local/bin/*'
  )
  return "$err"
}

check_python_syntax() {
  /usr/bin/env python3 -B -I - <<'PY'
import ast
import subprocess
import sys
from pathlib import Path

files = subprocess.check_output(
    ["git", "ls-files", "-co", "--exclude-standard", "--", "*.py"],
    text=True,
).splitlines()
errors = 0
for rel in files:
    if not rel:
        continue
    p = Path(rel)
    if not p.is_file():
        continue
    try:
        ast.parse(p.read_text(encoding="utf-8"), filename=rel)
    except SyntaxError as exc:
        print(f"PYTHON SYNTAX ERROR: {rel}: {exc}", file=sys.stderr)
        errors += 1
sys.exit(1 if errors else 0)
PY
}

check_unit_tests() {
  local err=0
  local td
  for td in tests .agents/session-hosts/tests .claude/skills/*/tests; do
    [ -d "$td" ] || continue
    printf '    - %s\n' "$td"
    if ! /usr/bin/env python3 -B -I -m unittest discover -s "$td" -p 'test_*.py'; then
      err=1
    fi
  done
  return "$err"
}

run_step "generated-agent-docs" check_build_agents
run_step "json-configs" check_json_configs
run_step "skill-frontmatter" check_skill_frontmatter
run_step "skill-slash-args" check_skill_slash_args
run_step "shell-scripts" check_shell_scripts
run_step "python-syntax" check_python_syntax
run_step "unit-tests" check_unit_tests

if [ "${#failures[@]}" -gt 0 ]; then
  printf '\nFAILED CHECKS (%d):\n' "${#failures[@]}" >&2
  for item in "${failures[@]}"; do
    printf '  - %s\n' "$item" >&2
  done
  exit 1
fi

printf '\nAll checks passed.\n'
