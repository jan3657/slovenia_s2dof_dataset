# Task 10 report: the discovered pool now obeys the §7.2 anti-dominance caps

Branch `worktree-agent-a48ce6d3c00fdf52a`, off `fb6833f`.

## Summary

`discover_pool` now draws under `PoolCaps`. Four of the five pool-stage caps
are enforced and counted in `cap_binds`; the fifth, `source_tile`, is declared
deferred in `DiscoveryResult.deferred_caps` with a machine-readable reason. The
cap machinery was factored out of `build_pool` into
`plan_pool.PoolCapLedger` and is now shared by both enumeration paths rather
than copied.

## Which caps are enforced, and which is deferred

Task 5's module header claimed **three** of the five caps (source-tile, survey,
admin-region) need identity that does not exist at discovery time. Reading the
code, that is true of one, not three. Cap by cap:

| cap | enforced? | rests on |
| --- | --- | --- |
| `provider` | **yes** | `provider_for(plan.source_id)` — the registry's organisation. No tile involved. |
| `spatial_cell` | **yes** | `spatial_cell_id_for(crs, cx, cy)` — 10 km of ground under the crop's own centre. No tile involved. |
| `admin_region` | **yes** | the centroid, resolved against `plan.boundaries`. |
| `survey` | **yes**, conservatively | (product × region × year), year from the plan. |
| `source_tile` | **no — deferred** | a tile identity that does not exist yet. |

### Why `admin_region` does *not* need tile identity

`admin_region_for(source_id, tile, centroid, ...)` tries the source's tile-id
decoder first and the boundary layer second. `_synthetic_tile`'s id is
`"{product_id}#{col}#{row}"`, and its docstring says the shape was chosen
deliberately so it matches **no** decoder in `attribution.ADMIN_DECODERS`
(NAIP wants `^[a-z]{2}_m_`, LINZ wants `^[a-z-]+?_\d{4}`). So every region at
discovery time comes from the polygon the crop's centre falls in — real
geography, not synthetic identity. If anything it is more trustworthy than a
decode of somebody's filename. The cap binds honestly, so it is enforced.

### Why `survey` is enforced but flagged as conservative

`survey_id_for(product_id, admin_region, acquired_start)` is (programme ×
region × year). Product and region are real here; the year comes from the
**plan's** declared acquisition window rather than from a per-tile date,
because discovery has no per-tile dates. So the partition is real but
**coarser** than the one fetch will compute: several survey years inside one
product and region collapse into one key.

Coarser means the cap binds **earlier** than the true partition would, never
later. That is the safe direction for an anti-dominance cap (it can never let
a real survey exceed 15%) and the wrong direction for a shortfall (it can
report a deficit the true partition would not have). Enforcing it and saying so
beats not enforcing it: the alternative is a pool that satisfies no survey cap
at all. A unit held short this way now names the cap in its reason string, so
the conservatism is visible wherever it costs anything.

### Why `source_tile` is deferred rather than applied

Every entry's tile is the crop's own cell, minted per drawn `CellRef`. Cells
from `candidate_cells` are non-overlapping, so **every entry carries a tile id
no other entry shares** and a cap of 4 crops per tile cannot bind — applying it
would report a guarantee that was never made. That is the one place where Task
5's "worse than reporting none" argument holds, and this task keeps it.

The deferral is **declared, never silent**:

* `DiscoveryResult.deferred_caps == ("source_tile",)`.
* `source_tile` is **absent** from `cap_binds`, not sitting there at `0`. A
  zero reads as "enforced, never bound", which is precisely the silence
  requirement 3 exists to break. `PoolCapLedger` builds `binds` from the
  enforced set only, so this cannot drift.
* `DEFERRED_CAP_REASONS["source_tile"]` carries the prose a report prints
  beside the name.
* `set(cap_binds) | set(deferred_caps) == set(POOL_CAP_NAMES)` is asserted, so
  a cap can never go *missing* — only enforced or declared.
* The module header states it in full, replacing the "WHAT THIS MODULE DOES NOT
  DO" section that was there.

The cap is still enforced downstream by `allocate`, over crops that by then
carry real tiles.

## Shared machinery, not duplicated

I read `build_pool` first, as the brief asked, and also `allocate.CapLedger`.

**What I did:** extracted `build_pool`'s five inline cap conditionals into
`plan_pool.PoolCapLedger` and made both `build_pool` and `discover_pool` use
it. `build_pool`'s loop shrank from ~45 lines to 10. The refactor is
behaviour-preserving — same evaluation order (`POOL_CAP_NAMES`), same
`(source_id, product_id, tile_id)` tile key, same charging of *every*
contributing tile, same `math.floor(fraction * block_target)` — and
`test_corpus_plan_pool.py`'s 34 existing tests pass untouched.

**Why not `allocate.CapLedger`,** which already exists: it is right for
selection and wrong for the pool stage. It keys the source-tile cap on the bare
tile id (the pool stage must key on source+product — tile-id namespaces are per
product); it carries the 2 km minimum-separation index, which `plan_pool`'s own
header says must *not* be applied to a pool because it would delete the
alternates the allocator needs; and it reads an `allocate.Caps` whose shares are
`Fraction`s rather than `PoolCaps`. Bending either one to fit the other would
have changed behaviour in a stage neither brief asked me to touch. They stay
apart; a comment on `PoolCapLedger` says why, so the next reader does not have
to re-derive it.

`enforced=` on the ledger is not a loosening dial — it exists solely so the one
cap that cannot be evaluated is *visibly* out (absent from `binds`, present in
`deferred`) rather than silently zero.

## The block target the share caps are fractions of

`sum(final[block].values())` — the post-redistribution target, i.e. the number
of crops the block is actually being built to. Not `target`: a block whose
ground forced its ask down (southern, measured 0.8x) would otherwise carry a
provider budget sized for a corpus it is not going to have, and the cap would
sit above the whole block and never bind.

## TDD evidence

**Red, committed before any implementation** (`1e2028b`):

```
FAILED test_a_block_dominated_by_one_provider_is_capped_and_the_cap_is_named
E  AssertionError: no provider may hold more than half a non-exempt block: {'geoland.at': 20}
E  assert 20 <= 10
1 failed, 13 passed
```

**Green after implementation** (`ff0e339`): 19 passed in that module, 54 across
both cap modules.

## Load-bearing proof (verbatim)

Cap application disabled by replacing `blocking = ledger.blocking_cap(entry)`
with `blocking = None` in `discover_pool._accept`, then
`python -m pytest data/aerial/tests/test_corpus_discover_pool.py -q`:

```
E       AssertionError: no provider may hold more than half a non-exempt block: {'geoland.at': 20}
E       assert 20 <= 10
E        +  where 20 = max(dict_values([20]))
E        +    where dict_values([20]) = <built-in method values of Counter object at 0x7fd08b1b0cb0>()
E        +      where <built-in method values of Counter object at 0x7fd08b1b0cb0> = Counter({'geoland.at': 20}).values
E           AssertionError: eu_rest is NOT exempt and must be held to half: {'geoland.at': 20}
E           assert 20 <= 10
E       AssertionError: int(0.15 * 20) == 3 is the whole survey a single-region block has; got 20 - the default caps are not the design caps
E       assert 20 == 3
E       KeyError: 'southern/built'
```

```
FAILED data/aerial/tests/test_corpus_discover_pool.py::test_a_block_dominated_by_one_provider_is_capped_and_the_cap_is_named
FAILED data/aerial/tests/test_corpus_discover_pool.py::test_the_provider_cap_is_not_applied_to_the_exempt_blocks
FAILED data/aerial/tests/test_corpus_discover_pool.py::test_a_single_region_block_by_default_is_held_to_the_survey_cap
FAILED data/aerial/tests/test_corpus_discover_pool.py::test_a_unit_held_short_by_a_cap_says_which_cap_in_its_reason
4 failed, 15 passed in 2.71s
```

Restored: `19 passed`.

Two of the new tests survive the disabling, correctly and by design:
`test_the_source_tile_cap_is_declared_deferred_not_silently_skipped` is about
the *declaration*, and `test_the_capped_draw_is_still_deterministic_under_seed`
is about the seed. Both are still worth having; neither is claimed as a guard
on cap application.

## Measured behaviour of the fixtures

```
eu_rest        {'geoland.at': 10, 'Kadaster / PDOK': 10}  binds {'provider': 50}  deferred ('source_tile',)
si_neighbours  {'geoland.at': 10, 'Kadaster / PDOK': 10}  binds {'provider': 50}
naip           {'geoland.at': 20}                          binds {'provider': 0}
southern       {'geoland.at': 20}                          binds {'provider': 0}
single-region southern, target 20 -> 3 entries, binds {'survey': 47}, shortfalls {'southern/built': 17}
```

The exemption is asserted on the *behaviour of a run*, not on the value of the
frozenset (which is also checked): a cap wired to the wrong block list would
leave that constant untouched.

## Shortfall reporting

A unit held short by a cap now says which cap, and how many cells it turned
away:

```
caps: 3 of 20 'built' crop(s) filled from 20 attempted, against a censused 50.
The ground is there and the draw reached it. The §7.2 anti-dominance cap(s)
survey (47) turned away 47 further 'built' cell(s). Raising the pass budget
will not fill those; only more ground under a different provider, survey,
region or 10 km cell will.
```

The pre-existing `draw:` branch advised raising `candidates_per_crop` /
`max_cells_per_pass` / `max_rounds`. For a cap-held unit that advice is wrong
and expensive — it would spend a national footprint's worth of draws against a
limit that will not move — so the cap branch replaces it rather than appending
to it. A test asserts the draw-budget advice is *absent* when a cap bound.

Crops a cap refuses are **never** quietly dropped: `remaining` is left
untouched, so the draw goes looking for that crop where the cap has room, and
if there is nowhere the deficit lands in `shortfalls`.

## Files changed

* `data/aerial/corpus/plan_pool.py` — new `POOL_CAP_NAMES`, `PoolCapLedger`;
  `build_pool` rewired onto it.
* `data/aerial/corpus/discover_pool.py` — `caps=` parameter, ledger applied in
  `_accept`, `DEFERRED_CAP_REASONS` / `DISCOVERY_ENFORCED_CAPS` /
  `DISCOVERY_DEFERRED_CAPS`, `DiscoveryResult.deferred_caps`, cap-aware
  `_reason`, rewritten module header.
* `data/aerial/tests/test_corpus_discover_pool.py` — 6 new tests, `_LOOSE`
  caps + `_RegionPerCell` + `_two_provider_plans` fixtures, `offset_cells` on
  the row helpers.
* `data/aerial/tests/test_corpus_plan_pool.py` — 1 new ledger test.

## Test suite

`python -m pytest data/aerial -q` → **1466 passed, 3 skipped** in 6:11.

The brief's baseline of 1462 reconciles exactly: base was 1459 passed + the
same 3 skips (1462 collected). The 3 skips are
`test_corpus_boundaries.py` asking for `scripts/fetch_admin_boundaries.py` to
be run; they predate this branch and are unrelated. +7 tests, none weakened,
skipped or deleted. No test reaches the network — `candidate_cells`, the
strata and the refiner are all local or injected fakes, and the two new
fixtures add no I/O.

## Self-review findings (things I changed after first getting green)

1. **Contradictory shortfall advice.** The first version appended the cap note
   to the existing `draw:` branch, producing "raise the pass budget … raising
   the pass budget will not fill these" in one string. Split into a `caps:`
   branch; test now asserts the bad advice is gone.
2. **Mutable default argument** `blocked: Mapping[str, int] = {}` on `_reason`.
   Made required — there is exactly one call site.
3. **`DISCOVERY_DEFERRED_CAPS` was dead.** Now asserted against
   `result.deferred_caps` so the constant and the behaviour cannot diverge.
4. **`test_crops_drawn_from_one_footprint_never_overlap` passed silently under
   the new caps** — with 4 entries instead of 30, still non-overlapping. That
   is a test quietly testing less, so it got `_LOOSE` too.

## Concerns

1. **The census tests now declare `caps=_LOOSE`.** Their fixtures are one
   product, in one admin region, in one year — under the real caps the survey
   cap binds at `int(0.15 × 20) == 3` and there is no census behaviour left to
   observe. Not one assertion in them changed; only the caps they run under are
   now stated instead of absent. This is the same device
   `test_corpus_allocate.py` already uses (`LOOSE`), for the same stated
   reason. The default path is not left unmeasured:
   `test_a_single_region_block_by_default_is_held_to_the_survey_cap` runs it
   and pins the outcome at 3, and all six new cap tests use the default caps.
   Still — a reviewer should look at that decision rather than take it from me.
2. **A small block gets a zero limit.** `int(0.15 × 5) == 0` blocks everything.
   This is inherited from `build_pool` unchanged and is a property of the §7.2
   fractions at small n, not a new behaviour, but at national scale it means a
   *unit-level* quota inside a small block can come back empty with a large
   `survey` bind count. It reports rather than hides, which is the right
   posture, but it is worth knowing before reading a shortfall table.
3. **A cap-blocked cell is minted before it is rejected.** `blocking_cap` needs
   the entry (survey, region, spatial cell), so each rejected cell still pays
   for `_entry`'s ~200 µs bbox transform and admin resolution. In the fixtures
   above that is 50 wasted mints; on a national pass with a provider already at
   its ceiling it could be a full pass's worth. It is bounded (`max_rounds`,
   and the no-progress break ends the block after one such pass) and I did not
   add a pre-mint fast path because that would fork the cap logic into a second
   place — exactly what requirement 2 asks to avoid. Flagged for measurement on
   the first real national run rather than optimised blind.
4. **`deferred_caps` does not yet reach `write_ingest_report`.** `discover_pool`
   is not wired into `ingest` at all yet (nothing outside its own tests calls
   it), so I did not add a speculative, untested `getattr` branch there. When
   the wiring task lands, `write_ingest_report` should gain
   `"cap_deferrals": sorted(result.pool.deferred_caps)` next to `"cap_binds"`,
   with a test. Recording it here rather than half-doing it.
5. **The survey cap's coarseness is a real, if conservative, distortion.** See
   above. If the national run reports large `survey` bind counts, the first
   thing to check is whether per-tile dates would have split those surveys —
   the fix would be to carry acquisition windows per footprint fragment, not to
   loosen the cap.
