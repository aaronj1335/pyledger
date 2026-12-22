#!/bin/bash
set -euo pipefail

if [ "${CLAUDE_CODE_REMOTE:-}" != "true" ]; then
  exit 0
fi

git config --local user.name 'Aaron Stacy'
git config --local user.email '787066+aaronj1335@users.noreply.github.com'

required_uv_spec="$(sed -n \
  "s/^required-version = '\(.*\)'$/\1/p" \
  "$CLAUDE_PROJECT_DIR/pyproject.toml")"
if [ -n "$required_uv_spec" ] &&
    ! uv --directory "$CLAUDE_PROJECT_DIR" version >/dev/null 2>&1; then
  python3 -m pip install --quiet --user --only-binary=:all: "uv$required_uv_spec"
fi
