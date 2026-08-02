# Task 3 report — the shortfall pre-check, and the census cross-check

Branch: `worktree-agent-a9c98d1465bd754ce` (worktree off `design/aerial-source-registry`).

Scope as delivered: `shortfalls()` written test-first, plus an independent
cross-check of Task 2's `census()` against the controller's reference method.
`census()` itself was already delivered by Task 2 and was **not** rewritten.

**Headline: the two censuses agree.** Every block matches the spec's
built-fraction figure to within 15 km² out of 167,471 — 0.009% at worst — and
every differing cell is a boundary cell, proven below.

---

## 1. TDD evidence for `shortfalls`

### RED — commit `00a3e09`

Five tests appended to `data/aerial/tests/test_corpus_strata.py`:

- `test_shortfalls_name_only_the_families_that_cannot_be_filled` (the brief's)
- `test_a_family_absent_from_the_census_is_the_loudest_shortfall`
- `test_undecided_area_is_not_supply_for_any_family`
- `test_a_target_that_is_met_is_absent_rather_than_reported_as_zero`
- `test_a_target_named_for_something_that_is_not_a_quota_family_is_refused`

```
$ python -m pytest data/aerial/tests/test_corpus_strata.py -k shortfall -x -q
>       from data.aerial.corpus.strata import shortfalls
E       ImportError: cannot import name 'shortfalls' from 'data.aerial.corpus.strata'
1 failed, 24 deselected in 0.44s
```

Committed at RED, before any implementation existed.

### GREEN — commit `98ddd6f`

`shortfalls(census, targets) -> dict[str, int]` in `data/aerial/corpus/strata.py`.

```
$ python -m pytest data/aerial/tests/test_corpus_strata.py -q
26 passed in 1.66s
```

Three properties the tests pin, each chosen because getting it wrong is silent:

| property | why it is not cosmetic |
|---|---|
| a family **absent** from the census has its whole target as the deficit | the zero-supply quota is precisely the one that must not be skipped for want of a dict key |
| `undecided` never offsets a deficit | it is area nobody has classified yet; if it counted as supply, unlooked-at ground would read as built ground and D5's pre-check would wave through a quota that cannot be drawn. A deficit can therefore only *shrink* after refinement, never appear |
| a target naming something that is not a quota family is **refused** | `undecided` is a census key and never an allocation; a target on it (or a typo) would otherwise be reported as a full-size deficit against a quota that does not exist, inside the one report the sampler trusts |

A deficit that rounds to zero is not reported — the census counts 1 km cells, so
a sub-cell gap is below the resolution of the thing being measured.

### End-to-end, on the real numbers

`shortfalls()` against the measured built supply and the spec's "built needed
km²" column:

```
si_neighbours    {}
eu_rest          {}
naip             {}
southern         {'built': 678}
```

It names `southern` and only `southern` — the spec's own finding, now decidable
before a cell is drawn.

---

## 2. The cross-check

### 2a. What `scripts/smod_census.py` actually computes

Run verbatim, unmodified, against the controller's own scratchpad copy of
GHS-SMOD (the path hardcoded in the script; the file is still there):

```
block             urban_ctr   dense_uc  semi_dense   suburban  rural_clu   low_rural  vlow_rural
--------------------------------------------------------------------------------------------
si_neighbours         6,457      5,164       1,763     17,136     10,742      77,575     325,300
eu_rest               6,431      3,461         800     10,054      4,882      53,480     461,760
naip                 56,934     14,577      12,050    106,940     26,811     400,939   8,594,814
southern                946        411          56        796        450       4,164     253,246

block               crops  built needed km2  built available    ratio
----------------------------------------------------------------------
si_neighbours      10,000             3,775           30,520     8.1x
eu_rest            15,000             5,662           20,746     3.7x
naip               17,500             6,606          190,501    28.8x
southern            7,500             2,831            2,209     0.8x  <-- SHORT
```

**Important discovery about the brief's premise.** The committed
`smod_census.py` counts SMOD *classes* only — it never reads GHS-BUILT-S and
never computes a built fraction. Its "built available" column is SMOD
21+22+23+30, giving the 8.1x / 3.7x / 28.8x / 0.8x ratios quoted in commit
`f9c0472`'s message. The spec §2 **built-fraction** table (23,652 / 16,542 /
167,471 / 2,153) was produced by an ad-hoc adaptation of this script that was
never committed and is not in the scratchpad.

So the cross-check needed a reference implementation reconstructed, not merely
run. I rebuilt one (`x_built_reference.py`, script preserved in §5) that keeps
`smod_census.py`'s masking code **byte for byte** — same
`transform_geom` → `from_bounds().round_offsets().round_lengths()` →
`geometry_mask` → `arr[mask]` path, same boundary file, same block→ISO map —
and only swaps the raster for GHS-BUILT-S with a ≥10% threshold and NoData
excluded.

That reconstruction reproduces the spec table **exactly, in both columns**,
which is what licenses it as the reference:

```
block             >=10% built  >=20% built   >=10% & SMOD classified   units
------------------------------------------------------------------------------
si_neighbours          23,652        7,774                    23,652     338
eu_rest                16,542        7,028                    16,542      67
naip                  167,471       61,580                   167,471      51
southern                2,153        1,271                     2,153      23
```

Spec §2 says 23,652 / 16,542 / 167,471 / 2,153 at ≥10% and 7,774 / 7,028 /
61,580 / 1,271 at ≥20%. All eight figures match. The method is therefore the
controller's, not mine.

The third column also settles a question the brief flagged: the extra condition
`census()` applies over a pure built-fraction count — D2's requirement that SMOD
be classified — costs **exactly zero cells** in all four blocks. GHS-SMOD has no
NoData anywhere ≥10%-built ground exists. So the two measures are directly
comparable, with no by-construction offset to reason about.

### 2b. `census()` over the same admin geometries

`Strata.load` on the locked pair, then `census(st, shape(feature))` summed per
block over the same `admin_ne10m.geojson` features:

```
block                    built   agriculture        forest rural_village         water      mountain     undecided  units
----------------------------------------------------------------------------------------------------------------------------------
si_neighbours           23,663             0             0         7,661         2,472             0       413,258    338
eu_rest                 16,547             0             0         2,528         3,801             0       521,898     67
naip                   167,486             0             0        15,725       253,705             0     9,032,906     51
southern                 2,153             0             0           206         8,608             0       257,729     23
```

(agriculture / forest / mountain are structurally zero: these two rasters cannot
separate them, so that ground lands in `undecided`, which is exactly what the
seventh key exists to say.)

### 2c. Side by side — the built column

| block | reference (`smod_census.py` method on BUILT-S) | `census()` | diff | relative |
|---|---:|---:|---:|---:|
| si_neighbours | 23,652 | 23,663 | +11 | +0.046% |
| eu_rest | 16,542 | 16,547 | +5 | +0.030% |
| naip | 167,471 | 167,486 | +15 | +0.009% |
| southern | **2,153** | **2,153** | **0** | **0.000%** |

Spec §2 column, for reference: 23,652 / 16,542 / 167,471 / 2,153 — the reference
column reproduces it exactly.

### 2d. Verdict: they agree, and the residue is proven to be the edge

**They agree.** But "0.05% is small" is not an argument, so I localised every
differing cell rather than waving at the magnitude.

Per country:

```
iso   reference   census()    diff
------------------------------------
SI          413        415      +2
AT        2,327      2,327      +0
CH        2,204      2,205      +1
IT       18,708     18,716      +8
NL        5,942      5,944      +2
ES       10,600     10,603      +3
US      167,471    167,486     +15
NZ        2,153      2,153      +0
```

Then, for the worst case (US), the exact cells only one method claims, with each
cell centre's distance to that unit's own admin boundary:

```
  North Dakota      cell (9875,3557)  census() only    376.2 m from the boundary
  Ohio              cell (10930,4389) census() only     16.1 m from the boundary
  New York          cell (11764,4154) census() only    228.6 m
  New York          cell (11765,4154) census() only    184.0 m
  New Hampshire     cell (12128,3910) census() only    102.6 m
  New Hampshire     cell (12129,3910) census() only    136.2 m
  South Carolina    cell (10745,5102) reference only     0.1 m
  Delaware          cell (11623,4232) census() only    121.9 m
  South Dakota      cell (10041,3930) census() only    404.8 m
  South Dakota      cell (10042,3930) census() only    369.5 m
  Kansas            cell (9158,4548)  census() only    128.4 m
  Kansas            cell (9159,4548)  census() only    128.4 m
  Illinois          cell (10715,4038) reference only     0.1 m
  Kentucky          cell (10262,4605) census() only     75.6 m
  Arkansas          cell (9641,5005)  census() only    227.2 m
  Tennessee         cell (10486,4778) census() only     41.3 m
  Tennessee         cell (10487,4778) census() only     25.3 m
  Tennessee         cell (10488,4778) census() only      9.4 m
  Indiana           cell (10715,4038) census() only      0.1 m
```

**Not one interior cell differs.** Every disputed cell centre lies within 405 m
of the polygon edge — i.e. inside the single 1 km cell that straddles the
border. A difference in the *classification rule* would appear in the interior
and could not possibly confine itself to the boundary; a difference in
*membership* can appear nowhere else. So the residue is membership, and the two
implementations of D2's rule are in exact agreement wherever the rule is what is
being tested.

Cell (10715,4038) is the tell: it is "reference only" for Illinois and
"census() only" for Indiana. The same cell, assigned to opposite sides of the
state line by the two methods — which is why it contributes nothing to the US
total.

**Why the diff leans positive.** `census()` segmentizes the WGS84 geometry at
0.02° before reprojecting, so its edges follow the true Mollweide curve;
`geometry_mask`'s path reprojects vertex to vertex and cuts the chord, losing a
sliver of the outermost cells. The differing units bear this out — North Dakota,
South Dakota, Kansas, Tennessee, New York: states with long straight
constant-latitude borders, which is exactly where a non-densified reprojection
errs and where a coastline (dense vertices) does not. NZ and AT, which have no
such borders, differ by zero. On this axis `census()` is the *more* correct of
the two.

**Nothing here is a stop-and-report.** The measured quantity is unchanged, the
spec's ratios are unchanged to three significant figures, and `southern` — the
one number any decision rests on — is identical to the unit.

---

## 3. A separate finding: `eu_rest` excludes Germany entirely

Not a disagreement between the two implementations — both reproduce it — but it
materially affects a quota decision, so it is recorded here.

`admin_ne10m.geojson` has 479 features and **no feature carries `iso_a2 == "DE"`**
(SI 193, IT 110, ES 52, US 51, CH 26, NZ 23, NL 15, AT 9 — 479, no remainder).
Germany lives in `admin_de_kreise.geojson`, whose features carry only a `unit`
property. `smod_census.py` filters on `iso_a2`, so `eu_rest` is **NL + ES only**,
and the spec's 16,542 km² is a Netherlands-plus-Spain figure. This is not a bug
in either census; it is a property of the boundary layer, and
`test_germany_is_not_served_by_natural_earth` in
`data/aerial/tests/test_corpus_boundaries.py` already documents the split.

Germany's own contribution, via `census()` over all 434 Kreise:

```
built 28,135    rural_village 7,197    water 1,180    undecided 320,725
```

So `eu_rest`'s real built supply is ≈ 44,682 km², not 16,542 — headroom ≈ **7.9x**
against the 5,662 km² target, not the spec's **2.9x "(tight)"**. The spec's
tightest-but-one block is not tight at all.

Direction of the error is safe (supply understated, so the pre-check
over-reports), and it does not touch the `southern` finding. But whatever wires
discovery to boundaries must query **both** layers per D-block, or `eu_rest` will
be enumerated over two countries out of three. The existing
`admin_region_for` resolver already handles both layers; only a census keyed on
`iso_a2` alone misses it.

---

## 4. Files changed

- `data/aerial/corpus/strata.py` — added `shortfalls()`. Nothing else touched;
  `census()` and `Strata` are Task 2's, unmodified.
- `data/aerial/tests/test_corpus_strata.py` — five tests appended.
- `.superpowers/sdd/2026-08-01-national-discovery/task-3-report.md` — this file.

Not changed, deliberately: `scripts/smod_census.py` is the controller's
artefact and stays as run.

Cross-check scripts live in the session scratchpad (`x_built_reference.py`,
`x_strata_census.py`, `x_diff_localise.py`, `x_de.py`, `x_shortfalls_real.py`)
and are not committed — they are one-shot evidence, not pipeline code, and
`x_built_reference.py` is reproduced verbatim in §5 so the reference figure can
be regenerated without them.

The real rasters and boundary layers were symlinked into the worktree from the
main checkout (both paths are gitignored, so nothing was staged, and the main
checkout was never written to).

---

## 5. The reference implementation, verbatim

Kept here because the committed `smod_census.py` does not compute the
built-fraction figure and nothing else in the repo does either. Paths point at
the controller's scratchpad copies of the two GHSL rasters — swap them for
`data/aerial/corpus/strata/{built_s_1km.tif,smod_1km.tif}` to rerun from the
locked pair.

```python
import json, sys
import numpy as np, rasterio
from rasterio.features import geometry_mask
from rasterio.warp import transform_geom
from rasterio.windows import from_bounds

BUILT = ".../builts/GHS_BUILT_S_E2020_GLOBE_R2023A_54009_1000_V1_0.tif"
SMOD  = ".../smod/GHS_SMOD_E2020_GLOBE_R2023A_54009_1000_V2_0.tif"
BOUNDARIES = "data/aerial/corpus/boundaries/admin_ne10m.geojson"
NODATA_BUILT, NODATA_SMOD = 4294967295, -200
BLOCKS = {"si_neighbours": ["SI", "AT", "CH", "IT"],
          "eu_rest": ["DE", "NL", "ES"], "naip": ["US"], "southern": ["NZ"]}

def census(iso_codes):
    feats = [f for f in json.load(open(BOUNDARIES))["features"]
             if f["properties"].get("iso_a2") in iso_codes]
    tally = {"ge10": 0, "ge20": 0, "ge10_and_smod_classified": 0}
    with rasterio.open(BUILT) as src, rasterio.open(SMOD) as smod_src:
        for f in feats:
            geom = transform_geom("EPSG:4326", src.crs, f["geometry"])
            xs, ys = [], []
            def walk(c):
                if isinstance(c[0], (int, float)): xs.append(c[0]); ys.append(c[1])
                else:
                    for x in c: walk(x)
            walk(geom["coordinates"])
            win = from_bounds(min(xs), min(ys), max(xs), max(ys),
                              src.transform).round_offsets().round_lengths()
            arr = src.read(1, window=win)
            if arr.size == 0: continue
            smod = smod_src.read(1, window=win)
            mask = geometry_mask([geom], out_shape=arr.shape, invert=True,
                                 transform=src.window_transform(win))
            vals = arr[mask]
            valid = vals != NODATA_BUILT
            frac = np.where(valid, vals, 0).astype(np.float64) / 1_000_000.0
            ge10 = valid & (frac >= 0.10)
            tally["ge10"] += int(ge10.sum())
            tally["ge20"] += int((valid & (frac >= 0.20)).sum())
            tally["ge10_and_smod_classified"] += int(
                (ge10 & (smod[mask] != NODATA_SMOD)).sum())
    return tally, len(feats)
```

---

## 6. Full suite

```
$ python -m pytest data/aerial/tests -q
1449 passed, 16 warnings in 375.37s (0:06:15)
```

The brief's baseline is 1441 passed / 3 skipped = 1444 tests. The 3 skips are
`test_corpus_boundaries.py`'s `needs_layers` block, which runs here because the
boundary layers were symlinked in for the cross-check: 1444 passed + 5 new =
**1449 passed, 0 skipped**. Every test is accounted for and none was lost. No
test touches the network; the cross-check reads local rasters only and is not
part of the suite.

---

## 7. Self-review

Read back with fresh eyes after GREEN.

- **`census` the parameter shadows `census` the function** inside `shortfalls`.
  The name is the interface the brief specifies, so it stays, but a future edit
  reaching for `census(...)` in that body would silently get a dict. Defused
  with an explicit docstring line rather than left as a trap.
- **`int(round(...))` on a sub-km² deficit yields 0 and is dropped.** Deliberate
  and documented: the census's own unit is a 1 km cell, so a 0.4 km² gap is
  below the resolution of the measurement and reporting it would imply a
  precision the input does not have. All current callers pass integers, where
  the question does not arise.
- **A negative target** produces a negative deficit and is silently not
  reported. Correct — a negative target is "want nothing", which is never short
   — but it is unvalidated. Left alone: refusing it would be a guess about a
  caller that does not exist.
- **Extra keys in `census` are ignored**, only `targets` is validated. That is
  the right asymmetry: a census may legitimately carry `undecided` (it always
  does) and future keys, while a target names a quota and a wrong one is a bug.
- **Ordering in the module**: `load_strata`, `census`, `shortfalls`, then the
  private helpers. Publics together, privates after — consistent with the file
  as it stood.
- **The reference reconstruction is the weak link in the cross-check**, and I
  want that stated plainly rather than buried: I could not run the controller's
  actual built-fraction script because it was never committed. My confidence
  that the reconstruction is faithful rests on it reproducing all **eight**
  published figures (both the ≥10% and the ≥20% column, four blocks each) while
  reusing `smod_census.py`'s masking code unaltered. Eight exact matches is
  strong, but it is agreement with the *output*, not inspection of the original
  source.

## 8. Concerns

1. **`eu_rest` is NL+ES, not DE+NL+ES** (§3). The largest of the three
   countries contributes nothing to that block's supply figure because the
   Natural Earth layer has no German features. Both censuses reproduce this
   faithfully, so it is not a cross-check failure — but the spec's "2.9x
   (tight)" is really ≈7.9x, and discovery must query both boundary layers or
   it will enumerate two-thirds of the block. Worth an amendment note in the
   spec.
2. **`scripts/smod_census.py` does not compute the numbers the spec attributes
   to it.** Anyone rerunning it expecting the built-fraction table gets the
   SMOD-class table instead. Promoting §5's reference into `scripts/` — or a
   `--built` flag on the existing script — would close a real reproducibility
   gap. Deliberately not done here: it is outside this task's file list and the
   controller's artefact should not be edited without a decision.
3. **`shortfalls` has no notion of a block.** It compares one census to one set
   of targets. The four-block loop lives in the caller, as does the D6 rule about
   redistributing a block's deficit to blocks with headroom. That is the right
   seam, but it means nothing yet enforces that the pre-check is *called* before
   drawing — D5's guarantee is only as good as the sampler that uses this.
