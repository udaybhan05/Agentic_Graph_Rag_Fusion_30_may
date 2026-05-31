#!/usr/bin/env bash
# Post-edit hook: auto-format Python files with ruff after Write/Edit.
# Reads tool input JSON from stdin, extracts file_path, runs ruff format + check --fix.
set -euo pipefail

command -v jq &>/dev/null || exit 0

INPUT=$(cat)
FILE_PATH=$(echo "$INPUT" | jq -r '.tool_input.file_path // empty')

[[ -z "$FILE_PATH" ]] && exit 0
[[ "$FILE_PATH" != *.py ]] && exit 0
[[ ! -f "$FILE_PATH" ]] && exit 0

RUFF="${CLAUDE_PROJECT_DIR:-.}/.venv/bin/ruff"
[[ ! -x "$RUFF" ]] && RUFF=$(command -v ruff 2>/dev/null || true)
[[ -z "$RUFF" ]] && exit 0

# Stderr is preserved (was 2>/dev/null) so a real format/lint failure is
# visible in the hook output instead of silently no-op'ing — the ``|| true``
# still keeps the hook non-blocking when ruff errors out on a transient.
"$RUFF" format "$FILE_PATH" || true
"$RUFF" check --fix "$FILE_PATH" || true

exit 0
