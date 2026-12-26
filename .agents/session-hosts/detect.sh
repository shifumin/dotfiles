#!/usr/bin/env bash
# Print the session host this shell runs in: a folder name in this directory, or "none".
# The first match wins; Herdr comes first because it also runs inside Rex panes.
set -euo pipefail

if [[ "${HERDR_ENV:-}" == "1" ]]; then
  echo herdr
elif [[ -n "${REX_BLOCK:-}" ]]; then
  echo rex
else
  echo none
fi
