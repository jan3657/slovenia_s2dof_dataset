#!/usr/bin/env bash
# Wait out the store migration, prove the copy is faithful, then queue M2/M3.
#
# The store had to leave home: home is capped at 2.00 TB by ceph.quota.max_bytes
# and already holds 1.60, which does not fit 200k crops. `/ceph/projects/e7` has
# no quota. The chain must not start against a half-copied store, because
# `--resume-fetched` reads the store to decide what is already on disk and would
# silently plan a fetch for crops that exist.
#
# Verification is by count and by bytes, not by rsync's exit code alone - the
# copy was suspended and resumed with SIGSTOP/SIGCONT, and a resumed rsync that
# loses its source can still exit 0 having written nothing further.
set -uo pipefail

SRC=/ceph/grid/home/jd3099/corpus/pilot50k
DST=/ceph/projects/e7/jd3099/s2dof/store/pilot50k
LOG=/ceph/projects/e7/jd3099/s2dof/logs/migrate_then_chain.log

exec >>"$LOG" 2>&1
echo "=== $(date '+%F %T') waiting for migration ==="

while ps -u "$USER" -o args --no-headers | grep -q "[r]sync.*pilot50k"; do
    n=$(find "$DST" -type f 2>/dev/null | wc -l)
    echo "$(date '+%F %T') copying, $n files"
    sleep 300
done

src_n=$(find "$SRC/crops" -type f 2>/dev/null | wc -l)
dst_n=$(find "$DST/crops" -type f 2>/dev/null | wc -l)
src_b=$(du -sb "$SRC/crops" 2>/dev/null | cut -f1)
dst_b=$(du -sb "$DST/crops" 2>/dev/null | cut -f1)
echo "$(date '+%F %T') crops: src $src_n files / $src_b B, dst $dst_n / $dst_b B"

if [ "$src_n" -ne "$dst_n" ] || [ "$src_b" -ne "$dst_b" ]; then
    echo "MIGRATION INCOMPLETE - not queueing the chain. Re-run the rsync."
    exit 1
fi

# The source stays put. Reclaiming home is a separate, deliberate step; a
# milestone that is mid-fetch is the worst possible moment to delete the only
# other copy of 68 GB of crops.
echo "$(date '+%F %T') copy verified, queueing 200k then 1m"
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset || exit 1
sbatch scripts/slurm_milestone.sbatch 200k 1m
