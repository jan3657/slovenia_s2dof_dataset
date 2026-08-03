#!/usr/bin/env bash
# Task 17: report the acquisition's crop count every minute until it stops
# growing for three checks in a row (or the target is hit).
DIR="${1:-/ceph/grid/home/jd3099/.cache/tmp/t17/acquire}"
LAST=-1
STILL=0
while true; do
  N=$(find "$DIR/crops" -name '*.png' 2>/dev/null | wc -l)
  echo "$(date +%H:%M:%S) crops=$N"
  if [ -f "$DIR/ingest_report.json" ]; then echo "REPORT WRITTEN"; break; fi
  if [ "$N" = "$LAST" ]; then STILL=$((STILL+1)); else STILL=0; fi
  LAST=$N
  if [ "$STILL" -ge 20 ]; then echo "STALLED at $N"; break; fi
  sleep 60
done
