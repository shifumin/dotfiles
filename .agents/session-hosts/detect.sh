#!/usr/bin/env bash
# Print the session host this shell runs in: a folder name in this directory, or "none".
# The first match wins.
set -euo pipefail

if [[ -n "${REX_BLOCK:-}" ]]; then
  echo rex
else
  echo none
fi
