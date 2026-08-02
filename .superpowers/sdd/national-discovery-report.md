# National discovery, measured at pilot scale

Task 8 of `docs/superpowers/plans/2026-08-01-national-discovery.md`.
Measured in the main checkout, branch `design/aerial-source-registry`, head
`440090a`, against the real strata rasters and the real boundary layers.
(`dfc4bef` landed on top mid-measurement; it touches only the plan ledger, so
every figure below still describes the code at HEAD.)
**No source file was modified by this task.**

The headline first, because the rest of this report qualifies it heavily:

> The ~672-crop discovery ceiling is gone. A single census-only run pools
> **39,209 candidate cells**, **155.6x** the 252 the AOI harness produced.
>
> That pool is **46.1% of the 85,000 target**, its family mix is **75.5% built
> against a 36% design share** with three of six quota units at **zero**, and
> **28.1% of it can be fetched today**. Discovery is no longer the binding
> constraint. Three other things now are.

---

## 1. Census-only run

```
python scripts/smoke_build.py --national --no-cover-refine \
  --stop-after discovery --limit 50000 --seed 20260731 --out <scratch>
```

`--no-cover-refine` is Task 7's own invocation and is kept so the figures are
comparable; §8 says what turning it on would change and why it was not run.

| | |
|---|---|
| wall-clock, whole process | **150.3 s** (`real 2m30.290s`) |
| `report.timings.discovery_s` | **148.4 s** |
| `report.discovery.seconds` | **146.9 s** |
| pool entries | **39,209** |
| units reported short | **19** (of 24 block x unit pairs) |
| built threshold recorded | 0.10 |
| `cap_binds` | `admin_region 0, provider 0, spatial_cell 6495, survey 0` |
| `deferred_caps` | `["source_tile"]` |
| pool refusals | **0** |

**No imagery was fetched.** The run returns at `--stop-after discovery`,
before the ingest stage is entered. The output directory afterwards contains
exactly two files — `pool.json` (43 MB) and `smoke_report.json` — and no
`crops/` directory, no `ingest_report.json`, no `.reject.json` sidecar.
Everything the stage reads is local: the registry, the probe store, the two
boundary GeoJSONs and the two GHSL rasters.

### Where the 148 s goes — and it is not the decode

Task 7 attributed the run to "decoding the 3.9 GB strata pair once". Measured
directly, in one process, with the page cache warm:

| stage | seconds |
|---|---:|
| `load_strata()` | **13.0** |
| `discover_pool` total | **130.5** |
| — of which `candidate_cells` (the draw) | 66.2 |
| — remainder: census + per-cell classify + entry minting | 64.3 |

So the decode is under 10% of the run once the files are in cache. A cache for
it (Task 7's C6) would save ~13 s of ~148 s; the draw and the per-cell work
are the cost.

Corroboration from a second run at `--limit 40`: whole discovery stage
**22.1 s**. Same census, same decode, a draw three orders of magnitude
smaller.

### Per-block census (km2 of ground, at >=10% built)

| block | built | rural_village | water | undecided | agri/forest/mountain |
|---|---:|---:|---:|---:|---:|
| eu_rest | 19,355 | 3,348 | 3,675 | 558,290 | 0 / 0 / 0 |
| naip | 166,793 | 15,463 | 211,615 | 7,559,747 | 0 / 0 / 0 |
| si_neighbours | 3,179 | 1,182 | 797 | 63,931 | 0 / 0 / 0 |
| southern | 2,153 | 206 | 8,347 | 257,116 | 0 / 0 / 0 |

The three zero columns are not missing ground. They are the three units the
two rasters cannot decide by construction; that ground is the `undecided`
column and only the WorldCover refinement pass can split it. See §8.

### Shortfalls, and the two blocks capped before a single draw

`southern` **is** reported short and its deficit **is** redistributed, as D4
requires — and so is `si_neighbours`, which the design did not predict.

| unit | deficit | moved to | unplaced |
|---|---:|---|---:|
| built | 5,625 | naip +5,294, eu_rest +331 | 0 |
| rural_village | 3,771 | naip +3,771 | 0 |
| water | 90 | naip +86, southern +3, eu_rest +1 | 0 |

19 shortfalls in total, 51,483 crops against what the four blocks were
originally asked for. By cause:

- **12 shortfalls, 37,400 crops** — `no cover_refiner`: agriculture, forest and
  mountain in all four blocks, 0 filled of every one. Refinement was off.
  (That is the whole corpus target for those three units.)
- **6 shortfalls, 11,121 crops** — `supply`: the census measured less ground
  than the target and the target was cut to the supply *before* drawing.
  (`si_neighbours` built 3,262 and southern built 3,349 are the two big ones.)
- **1 shortfall, 2,962 crops** — `draw`: `naip/rural_village` filled 1,501 of
  4,463 "though the census measured 14,747. The ground is there and the draw
  did not reach it inside its pass budget." §7 measures that claim.

---

## 2. Pool composition, against the 85,000 target

**39,209 of 85,000 = 46.1%.** The target is missed, by 45,791 crops.

At the *un*-overbuilt figure the pool is 39,209 against 50,000 = 78.4%, but
that is the wrong comparison: the 1.7x exists because ~40% of a pool is
expected to die in QC and dedup, so an under-built pool converts to an
under-sized corpus.

### By block

| block | entries | share of pool | target (85k x share) | fraction |
|---|---:|---:|---:|---:|
| naip | 19,056 | 48.6% | 29,750 | **64.0%** |
| eu_rest | 13,566 | 34.6% | 25,500 | **53.2%** |
| si_neighbours | 4,528 | 11.5% | 17,000 | **26.6%** |
| southern | 2,059 | 5.3% | 12,750 | **16.2%** |

Every block misses. The two the census capped miss worst, which is the
redistribution working as designed — quota left `si_neighbours` and `southern`
and could only partly be absorbed elsewhere.

### By product

| product | route | entries | fetchable today |
|---|---|---:|---|
| us_naip/naip_pc | `pc_blob_cog` (STAC) | 19,056 | **no** |
| es_pnoa/pnoa_ma | `ign_wms` (rendered) | 6,461 | yes |
| nl_pdok/ortho25 | `pdok_wmts_rd` (rendered) | 3,921 | yes |
| ch_swisstopo/swissimage_dop10 | `stac_cog` | 3,210 | **no** |
| de_niedersachsen/dop20 | `stac_cog` | 3,184 | **no** |
| nz_linz/nz_imagery | `s3_static_cog` (STAC) | 2,059 | **no** |
| si_dof/dof050 | `jv_download_dof` (WFS) | 677 | **no** |
| it_fvg/trueorto_1720 | `irdat_wms` (rendered) | 641 | yes |

All eight products contribute. Germany contributes 3,184, resolved to real
Kreise — Task 7's finding reproduces.

### By quota family — the mix is badly skewed, and this is the second finding

Every one of the 39,209 pooled cells was re-classified from its recorded
centroid against the same strata pair:

| quota unit | design share | target | pooled | realised share | fraction of target |
|---|---:|---:|---:|---:|---:|
| built | 36% | 30,600 | **29,590** | **75.5%** | 96.7% |
| rural_village | 15% | 12,750 | 5,567 | 14.2% | 43.7% |
| water | 5% | 4,250 | 4,051 | 10.3% | 95.3% |
| agriculture | 22% | 18,700 | **0** | 0% | **0%** |
| forest | 18% | 15,300 | **0** | 0% | **0%** |
| mountain | 4% | 3,400 | **0** | 0% | **0%** |

(1 of the 39,209 re-classifies as `undecided`: the draw classifies at a cached
point transform and the pool records the reprojected-bbox midpoint, the two
agree to well under a metre, and exactly one cell sits close enough to a 1 km
strata boundary for that to matter. It is a measurement artefact of this check,
not a pool defect.)

**Three of six quota units are empty.** A 39,209-entry pool made of 75.5%
built ground is not 46% of the intended corpus; it is 46% of the count and a
different corpus. Filling the other three units is entirely the WorldCover
refinement pass's job (§8) and it has still never been run at scale.

---

## 3. The ceiling question, answered directly

| | pool |
|---|---:|
| AOI harness, `--limit 300` | **252** |
| AOI harness, `--limit 700` | **265** |
| `--national`, `--limit 50000` | **39,209** |

The 252 is not taken on trust: it is recomputed here from the committed
`data/aerial/corpus_smoke/smoke_report.json`, whose `command` field records
`--limit 300` and whose `per_source_pool` sums to exactly 252 over the eight
products, with `discovery` summing to exactly **168 tiles**. The 265 at
`--limit 700` is the design spec's own measurement (§1) and was not re-run.

**39,209 / 252 = 155.6x. 39,209 / 265 = 148.0x. Against the ~672-crop
structural ceiling (168 tiles x `source_tile_max` 4), 58.3x.**

The ceiling is gone, and it is gone for the reason the design predicted: the
pool no longer depends on how many tiles a hand-placed box happened to
intersect. Raising `--limit` now raises the pool, which is precisely what it
did not do before.

---

## 4. Fetchability — the finding that matters most

**11,023 of 39,209 pool entries (28.1%) are fetchable today. 28,186 (71.9%)
are not.**

A national pool mints a synthetic tile per crop whose `href` is the *plan's*.
That is correct for a rendered route, where one endpoint serves every crop,
and wrong for every item-index route, where the href is per item and is
resolved at fetch time — which the discovery stage does not do. It is surfaced
per product as `fetchable_from_plan_href`.

| product | entries | plan href is fetchable | live probe |
|---|---:|---|---|
| es_pnoa/pnoa_ma | 6,461 | yes (WMS) | **1 pooled, 1 written** |
| nl_pdok/ortho25 | 3,921 | yes (WMTS) | not drawn in the probe |
| it_fvg/trueorto_1720 | 641 | yes (WMS) | **1 pooled, 1 written** |
| **fetchable subtotal** | **11,023 (28.1%)** | | |
| us_naip/naip_pc | 19,056 | no (STAC) | **14 pooled, 0 written, 14 read_failed** |
| ch_swisstopo/swissimage_dop10 | 3,210 | no (STAC) | **7 pooled, 0 written, 7 read_failed** |
| de_niedersachsen/dop20 | 3,184 | no (STAC) | **10 pooled, 0 written, 10 read_failed** |
| nz_linz/nz_imagery | 2,059 | no (static STAC) | **5 pooled, 0 written, 5 read_failed** |
| si_dof/dof050 | 677 | no (WFS) | not drawn in the probe |
| **unfetchable subtotal** | **28,186 (71.9%)** | | |

### The live probe, and why it is not an egress artefact

```
python scripts/smoke_build.py --national --no-cover-refine \
  --stop-after fetch --limit 40 --workers 8 --seed 20260731
```

→ discovery 22.1 s, **pool 38 entries**, ingest 61.0 s,
**written 2, rejected 36, skipped 0**, every rejection classified
`read_failed`. The sidecars say what happened:

```
ch_swisstopo   RasterioIOError("'/vsicurl/https://data.geo.admin.ch/api/stac/v0.9'
                                not recognized as being in a supported file format.")
de_niedersachsen RasterioIOError("'/vsicurl/https://dop20-rgb.s3.eu-de.cloud-object-
                                storage.appdomain.cloud' not recognized as ...")
nz_linz        RasterioIOError("'/vsicurl/https://nz-imagery.s3-ap-southeast-2.
                                amazonaws.com/catalog.json' not recognized as ...")
us_naip        RasterioIOError('HTTP response code: 404')
```

The reader is being handed a *catalogue endpoint* and asked to open it as a
raster. That is a missing per-item href, not a missing route: the hosts
answered.

Two independent controls rule out "this machine has no egress":

1. In the same run, both rendered products fetched — 2 of 2 written.
2. The committed AOI run on this same repo fetched **all eight** products
   (`per_source_written`: 252 pooled, 242 written; the only rejections are 10
   NZ `valid_fraction_below_minimum`, a QC verdict, not a transport failure).
   The same five products that fail nationally succeed under AOI discovery,
   because AOI discovery resolves a real item href per tile.

The AOI report's own `synthetic` flag draws the same line independently: it is
`true` for exactly `es_pnoa`, `it_fvg` and `nl_pdok` — "rendered WMS/WMTS; no
item index, so tiles are lattice-aligned windows" — and `false` for the other
five, which carry real item ids (`E0634`, `swissimage-dop10_2019_2682-1246`,
`ca_m_3611918_nw_11_060_20220620`, …). The three products national discovery
can fetch are precisely the three that never needed an item index.

### What this means, in the terms the brief asks for

**A pool of 39,209 cells that can only fetch 11,023 of them is not a
39,209-crop pilot.** Taken at face value the national path today delivers a
ceiling of **11,023 candidate crops** — still 43.7x the AOI harness's 252, but
**13.0% of the 85,000 target**, not 46.1%. And those 11,023 sit on three
products in two blocks (`eu_rest` 10,382, `si_neighbours` 641), so the corpus
they could build has no `naip` and no `southern` at all.

This is a real gap between spec D3 — "footprints from each route's own index
(STAC bbox query, WFS sheet index, WMS GetCapabilities extent)" — and the
implementation, which uses declared coverage for all eight. Closing it means
resolving item hrefs at discovery time for the five item-index routes. It is
not a tuning problem and no constant in this report can move it.

---

## 5. Supply, corrected

Task 7's figures reproduce exactly. Measured over the release-ready product
**footprints**, at >=10% built:

| block | built km2 measured | built km2 needed @50k | headroom | design's country-level figure |
|---|---:|---:|---:|---|
| si_neighbours | **3,179** | 3,775 | **0.84x** | 23,652 (6.3x) |
| eu_rest | 19,355 | 5,662 | 3.42x | 44,677 (7.9x) |
| naip | 166,793 | 6,606 | 25.25x | 167,471 (25.4x) |
| southern | **2,153** | 2,831 | **0.76x** | 2,153 (0.8x) |

("needed" is the pilot's own 50,000 crops, no overbuild: `50,000 x 0.36 built
x block share x 1.048576 km2 per crop`. Task 7 wrote 3,773 for `si_neighbours`
where that formula and the design spec both give 3,775; the ratio is 0.84
either way.)

**Two blocks are short, not one.** `southern` was known. `si_neighbours` was
not — the design assumed it had 6x headroom and recorded, in the spec, that
this assumption had been *checked*: "before measuring, this design assumed
`si_neighbours` would be the short block. It has 6x headroom."

### The gap, in one paragraph

The census in the design counted **whole countries**; the sources do not cover
whole countries. `scripts/smod_census.py` defines `si_neighbours` as
`["SI", "AT", "CH", "IT"]` and `eu_rest` as `["DE", "NL", "ES"]`, and censuses
those four and three national polygons entire. But `at_basemap` is not
release-ready, so Austria contributes no ground at all; `it_fvg` covers Friuli
Venezia Giulia, four provinces out of Italy's 110 Natural Earth units; and
`de_niedersachsen` covers one Bundesland of sixteen. So `si_neighbours`'
footprints hold 3,179 km2 of the 23,652 km2 its countries hold — **13.4%** —
and `eu_rest`'s hold 19,355 of 44,677 — **43.3%**. The two blocks whose
sources are national in scope reproduce the design almost exactly (`naip`
99.6%, the 678 km2 gap being the deliberately excluded Alaska and Hawaii;
`southern` 100.0%). The design's headroom table is not wrong about the ground;
it is answering a question — "how much built ground is in these countries" —
that is not the question the pilot needs answered, which is "how much built
ground can these eight products actually deliver". The corrected answer puts a
second block under 1.0x.

---

## 6. Edge-straddling cells

`footprint_index.candidate_cells` accepts a cell when its **centre** falls
inside the projected footprint. A 1024 m cell whose centre is 400 m inside a
coastline is admitted, and its bbox hangs over the edge.

Measured on the real 39,209-entry pool, by testing each entry's bbox for full
containment in the same projected footprint the draw used:

| product | entries | fully inside | straddling | rate |
|---|---:|---:|---:|---:|
| nz_linz/nz_imagery | 2,059 | 1,796 | 263 | **12.77%** |
| es_pnoa/pnoa_ma | 6,461 | 5,988 | 473 | 7.32% |
| it_fvg/trueorto_1720 | 641 | 602 | 39 | 6.08% |
| nl_pdok/ortho25 | 3,921 | 3,739 | 182 | 4.64% |
| de_niedersachsen/dop20 | 3,184 | 3,041 | 143 | 4.49% |
| ch_swisstopo/swissimage_dop10 | 3,210 | 3,093 | 117 | 3.64% |
| si_dof/dof050 | 677 | 653 | 24 | 3.55% |
| us_naip/naip_pc | 19,056 | 18,789 | 267 | 1.40% |
| **total** | **39,209** | **37,701** | **1,508** | **3.85%** |

**3.85% is material at this scale but it is not the problem.** 1,508 wasted
fetches in a 39,209 pool, ~3,270 in a full 85,000 one. That is real cost — each
is a full crop read whose result is thrown away downstream — but it is an order
of magnitude smaller than the 71.9% that cannot be fetched at all, and two
orders smaller than the 45,791-crop shortfall. The obvious fix — admit a cell
only when its bbox is contained, `shapely.contains` on the box rather than
`contains_xy` on the centre — is a small change in one acceptance test, but it
is **not** free and should not be made casually: centre-membership is
deliberate and is the same rule `strata.census` uses to count supply
("membership is by cell centre, not by overlap"), so changing the draw without
changing the census would make the two disagree about how much ground exists.

Two qualifications, so the number is not over-read:

- The rate is a coastline/border effect, which is why NZ (long coast, many
  islands) is 9x NAIP (mostly interior). It scales with perimeter-to-area, so
  a block's rate is stable as the pool grows — 3.85% is a rate, not a
  one-off.
- A straddling cell is not *certain* to be rejected. The footprint is an
  administrative boundary, not the imagery's own coverage; a cell that hangs
  over a land border may be fully imaged anyway, while one that hangs over
  the sea will come back part-nodata and die on QC's valid-fraction check
  (the mechanism that produced the 10 `valid_fraction_below_minimum`
  rejections in the committed AOI run). 3.85% is therefore an upper bound on
  the waste and a lower bound on nothing.

---

## 7. The two extrapolated constants

Both were extrapolated from Task 4's numbers and recorded as unmeasured in the
plan ledger. Both were measured here, on the real footprints. **One is right,
one is inert, and neither is what is holding the pool down.**

### `MAX_CELLS_PER_PASS = 200_000` — the cost estimate is right

Its docstring predicts "about 6 s and ~90 MB per pass", extrapolated from Task
4's 85,000 cells at 2.5 s / 39 MB. Measured directly on the NAIP footprint
(EPSG:5070, 12,758,160 covering cells), in a process with nothing else loaded:

| limit | returned | seconds | tracemalloc peak | RSS delta |
|---|---:|---:|---:|---:|
| 85,000 | 85,000 | **3.13 s** | **37.0 MB** | +15 MB |
| 200,000 | 200,000 | **6.92 s** | **85.5 MB** | +109 MB |

**6.92 s against 6 s predicted; 85.5 MB against 90 MB predicted.** The
extrapolation was sound, and the linearity it assumed holds (2.35x the cells
for 2.21x the time and 2.31x the traced memory). The constant is safe where it
sits.

### `MAX_CELLS_PER_PASS` is nonetheless the binding constant

Instrumenting every pass of the real 50,000-crop run:

- **26 passes. 21 of them (81%) asked for exactly 200,000** — i.e. the
  census-derived ask was clipped by the ceiling. On those passes
  `CANDIDATES_PER_CROP` has no effect whatsoever, because the number it
  multiplies is thrown away.
- **14 of 26 passes returned fewer cells than they asked for**, and not
  because the budget ran out: five of the eight footprints are simply smaller
  than 200,000 cells. `de_niedersachsen` returns 45,498 every time (x 1.048576 km2
  = 47,708 km2, against Niedersachsen's 47,710); `ch_swisstopo` 39,515
  (41,435 vs 41,285); `nl_pdok` 35,393; `si_dof` 19,360 (20,300 vs Slovenia's
  20,271); `it_fvg` 6,989. **For those five products one pass already enumerates the
  entire footprint**, so no ceiling and no factor can add a cell.
- Only three footprints exceed the ceiling: NAIP (12.76 M covering cells),
  NZ (1.96 M) and PNOA (1.04 M).

That is exactly what `naip/rural_village`'s own shortfall reason says: 1,501
of 4,463 filled, "the ground is there and the draw did not reach it inside its
pass budget". NAIP's `rural_village` is 15,463 km2 in a 7.95 M km2 census —
0.19% of the footprint — so filling 8,234 of them needs ~4.2 M draws, and the
ceiling caps each pass at 200,000.

### `CANDIDATES_PER_CROP = 4` — inert at national scale

Re-ran the identical discovery at `candidates_per_crop=8`, everything else
held:

| run | entries | shortfall total | seconds | passes | at ceiling |
|---|---:|---:|---:|---:|---:|
| factor 4, ceiling 200k (baseline) | **39,209** | 51,483 | 130.5 | 26 | 21 |
| factor 8, ceiling 200k | **39,209** | 51,483 | 132.1 | 26 | 22 |

**Byte-identical outcome — same pool size, same per-block split, same
shortfalls.** Doubling the safety factor bought one more clipped ask and
nothing else. At national scale the factor never decides anything: either the
ceiling clips the ask above it, or the footprint runs out below it. The
constant is not wrong; it is *unreachable*, and the Task 5 note asking Task 8
to measure it is answered — measuring it changes no number.

### Raising the ceiling: what 200,000 is actually costing

Third run, `candidates_per_crop=4`, `max_cells_per_pass=1_000_000`:

| run | entries | seconds | draw seconds | passes | at ceiling |
|---|---:|---:|---:|---:|---:|
| ceiling 200k (baseline) | 39,209 | 130.5 | 66.2 | 26 | 21 |
| ceiling 1M | **44,373** | **271.9** | 171.7 | 18 | 7 |

**+5,164 entries (+13.2%) for 2.08x the wall clock.** The `naip/rural_village`
shortfall — the one the reason string blamed on the pass budget — goes to
**zero** (2,962 -> filled), and `eu_rest/rural_village` falls 1,046 -> 766. The
reason string was right about its own case. At a 1M ceiling every footprint
except NAIP is enumerable whole in one pass (PNOA returns 476,532 cells ~ 499,700
km2, about peninsular Spain; NZ returns 255,400 ~ 267,800 km2, against New
Zealand's 268,021), so 1M
is close to the point of diminishing returns for seven of eight products.

**But raising it has a side effect that is not a budget effect, and it is
worth recording.** The pass loop visits a block's products in sorted order and
decrements the block's `remaining` as it goes, so a larger pass lets the first
product it reaches take more of the block's quota:

| product (eu_rest, in visit order) | ceiling 200k | ceiling 1M |
|---|---:|---:|
| de_niedersachsen/dop20 | 3,184 | 3,184 |
| es_pnoa/pnoa_ma | 6,461 | **9,658** |
| nl_pdok/ortho25 | 3,921 | **1,004** |

`nl_pdok` loses 74% of its representation — and it is one of only three
products in the pool that can actually be fetched (§4). So `MAX_CELLS_PER_PASS`
is not only a cost knob; it is also, unintentionally, the knob that controls
how evenly a block's quota is spread across its products. Raising it should be
a deliberate decision with that trade-off named, not a tuning step.

---

## 8. What was not measured, and why

**The WorldCover refinement pass was not run at scale.** It is the single
largest missing measurement in this report, and it is why agriculture, forest
and mountain — 44% of the design's quota, 37,400 of the 85,000 target — are at
zero. It was left off for two reasons, both stated rather than assumed:

1. Task 7's C5 records that it has never been run live at all. Running it
   inside this task would have made every other figure in this report
   incomparable with Task 7's.
2. It is a network read per undecided cell against a WorldCover S3 bucket.
   With three units short by 37,400 crops and the sampler feeding it undecided
   cells in batches sized to what is still wanted, an unbounded pass at
   `--limit 50000` is a long unattended fetch, which this task was explicitly
   told not to start. It is bounded (per-read deadline, shed after 3
   consecutive failures), so it would not wedge — but "bounded" and "short"
   are not the same claim.

The honest statement is: **the pool's size is measured, its family mix is
measured, and the ceiling on the three refinable units is not.** Until the
refiner runs at scale nobody knows whether the national path can reach 85,000
entries or whether it tops out near 39,209 plus whatever the refiner can add.

Also not measured: `nl_pdok` and `si_dof` were not drawn into the 38-entry
fetch probe, so their two rows in §4 are predictions from `route_rendered`,
not observations. Both are well-founded on the committed AOI report's own
`synthetic` flag, which marks exactly the three rendered products
(`es_pnoa`, `it_fvg`, `nl_pdok`) as fetched from lattice-aligned windows with
no item index — the same footing national discovery puts them on — while
`si_dof` is `synthetic: false` and fetched real WFS sheet ids (`E0634`,
`E0644`, …) that national discovery does not produce. But a prediction is not
a measurement, and 4,598 of the 39,209 entries rest on one.

---

## 9. Verdict against what Task 8 was asked to show

| claim | verdict |
|---|---|
| Census-only run produces a per-block census and honest shortfalls, no imagery | **met** |
| `southern` reported short, deficit redistributed | **met** — and `si_neighbours` too |
| The ~672-crop ceiling is gone | **met**, 58.3x it; 155.6x the realised 252 |
| Pool of ~85,000 at `--limit 50000` | **MISSED — 39,209, 46.1%** |
| A pool spanning all four blocks | **met**, though every block is under target |
| The pool is a 50,000-crop pilot | **MISSED — 28.1% of it is fetchable** |
| Six quota units filled | **MISSED — three are empty** |
| `MAX_CELLS_PER_PASS` cost estimate | **confirmed** (6.92 s / 85.5 MB vs 6 s / 90 MB) |
| `MAX_CELLS_PER_PASS` binds in practice | **yes** — 21 of 26 passes; 5x it buys +13.2% |
| `CANDIDATES_PER_CROP` worth tuning | **no** — factor 8 gives an identical pool |

Three targets were missed and none of the three is a rounding matter. In
priority order, what a 50,000-crop pilot now needs:

1. **Per-item href resolution at discovery for the five item-index routes**
   (spec D3, unimplemented). Without it the pilot ceiling is 11,023, not
   39,209.
2. **The WorldCover refinement pass, run and measured at scale.** Without it
   44% of the quota is unreachable and the corpus is three-quarters built
   ground.
3. **More ground for `si_neighbours` and `southern`** — at 0.84x and 0.76x
   these two are short of the pilot's own built quota regardless of anything
   in the software. `at_basemap` reaching release-ready would close most of
   the first; the second is the Australian source the plan already flagged as
   out of scope.

Raising `MAX_CELLS_PER_PASS` is a fourth item and a smaller one: 5x it buys
+13.2% of pool for 2.08x the wall clock and closes the `rural_village`
shortfalls, but it can only help the three products whose footprints exceed
it, and it shifts a block's quota towards whichever product the pass loop
reaches first — which cost `nl_pdok`, one of the three *fetchable* products,
74% of its entries. Not a free knob.

---

## Reproduction

```bash
cd /ceph/grid/home/jd3099/projects/slovenia_s2dof_dataset   # head 440090a

# §1, §2, §3, §5 — the census-only run
python scripts/smoke_build.py --national --no-cover-refine \
  --stop-after discovery --limit 50000 --seed 20260731 --out <scratch>/census

# §4 — the live fetch probe
python scripts/smoke_build.py --national --no-cover-refine \
  --stop-after fetch --limit 40 --workers 8 --seed 20260731 --out <scratch>/fetch40

# §3 — the AOI figures, from the committed report
python -c "import json; r=json.load(open('data/aerial/corpus_smoke/smoke_report.json')); \
print(r['command'], sum(r['per_source_pool'].values()), \
sum(v['tiles'] for v in r['discovery'].values()))"
```

§6 and §7 were measured by two throwaway scripts (footprint containment over
`pool.json`; instrumented re-runs of `discover_pool` with `pass_limit` and
`candidate_cells` spied on, sharing one `load_strata()`). Neither touches the
network or the repo, and neither is committed — every input they read is
listed above and every number they produced is in this report.
