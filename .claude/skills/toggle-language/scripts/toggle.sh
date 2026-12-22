#!/usr/bin/env bash
# Toggle Claude Code's outputStyle in ~/.claude/settings.json while preserving symlinks.
# Prints "TOGGLED: ..." on success, or "ERROR: ..." with exit 1 and settings.json left untouched.
set -euo pipefail

SETTINGS_FILE="${HOME}/.claude/settings.json"
BACKUP_FILE="${HOME}/.claude/.outputstyle_backup"

fail() {
  echo "ERROR: $1"
  exit 1
}

command -v jq >/dev/null || fail "JQ_NOT_FOUND"
[[ -f "${SETTINGS_FILE}" ]] || fail "SETTINGS_NOT_FOUND"

# Resolve symlink target so atomic replace does not overwrite the symlink with a regular file.
REAL_SETTINGS="$(readlink -f "${SETTINGS_FILE}")"
REAL_DIR="$(dirname "${REAL_SETTINGS}")"

[[ -r "${REAL_SETTINGS}" ]] || fail "NOT_READABLE (${REAL_SETTINGS})"
# An empty file is not an object either; jq would otherwise "succeed" with no output.
jq -e 'type == "object"' "${REAL_SETTINGS}" >/dev/null || fail "INVALID_JSON (${REAL_SETTINGS})"

CURRENT="$(jq -r '.outputStyle // empty' "${REAL_SETTINGS}")"
RESTORED=""
if [[ -z "${CURRENT}" ]]; then
  [[ -f "${BACKUP_FILE}" ]] && RESTORED="$(tr -d '\r\n' < "${BACKUP_FILE}")"
  [[ -n "${RESTORED}" ]] || fail "NO_BACKUP"
fi

# Check every write target before the first write, so a denied path never leaves a half-applied toggle.
# The file itself needs checking too: a sandbox can deny it while its directory stays writable.
targets=("${REAL_DIR}" "${REAL_SETTINGS}")
if [[ -n "${CURRENT}" ]]; then
  if [[ -e "${BACKUP_FILE}" ]]; then
    targets+=("${BACKUP_FILE}")
  else
    targets+=("$(dirname "${BACKUP_FILE}")")
  fi
fi
for target in "${targets[@]}"; do
  [[ -w "${target}" ]] || fail "NOT_WRITABLE (${target})"
done

TMP_FILE="$(mktemp "${REAL_DIR}/.settings.json.XXXXXX")"
trap 'command rm -f "${TMP_FILE}"' EXIT
# mktemp creates the file as 0600; carry over the original permissions.
command cp -p "${REAL_SETTINGS}" "${TMP_FILE}"

if [[ -n "${CURRENT}" ]]; then
  jq 'del(.outputStyle)' "${REAL_SETTINGS}" >| "${TMP_FILE}"
  printf '%s\n' "${CURRENT}" >| "${BACKUP_FILE}"
  command mv -f "${TMP_FILE}" "${REAL_SETTINGS}"
  echo "TOGGLED: OFF (backup: ${CURRENT})"
else
  jq --arg style "${RESTORED}" '.outputStyle = $style' "${REAL_SETTINGS}" >| "${TMP_FILE}"
  command mv -f "${TMP_FILE}" "${REAL_SETTINGS}"
  echo "TOGGLED: ON (restored: ${RESTORED})"
fi
