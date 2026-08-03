#!/usr/bin/env bash
# Task 17: prove the deadline tests are RED against the pre-change fetch.py.
# Runs in a throwaway copy of the source tree so the live worktree - and the
# measurement runs using it - are never touched.
source "$(dirname "$0")/_t17_env.sh"
SCRATCH=/ceph/grid/home/jd3099/.cache/tmp/t17/redcheck
rm -rf "$SCRATCH"
mkdir -p "$SCRATCH"
cp -r "$PROJECT_DIR/data" "$PROJECT_DIR/scripts" "$SCRATCH/"
rm -rf "$SCRATCH/data/aerial/corpus/worldcover" \
       "$SCRATCH/data/aerial/corpus/strata" \
       "$SCRATCH/data/aerial/corpus/item_index" \
       "$SCRATCH/data/aerial/corpus/boundaries"
cd "$PROJECT_DIR"
git show "${1:-HEAD}:data/aerial/corpus/fetch.py" > "$SCRATCH/data/aerial/corpus/fetch.py"
cd "$SCRATCH"
export PYTHONPATH="$SCRATCH"
exec python -m pytest data/aerial/tests/test_corpus_fetch.py -q \
     -k "keeps_delivering or never_returns_still_trips or budget_its_own_size" \
     -p no:cacheprovider
