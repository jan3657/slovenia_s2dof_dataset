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
Task 3: complete (commits 00a3e09..a00c5db, merged at 1119edd). THE TWO CENSUSES
  AGREE: built km^2 at >=10% differs by 11 / 5 / 15 / 0 across the four blocks,
  worst 15 in 167,471. All 19 disputed US cells lie within 405 m of an admin
  boundary and NO interior cell differs - polygon membership under two
  reprojection methods, not the D2 rule. The census can be trusted.
Task 3: FINDING - admin_ne10m.geojson has ZERO German features (controller
  verified: SI 193, AT 9, CH 26, IT 110, DE 0, NL 15, ES 52, US 51, NZ 23).
  Germany is in admin_de_kreise.geojson, 434 Kreise, whose only property is
  `unit`. So eu_rest's 16,542 was NL+ES only; Germany adds 28,135 km^2 and real
  headroom is 7.9x, not the spec's "2.9x (tight)". Spec corrected at 8a92544.
  NOT COSMETIC: a footprint from admin_ne10m alone hands de_niedersachsen/dop20 -
  one of the eight release-ready products - ZERO candidate cells with no error.
  Same silent-starvation shape Task 9 just closed. Baked into Task 5's dispatch.
Task 3: note - the COMMITTED scripts/smod_census.py counts SMOD classes and never
  reads BUILT-S; the spec's built-fraction table came from an uncommitted
  adaptation. Task 3 reconstructed the reference and reproduced all eight
  published figures exactly.
Task 5: complete (commits 4a93194..27308f4, merged at fb6833f), 1462 passed.
  STEP 5 PROOF INDICTED THE BRIEF, which is the best possible outcome: with the
  guard removed, the brief's OWN two assertions still passed - ten cells of
  ground yields ten crops either way - so that test alone proved nothing. The
  implementer added an assertion on how much ground the sampler ASKS for, which
  does fail: 19x the ask for identical output (31,768 draws vs 1,672 on a
  realistic footprint). It does not hang; Task 4's draw budget bounds it.
  Two defects found by probing OUTSIDE the tests, both fixed test-first:
    - a fixed 4x oversample filled 2 of 10 on a realistic mix. Built is ~2% of
      NAIP, so the 36% built quota would have come back near-empty AND SILENT.
    - transform_bounds cost 202 microseconds per DRAWN cell.
Task 5: CONCERN 1 -> TASK 10 (new). discover_pool never applies PoolCaps and its
  cap_binds is empty; build_pool exists to "enumerate candidate crops
  deterministically UNDER THE POOL CAPS". Uncapped, NAIP's 25.4x headroom lets
  the most abundant source dominate exactly as spec 7.2 forbids. Dispatched with
  the crux named: three of five caps need SourceTile identity that does not exist
  at discovery time, and a cap that cannot be evaluated must be DECLARED.
Task 5: minor (deferred): census refuses antimeridian footprints - the real
  southern footprint must split off the Chathams.
Task 5: minor (deferred): MAX_CELLS_PER_PASS=200_000 and CANDIDATES_PER_CROP=4
  are extrapolated from Task 4, not measured. Task 8 should measure them.
Task 5: note - the brief's _fake_strata sketch could not work; census() reads the
  arrays directly. A real Strata over a synthetic 256 m array was used. My error.
Task 10: complete (commits 1e2028b..cdcf4a9, merged at 27e8d74), 1466 passed.
  ENFORCED: provider, spatial_cell, admin_region, survey. DEFERRED: source_tile
  ONLY. Task 5's header claimed three caps need tile identity; measured, only one
  does. admin_region is centroid-resolved; survey is real but coarser (plan-level
  year, so it binds EARLIER than truth, never later - flagged in the reason).
  source_tile genuinely cannot bind: discovery mints one unique tile per crop.
  THE DESIGN DECISION WORTH KEEPING: source_tile is ABSENT from cap_binds rather
  than present as 0, because a 0 would read as "enforced, never bound". A test
  asserts set(cap_binds) | set(deferred_caps) == set(POOL_CAP_NAMES), so no cap
  can silently vanish, and it MEASURES the uniqueness the deferral rests on.
  Machinery SHARED, not duplicated: build_pool's inline caps extracted to
  plan_pool.PoolCapLedger, behaviour-preserving, its 34 tests untouched. Chose
  this over allocate.CapLedger deliberately - wrong tile key, and it carries the
  2 km separation the pool stage must not apply.
Task 10: minor (deferred): census tests now declare caps=_LOOSE (their fixture is
  one product/region/year where the survey cap binds at 3); assertions unchanged
  and the default path has its own test.
Task 10: minor (deferred): cap-blocked cells are minted before rejection
  (~200 us each) - bounded, not optimised, to avoid forking the cap logic.
Task 10: CONCERN 3 -> folded into Task 7: deferred_caps does not reach
  write_ingest_report because discover_pool is not wired to ingest at all.
Task 7 dispatched with FOUR accumulated requirements beyond its brief: both
  boundary layers (Germany!), deferred_caps into the report, the GHSL registry
  entry Task 1 left, and the V1.4 amendment with its measured reasons.
Task 7: complete (commits e0b3a90..dbefaa3, merged at 440090a), 1480 passed.
  *** THE CEILING IS GONE ***: --national --stop-after discovery --limit 50000
  produced a 39,209-ENTRY POOL against the AOI harness's 252. ~155x.
  Germany confirmed yielding cells: 3,184 entries, each resolved to a REAL Kreis
  (DE-03241-Region Hannover x230, DE-03454-Emsland x178, ...). Niedersachsen is
  cut out of Germany by the AGS key its Kreis names carry, not by a bounding box.
  That is what querying BOTH boundary layers bought; without it this product
  would have contributed zero, silently.
  V1.4 amendment written; GHSL registry entry + evidence file added.

Task 7: TWO FINDINGS THAT CHANGE THE PICTURE, both recorded not smoothed over.

  (A) FETCHABILITY. A national pool is fetchable only on RENDERED routes.
      Item-index routes (STAC/WFS) carry no plan-level href, so a drawn cell has
      no asset to fetch. Reported per product as `fetchable_from_plan_href`.
      Task 8 Step 2 would fail most crops on 5 of the 8 products.
      This is a REAL GAP BETWEEN SPEC D3 AND THE IMPLEMENTATION: D3 said
      footprints come from each route's own index (STAC bbox query, WFS sheet
      index, WMS GetCapabilities extent), but the implementation used declared
      coverage boxes for all of them. Pooling 39k cells is not the same as being
      able to fetch 39k crops.

  (B) SUPPLY IS SMALLER THAN THE COUNTRY-LEVEL CENSUS. Measured over the
      release-ready FOOTPRINTS rather than whole countries, si_neighbours is now
      SHORT TOO: 3,179 km^2 built against 3,773 needed = 0.84x, alongside
      southern at 0.76x. southern and naip reproduce the design's figures.
      My census counted whole countries; the sources do not cover whole
      countries. The spec's headroom table is therefore optimistic for any block
      whose sources are regional (si_neighbours is AT+CH+IT+SI regional products).

Task 7: minor (deferred): the coverage table is hand-declared - typos raise but
  completeness is not checkable; route-index discovery (D3) is the real fix.
Task 7: minor (deferred): one CRS per product, where NAIP and PNOA span several.
Task 7: minor (deferred): the WorldCover refinement pass is bounded and
  stub-tested but never measured live.
Task 7: minor (deferred): 146 s per run, dominated by one 3.9 GB decode.
Suite verified by controller at 440090a: 1483 passed.
All eight plan tasks plus the two the plan grew (T9 ten-to-six mapping, T10 caps)
are merged. Task 8 (measurement only, no code) dispatched against the main
checkout, told to quantify the fetchability gap in crop terms and to state
plainly if any target was missed.
Task 8: complete (commit f54f311). MEASUREMENT, no code changed.
  Pool 39,209 in 148.4 s. Old ceiling recomputed independently from the committed
  smoke_report.json: 168 tiles, per_source_pool sums to exactly 252 -> 155.6x.
  BUT: 46.1% of the 85,000 target - MISSED by 45,791.
  FETCHABLE: 11,023 / 39,209 = 28.1%, measured LIVE not inferred - 2/2 on
  rendered routes, 0 OF 36 on the four STAC products, every failure a
  RasterioIOError opening a catalogue endpoint as a raster. Egress ruled out two
  ways. Real pilot ceiling today: 11,023 crops, three products, two blocks.
  THREE OF SIX QUOTA UNITS EMPTY (agriculture/forest/mountain = 37,400 crops);
  realised mix 75.5% built against a 36% design share. Cause: the WorldCover
  refiner has still never run at scale - deliberately not run, being a per-cell
  network read.
  Blocks short: southern 0.76x AND si_neighbours 0.84x; every block under its
  pool target (naip 64%, eu_rest 53%, si_neighbours 27%, southern 16%).
  Edge-straddling 3.85% (NZ worst 12.77%).
  CONSTANTS: CANDIDATES_PER_CROP is INERT - factor 8 gives a byte-identical pool.
  MAX_CELLS_PER_PASS binds on 21 of 26 passes; raising it 5x buys +13.2% pool for
  2.08x wall clock and SKEWS a block's quota to the first product visited,
  costing nl_pdok - a FETCHABLE product - 74% of its entries.

ALL TEN PLAN TASKS MERGED. Suite 1483. Worktrees pruned, branches deleted.

Task 11 (new): close the D3 gap - resolve a drawn cell to a real asset href via
  each route's own discovery driver, so item-index routes become fetchable.
  Stalled at the live check (third watchdog stall in this project) with THREE
  COMMITS SURVIVING and a clean tree: 7882aa8 RED, bfe41ff resolution,
  4a16893 one request per region. Resumed to finish the live check, the
  load-bearing proof, the suite and the report.
Task 11: complete (12 commits, merged at 2db773f). Suite 1501 passed.
  FETCHABLE 5.4% (51/952) -> 100.0% (476/476), same seed/footprints/census with
  resolution the only difference. Live proof: 6 of 6 crops written, 3 on a STAC
  product where Task 8 measured 0 of 36.
  BATCHING HOLDS - the constraint that mattered most against public catalogues:
  69/123/139 driver queries for a 1,000-cell pool (si_dof/swisstopo/niedersachsen),
  HARD CEILINGS 96/187/255 whatever the pool size; 178 queries for the whole
  959-cell national run.
  THE DROP COUNTER EARNED ITSELF ON ITS FIRST RUN: it exposed a live bug where
  GURS WFS returns 400 above count=300, which had silently turned EVERY Slovenian
  cell into an index_error. Fixed, verified 30/30. This is exactly why
  requirement 3 said drops must be counted with a reason rather than skipped -
  a fourth silent starvation, caught by the instrument built to catch it.

Task 11: THE REMAINING GAP, declared not hidden. NAIP (35% of the corpus) and
  LINZ (15%) resolve NOTHING - half the corpus by share.
    NAIP: items are per-UTM-zone (EPSG:26915) against a single 5070 lattice.
          Fix is one plan per zone. Tractable.
    LINZ: NO SPATIAL INDEX AT ALL. One bucket costs 2,105 item GETs (~10.7 min)
          against one of 823 collections - the walk IS the query. Needs a
          different approach, not a bigger loop.
  Both are declared, both drop-counted, neither queried.
Task 11: minor (deferred): swisstopo loses 21% and Niedersachsen 78% to
  too_many_source_tiles - stacked survey years with no `vintage` on those plans.
  Cheapest recovery available.
Task 11: minor (deferred): the before/after table predates the GURS fix.
Task 11: minor (deferred): allocate will bind on REAL tiles for the first time;
  not exercised end to end.

FOURTH session interruption (T12 NAIP per-zone, T13 refiner at scale).
Recovery, verified before acting:
  T12 (a67fca5db6c6e4423): TWO COMMITS SURVIVED - 4d5045c RED, f15ad8b the
    per-zone footprints. Report written but uncommitted. Resumed.
  T13 (ae096b39b344a03e8): 0 commits but 517 UNCOMMITTED LINES across 5 files
    survived, including ordered_map_threads in parallel.py. Controller read the
    diff: it is the right call and its reasoning is sound - ordered_map runs
    PROCESSES because QC/dedup are CPU-bound numpy, while WorldCover refinement
    sits in libcurl, so THREADS are correct and worker policy still has one home.
    Resumed and told to commit before anything else.
Both resumed with their context intact rather than restarted.
Task 12: complete (4 commits: 4d5045c red, f15ad8b green, 39c1c9d + c06e03c
  report). Suite 1512 passed, 3 skipped, from a 1498+3 baseline measured on
  3397fd5; 14 tests added, none touched.
  REPRODUCTION CAVEAT: symlinking the gitignored strata/boundary layers in for
  the live check un-skips 3 layer-gated tests in test_corpus_boundaries (skipif
  is evaluated at COLLECTION) - more coverage, but the skip count stops matching
  the baseline's and the two runs are not comparable. The figure above is with
  the symlinks removed. Anyone re-measuring must do the same.
  NAIP RESOLVED 0/195 (0.0%) -> 190/195 (97.4%), all 190 fetchable, live
  against the Planetary Computer; 5 of 5 crops written for real. The only
  drops are 5 no_covering_item; tile_crs_mismatch is gone from the counter and
  us_naip is gone from UNRESOLVABLE_INDEX_ROUTES.
  THE ZONE MAPPING HAS ONE HOME: `utm_zone_for_lon` (half-open 6-degree bands)
  and its inverse `utm_zone_band`; the CRS is arithmetic (26900 + zone), never
  a list. Task 11 predicted this fix would need a state->zone table - it does
  not, and a table would have been the second home.
  THE CAP KEY DID NOT MOVE: two zone plans over Kansas admit floor(0.15*24)==3
  crops BETWEEN them, one survey's ceiling. Had the split reached the key the
  same run would hold 6. National run: 44 states, 47 surveys, no cap bound.
  BATCHING HELD: 971 queries for a 1,000-cell pool against 964 for the single
  plan replaced - 1.007x for 10x the plans - and the hard ceiling FELL, 25,638
  buckets against 32,092, because zone clips bound CONUS tighter than one
  Albers bbox. Live: 185 queries for 195 cells.
Task 12: THE SKEW THE BRIEF WARNED OF DID HAPPEN, and the survey-cap test caught
  it on its first run: with the block visiting all ten plans in order, EPSG:26914
  took everything and 26915 got nothing. Fixed by `visit_order`/`plan_share` in
  discover_pool - A PRODUCT SPLIT INTO TEN PLANS IS STILL ONE PRODUCT and shares
  its own quota between its own plans. plans_left==1 returns `remaining`
  unchanged, so every other product is bit-for-bit as before. Live result: 17-21
  entries per zone across all ten. Asserted, not assumed: a second product in
  the same block gets the same count whether NAIP is one plan or two.
  PER ZONE, live and instrumented: all ten zones offered 18-21 cells and ALL TEN
  RESOLVE; seven of ten at 100%. The only 5 drops are no_covering_item in
  26916/26917/26918 - real survey gaps in the south-east, not a frame problem.
  16 of the 44 states drawn were drawn by MORE THAN ONE zone plan (Texas by
  three) and every one is a single admin_region and a single survey per year -
  the §7.2 cap key demonstrably did not split. 8 real crops fetched across 3
  zones, all written.
Task 12: NOT fixed, and deliberately: the INTER-product rule is untouched, so
  nl_pdok still loses 74% to being third in eu_rest. Changing that collides with
  test_the_provider_cap_is_not_applied_to_the_exempt_blocks ("the first product
  drawn must be allowed the whole block") and is a controller decision.
Task 12: minor (deferred): NAIP's absolute query cost at 50k crops is ~29,750
  cells x 0.97 q/cell, bounded at 25,638 buckets/pass x 4 passes. Watch the
  first national run. The lever (`bucket_m` per product) exists but is global.
Task 12: minor (deferred): Alaska and Hawaii are still excluded, but the reason
  changed - it was "5070 is undefined there", it is now "the pilot is CONUS".
  Re-adding them is three more zone plans.
Task 12: complete (5 commits, merged at 3437518). Suite 1515 passed.
  NAIP RESOLVED 0/195 (0.0%) -> 190/195 (97.4%), all fetchable, 8 real crops
  written, ZERO tile_crs_mismatch. The 5 drops are honest no_covering_item.
  All ten zones resolve (26910-26919, 18-21 cells each, seven at 100%); no zone
  carries the product and none starved.
  COST: 971 queries for a 1,000-cell pool vs 964 for the single plan replaced =
  1.007x for 10x the plans, and the hard ceiling FALLS (25,638 buckets vs
  32,092). Live: 185 queries / 195 cells.
  SURVEY CAP KEY UNCHANGED: 16 of 44 states drawn by more than one zone plan
  (Texas by three), each still ONE admin_region and one survey per year. Pinned
  by a test on the cap's BEHAVIOUR: two zone plans of Kansas admit
  floor(0.15*24)==3 BETWEEN them, not 3 each.
  THE SKEW I WARNED ABOUT DID HAPPEN and was caught before shipping: the first
  implementation gave EPSG:26914 everything and 26915 nothing, caught by the
  survey-cap test on its first run. Fixed by visit_order/plan_share - a product
  split into ten plans is still one product and shares its own quota.
  CONTROLLER VERIFIED the bit-for-bit claim independently: plan_share returns
  `remaining` unchanged when plans_left==1, so every single-plan product is
  provably untouched. Mechanism matches the claim.
Task 12: minor (deferred): plan_share is shared discover_pool machinery. The
  INTER-product rule is untouched, so nl_pdok's 74% loss remains; closing it
  collides with test_the_provider_cap_is_not_applied_to_the_exempt_blocks.
Task 12: minor (deferred): at 50k, NAIP is ~29,750 cells x 0.97 q/cell - bounded,
  but watch the first run.
Task 12: minor (deferred): Alaska/Hawaii still excluded, for a new reason.
Task 13: complete (commits 68b0b4f..e00f7b5, merged at 61f3314). Suite 1530.
  THE THREE NATURAL UNITS FILLED FOR THE FIRST TIME: forest 47, agriculture 44,
  mountain 1 from 102 answered reads, against 0/0/0 in every prior pool.
  ordered_map_threads beside ordered_map - threads because these workers sit in
  libcurl, processes because QC/dedup are numpy. 5.4x at 16 workers.
  Also fixed a tile-seam NotImplementedError (pure geometry, zero network) that
  was feeding the STALL counter - three consecutive seams would have shed an
  entire national pass. Real at 2 of 15 probe points.
  CONTROLLER ERROR, recorded: I briefed --cover-refine as default OFF. It was
  already ON (set_defaults(cover_refine=True) predates the task). My error.

THE SCALE BLOCKER, and how the controller's first reading of it was WRONG:
  Task 13 reported "the proxy answers 32 requests then collapses". I tried to
  verify and could NOT reproduce it: 150 scattered reads from ONE open /vsis3
  handle ran at 21.3 reads/s with ZERO failures. I nearly concluded the blocker
  was transient.
  Then I ran the real thing - --national --stop-after discovery --limit 50000 -
  and it WEDGED: 38 s CPU, 73 threads, ZERO open sockets, no progress for seven
  minutes. Killed.
  So the agent was right and my verification was measuring the wrong thing. The
  variable is not requests-per-tile, it is the NUMBER OF DISTINCT TILES: 3-degree
  WorldCover tiles, ~180 for CONUS alone, each a separate /vsis3 open through the
  proxy. One tile is healthy; hundreds of opens are not.
  LESSON: a reproduction that does not reproduce the SHAPE of the workload proves
  nothing. My single-tile test was not the national pass in miniature.
  -> TASK 14: fetch the needed tiles once, locally, exactly as GHSL already is.
     One tile is 85,040,674 bytes measured; a few hundred is ~25 GB against a
     2 TB budget, replacing ~10^5 remote reads.
NOTE: Task 13 killed the controller's pilot run believing it orphaned. It was
  mine, launched deliberately. Right instinct, wrong facts - no harm done, but
  worth recording so it is not read later as a mystery process.

### Southern-block source research (complete, report at .superpowers/sdd/southern-block-sources.md)

*** A SPEC-LEVEL FINDING, needs an owner decision eventually ***
southern CAN reach its 15% share at the 50k pilot (2.21x with two promotions,
vs 0.76x today) but CANNOT at 250k Tier 1: 0.44x, 6,257 km^2 against 14,156
needed. Even if EVERY Australian state were licence-clean it is 1.16x - i.e.
sampling 86% of all built ground before QC attrition. The share the open
southern imagery actually supports at Tier 1 is ~4%. Only resolving South
Africa's licence (17,661 km^2, currently NO instrument at all) keeps 15% honest.
So the 250k plan needs either a licence breakthrough or a share rebalance.

TWO SOURCES CLEAR THE BAR:
  Queensland SISP (AU) 0.10 m, license_id CC-BY-4.0 read LIVE from data.qld.gov.au,
    +3,145 km^2 built. TRAP CAUGHT: the mosaic silently mixes
    "(c) Planet Labs, all rights reserved" satellite AND 2.40 m material. Both
    closed by ONE clause: acq_platform=1 AND lowps<=1.0. Do not promote without it.
  IDEuy Uruguay 0.32 m national / 0.10 m urban, 16-bit RGBI, licence fetched and
    hashed, grants commercial use + redistribution + adaptation with attribution
    and a change note. +959 km^2. BEST fetch route on the list: a GeoJSON manifest,
    6,597 features with direct file URLs.

LINZ HAS A DECISIVELY BETTER ROUTE - controller verified independently:
  ONE GET of https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json
  returns 246,971 bytes in 2.1 s and lists ALL 823 collections as rel:child.
  The href alone carries region, years, GSD and CRS
  (./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json); each
  collection.json then carries bbox, temporal interval and the licensor role.
  So: one GET to enumerate, one per CANDIDATE COLLECTION - never per item.
  Replaces the measured 2,105 item GETs (~10.7 min) for ONE bucket.
  Same shape as this project's TTN5 decode: structure already in the identifier.
  -> TASK 15 dispatched. Cheaper than either promotion and fixes the source we
     already have.
  Bonus to check: one collection's temporal interval is a 2-DAY window, so the
  blanket precision:range on LINZ may be pessimistic and some LINZ ground could
  enter the section 8 season quotas.

FULL CHAIN PROVEN END TO END (controller, --national --no-cover-refine
--limit 200): pool 161 entries, 161 FETCHABLE, 160 crops on disk. National
discovery -> resolution -> fetch works. 15 units short, which is exactly the
refiner being off.

Task 15: complete (commits 7ad60db..502422e, merged at 1b4f5ad).
  LINZ 0/300 resolved (declared index_unavailable, never queried; the walk cost
  2,105 item GETs per bucket) -> 92/300 on TWENTY-SIX GETs total: 1 catalog.json
  + 25 candidate collections, indexing 24,990 items across 15 surveys and 10
  regions in 11.8 s. 5 real crops from 5 different surveys. The count is bounded
  by COLLECTIONS and can never be bounded by items.
  Load-bearing proof on ordinary NZ ground (taranaki, which the old driver's
  hardcoded prefixes never named): 8/8 with the catalogue, 0/8 with the walk.
  DATE PRECISION handled with integrity: genuinely mixed (45 of 284 collections
  open and close same-day, 163 span over a month), so derived PER COLLECTION and
  never declared for the product. 4 collections declaring a single instant while
  their slug says two years were REFUSED. Nothing weakened to gain quota.
Task 15: minor (deferred): the 0.25 m gate costs LINZ coverage - 208 of 300 cells
  dropped no_covering_item. Widening to the rural 0.25-1.0 m band is 2.7x the
  ground and 16 regions, but needs a registry native_gsd_m change AND a per-tile
  delivered_gsd_m (a fixed 0.25 would be a 4x UPSAMPLE from a 1 m survey).
  Deliberately not smuggled in.
Task 15: minor (deferred): no_covering_item does not distinguish a survey gap
  from a bbox over-select; LINZ publishes capture-area.geojson per collection
  which would fix it at one extra GET each.

Task 14: complete (12 commits, merged at ed784cc). Suite 1595 passed.
  *** THE GOAL MEASUREMENT ***  Pilot scale, targets national_targets(50000),
  74,697 entries:
    built 36.5% (design 36)   agriculture 23.8% (22)   forest 19.8% (18)
    rural_village 11.9% (15)  water 6.0% (5)           mountain 2.0% (4)
  ALL THREE PREVIOUSLY-EMPTY UNITS FILL, agriculture and forest at or above
  design share. 140,706 refiner reads, 139,619 (99.88%) off local files, 0
  absent, 4 failed.
  Mirror: 175 of 176 derived tiles, 11,579,666,716 bytes, 511 s. The 176th
  (S51E177) is open ocean ESA does not publish - recorded as `absent` with its
  404 rather than silently dropped. Local window read 1.8 ms vs ~150 ms remote.

CONTROLLER ERROR, owned: Task 14 reported "something outside this session
  emptied the mirror at 11:06, including the tracked lockfile". That was ME - I
  `mv`d the 11.6 GB from its worktree into the main checkout to avoid
  re-downloading, without checking whether a run was still reading them. It
  clipped that run's tail (164 remote reads, 4 timeouts, 24,834 shed), so the
  reported mix is a LOWER BOUND and the real figures are at least that good.
  Lesson: check for readers before moving data out from under a live process.
  Silver lining the agent noted: storage vanished mid-pass and the run returned
  a NAMED REPORT instead of wedging - the guards did their job.
  Tiles verified in the main checkout afterwards: `--check` says 175 on disk,
  1 not published upstream, grid + size + sha256 all re-verified.

THE LAST BOTTLENECK: driver_tile_resolver, ~1.1 s per STAC query, ~29,750
  queries at 50k - the bill Task 12 deferred. It is the SAME DISEASE one stage
  over: fetch the index once instead of querying per cell, exactly as WorldCover
  and GHSL now do. -> Task 16.

Task 16: complete (10 commits, merged at 04b5b38). Suite 1667 passed.
  *** THE 50k RUN COMPLETED *** --limit 50000 in 84.5 minutes (discovery 67 min,
  ingest 17 min). Pool 74,439 entries, 74,439 FETCHABLE (100%), all eight
  products present, 60,474 of 88,656 offered cells resolved.
  Mix: built 31.7%, agriculture 27.7%, forest 22.6%, rural_village 10.5%,
  water 5.3%, mountain 2.2%.
  WorldCover: 193,939 reads, ALL LOCAL, 0 remote, 0 timeouts, 0 abandoned.
  QUERIES: ~18,269 HTTP requests -> 137. 133x. NAIP 12,028 -> 0, Niedersachsen
  371 -> 0, swisstopo 319 -> 0. The 137 remaining are LINZ (26) and Slovenia
  (111), deliberately left live. The three indexes cost 1,614 requests ONCE
  (552,085 items, 34.7 MB, 881 s) so the first run repays them tenfold.
  Found and fixed en route: stac_item_to_tile built a fresh PROJ pipeline PER
  ITEM - 63 minutes of CPU on NAIP alone, now 8.5 s, bit-identical against
  rasterio across five CRSs.
  Task 12's ~29,750 NAIP query prediction was 2.5x HIGH; the real figure is
  12,028. Predictions in this project keep running high - worth remembering.
Task 16: minor (deferred): an empty harvest would have destroyed the index it
  was refreshing (fixed in-task, noted as a class of hazard).
Task 16: minor (deferred): the 30-day staleness default is a judgement, not a
  measurement; --verify-live is the way to make it one.
Indexes copied into the main checkout and verified: 3 products, 552,085 items,
  34 MB, `--check` clean.

THE LAST BLOCKER: the fetch half. At 50k, ALL EIGHT hosts tripped their circuit
  breakers on consecutive timeouts and 74,269 crops were shed host_circuit_open.
  Nothing lost - sheds are not persisted, so they stay retryable, and the run
  reported honestly instead of wedging. But no dataset comes out.
  Known and NOT the cause: the tile cache already groups crops by whole tile set
  (crop_group_key), so redundant opens are already avoided.
  -> Task 17: DIAGNOSE FIRST. Candidates to separate: group_timeout_s too tight
     for 113 MB Slovenian sheets and hundred-MB NAIP quads; genuine proxy
     collapse on many distinct opens; per-host workers too high for OPENS as
     opposed to range reads. Told explicitly that "this needs a different network
     position" is a successful outcome - the owner has said login nodes have
     direct egress while compute nodes do not.
