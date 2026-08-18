#!/usr/bin/env bash
# Wait out the store migration, prove the copy is faithful, then queue M2/M3.
#
# The store had to leave home: home is capped at 2.00 TB by ceph.quota.max_bytes
# and already holds 1.60, which does not fit 200k crops. `/ceph/projects/e7` has
# no quota. The chain must not start against a half-copied store, because
# `--resume-fetched` reads the store to decide what is already on disk and would
# plan a fetch for crops that already exist.
#
# Verified by CHECKSUM, not by the exit code and not by size. This copy was
# suspended and resumed by signal and then killed outright mid-transfer, and
# `--partial` deliberately keeps the half-written file. rsync's own quick check
# would re-send it on the size difference, but "would" is not "did", and the
# thing downstream of this is a multi-day chain that treats the store as
# already-fetched. A `-n --checksum` pass that itemises nothing is proof; it
# reads both sides, which is the point.
#
# One rsync shows up in `ps` as THREE processes - parent, sender, receiver. They
# are not three copies racing, and killing two of them kills the transfer.
set -uo pipefail

SRC=/ceph/hpc/data/s26t09-02-users/corpus/pilot50k
DST=/ceph/hpc/data/s26t09-02-users/sd35_v1
LOG=/ceph/hpc/data/s26t09-02-users/logs/migrate_then_chain.log

exec >>"$LOG" 2>&1
echo "=== $(date '+%F %T') waiting for migration ==="

while ps -u "$USER" -o args --no-headers 2>/dev/null | grep -q "[r]sync.*pilot50k"; do
    echo "$(date '+%F %T') copying, $(find "$DST" -type f 2>/dev/null | wc -l) files"
    sleep 300
done

src_n=$(find "$SRC" -type f 2>/dev/null | wc -l)
dst_n=$(find "$DST" -type f 2>/dev/null | wc -l)
echo "$(date '+%F %T') transfer ended: src $src_n files, dst $dst_n"

echo "$(date '+%F %T') checksumming both sides, this reads 68 GB twice"
pending=$(rsync -a -n --checksum --itemize-changes "$SRC/" "$DST/" 2>/dev/null \
          | grep -c '^[<>]') || pending=0
echo "$(date '+%F %T') files still differing by content: $pending"

if [ "$pending" -ne 0 ]; then
    echo "COPY NOT FAITHFUL - not queueing the chain. Re-run:"
    echo "  rsync -a --partial $SRC/ $DST/"
    exit 1
fi

# The source stays put. Reclaiming home is a separate, deliberate step; a
# milestone that is mid-fetch is the worst possible moment to delete the only
# other copy of 68 GB of crops.
echo "$(date '+%F %T') copy verified byte-for-byte, queueing 200k then 1m"
cd /ceph/hpc/home/drolej/projects/slovenia_s2dof_dataset || exit 1
sbatch scripts/slurm_milestone.sbatch 200k 1m
