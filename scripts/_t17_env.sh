#!/usr/bin/env bash
# Task 17 worktree environment. Same as scripts/_env.sh but rooted in the
# worktree so the diagnosis runs against the code under test.
export PROJECT_DIR="/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset/.claude/worktrees/agent-a863b1b9f907cfccf"
export VENV="/ceph/grid/home/jd3099/venvs/satellite_upscaling"
export http_proxy=http://www-proxy.ijs.si:8080
export https_proxy="$http_proxy"
export HTTP_PROXY="$http_proxy"; export HTTPS_PROXY="$http_proxy"
export all_proxy="$http_proxy"; export ALL_PROXY="$http_proxy"
export NO_PROXY="127.0.0.1,localhost,$(hostname -s 2>/dev/null),$(hostname -f 2>/dev/null)"
export no_proxy="$NO_PROXY"
export TMPDIR="/ceph/grid/home/${USER:-$(whoami)}/.cache/tmp"; mkdir -p "$TMPDIR"
export PYTHONPATH="$PROJECT_DIR"
cd "$PROJECT_DIR"
source "${VENV}/bin/activate"
