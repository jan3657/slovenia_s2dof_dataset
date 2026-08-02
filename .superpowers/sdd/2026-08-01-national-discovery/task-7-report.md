# Task 7 — Wire it in, and record the amendment

Branch: `worktree-agent-af4b6ce48532d6597`, off head `27e8d74`.

Status: **DONE_WITH_CONCERNS**. Everything asked for is wired, tested and
committed. Two concerns below are material for Task 8 and are stated plainly
rather than buried: national discovery's pool is **fetchable only on rendered
routes**, and the release-ready footprints turn out to hold **far less built
ground than the design's country-level census**, which puts a second block
short alongside `southern`.

---

## 1. What was wired, and how the two paths stay separate

`scripts/smoke_build.py` gains `--national`, **default off**.

The separation is structural, not conditional-by-convention. `run_ingest`
already takes *either* `tiles_by_product=` (a tile list, from AOI discovery) *or*
`pool=` (a built pool), and consults exactly one of them — its own docstring
says so, and the `pool is None` branch is what enforces it. So:

| | AOI path (default) | national path (`--national`) |
|---|---|---|
| discovery stage | `discover(plans, report["discovery"])` | `national_discovery(...)` |
| produces | `tiles_by_product` | a `DiscoveryResult` |
| `run_ingest` argument | `tiles_by_product=`, `pool=None` | `pool=`, `tiles_by_product=None` |
| pool written by | `run_ingest` | `national_discovery` (run_ingest never overwrites a pool it was handed) |
| everything after fetch | identical code | identical code |

`DiscoveryResult` **is a** `PoolResult` (subclass, four extra fields), so nothing
downstream needed to change: QC, dedup, labelling, allocation, splits and
packaging are the same functions, called the same way.

Three edits touch shared lines, and all three are behaviour-preserving on the
default path:

1. `report["discovery_mode"]` is a new key — `"aoi"`, `"national"`, or
   `"resumed"`. `"resumed"` is deliberate: a resumed run's pool is a decision an
   earlier run took, and calling it `"aoi"` would attribute a national pool to
   the hand-placed boxes.
2. The `argparse` construction moved into `build_parser()` so a test can assert
   a default without running a build. `main` calls it. No option changed.
3. The calibration guard changed from `not args.resume_fetched` to
   `tiles_by_product is not None`. Calibration picks a real discovered tile per
   product; national discovery produces no tile list. In resume mode
   `tiles_by_product` is already `None`, so the condition is **identical** for
   every pre-existing invocation, and now also correct under `--national`.

`--resume-fetched --national` is refused by the parser: a resume runs no
discovery, so the flag could only mislead.

### Report additions (all under `report["discovery"]` in national mode)

`mode`, `seconds`, `built_threshold`, `targets`, `pool_entries`, `products`
(per product: key, block, country, CRS, route, footprint bounds,
`fetchable_from_plan_href`, coverage note), `blocks` (per block: `counts`,
`supply`, `target`, `capped`, `final` — the four kept apart so a block that was
short is distinguishable from one that absorbed somebody else's deficit),
`redistribution`, `shortfalls`, `reasons`, `cap_binds`, `deferred_caps`,
`deferred_cap_reasons`, `refusals`, `per_source_pool`, `cover_refine`.

## 2. How the default path was proved unchanged

- `--national` defaults to `False`, asserted directly:
  `build_parser().parse_args([]).national is False`.
- The full suite is the real proof. Final run, at HEAD, with the borrowed
  rasters and boundary layers **removed** again so the figure is comparable to
  the stated baseline:

  ```
  1480 passed, 3 skipped, 19 warnings in 371.94s (0:06:11)
  ```

  That is the **1466 passed, 3 skipped** baseline plus this task's 14 new
  tests, none of the existing ones edited except the one that exists to be
  edited (see §5). The 3 skips are `test_corpus_boundaries.py` cases needing
  untracked generated layers, exactly as at base. (An earlier run with the
  layers symlinked in reported 1481 passed, 0 skipped — the same tests, with
  those 3 able to run.)
- No pre-existing test was weakened, skipped or deleted.

## 3. Both boundary layers, and Germany

`admin_units()` reads **both** layers, always:

- `admin_ne10m.geojson` → 8 countries keyed by `iso_a2`
  (measured here: SI 12 units / 193 features, IT 110, ES 52, US 51, CH 26,
  NZ 23, NL 15, AT 9 — and **DE 0**).
- `admin_de_kreise.geojson` → every feature is German by construction, so this
  is what puts `DE` in the result at all (401 distinct unit names over 434
  features).

`country_footprint()` **raises** `NationalPlanError` when a declared country has
no polygons, rather than returning an empty geometry. That is the Germany bug as
a guard, and
`test_a_declared_country_with_no_polygons_is_refused_not_silently_empty` is the
same bug as a test: build the layers with Natural Earth only, ask for `DE`, and
the call must raise.

### Verification that Germany now yields cells — live, on the real layers

Rasters and boundary layers were symlinked in from the main checkout (treated
read-only) and removed again afterwards.

```
de_niedersachsen/dop20   cells= 200/200  0.06s  bounds=[6.64, 51.30, 11.60, 53.89]
```

Every one of the eight products returns a full 200 of 200 in under 0.1 s. Then
the full census-and-draw at pilot scale:

```
python scripts/smoke_build.py --national --no-cover-refine \
  --stop-after discovery --limit 50000 --seed 20260731
```

→ pool of **39,209 entries**, of which **de_niedersachsen/dop20 contributes
3,184**. Read back through `plan_pool.read_pool`, a German entry looks like:

```
crop_id      dop20__epsg25832__594_5644
admin_region DE-03158-Wolfenbüttel        (resolved from the Kreise layer)
survey_id    dop20:DE-03158-Wolfenbüttel:undated
crs          EPSG:25832
```

with 230 crops in Region Hannover, 178 in Emsland, 152 in Osnabrück, 137 in
Göttingen. **Germany yields candidate cells, in Niedersachsen, resolved to real
Kreise.**

The bounds above are Niedersachsen's, not Germany's, because coverage is
declared as admin unit **names** rather than boxes — a name can be checked
against the layer, so a typo raises
(`test_an_admin_unit_name_that_does_not_exist_is_refused`) where a box is
unfalsifiable. Niedersachsen is selected by the **AGS key** its Kreis names
carry (`03…`): 55 features / 45 distinct names, which matches the 55 the
registry recorded when the layer was built. That is the one product neither
layer names directly, and the key is what makes it exact.

Other declared coverage, each with the reason beside it in the code: FVG is its
four Natural Earth provinces (without it, all of Italy — 40× its own ground);
the Canaries are dropped from PNOA (1,800 km outside EPSG:25830); Alaska and
Hawaii from NAIP (EPSG:5070 is CONUS); Chatham and Kermadec from LINZ (negative
longitudes, a footprint spanning the antimeridian reprojects to a band across
the world); and Bonaire, St. Eustatius and Saba from PDOK — that last one found
by running, not reading: with them in, 200 draws in EPSG:28992 returned **67**
cells, two thirds of the budget spent on the Atlantic.

## 4. Where `deferred_caps` surfaces

Two places, both keyed to the same rule: `cap_binds` holds exactly the caps that
**were** enforced, so a deferred cap is *absent* from it rather than sitting at
0 — a 0 reads as "enforced, never bound".

1. **`data/aerial/corpus/ingest.py::write_ingest_report`** now emits
   `deferred_caps` and `deferred_cap_reasons`, read via
   `getattr(result.pool, "deferred_caps", ())` so a plain `PoolResult` from
   `build_pool` reports `[]` and `{}` — **present and empty, never absent**, because
   an absent key reads as an old report rather than a complete one. Reasons come
   from `discover_pool.DEFERRED_CAP_REASONS`, so the sentence is not restated.
2. **`report["discovery"]["deferred_caps"]` / `["deferred_cap_reasons"]`** in the
   smoke report, beside `cap_binds`.

Measured on the live run: `cap_binds = {admin_region: 0, provider: 0,
spatial_cell: 6495, survey: 0}`, `deferred_caps = ["source_tile"]`. Four
enforced, one declared, and the two sets are disjoint.

## 5. The registry entry

Task 1 archived the JRC copyright notice and its sha256 sidecar but added no
registry entry. Added:

- **licence `eu_jrc_ghsl_ccby40`** — CC BY 4.0, `spdx: CC-BY-4.0`,
  `snapshot_id: eu_jrc_ghsl_ccby40@2026-08-02`,
  `text_sha256: f20723519a…10d2` (the value `fetch_strata_layers.py` prints),
  `source_url` the JRC's own `copyright.txt`. Attribution required, with a
  **change note** — the archived text says reuse is allowed "provided
  appropriate credit is given and any changes are indicated", and we do change
  them (the pair is read into one classified family code per cell). Same
  reasoning that put a *Verwaltungsgrenzen verändert* note on BKG's VG250.
- **evidence `ev_jrc_ghsl_ccby_01`** — the grant quoted verbatim out of the
  archived instrument.
- **two `stratification_sources`**, `jrc_ghs_built_s` and `jrc_ghs_smod`: two
  published products, two URLs, two checksums, keyed separately in the strata
  lockfile; one licence, one verified-identical 1 km Mollweide grid. `gsd_m:
  1000.0` — three orders of magnitude coarser than the 0.25–1.0 m imagery rule,
  which is why they stratify rather than ship.

`test_worldcover_is_a_stratification_source_not_an_imagery_source` pins that set
and was updated from three ids to five. That test exists so a new layer is a
deliberate edit there rather than a silent addition; this is that edit. It is
the only pre-existing test touched.

## 6. The V1.4 amendment

`Sd35l_aerial_dataset_v1.4.md`, copied from V1.3, with a changelog entry at the
top in the V1.3 entry's voice and §7's table replaced.

- **What changed:** the five built families (suburban 12, dense urban 8,
  industrial 7, transport 5, construction 4) merge into one **built 36%** quota
  unit. The other five keep their shares. Confined to §7.
- **Measured reasons:** no cheap global layer separates the five — WorldCover
  has one built class, SMOD's gradient separates density not function. OSM
  rejected on evidence: Schultz et al., *Scientific Data* 2025, **61.8%** of EU
  area directly labelable from tags, **Italy and Spain both under 40%** — two of
  the eight release-ready sources, in blocks carrying half the corpus; NZ
  incomplete, US TIGER roads-only, Overture the same data repackaged. CORINE
  maps onto **7 of the 10** families almost perfectly and is rejected anyway:
  downloads require EU Login, failing the no-credential-gated-sources rule. NLCD
  noted and not adopted.
- **What did NOT change:** every crop still carries its ten-family RemoteCLIP
  label, still assigned by the same procedure, still recorded per crop, still
  exported, still feeding the `ccr_v1` conditioning slot, with realised built
  sub-shares still reported per run. Only the unit the allocator fills changed.
  §1–§6 and §8–§13 untouched.

§7's new table names, for each of the six units, the scene families it is filled
from, so the two vocabularies stay legible side by side.

## 7. TDD evidence

| commit | step |
|---|---|
| `e0b3a90` | **RED** — 12 failing tests, committed before any implementation |
| `d32fd48` | **GREEN** — `--national` wiring + `deferred_caps` into the ingest report |
| `9049d4c` | registry: licence, evidence, two stratification sources |
| `2865353` | two fixes found by *running* (see below) |
| `7b407b6` | V1.4 amendment |
| `684de16` | self-review: made the refiner's shedding testable, +2 tests |
| `<final>` | measured-figure corrections + this report |

RED output, verbatim head:

```
12 failed in 1.70s
FAILED …::test_germany_yields_a_footprint_from_the_kreise_layer
FAILED …::test_a_declared_country_with_no_polygons_is_refused_not_silently_empty
FAILED …::test_deferred_caps_reach_the_ingest_report
… (12 total)
```

Two defects were found by running rather than reading, and both are recorded in
`2865353`:

- `test_no_allow_right_cites_evidence_belonging_to_another_licence` failed on
  the new licence, because an evidence quote must be a **literal substring** of
  the archived text and the JRC notice is hard-wrapped. The tidied one-line
  quote matched nothing. The guard works; the quote now carries the file's own
  line breaks.
- PDOK's Caribbean municipalities, above.

And one while writing the refiner test: `cover_label` sizes every pixel as a
1/12000-degree WorldCover cell **whatever geotransform it is handed**, so a
made-up 0.001-degree window scored `covered_fraction` 0.007 and was correctly
refused as unusable. The stub now returns the grid the real reader returns.

## 8. Files changed

```
Sd35l_aerial_dataset_v1.4.md                       (new)
scripts/smoke_build.py                             (+~600)
data/aerial/corpus/ingest.py                       (+15)
data/aerial/sources/registry.yaml                  (+54)
data/aerial/sources/evidence/ev_jrc_ghsl_ccby_01.json   (new)
data/aerial/tests/test_smoke_build_national.py     (new, 14 tests)
data/aerial/tests/test_registry_data.py            (pinned set 3 -> 5)
.superpowers/sdd/2026-08-01-national-discovery/task-7-report.md  (new)
```

Everything staged by path. Nothing under `data/aerial/corpus_smoke/inspection/`
was touched.

## 9. Self-review findings (fixed in-flight)

- **The live refiner had no test at all.** `refine_unit`'s mapping was covered;
  the loop around it — deadline, consecutive-failure counter, the switch from
  reading to abandoning — was not, because it built its own `/vsis3` opener with
  no seam below it. `read_window` is now injectable and two tests drive it: a
  dead endpoint stops being read after `stall_limit` consecutive failures and
  the rest are counted as **abandoned** rather than as further reads; and a
  window of cropland comes back as `agriculture`. Neither touches the network.
- **`cover_refine` stats landed at the top level of the report**, not under
  `discovery`. Folded in, and written as `null` when the pass was skipped rather
  than omitted.
- **A comment claimed the census run "takes seconds".** It took **146 s**,
  most of it decoding the 3.9 GB strata pair once. Corrected to the measured
  figure.

## 10. Concerns

**C1 — a national pool is fetchable only on rendered routes.** National
discovery mints a synthetic tile per crop whose `href` is the *plan's*, which is
correct for WMS/WMTS (es_pnoa, it_fvg, nl_pdok — one endpoint for all crops) and
**wrong for every item-index route** (si_dof WFS, ch_swisstopo/naip/de/nz STAC),
where the href is per item and is resolved at fetch time — which this stage does
not do. That is `discover_pool`'s own stated deferral (`source_tile`), and it is
not something Task 7 could close inside `smoke_build`. It is reported per
product as `fetchable_from_plan_href`, so an operator sees it before the fetch
does. **Consequence for Task 8: `--national --stop-after fetch` will fail most
crops on five of eight products.** The census-only run (Step 1) is unaffected
and is the run that carries this task's value today.

**C2 — real supply is much smaller than the design's country-level census, and
`si_neighbours` is now short too.** Measured at ≥10% built, over the footprints
of the release-ready products rather than over whole countries:

| block | built km² measured | built km² needed @50k | headroom | design's figure |
|---|---:|---:|---:|---|
| si_neighbours | **3,179** | 3,773 | **0.84×** | 23,652 (6.3×) |
| eu_rest | 19,355 | 5,662 | 3.4× | 44,677 (7.9×) |
| naip | 166,793 | 6,606 | 25.2× | 167,471 (25.4×) |
| southern | **2,153** | 2,831 | **0.76×** | 2,153 (0.8×) |

`southern` and `naip` reproduce the design exactly (NAIP's 678 km² difference is
Alaska and Hawaii, deliberately excluded). The other two do not, and the reason
is not a disagreement — it is that `si_neighbours` is SI + CH + **FVG**, not
SI+AT+CH+**all of Italy** (at_basemap is not release-ready), and `eu_rest` is
**Niedersachsen** + NL + peninsular ES, not all of Germany. The design censused
countries; this censuses ground the corpus can actually fetch. **So a second
block is short, and the redistribution now moves 5,625 built crops out of
`si_neighbours` and `southern` into `naip` and `eu_rest`.** That is reported, not
hidden — but it is an owner decision, the same one D4 flags for `southern`.

**C3 — the coverage table is hand-declared.** Eight `NationalCoverage` entries
name a CRS and a set of admin units. Every name is checked against the layer and
a typo raises, and the AGS-key and province selections are exact — but
*completeness* is not checkable: if a product covers ground outside the units
named, it is silently narrower. Design D3's answer (footprints from each route's
own index) is the real fix and is out of this task's scope.

**C4 — one CRS per product, where a product spans several.** NAIP is flown per
state in that state's UTM zone and PNOA spans EPSG:25828–25831; each gets one
CRS for the draw (5070 and 25830). The lattice and the census are unaffected —
the census works on the WGS84 footprint — but crop bboxes for those two are cut
in a CRS their imagery is not stored in, which compounds C1.

**C5 — the WorldCover refinement pass is unmeasured at scale.** It is bounded
(per-read deadline, shed after 3 consecutive failures) and tested against a
stub, but no live run of it exists: the census run used `--no-cover-refine`
precisely so it would touch nothing. Without it, 45% of the corpus (agriculture,
forest, mountain) reports short and **says so** — every one of those 12
shortfalls carries the reason `no cover_refiner: … 0 of N filled`. Task 8
should measure the refined pass before trusting a pool size from it.

**C6 — 146 s, dominated by one decode.** `Strata.load` decodes the 3.9 GB pair
strip by strip on every invocation. Fine for one run; worth a cache if Task 8
iterates.
