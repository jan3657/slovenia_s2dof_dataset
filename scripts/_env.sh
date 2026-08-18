#!/usr/bin/env bash
# scripts/_env.sh — shared environment for the Slovenia S2→DOF dataset project. `source` this.
# CPU + network only (no GPU/training here). Shares the satellite_upscaling venv (rasterio, pyproj,
# pystac_client, geopandas, shapely, scipy, PIL, SimpleITK, cv2). Make a dedicated venv later if wanted.
set -eo pipefail   # note: NOT -u — venv activate / shell snapshots reference unset vars

export PROJECT_DIR="/ceph/hpc/home/drolej/projects/slovenia_s2dof_dataset"
export VENV="/ceph/hpc/home/drolej/venvs/satellite_upscaling"

# ---- Network & proxy (open OGC/STAC/Overpass/Geofabrik access) ----
# VEGA(no proxy): export http_proxy=http://www-proxy.ijs.si:8080
# VEGA(no proxy): export https_proxy="$http_proxy"
# VEGA(no proxy): export HTTP_PROXY="$http_proxy"; export HTTPS_PROXY="$http_proxy"
# VEGA(no proxy): export all_proxy="$http_proxy"; export ALL_PROXY="$http_proxy"
# VEGA(no proxy): export NO_PROXY="127.0.0.1,localhost,$(hostname -s 2>/dev/null),$(hostname -f 2>/dev/null)"
# VEGA(no proxy): export no_proxy="$NO_PROXY"

export TMPDIR="/ceph/hpc/data/s26t09-02-users/tmp"; mkdir -p "$TMPDIR"   # VEGA: project tmp, never NSC home

module load Python/3.11.5-GCCcore-13.2.0 2>/dev/null || true   # venv python needs module libs
cd "$PROJECT_DIR"
source "${VENV}/bin/activate"
echo "[slo-env] PROJECT_DIR=$PROJECT_DIR  venv=$VENV"
