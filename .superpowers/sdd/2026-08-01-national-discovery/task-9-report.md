# Task 9 report: bridge the ten-family scene label to the six quota units

Branch: **`worktree-agent-ab53aa423882094a9`**
Worktree: `/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset/.claude/worktrees/agent-ab53aa423882094a9`
Base: `421580f` (unchanged).

Commits, oldest first:

| SHA | Subject |
|---|---|
| `086a10f` | quota: name the built-cell starvation in a test, before fixing it |
| `1213c7a` | quota: give the ten scene families their six quota units |
| `45603eb` | quota: group the pool by quota unit, not by the scene label |
| `9a22761` | quota: refuse a quota cell that names a scene family, not a unit |
| `232e522` | quota: prove the two tables cannot drift, and say which unit |

Full suite: **1400 passed, 3 skipped** (baseline 1394 + 3, plus the 6 tests
added here). No test weakened, skipped or deleted. No test touches the network.

---

## 1. RED — the bug, against the current code

`test_the_built_quota_is_filled_by_the_five_built_families` builds six
`suburban` and six `industrial` crops, allocates them against a single
`("naip", "built")` quota cell with `QUOTA_FAMILY_SHARES`, and asserts the cell
fills. Run at base `421580f`, verbatim:

```
__________ test_the_built_quota_is_filled_by_the_five_built_families ___________

    def test_the_built_quota_is_filled_by_the_five_built_families():
        """Spec D1 collapsed the quota to six units, but no crop is ever LABELLED
        `built` - the ten-family RemoteCLIP label says `suburban` or `industrial`.
        Grouping the pool by the raw label leaves the `built` cell, 36% of the
        corpus, matching zero crops and reporting a 100% deficit with no error
        raised. That is the silent starvation this mapping exists to close."""
        from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES

        cands, cover, scene = merge(
            pool(6, block="naip", family="suburban"),
            _shifted(pool(6, block="naip", family="industrial"), dlon=1.0))
        res = allocate(cands, cover=cover, scene=scene,
                       quotas=quotas({("naip", "built"): 8}),
                       family_shares=QUOTA_FAMILY_SHARES, caps=LOOSE)
        cell = res.cells[0]
>       assert cell.eligible == 12, "both built families belong to the built cell"
E       AssertionError: both built families belong to the built cell
E       assert 0 == 12
E        +  where 0 = CellReport(block='naip', family='built', target=8, filled=0, absorbed=0, deficit=8, eligible=0, eligible_exhausted=True, rejections=()).eligible

data/aerial/tests/test_corpus_allocate.py:550: AssertionError
```

That `CellReport` is the whole bug in one line:

```
CellReport(block='naip', family='built', target=8, filled=0, absorbed=0,
           deficit=8, eligible=0, eligible_exhausted=True, rejections=())
```

`deficit=8` out of `target=8` — a 100% deficit — with `rejections=()` (no cap
bound) and `eligible_exhausted=True` (the cell "ran out"). Nothing raised,
nothing warned. In the shortfall report this is indistinguishable from a cell
whose supply genuinely ran dry, which at national scale is 36% of the corpus
quietly missing.

Alongside it, the three other new tests failed on `ImportError: cannot import
name 'QUOTA_UNIT_OF' / 'UnknownSceneFamilyError' from
'data.aerial.corpus.plan_pool'`, confirming the controller's finding that no
ten-to-six mapping existed anywhere in the tree. (I re-checked independently:
`grep -rn "QUOTA_UNIT\|'built'\|\"built\"" --include=*.py data scripts` hit only
`QUOTA_FAMILY_SHARES` itself.)

Committed as `086a10f` before any implementation.

## 2. GREEN

```
$ python -m pytest data/aerial/tests/test_corpus_allocate.py -q
...........................................                              [100%]
43 passed in 0.78s
```

and the full suite:

```
$ python -m pytest data/aerial -q
1400 passed, 3 skipped, 17 warnings in 364.46s (0:06:04)
```

The 3 skips are the `test_corpus_boundaries.py` cases needing untracked
generated layers, exactly as the brief describes.

## 3. What was implemented

**`data/aerial/corpus/plan_pool.py`** — beside `QUOTA_FAMILY_SHARES`:

- `QUOTA_UNIT_OF: dict[str, str]` — the ten scene families to the six units,
  exactly as the brief specifies (five built families → `built`, the other
  five identity).
- `quota_unit_of(family) -> str` — the lookup. Not a bare dict access, so the
  unmapped case raises `UnknownSceneFamilyError` naming the family and listing
  the known ones.
- `UnknownSceneFamilyError(ValueError)` — a `ValueError`, not a `KeyError`, so
  a stray `except KeyError` around a dict lookup cannot swallow it.
- `assert_quota_units_agree()` — the two tables are one decision written twice;
  this refuses at import time if their unit sets differ.
- `NotAQuotaUnitError` / `assert_quota_units(families)` — see §5 below.

**`data/aerial/corpus/allocate.py`** — `_Allocation.__init__` (the line that
was `:278`):

```python
for c in self.eligible:
    unit = quota_unit_of(scene[c.crop_id].primary_family)
    self.by_cell[(c.block, unit)].append(c)
```

Everything downstream (`fill`, `_order`, `run_reapportion`,
`run_entropy_repair`, `result`) already keys off `by_cell` and `QuotaCell.key`,
so nothing else in the allocator needed touching; `run_reapportion` looks up
`family_shares[q.family]`, which is quota-unit-keyed on both sides.

Also: one call site each in `scripts/smoke_build.py` and
`data/aerial/tests/test_corpus_package.py` now builds its quota table from
`QUOTA_FAMILY_SHARES` — see §5, this is required, not cosmetic.

## 4. Load-bearing proof

Reverted only the grouping line to the raw label
(`unit = scene[c.crop_id].primary_family  # LOAD-BEARING PROBE`), everything
else in place, and re-ran:

```
$ python -m pytest data/aerial/tests/test_corpus_allocate.py -q
3 failed, 39 passed in 0.73s

FAILED test_the_built_quota_is_filled_by_the_five_built_families
FAILED test_an_unmapped_scene_family_raises_and_names_itself
FAILED test_a_disputed_crop_is_still_excluded_before_grouping
```

with the built cell back to the same 100% deficit:

```
>       assert cell.eligible == 12, "both built families belong to the built cell"
E       assert 0 == 12
E        +  where 0 = CellReport(block='naip', family='built', target=8, filled=0, absorbed=0, deficit=8, eligible=0, eligible_exhausted=True, rejections=()).eligible
```

Two things worth noting in that output:

- `test_an_unmapped_scene_family_raises_and_names_itself` failed with
  **`Failed: DID NOT RAISE UnknownSceneFamilyError`** while its second
  assertion — `quota_unit_of("orbital_habitat")` raising directly — still
  passed. That is the specific check this project keeps needing: the guard is
  not merely *defined*, it is *reached from the call site*. Delete the call and
  the test notices.
- `test_a_disputed_crop_is_still_excluded_before_grouping` failed on
  `len(res.selected) == 3` → `0`, i.e. the disputed test also depends on the
  mapping, not on an incidental path.

The probe was then reverted (`cp` of a pre-probe copy) and the module re-run:
`42 passed`. No probe text remains — `grep -n "LOAD-BEARING" data/aerial/corpus/allocate.py`
returns nothing, and the committed diff shows only the `quota_unit_of` form.

## 5. The mirror bug, found while doing this

Grouping by unit closes the `built` cell's starvation and **opens its exact
mirror**: `quota_table(n, FamilyTable.shares)` still builds a ten-family quota
table, and against a unit-grouped pool a `suburban` cell now matches nothing.
Measured, before adding any guard, with four `suburban` crops in the pool:

```
ten-family quota cell, no guard: CellReport(block='naip', family='suburban',
    target=2, filled=0, absorbed=0, deficit=2, eligible=0,
    eligible_exhausted=True, rejections=())
selected: ()
```

The same silent 100% deficit, one vocabulary over. **Two live call sites were
in exactly that state**, so shipping the mapping alone would have moved the bug
rather than fixed it:

- `scripts/smoke_build.py:1056` — `quota_table(args.limit, table.shares)` with
  the ten-family table. Five of its ten cells (36% of the run) would have
  starved silently.
- the `corpus` fixture in `data/aerial/tests/test_corpus_package.py:147`, same
  shape.

So `allocate` now calls `assert_quota_units(q.family for q in quotas)` before
anything else, raising `NotAQuotaUnitError` that names the offending family
*and* the unit it belongs to, and both call sites build their table from
`QUOTA_FAMILY_SHARES`. The package fixture's crops are all `agriculture`, so its
selection is unchanged and all 39 of its tests pass untouched otherwise; the
plan's Task 6 note ("where an existing allocate test asserts ten families,
update the expectation to the six units — that is the deliberate change, not a
weakening") anticipated exactly this.

This is the one place I went beyond the brief's file list. It is flagged here
because it is the controller's call whether `smoke_build`'s pilot run should
report against six units — but the alternative was knowingly leaving a script
that starves 36% of its quota without saying so, which is the bug this task
exists to remove.

## 6. `family_disputed` — read, not assumed

`eligibility` (`data/aerial/corpus/allocate.py:203-223`) runs **before** any
grouping, inside `_Allocation.__init__`, and excludes in this order: `qc:*`,
`dedup_non_survivor`, `cover_incomplete`, `scene_unlabelled`,
`family_disputed`, `unknown_block:*`. The disputed test is
`scene[c.crop_id].disputed`, a boolean on `SceneLabel`, not a family name.

In `label_scene.scene_label` a disputed crop is built by
`label(primary=None, reason=...)` → `disputed=(reason is not None)`, so
`disputed` ⟺ `primary_family is None`. `"family_disputed"` is therefore an
*exclusion reason string*, never a value of `primary_family`, and it correctly
has **no entry** in `QUOTA_UNIT_OF`.

Behaviour is unchanged and now asserted twice:

- the pre-existing `test_ineligible_crops_are_excluded_with_a_reason` still
  asserts `res.excluded[...] == "family_disputed"` (untouched, passing);
- the new `test_a_disputed_crop_is_still_excluded_before_grouping` puts a
  `Sc(primary_family=None, disputed=True)` crop in a `built` pool and asserts
  the reason string, that the crop is not selected, that the other three fill,
  and that `"family_disputed" not in QUOTA_UNIT_OF`. Because `None` is not a
  key of the mapping, this test also pins the *ordering*: if exclusion ever
  moved after grouping, `quota_unit_of(None)` would raise and the test would
  fail rather than the crop silently changing status.

## 7. The ten-family label is still recorded

Only the *grouping* changed. Verified by reading each site:

- **On the crop:** `SceneLabel.primary_family` is never written by the
  allocator; `allocate` takes `scene` as a read-only `Mapping`. The new test
  asserts it directly — after allocation, the crops counted in the `built` cell
  still report `{"suburban", "industrial"}` as their `primary_family`.
- **In the parquet:** `data/aerial/corpus/package.py:105` —
  `"family": sc.primary_family, "family_disputed": sc.disputed` — unchanged,
  and `test_corpus_package.py:268` still asserts `family` is in the column set.
- **In `ccr_v1`:** `data/aerial/corpus/ccr.py:115` —
  `"scene_family": CcrField(scene.primary_family, ...)` — unchanged.
- **In the splits:** `data/aerial/corpus/splits.py:141` groups parquet rows by
  `(block, family)` where `family` is the ten-family column, and
  `scripts/smoke_build.py:1089` feeds `make_splits` the ten-family label. Both
  untouched — split stratification is deliberately still ten-family; only the
  *quota* is six.

## 8. Files changed

| File | Change |
|---|---|
| `data/aerial/corpus/plan_pool.py` | `+85`: `QUOTA_UNIT_OF`, `quota_unit_of`, `UnknownSceneFamilyError`, `NotAQuotaUnitError`, `assert_quota_units`, `assert_quota_units_agree` |
| `data/aerial/corpus/allocate.py` | `+17/-1`: group by mapped unit; quota-unit precondition; module docstring |
| `data/aerial/tests/test_corpus_allocate.py` | `+116`: 6 new tests + `_shifted` helper |
| `data/aerial/tests/test_corpus_package.py` | `+9/-3`: fixture quota built from `QUOTA_FAMILY_SHARES` |
| `scripts/smoke_build.py` | `+12/-3`: allocation stage uses `QUOTA_FAMILY_SHARES` |

New tests:

1. `test_the_built_quota_is_filled_by_the_five_built_families` — the bug.
2. `test_every_scene_family_maps_to_a_quota_unit` — asserted against
   `load_family_table().family_ids`, so a new family in
   `scene_families.yaml` cannot be added without this failing; also asserts
   `set(QUOTA_UNIT_OF.values()) == set(QUOTA_FAMILY_SHARES)`, the built five,
   and the five identities.
3. `test_an_unmapped_scene_family_raises_and_names_itself` — through
   `allocate`, and directly through `quota_unit_of`.
4. `test_a_quota_cell_naming_a_scene_family_rather_than_a_unit_raises` — the
   mirror guard; asserts the message names both `suburban` and `built`.
5. `test_the_two_quota_tables_cannot_drift_apart` — monkeypatches the tables
   into disagreement and asserts the raise, so the import-time check is not a
   guard that passes vacuously.
6. `test_a_disputed_crop_is_still_excluded_before_grouping`.

## 9. Self-review, with fresh eyes

- **Is the ten-family label the same field as the quota family?** No — checked
  before implementing, since the brief said to stop if it were. `SceneLabel.
  primary_family` (ten, RemoteCLIP under the WorldCover admissible set) and
  `QuotaCell.family` (six, spec D1) are separate fields on separate objects,
  and the ten-family label has four independent downstream consumers (parquet
  column, `ccr_v1` slot, split stratification, smoke-report `families`
  counter). Mapping one to the other for *grouping* loses nothing; the label is
  never overwritten. No design collision.
- **Did the mapping reach its call site?** Proven by the probe in §4 — the
  unmapped-family test fails with `DID NOT RAISE` when the call is reverted.
- **Two copies of "the built five"?** No. `QUOTA_UNIT_OF` is the only place the
  five built families are enumerated; `allocate` imports the function, and the
  guard message derives `built` from the table.
- **Import direction.** `allocate` now imports `plan_pool`, which pulls in
  `pyproj`/`rasterio` at import time. No cycle (`plan_pool` imports
  `attribution`/`lattice`/`gate`/`sources.schema`, none of which import
  `allocate`; `splits` and `package` import `allocate`, not the reverse), and
  the full suite confirms it. It does make `allocate` a heavier import than it
  was — noted as a taste question, not a defect.
- **Test isolation.** `_shifted` exists because `pool()` lays every family on
  the same grid, so two pools in one block would collide under the 2 km
  separation cap and the built cell would fill 6 of 12 rather than 8 — the test
  would have "passed" for the wrong reason at a different target. Shifting one
  pool 1° east (~77 km) removes the interaction.
- **Network.** No new test touches it; the only new I/O is
  `load_family_table()` reading the tracked YAML, already used at module scope
  in this file.

## 10. Concerns

1. **`scripts/smoke_build.py` now reports its allocation against six units,**
   not ten. The `cells_short` / `binding_caps` entries in `smoke_report.json`
   will name `built` where they used to name `suburban`, `industrial` and so
   on. Nothing downstream of the report parses those names as far as I can
   see, and splits/packaging still use the ten-family label — but it changes
   the shape of a human-facing artefact, and Task 7 also touches this script,
   so it is worth the controller's eye when merging.
2. **`family_shares` is not validated against the quota cells.** If a caller
   passes six-unit quotas with ten-family `family_shares` (or vice versa),
   `run_reapportion`'s `self.family_shares[q.family]` raises a bare
   `KeyError('built')` — and only when a shortfall actually needs
   re-apportioning, so a clean run would pass and a short one would crash
   mid-allocation. That is loud rather than silent, so I left it alone rather
   than widen this task's surface; a four-line precondition beside
   `assert_quota_units` would close it if the controller wants it.
3. **Ten-family quota tables are now refused outright.** If any workflow
   deliberately wants a ten-family quota — allocating a corpus stratified by
   scene family rather than by quota unit — it can no longer do so through
   `allocate`. I judged that correct (the pool is grouped by unit, so such a
   table cannot be honoured), but it is a deliberate narrowing of a public
   function and the controller should know it happened.
