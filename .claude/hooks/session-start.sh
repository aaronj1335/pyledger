#!/bin/bash
set -euo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

git config --local user.name 'Aaron Stacy'
git config --local user.email 'aaron.r.stacy@gmail.com'

required_uv_version="$(sed -n \
  "s/^required-version = '\(.*\)'$/\1/p" \
  "$CLAUDE_PROJECT_DIR/pyproject.toml")"
if [ -n "$required_uv_version" ] &&
    [ "$(uv --version 2>/dev/null | awk '{print $2}')" != "$required_uv_version" ]; then
  python3 -m pip install --quiet --user "uv==$required_uv_version"
fi
