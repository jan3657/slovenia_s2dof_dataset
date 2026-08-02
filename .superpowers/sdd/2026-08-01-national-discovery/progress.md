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
Task 9: complete (commits 086a10f..71b0ea7, merged at 16b0068). Six commits, one
  per TDD step, exactly as asked.
  RED captured VERBATIM, which is the point of the task:
    CellReport(family='built', target=8, filled=0, deficit=8, eligible=0, rejections=())
  A 100% deficit on 36% of the corpus, reported as an ordinary shortfall with no
  error raised. That is the bug, now permanently a test.
  Load-bearing probe: reverting the grouping line fails 3 tests, one with
  DID NOT RAISE - the guard demonstrably reaches its call site.
  NO design collision: the ten-family label and the quota family are genuinely
  two fields, so mapping loses nothing downstream.
Task 9: SCOPE EXPANSION, disclosed and correct. Closing the bug exposed its
  MIRROR - a ten-family quota cell against a unit-grouped pool starves
  identically. So allocate now REFUSES a quota cell naming a scene family rather
  than a unit, and two live call sites (scripts/smoke_build.py and the
  test_corpus_package fixture) were switched to QUOTA_FAMILY_SHARES. Beyond the
  brief's file list, but the right call: fixing one direction and leaving the
  mirror open would have been worse than not fixing either.
  VISIBLE OUTPUT CHANGE: smoke-report quota cell names are now the six units.
Task 9: minor (deferred): family_shares is still unvalidated against the quota
  cells - a mismatch raises a loud KeyError mid-reapportion rather than failing
  silently, so it is acceptable, but it is not checked up front.
Suite after T9 merge: 1423 passed.
Task 2: complete (commits fc2574f..fa4690b, merged at 156576a), 20 new tests.
  Deviation disclosed and correct: the brief's "18 MB + 146 MB" were COMPRESSED
  sizes; decoded the pair is 3.9 GB, so load() classifies strip by strip and
  keeps only int8 codes (650 MB). Briefed interfaces unchanged.
Task 2: CONCERN 1 CONFIRMED BY THE CONTROLLER, and it was right. The agent
  flagged it as unverifiable because the rasters are gitignored and absent from
  its worktree; the controller has them. Measured on the real pair:
    SMOD water cells (class 10):   365,190,496
      where BUILT-S is NoData:     327,178,842   = 89.6%
      where BUILT-S is valid:       38,011,654
  The NoData-in-EITHER-raster rule defers 89.6% of water cells instead of
  classifying them. Most of that is open ocean no footprint covers, so
  corpus-level damage is smaller than the raw figure - but the RULE is wrong,
  coastal and inland water inside real footprints is affected, and every deferred
  cell becomes a WorldCover network read the design exists to avoid.
  -> fix round 1 dispatched: rules 2 and 3 (rural_village, water) need only SMOD;
     only rule 1 (built) needs BUILT-S. SMOD NoData still defers everything.
  -> also asked for census to surface an "undecided" key: Task 3 needs it, and a
     census that hides what it could not classify would OVERSTATE supply.
Task 2: minor (accepted, no action): data/aerial/corpus/strata.py and Task 1's
  strata/ directory share a name; CPython resolves it deterministically.
Task 2: fix round 1/5 (commits cfd3448..74a81e5, merged). RED was
  `assert None == 'water'` (4 failed, 17 passed) -> GREEN 21 passed.
  Rule now: SMOD NoData defers everything; BUILT-S NoData defers ONLY rule 1.
  The implementer's own framing of why this is not a D2 violation is worth
  keeping: "a cell whose built-up surface cannot be MEASURED is a cell that
  cannot be SHOWN to be built". The 365M/327M/89.6% measurement is now in the
  family_codes docstring with "do not reintroduce the symmetry; it looks tidier
  and is wrong in the common case."
  census gained UNDECIDED_KEY, deliberately OUTSIDE QUOTA_FAMILIES so nothing
  allocates to it by iterating families. Seven values now sum to every cell
  centre inside the geometry (asserted).
  Suite with fix: 1441 passed, 3 skipped.
Task 2: complete (review folded into the controller's own measurement, which is
  what drove the fix).
Task 3: SCOPE REDUCED before dispatch - Task 2 already delivered census() with
  the undecided key, so Task 3 is now shortfalls() plus the CROSS-CHECK of
  census() against scripts/smod_census.py, the controller's reference that
  produced the spec's numbers. Told explicitly: if they disagree, STOP and
  report; do not force agreement. Reference built-fraction figures to reproduce:
  si_neighbours 23,652 / eu_rest 16,542 / naip 167,471 / southern 2,153.
  Also told the real rasters are gitignored and must be copied from the main
  checkout (read-only) - the same trap that cost Task 5 of the previous plan a
  fixture rebuild.
Suite verified by controller at merged head ee6ea68: 1444 passed (main checkout;
the worktree figure of 1441+3 skipped is the same total - the 3 boundary tests
need a gitignored derived layer that exists here).
Merged so far: T1 (8a35a6f), T6 (421580f), T4 (25c8818), T9 (16b0068),
T2 + its fix (156576a, ee6ea68).
Remaining: T3 (running), T5, T7, T8.
