# Task 5 report — the seeded quota-filling sampler

Branch: `worktree-agent-ad7620bbc2709b367` (worktree off `design/aerial-source-registry`).

Suite: **1462 passed** against the stated baseline of **1449** (+13 new tests).
No existing test was touched, weakened or skipped.

---

## 1. What was implemented

`data/aerial/corpus/discover_pool.py` (new) and
`data/aerial/tests/test_corpus_discover_pool.py` (new). Nothing else in the
tree changed.

`discover_pool(plans, strata, targets, seed, cover_refiner=None) -> DiscoveryResult`
does the five briefed things in order:

1. **Census each block's footprint.** `census(strata, unary_union(footprints))`
   per block, once, before anything is drawn.
2. **Cap and redistribute.** `redistribute()` reduces each block's target to its
   measured supply and moves the freed quota proportionally to blocks with
   headroom.
3. **Draw, classify, fill.** `candidate_cells` per plan, `strata.classify` per
   drawn cell, accepted into whichever quota unit is still short.
4. **Refine only the undecidable.** Cells the strata returned `None` for go to
   `cover_refiner`, in chunks the size of what is still wanted.
5. **Report.** `shortfalls` keys every unfilled unit as `"<block>/<unit>"`;
   `DiscoveryResult.reasons` says why for each one.

### Supporting types

| name | what it is |
|---|---|
| `DiscoveryPlan` | one product's real WGS84 footprint plus everything `PoolEntry` needs, including that product's own `boundaries` resolver |
| `BlockCensus` | `counts` / `supply` / `target` / `capped` / `final` per block, kept as five separate numbers on purpose |
| `Redistribution` | per unit: the pooled deficit, where it went, and how much went nowhere |
| `DiscoveryResult` | a `PoolResult` subclass carrying `blocks`, `redistribution`, `reasons`, `built_threshold` — exactly the four things Task 7's report is required to record |
| `pass_limit` / `supply_crops` / `block_targets` / `redistribute` | the arithmetic, exposed so it is testable without drawing |

### Two decisions worth naming

**Supply is not the census verbatim for three of the six units.** `strata`
decides `built`, `rural_village`, `water` and returns `None` for everything
else. For the three it decides, supply is the census. For `agriculture`,
`forest`, `mountain` supply is the census **plus the undecided area**, because
undecided ground is exactly and only where a refined crop of those three can
come from. Counting it as zero would cap 44% of the corpus at zero and ship a
dataset of built ground and water.

This is deliberately the opposite of `strata.shortfalls`, which never lets
undecided area offset a deficit. That function answers *"is this quota provably
unreachable from what has been measured"* — and undecided ground is unmeasured.
This module answers *"what is the largest target worth attempting"*, and for a
unit no raster decides, unmeasured ground is the only ground there is. The
three refinable units share one pool of undecided ground, so per-unit caps can
still be jointly infeasible; that residue is reported after drawing (`refin` in
the reason), never guessed at.

**Shortfalls are measured against what each block was ASKED for**, not against
the capped target it was given. A cap that hid the deficit it created would be
the same silent success the cap exists to prevent. So capping `southern` from
100 to 10 and then filling 10 reports `{"southern/built": 90}`, not `{}`.

---

## 2. TDD evidence

Six commits, each at a TDD boundary.

| commit | step |
|---|---|
| `4a93194` | RED — ten failing tests |
| `4ccfd01` | GREEN — the implementation |
| `11b932b` | RED — the rare-unit under-fill found by probing |
| `40a24ae` | RED — the 202 µs-per-drawn-cell transform |
| `2f5f146` | GREEN — both fixes |
| (this file) | the report |

### RED 1 — commit `4a93194`

```
$ python -m pytest data/aerial/tests/test_corpus_discover_pool.py -q
FAILED ...::test_a_block_whose_supply_is_short_is_capped_not_spun_on
FAILED ...::test_sampling_is_deterministic_under_seed
FAILED ...::test_the_refiner_is_called_only_for_undecidable_cells
FAILED ...::test_the_measured_supply_replaces_the_target_it_could_not_meet
FAILED ...::test_a_capped_blocks_deficit_moves_to_a_block_with_headroom
FAILED ...::test_undecided_ground_is_supply_only_for_the_units_the_rasters_cannot_decide
FAILED ...::test_without_a_refiner_the_refinable_units_are_reported_not_defaulted
FAILED ...::test_a_target_naming_something_that_is_not_a_quota_unit_is_refused
FAILED ...::test_crops_drawn_from_one_footprint_never_overlap
FAILED ...::test_a_crop_with_no_resolvable_admin_region_is_refused_and_counted
10 failed in 0.48s

E       ModuleNotFoundError: No module named 'data.aerial.corpus.discover_pool'
```

Committed at RED, before any implementation existed.

### GREEN 1 — commit `4ccfd01`

```
$ python -m pytest data/aerial/tests/test_corpus_discover_pool.py -q
10 passed in 1.38s
```

### GREEN, final — commit `2f5f146`

```
$ python -m pytest data/aerial/tests/test_corpus_discover_pool.py -q
13 passed in 1.83s

$ python -m pytest data/aerial -q
1462 passed, 18 warnings in 368.86s (0:06:08)
```

### Nothing in the tests reaches the network or the real rasters

`_fake_strata` constructs a genuine `Strata` over a synthetic int8 code array
on a 256 m Mollweide grid. Genuine, because `census()` reads `.codes`,
`.transform` and `.cell_area_km2` directly — a duck-typed stub carrying only
`classify_cell`, as the brief's sketch suggests, **could not be censused at
all**, and the census is what the entire no-spin guard is computed from. That
is the one place the brief's sketch had to be widened, and it is widened
towards *more* realism, not less. The 3.9 GB pair is never opened;
`cover_refiner` is a fake in every test that uses it.

The helpers make the counts arithmetic rather than luck: each footprint is the
exact ground of N crop cells snapped to `lattice`'s own grid, so a cell centre
sits 512 m inside it — four orders of magnitude outside any projection
round-trip error — and `candidate_cells` returns exactly N. 256 m strata cells
rather than the real 1 km put every crop-cell centre unambiguously inside one
coded region.

---

## 3. Step 5 — the no-spin guard, proved load-bearing (VERBATIM)

### What was removed

One line in `discover_pool`:

```python
    final, redistributed = redistribute(target, supply)
```

replaced by

```python
    # STEP 5 PROBE ONLY - the shortfall pre-check removed. Restore immediately.
    final = {b: dict(target[b]) for b in target}
    redistributed = ()
```

That is the whole pre-check: with it, the target the sampler draws against is
the target capped at the measured supply; without it, the sampler draws against
the raw target, exactly as a design with no census would.

### What happened — the test

The proof was run twice: once against the first implementation, once against
the final one. Both are recorded; the second is the one that matters, because
it is the shipped code.

```
$ python -m pytest "data/aerial/tests/test_corpus_discover_pool.py::test_a_block_whose_supply_is_short_is_capped_not_spun_on" -q
F                                                                        [100%]
=================================== FAILURES ===================================
___________ test_a_block_whose_supply_is_short_is_capped_not_spun_on ___________

        calls = _record_draws(monkeypatch)
        result = discover_pool(plans=_one_block_plan(supply=10),
                               strata=_fake_strata(built_cells=10),
                               targets={"built": 100}, seed=1)
        assert result.shortfalls, "a short block must report, not silently succeed"
        assert len(result.entries) == 10

        assert calls, "the sampler must actually enumerate something"
>       assert max(c["limit"] for c in calls) <= 10 * CANDIDATES_PER_CROP, (
            "the enumerator was asked for more ground than the census says exists; "
            "the shortfall pre-check did not reduce the target to the measured "
            "supply")
E       AssertionError: the enumerator was asked for more ground than the census says exists; the shortfall pre-check did not reduce the target to the measured supply
E       assert 400 <= (10 * 4)
E        +  where 400 = max(<generator object ...>)

data/aerial/tests/test_corpus_discover_pool.py:174: AssertionError
=========================== short test summary info ============================
FAILED data/aerial/tests/test_corpus_discover_pool.py::test_a_block_whose_supply_is_short_is_capped_not_spun_on
1 failed in 0.79s
```

Whole file, guard removed:

```
$ python -m pytest data/aerial/tests/test_corpus_discover_pool.py -q
FAILED ...::test_a_block_whose_supply_is_short_is_capped_not_spun_on
FAILED ...::test_a_capped_blocks_deficit_moves_to_a_block_with_headroom
2 failed, 10 passed in 2.18s
```

with, on the second:

```
        assert by_block["southern"].capped["built"] == 4
>       assert by_block["southern"].final["built"] == 4
E       assert 12 == 4
```

### **Read the first two assertions.** They passed.

```
        assert result.shortfalls, "a short block must report, not silently succeed"
        assert len(result.entries) == 10
```

Those are the brief's own assertions, and with the guard deleted **both still
pass**: ten cells of built ground yields ten crops whether or not the target was
capped first, and a target of 100 unfilled reports a shortfall either way. A
test that stopped there would have been precisely the worthless guard-test this
branch has already caught twice. That is why the test asserts on **how much
ground the sampler went looking for** — recorded through a monkeypatched
`candidate_cells` — and not only on what came back.

### What happened — the measurement

Instrumented outside pytest (`spin_probe.py`, run against the final
implementation), same seed, same footprints:

| case | guard | passes | cells asked for | cells returned | entries | wall |
|---|---|---:|---:|---:|---:|---:|
| 10-cell footprint, 10 built, target 100 | **removed** | 2 | **760** | 20 | 10 | 23 ms |
| 10-cell footprint, 10 built, target 100 | restored | 1 | **40** | 10 | 10 | 22 ms |
| 400-cell footprint, 10 built, target 100 | **removed** | 2 | **31,768** | 800 | 10 | 310 ms |
| 400-cell footprint, 10 built, target 100 | restored | 1 | **1,672** | 400 | 10 | 176 ms |

**19x the ask, for the same ten crops**, on both footprints. The identical
answer with 19x the work is the signature of the failure the design exists to
avoid, and it is invisible from the result alone.

Be exact about one thing: **without the guard the sampler does not hang.** Two
other bounds stop it — `candidate_cells`' own draw budget (Task 4), and a pass
that accepts nothing new ending the block. What the pre-check buys is that
those bounds are never reached: it is the difference between *bounded* and
*bounded and correct*. The brief allows either outcome ("hangs **or** exhausts
its draw budget"); what was observed is the second, quantified above. At
national scale the multiplier is the same shape and the base is 85,000 crops
over million-cell footprints, so it is minutes rather than milliseconds.

### What was restored

The single line, back to `final, redistributed = redistribute(target, supply)`.
Verified immediately:

```
$ python -m pytest data/aerial/tests/test_corpus_discover_pool.py -q
13 passed in 1.83s
```

and the probe's `passes=1 asked=40` / `passes=1 asked=1672` rows above are from
the restored build. The `git diff` of the working tree against `2f5f146` is
empty for that line; no probe code is committed.

---

## 4. How redistribution behaves when a block is capped

`redistribute(target, supply)` caps first, then pools per unit:

```
final[b][u] = min(target[b][u], supply[b][u])
deficit_u   = sum over blocks of (target[b][u] - final[b][u])
```

The deficit is handed out proportionally to `headroom[b] = supply[b][u] -
final[b][u]`, by largest remainder, **repeated** until it is placed or no
headroom is left.

**Several blocks short at once is not ambiguous**, which was the risk flagged in
my brief. Deficits are pooled per unit *before* anything is handed out, so it
makes no difference which short block is considered first — only the total
matters, and there is no ordering to get wrong. Blocks are visited sorted and
ties are broken by name, so the result never depends on dict ordering. The
repetition exists because one recipient's headroom can bind mid-round; a single
proportional pass would leave quota unplaced while ground for it still existed.

**Quota that finds no headroom anywhere is not dropped.** It stays in
`Redistribution.unplaced`, and the block it came from still reports its own
deficit in `shortfalls`. Measured, one block, nowhere to send it:

```
Redistribution(unit='built', deficit=90, moved={}, unplaced=90)
shortfalls {'southern/built': 90}
reason: "supply: the census measured 10 crop(s) of 'built' ground inside
southern's footprint against a target of 100, so the target was reduced to the
supply before drawing. The 90 freed crop(s) went to nowhere with headroom."
```

Two blocks, one short (the `southern` / `naip` case, target 40 built):

```
naip     supply 60  target 28  capped 28  final 36
southern supply  4  target 12  capped  4  final  4
Redistribution(unit='built', deficit=8, moved={'naip': 8}, unplaced=0)
entries 40   shortfalls {'southern/built': 8}
reason: "...The 8 freed crop(s) went to naip +8."
```

The whole 40 is delivered, `southern` still reports its own 8, and the
deviation is machine-readable in `result.redistribution` for Task 7's report.

**Interaction with the 1.7x overbuild** (the other risk flagged in my brief):
none, and by construction. `discover_pool` takes `targets` as crop counts and
never computes the overbuild itself — the caller passes
`pool_targets(...) x QUOTA_FAMILY_SHARES`, already overbuilt, exactly as it
passes them to `build_pool` today. Capping and redistribution then operate on
whatever number they are handed, in the same units. There is no place for the
two to compose wrongly because the overbuild is not visible from here. What
*is* worth the controller knowing: overbuilding 1.7x makes a short block short
by 1.7x as many crops, so `southern`'s 0.8x becomes a larger absolute deficit
to redistribute — that is arithmetic, not a bug, and it is reported.

---

## 5. The refiner: how it is invoked, and how "only undecidable" was verified

Invocation, per plan and per pass:

```python
while undecided:
    need = sum(remaining[u] for u in REFINABLE_UNITS if remaining[u] > 0)
    if need <= 0: break
    batch, undecided = undecided[:need], undecided[need:]
    labels = list(cover_refiner(tuple(batch)))
```

Three properties:

- **Only cells the strata returned `None` for.** A cell enters `undecided` on
  exactly the branch where `strata.classify(...) is None`; a decided cell is
  accepted or dropped and never reaches the list.
- **Only cells actually drawn.** `undecided` is built from `drawn`, the return
  of `candidate_cells`. Nothing is enumerated for the refiner.
- **Only as many as could still be used.** The batch is the size of what the
  refinable units still want, so a WorldCover read is never paid for a cell that
  could not fill anything. Measured on the brief's own scenario: 15 undecidable
  cells drawn, `len(seen) == 5`.

Verified two ways, not one. The brief's bound:

```python
assert 0 < len(seen) <= 15, "refiner must see undecidable cells only"
```

is a count, and a count is satisfiable by accident — so the test also asserts
the property directly, per cell:

```python
for ref in seen:
    lon, lat = _centroid_lonlat(ref)
    assert strata.classify(lon, lat) is None, (
        f"the refiner was handed {ref}, which the strata already decided")
```

A short/long label list is refused rather than zipped: answers are matched to
cells by position, so a length mismatch would label the wrong ground.

**One widening of the brief, deliberate.** The refiner is handed `CellRef`
objects, not bare bboxes. `label_cover.read_cover_window(crop_bbox, crop_crs)`
needs the CRS; a block can hold products in several CRSs (NAIP alone spans UTM
zones); a bare bbox in that setting is ambiguous and would be silently
mis-read. `CellRef` already carries `crs` and `bbox`, so nothing has to be
paired up by position — and the brief's fake, `def refiner(bboxes): seen.extend(bboxes); return [...] * len(bboxes)`,
works unchanged either way.

---

## 6. Two defects found by probing, and fixed

Both were found by running the sampler *outside its own tests*, on ground that
resembles a real footprint. Both would have passed every test written to that
point.

### 6a. A fixed oversample under-fills any realistic footprint

First implementation asked `candidates_per_crop x target` cells per pass. That
is enough only when the wanted unit is most of the footprint — true of every
test fixture and of no real product.

```
400-cell footprint, 10 built, target 10
-> 2 entries, shortfall 8
   reason: "draw: 2 of 10 'built' crop(s) filled ... the drawn cells did not
            carry the ground the census counted"
```

`built` is ~2% of NAIP's ground (167,471 km² of 8 M). At four draws per crop the
36% built quota — the **largest in the corpus** — would come back all but empty,
reported as an ordinary shortfall with no error raised. That is the same silent
starvation shape Task 9 found in the allocator.

The census already measures the mix, so `pass_limit` derives the ask from it: a
cell is drawn uniformly, so the share of draws landing on a unit's ground *is*
that unit's share of the census, and `n` crops of a unit that is fraction `f` of
the footprint needs about `n/f` draws. The **maximum** over the units still
wanted, not the sum — one draw is classified once and fills whichever unit it
turns out to be. Same case after: **10 of 10, no shortfall.**

`MAX_CELLS_PER_PASS = 200_000` bounds the other side, since a one-in-ten-thousand
unit would otherwise ask for 10,000 draws per crop and `candidate_cells`
materialises every cell it accepts (Task 4: 85,000 cells = 2.5 s / 39 MB, so this
is ~6 s / ~90 MB per pass). A unit still short under that bound is *reported*
short.

### 6b. 202 µs of coordinate transform per drawn cell

```
rasterio.warp.transform_bounds   202.2 us/cell  ->  17.2 s per 85,000
a cached pyproj point transform    1.2 us/cell  ->   0.1 s per 85,000
```

Every drawn cell must be classified and most are then discarded, so the draw
was paying the 202 µs version up to `MAX_CELLS_PER_PASS` times a pass — tens of
minutes at national scale, on the exact stage Task 8 has to time. The recorded
`centroid_lonlat` must stay the reprojected-bbox midpoint, because that is what
`plan_pool.build_pool` records and the two paths must not disagree about where
a crop is. So both exist: `_draw_point` (cached, for classification) and
`_centroid_lonlat` (exact, for the entry), pinned to the same ground by
`test_the_point_a_cell_is_classified_at_is_the_centroid_it_records` to under a
metre — four orders of magnitude inside the 1 km strata cell the answer is
looked up in.

---

## 7. Files changed

| file | change |
|---|---|
| `data/aerial/corpus/discover_pool.py` | **created**, 744 lines |
| `data/aerial/tests/test_corpus_discover_pool.py` | **created**, 396 lines, 13 tests |
| `.superpowers/sdd/2026-08-01-national-discovery/task-5-report.md` | this file |

Nothing else. `data/aerial/corpus/boundaries/*.geojson` were symlinked into the
worktree from the main checkout to reproduce the 1449 baseline; they are
gitignored and are not staged. Every commit stages by path.

---

## 8. Self-review

Read back with fresh eyes after the final GREEN.

- **Termination.** Three nested loops. The pass loop is bounded by `max_rounds`
  *and* exits on a pass that accepts nothing new. The plan loop is finite. The
  refine loop consumes from `undecided`, which strictly shrinks, and exits when
  nothing is wanted or nothing was accepted. `redistribute`'s `while left > 0`
  decreases `left` on every iteration that gives anything and breaks when it
  cannot — verified by inspection of all three exits.
- **`remaining` cannot go negative.** Every decrement is behind a
  `remaining.get(unit, 0) > 0` check, on both the decided and the refined path.
  A drawn cell of a unit not in `targets` is dropped, not counted.
- **Non-overlap.** `bbox` is `CellRef.bbox`, which is `lattice.cell_bbox`
  verbatim, so the corpus's core geometric invariant is held by the code that
  always held it. Pinned by `test_crops_drawn_from_one_footprint_never_overlap`.
- **Determinism.** Seeds are `blake2b(seed | block | product | pass)`, hashed
  rather than added so two runs one seed apart do not share most of their draws.
  Blocks, plans and units are all iterated in sorted order. Asserted both ways:
  same seed → same crop ids, different seed → different crop ids.
- **Stale comment** in `test_a_capped_blocks_deficit_moves_to_a_block_with_headroom`
  described a target of 20 when the test uses 40 — fixed.
- **`DiscoveryResult`'s four extra fields do not survive `read_pool`.** The
  docstring originally implied they round-trip. Corrected to say so plainly:
  they are measurements about how the pool was built, the machine that built it
  reports them, and a resuming machine reads them from the ingest report.
- **Unused imports:** none (checked with an AST pass; one stray `import shapely`
  in the test was removed).
- **Two boundary layers.** Not applicable to this module's own tests, but the
  finding is honoured in the design: `boundaries` is a field on `DiscoveryPlan`,
  per product, not one global resolver — because `admin_ne10m` carries zero
  German features and Kreise come from `admin_de_kreise`, so a single global
  layer would silently refuse every `de_niedersachsen` crop. The refusal message
  names both files.

---

## 9. Concerns

1. **The §7.2 anti-dominance caps are NOT enforced here, and `cap_binds` is
   empty.** Stated in the module header rather than implied. Three of the five
   (source-tile, survey, admin-region) are computed over tile identity that does
   not exist until real tiles are discovered — the "tile" here is the crop's own
   ground, minted per cell the way `smoke_build._synth_tiles` does for a
   rendered route — and a cap over a synthetic identity would report a bind that
   can never happen, which is worse than reporting none. **Task 7 must route
   this pool through a cap-enforcing stage, or the pilot ships an uncapped
   pool.** This is the single largest open item and I did not want to close it
   silently in either direction.
2. **`census` refuses a footprint crossing the antimeridian** (`strata.py`
   raises for longitudes outside [-180, 180]). NZ mainland is fine; the Chatham
   Islands are not. Whoever builds the real `southern` footprint in Task 7 must
   split it, or `discover_pool` will raise rather than mis-count.
3. **`pass_limit` sizes a per-product draw from the per-block census.** Where a
   block holds products with very different mixes the ask is mis-sized — a
   bounded number of extra or too-few draws, which the pass loop corrects and
   which is reported if it does not. The *supply* cap is always per block and
   measured; only the *ask* is estimated. Worth revisiting if Task 8 sees a
   block under-fill with ground still on the table.
4. **Two products in one block covering the same ground yield two crops of that
   ground**, with different `crop_id`s. This is existing `build_pool` behaviour,
   not new, but a footprint-wide sampler makes it much more likely than
   hand-placed AOIs did. `dedup` is downstream and will see them.
5. **`MAX_CELLS_PER_PASS = 200_000` and `CANDIDATES_PER_CROP = 4` are chosen,
   not derived** — the same class of item the ledger already records against
   Task 4's `DRAWS_PER_CELL = 64`. Both are extrapolations from Task 4's
   measurements (85,000 cells / 2.5 s / 39 MB). **Task 8 should measure them on
   real footprints** rather than trust the extrapolation.
6. **The brief's `_fake_strata` sketch could not have worked as written.** An
   object carrying only `classify_cell` cannot be censused, and the census is
   the whole basis of the guard. A real `Strata` over a synthetic array was used
   instead. Flagged because if another task's brief carries the same sketch, it
   will hit the same wall.
