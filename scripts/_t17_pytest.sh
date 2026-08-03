#!/usr/bin/env bash
# Task 17: run pytest in the worktree with the project's venv.
source "$(dirname "$0")/_t17_env.sh"
exec python -m pytest "$@"
