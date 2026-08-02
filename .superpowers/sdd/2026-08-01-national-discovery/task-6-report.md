# Task 6 report: six quota units

Branch: `worktree-agent-a39f728923754bcd5` (isolated worktree at
`/ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset/.claude/worktrees/agent-a39f728923754bcd5`,
based on `67b0ae4`).

Commit: `79a9076` — `quota: collapse ten scene families to six quota units`.

## What was implemented

Added `QUOTA_FAMILY_SHARES: dict[str, Fraction]` to `data/aerial/corpus/plan_pool.py`
(after `POOL_OVERBUILD`, near the brief's stated 61-64 region), verbatim from the
brief:

```python
QUOTA_FAMILY_SHARES: dict[str, Fraction] = {
    "built": Fraction(36, 100),
    "agriculture": Fraction(22, 100),
    "forest": Fraction(18, 100),
    "rural_village": Fraction(15, 100),
    "water": Fraction(5, 100),
    "mountain": Fraction(4, 100),
}
```

plus `from fractions import Fraction` (not previously imported in this module).

**`data/aerial/corpus/allocate.py` was NOT modified.** `quota_table(total,
family_shares)` (lines 83-91) is already fully generic over any
`family_shares` mapping — it does two-level `largest_remainder` apportionment
(blocks, then families inside each block) without ever hardcoding the
ten-family shape. Feeding it `QUOTA_FAMILY_SHARES` instead of the ten-family
`FamilyTable.shares` requires no code change; the brief's "reuse
`largest_remainder`, do not write a second apportionment" instruction is
satisfied by leaving `quota_table` exactly as it is. I verified this rather
than assumed it — see TDD evidence below, where the new test exercises
`quota_table` unmodified against the six-unit shares and passes on the first
implementation attempt (the only "implementation" being the new constant).

## TDD evidence

RED — added both tests from the brief first (one in each test file), then ran
just those two:

```
$ python -m pytest data/aerial/tests/test_corpus_plan_pool.py::test_quota_shares_sum_to_exactly_one data/aerial/tests/test_corpus_allocate.py::test_quota_table_covers_every_block_and_family -v
...
data/aerial/tests/test_corpus_plan_pool.py::test_quota_shares_sum_to_exactly_one FAILED
data/aerial/tests/test_corpus_allocate.py::test_quota_table_covers_every_block_and_family FAILED
E       ImportError: cannot import name 'QUOTA_FAMILY_SHARES' from 'data.aerial.corpus.plan_pool'
2 failed in 0.92s
```

GREEN — after adding the constant to `plan_pool.py`:

```
$ python -m pytest data/aerial/tests/test_corpus_plan_pool.py::test_quota_shares_sum_to_exactly_one data/aerial/tests/test_corpus_allocate.py::test_quota_table_covers_every_block_and_family -v
...
data/aerial/tests/test_corpus_plan_pool.py::test_quota_shares_sum_to_exactly_one PASSED
data/aerial/tests/test_corpus_allocate.py::test_quota_table_covers_every_block_and_family PASSED
2 passed in 0.53s
```

Full suite, run twice — once as the pre-edit baseline (launched before any
file was touched), once after the change:

```
baseline (before any edit, this worktree, base 67b0ae4):
1392 passed, 3 skipped, 19 warnings in 499.56s

after the change:
1394 passed, 3 skipped, 20 warnings in 386.15s
```

1392 + 3 = 1395, matching the stated baseline exactly. 1394 = 1392 + 2 (the
two new tests), 3 skipped unchanged, 0 failures, 0 regressions.

## Which existing tests were touched, and why

**None of the pre-existing tests were modified.** Only two tests were added
(net new, not edits):

- `test_quota_shares_sum_to_exactly_one` in `test_corpus_plan_pool.py`
- `test_quota_table_covers_every_block_and_family` in `test_corpus_allocate.py`

I looked specifically for the case the brief warned about — "existing
allocate tests may assert ten families... update the expectation, don't
weaken it" — and found none that needed it. Here is why: every existing test
in `test_corpus_allocate.py` that calls `quota_table` or `allocate` uses the
module-level fixture

```python
FAMILY_SHARES = load_family_table().shares
```

which reads the ten families straight from `scene_families.yaml` and is
completely independent of the new `QUOTA_FAMILY_SHARES` constant. Adding
`QUOTA_FAMILY_SHARES` to `plan_pool.py` does not change what
`load_family_table().shares` returns, does not change `quota_table`'s
behaviour, and does not touch `allocate()`/`_Allocation` at all — so every
existing assertion about the ten-family shape (`test_the_pilot_quota_table_is
_exactly_the_design_numbers`, `test_family_totals_are_the_parent_shares`,
etc.) is still testing exactly what it tested before, correctly, and stays
green untouched. There was nothing to update because nothing about the
ten-family path changed.

## How I confirmed the ten-family label is still assigned and recorded

Traced the full path with no edits along it:

- `data/aerial/corpus/label_scene.py` loads `scene_families.yaml` (ten
  families: suburban, dense_urban, industrial, transport, construction,
  agriculture, forest, rural_village, water, mountain) via
  `load_family_table()`, and assigns `SceneLabel.primary_family` per crop
  from RemoteCLIP's posterior renormalised over WorldCover-admissible
  families — untouched.
- `data/aerial/corpus/ccr.py:115` records `"scene_family":
  CcrField(scene.primary_family, ...)` into the `ccr_v1` structured concept
  record — untouched.
- `data/aerial/corpus/package.py:105` writes `"family": sc.primary_family,
  "family_disputed": sc.disputed` into the shipped per-crop metadata —
  untouched.
- `scripts/smoke_build.py:1056-1058` still calls
  `quota_table(args.limit, table.shares)` /
  `allocate(..., family_shares=table.shares, ...)` with `table.shares` being
  the ten-family `FamilyTable.shares` — untouched, still ten families.

`git diff --stat` against these four files (`label_scene.py`, `ccr.py`,
`package.py`, `allocate.py`) is empty. The commit touches only
`plan_pool.py` (the new constant) and the two test files (two new tests).

## Files changed

- `data/aerial/corpus/plan_pool.py` — added `QUOTA_FAMILY_SHARES` and the
  `Fraction` import.
- `data/aerial/tests/test_corpus_plan_pool.py` — added
  `test_quota_shares_sum_to_exactly_one`.
- `data/aerial/tests/test_corpus_allocate.py` — added
  `test_quota_table_covers_every_block_and_family`.

Staged and committed by explicit path (`git add
data/aerial/corpus/plan_pool.py data/aerial/tests/test_corpus_plan_pool.py
data/aerial/tests/test_corpus_allocate.py`), never `git add -A`. The
untracked `data/aerial/corpus_smoke/inspection/` directory noted in the
global constraints was left alone.

## Self-review findings

- Re-read the committed diff (`git show HEAD`) end to end: exactly the
  constant, the import, and the two tests — no stray changes, no formatting
  damage (two blank lines before the following `class
  DuplicateProductIdError` is correct PEP8 and matches the file's existing
  style elsewhere).
- Confirmed `QUOTA_FAMILY_SHARES` keys and values match the brief verbatim,
  including the explanatory comment.
- Confirmed neither new test weakens or duplicates an existing assertion;
  both are additive and independently meaningful (one proves the shares
  value is correct and sums to 1, the other proves `quota_table` — the
  actual consumer — produces a complete, correctly-summed table from it).
- Considered whether "modify `allocate.py:83-91`" in the brief obligated a
  code change there and concluded no: the brief's "Interfaces you should
  know" section describes `quota_table`'s existing location, not a mandate
  to edit it, and the explicit instruction to reuse `largest_remainder`
  rather than write a second apportionment is exactly satisfied by leaving
  it alone. Flagging this explicitly rather than making a cosmetic edit
  just to touch the file.

## Concerns — a real design point for whoever wires Task 7

This is the "stop and report a structural collision" check from the brief,
and I want to be explicit that I looked, and here is what I found — it is
**not a blocker for this task**, because nothing in Task 6's scope exercises
it, but it is a trap in wiring that has not happened yet:

`allocate()`'s `_Allocation.__init__` groups eligible crops for the D6
stratified fill by
```python
self.by_cell[(c.block, scene[c.crop_id].primary_family)].append(c)
```
i.e. it keys directly off the ten-family RemoteCLIP label, and matches that
key against `QuotaCell.family` (which comes from whatever `family_shares`
was apportioned by `quota_table`). Today this is safe because the only
caller (`scripts/smoke_build.py`'s AOI path) passes the **same** ten-family
`table.shares` to both `quota_table` and `allocate`, so the keys line up.

If `QUOTA_FAMILY_SHARES` (six units) were ever passed into `quota_table` and
the resulting `QuotaCell`s fed into `allocate()` **without also changing
`_Allocation`'s grouping**, the cell `(block, "built")` would look up
`self.by_cell[(block, "built")]`, which is always empty — no crop's
`primary_family` is literally `"built"` — and that cell would report 100%
deficit even though ~36% of eligible crops genuinely belong to one of the
five built sub-families. It would not error; it would silently starve.

Per the plan document I read for context (`docs/superpowers/plans/2026-08-01-
national-discovery.md`, Task 5), this collision does not actually arise as
currently planned: `discover_pool` (Task 5, not yet built in this worktree)
classifies cells directly into the six `QUOTA_FAMILIES` via
`Strata.classify_cell`, bypassing `_Allocation`/`primary_family` entirely,
and Task 7 is scoped to switch `smoke_build.py` between the old AOI path
(ten-family, through `allocate()`, unchanged) and the new national path
(six-unit, through `discover_pool`, not through `allocate()`). So the two
family granularities stay on two different code paths and never meet inside
`_Allocation`. But this is a property of how Task 7 is *planned* to wire
things, not something Task 6 enforces in code — worth Task 7's implementer
re-confirming before commit, since `allocate()` would accept
`QUOTA_FAMILY_SHARES` without complaint and produce a wrong-but-silent
result if ever pointed at it.

No test may reach the network: confirmed — nothing added touches the
network; both new tests are pure in-process assertions.
