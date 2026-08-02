# SDD ledger — plan: docs/superpowers/plans/2026-08-01-national-discovery.md

Base: 67b0ae4 on design/aerial-source-registry. Suite baseline: 1395 passed.

Dependencies: T2<-T1, T3<-T2, T5<-T2,T3,T4, T7<-all, T8<-T7.
T1, T4, T6 are mutually independent -> wave A in PARALLEL WORKTREES.
(Controller error earlier in this project: two implementers in one checkout saw
each other's uncommitted files and one reported a meaningless suite figure.
Never again - parallel implementers get parallel worktrees.)

## Progress

Wave A (T1, T4, T6) dispatched, then the session ended mid-flight. All three
agents produced NOTHING: two worktrees survived at base 67b0ae4 with zero commits
and zero uncommitted changes, the third worktree was never created, and no report
files were written. Verified before discarding. Stale worktrees removed; wave A
re-dispatched from scratch.
Task 6: complete (commits 79a9076..85137d4, merged at 421580f). quota_table was
  already generic over any family_shares mapping, so allocate.py needed no code
  change and no existing test needed updating. Suite 1394 passed, 3 skipped in a
  fresh worktree - the 3 skips are test_corpus_boundaries.py cases needing
  untracked generated layers, which PASS in the main checkout. That reconciles
  the worktree's 1394+3 against the main checkout's 1395+0; same total, not a
  regression.
Task 6: CROSS-CUTTING DEFECT surfaced by its implementer, verified by the
  controller at allocate.py:278. `_Allocation` keys by_cell on
  scene[...].primary_family (TEN-family) while QuotaCell.family is now SIX-unit,
  and no ten-to-six mapping exists anywhere in the tree. No crop's primary_family
  is ever literally "built", so the built quota - 36% of the corpus - would match
  zero crops and report a 100% deficit with NO error raised. Silent starvation,
  the exact failure shape this project keeps finding.
  -> Raised as TASK 9 (new, not in the original plan), dispatched. Blocks Task 7.
     Its RED step is to run the built-quota test against current code and capture
     the 100% deficit verbatim - the bug as a test.
Task 1: complete (commits 2b67f73..757a09a, merged at 8a35a6f). Rasters verified
  as specified: both 36082x18000, ESRI:54009, 1000 m, BYTE-IDENTICAL transforms,
  so cell-aligned and a cell count is a km^2 count.
  BUILT-S uint32 nodata 4294967295 sha256 c3998b5c...43c5
  SMOD    int16  nodata -200        sha256 1e2d7d7a...53a0
  Spot-check at Ljubljana: SMOD 30 (urban centre), 332,405 m^2 built, same cell
  index in both rasters.
  CONTROLLER ACTION: the .tif files are gitignored and existed only in the agent's
  worktree. Copied into the main checkout and `fetch_strata_layers.py --check`
  re-verified there ("strata rasters unchanged"). Any future worktree needing the
  REAL rasters must copy or re-fetch them; Task 2's tests use synthetic rasters
  and do not need them.
Task 1: minor (deferred): no registry.yaml entry for eu_jrc_ghsl_ccby40. The
  licence text and sha256 sidecar ARE archived under data/aerial/sources/licences/.
  Fold the registry entry into Task 7.
Task 1: minor (deferred): strata_paths() is repo-root-relative, matching
  BOUNDARIES_ROOT, so callers must run from the repo root.
SECOND session interruption (T4, T9, T2 in flight). Recovery, verified before
acting rather than assumed:
  T4 (a5ec230ba361c78db): 1 commit SURVIVED - 7793bfe with footprint_index.py
    (238 lines) + tests (176 lines), its message claiming 1408 passed/3 skipped.
    Plus ~17 uncommitted test lines. RESUMED via SendMessage, context intact.
  T9 (ab53aa423882094a9): 0 commits but 82 uncommitted lines in
    test_corpus_allocate.py - test_the_built_quota_is_filled_by_the_five_built_
    families plus a _shifted helper. Controller read it: it is the RIGHT test,
    asserting eligible==12, filled==8, deficit==0 against a ("naip","built")
    cell. RESUMED and told to commit that RED first, before anything else.
  T2 (aa3d0a0c0818b6336): no worktree, nothing produced. Re-dispatched fresh.
LESSON CONFIRMED: "commit early and often" is what separated T4's surviving work
from T2's total loss. It is now in every dispatch prompt, naming the failure.
Task 4: complete (commits 7793bfe..b981c38, merged at 25c8818). lattice.py
  composed cleanly - NO second lattice; bboxes are cell_bbox verbatim, so the
  non-overlap invariant is held by the code that always held it. The only
  duplicated arithmetic is a vectorised cell_centre (one point-in-polygon test
  per draw, millions of draws), pinned back to lattice by two tests.
  MEASURED: 1,000 cells over a country-sized box = ~1,100-1,700 draws, 0.03-0.10 s,
  <1 MB, IDENTICAL whether the covering range is 40k or 17.7M cells - which is
  the property that proves it never materialises the range. 85,000 from CONUS =
  2.5 s / 39 MB. Worst case (85,000 asked of a 38,750-cell supply): returns
  38,745 after 11.2 s and STOPS.
  Budget = 64 * min(limit, covering_cells); exhausted -> returns short, never
  raises, never loops.
  The uncommitted work recovered from the interruption was deliberate, not an
  experiment: 6087eb3 pins the densified projection against
  rasterio.warp.transform_bounds, which it exceeds by 134 m on a CONUS box -
  wider never narrower, so no candidate ground is silently excluded.
Task 4: minor (deferred): centre-in-footprint acceptance admits cells straddling
  the footprint edge. Ingest rejects them later, but they cost a fetch each.
  -> TASK 8 MUST MEASURE THIS; if the rate is material it is a real cost at 85k.
Task 4: minor (deferred): lru_cache'd pyproj Transformer is not thread-safe
  (same pattern already present in dedup.py).
Task 4: minor (deferred): DRAWS_PER_CELL=64 is chosen, not derived.
Suite after T4 merge, main checkout: 1417 passed.
CONTROLLER SPOT-CHECK of Task 4's central claim (independent of its own tests):
  1,000 cells from a Slovenia-sized box  -> 0.05 s, 1000 unique
  1,000 cells from a CONUS-sized box     -> 0.02 s, 1000 unique
  20,000 cells from CONUS                -> 0.09 s
  Wall-clock is FLAT across a ~440x difference in covering-range size, which is
  the observable property proving the range is never materialised. Verified.
