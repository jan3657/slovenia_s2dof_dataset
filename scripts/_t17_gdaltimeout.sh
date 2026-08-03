#!/usr/bin/env bash
# Task 17: does a TIGHTER GDAL per-request ceiling survive where 300 s does not?
# Same 8 x N work items, same width, only GDAL_HTTP_TIMEOUT / MAX_RETRY moved.
# GDAL reads these from the environment as well as from rasterio.Env, and
# `gdal_network_env()` sets them explicitly, so this wrapper edits the module
# constants in place for the child process only.
source "$(dirname "$0")/_t17_env.sh"
export T17_GDAL_TIMEOUT="${1:-60}"
export T17_GDAL_RETRY="${2:-2}"
GPH="${3:-30}"
exec python - "$GPH" <<'PY'
import os, sys
sys.path.insert(0, os.environ["PROJECT_DIR"])
from data.aerial.drivers.transport import gdal_net
gdal_net.GDAL_HTTP_TIMEOUT_S = int(os.environ["T17_GDAL_TIMEOUT"])
gdal_net.GDAL_HTTP_MAX_RETRY = int(os.environ["T17_GDAL_RETRY"])
print(f"GDAL_HTTP_TIMEOUT={gdal_net.GDAL_HTTP_TIMEOUT_S} "
      f"MAX_RETRY={gdal_net.GDAL_HTTP_MAX_RETRY}", flush=True)
from scripts.measure_fetch_concurrency import main
raise SystemExit(main([
    "--pool", "/ceph/grid/home/jd3099/.cache/tmp/t17/pool3k/pool.json",
    "--out", f"/ceph/grid/home/jd3099/.cache/tmp/t17/probe_gdal{os.environ['T17_GDAL_TIMEOUT']}",
    "--label", f"gdal{os.environ['T17_GDAL_TIMEOUT']}",
    "--workers", "8", "--max-in-flight", "16",
    "--groups-per-host", sys.argv[1],
    "--group-timeout-s", "300", "--host-failure-limit", "99"]))
PY
