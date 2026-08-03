# Task 18 — promoting Queensland SISP and IDEuy Uruguay into `southern`

Branch `design/aerial-source-registry`, five commits on top of `ed9ac4a`.
Full suite **1766 passed**, from a **1667** baseline. None weakened, skipped or deleted.

| | |
|---|---|
| Status | **DONE.** Both sources `release_ready`, both drawn in a national pool. |
| southern built ground | **2,153 km² → 6,261 km²** (0.76× → 2.21× of the 50k pilot quota) |
| Queensland licence | **CC-BY-4.0, verified live.** Filter proven against the live index and against pixels. |
| Uruguay licence | **Licencia de Datos Abiertos – Uruguay v0.1, instrument read in full.** Grants commercial use, redistribution and adaptation. |

---

## 1. Licence evidence I verified myself

Both were re-verified from primary sources at the end of the task, independently of
the research pass and independently of the repo's own drivers
(`scratchpad/verify_live.py` hits the raw endpoints).

### 1.1 Queensland — CC-BY-4.0

`GET https://www.data.qld.gov.au/api/3/action/package_show?id=queensland-imagery-latest-state-program-public-basemap-service`

```
license_id      = 'CC-BY-4.0'
license_title   = 'Creative Commons Attribution 4.0'
license_url     = 'https://creativecommons.org/licenses/by/4.0/'
isopen          = True
title           = 'Queensland Imagery Latest State Program Public Basemap Service'
```

The openness condition, verbatim from the dataset's own `notes`:

> "…Spatial Imagery Services Program (SISP). **Aerial imagery that is three years or older
> captured under SISP is made available for public use openly by the Department of
> Resources, Queensland.** Satellite imagery (Planet Q3 2017 mosaic) is visible in areas
> over Queensland where aerial photography is unavailable…"

Every admitted scene is 2022 or earlier, so every one is inside that window (measured;
`year` max over the 481 admitted rows is 2022).

And the service's own `copyrightText`, verbatim — the reason this task exists:

> "Includes material © State of Queensland (Department of Natural Resources and Mines,
> Manufacturing and Regional and Rural Development); **© Planet Labs Netherlands B.V.
> reproduced under licence from Planet and Geoplex, all rights reserved, 2026.**"

Both statements are true at once. The CKAN record licenses the *service*; the mosaic
carries two rights regimes and a pixel response distinguishes neither.

**Grant vs binding.** The CC BY 4.0 legal code is archived as
`au_qld_ccby40@2026-08-03` (`text_sha256 9ba9550a…`). Its §2(a)(1) is what *grants*:

> "the Licensor hereby grants You a worldwide, royalty-free, non-sublicensable,
> non-exclusive, irrevocable license to exercise the Licensed Rights in the Licensed
> Material to: a. **reproduce and Share the Licensed Material**, in whole or in part; and
> b. **produce, reproduce, and Share Adapted Material**."

That is `ev_au_qld_ccby_grant_01`, cited under `rights`. The CKAN record
(`ev_au_qld_ccby_01`) is the *binding* and is cited on the transport. My first pass had
these the other way round and
`test_no_allow_right_cites_evidence_belonging_to_another_licence` caught it — which is
exactly the rule the `de_bkg_dlde_by20` comment already records this project learning
once.

### 1.2 Uruguay — Licencia de Datos Abiertos – Uruguay v0.1

`GET https://catalogodatos.gub.uy/api/3/action/package_show?id=ide-ortoimagen-mdt-de-cobertura-nacional`

```
license_id  = 'odc-uy'
license_title = 'Licencia de DAG de Uruguay'
license_url = 'https://www.gub.uy/…/licencia_de_datos_abiertos_0.pdf'
isopen      = True
```

The `license_url` **is** the instrument, not a portal page about it — so the binding here
is stronger than the research pass assumed (it recorded only `license_id: odc-uy`) and
stronger than `it_fvg`'s catalogue-level chain.

I fetched the instrument itself: **155,676 B, PDF 1.5, one page,
`sha256 ee78c585910e1222af58f2c1ccb0a21a1492e01b84cecfaf09b03c4059e54497`**, 1,172
characters of extracted text. It is short enough to quote in full, which is the honest
way to record a licence this project is betting publication on:

> **Licencia de Datos Abiertos - Uruguay, Versión 0.1**
>
> **Autorización.** Los datos abiertos y los metadatos abiertos proporcionados, **para uso
> comercial y no comercial** podrán ser:
> - enajenados, reproducidos, **distribuidos**, publicados, traducidos, **adaptados,
>   transformados**, comunicados o puestos a disposición del público mediante cualquier
>   forma o procedimiento;
> - fusionados con datos propios y de terceros, pudiendo combinarse para formar conjuntos
>   de datos nuevos e independientes;
> - integrados en los procesos de negocio, productos y aplicaciones internas y externas en
>   las redes electrónicas públicas y privadas.
>
> **Nota de Origen.** A los efectos de utilizar los datos abiertos y metadatos abiertos en
> los términos referidos en el artículo anterior se deberá en todos los casos citar la
> siguiente información:
> - el nombre del proveedor,
> - la referencia a la "Licencia de Datos Abiertos – Uruguay".
> - la referencia al conjunto de datos que está siendo utilizado.
>
> **Los cambios, las ediciones, los nuevos diseños o modificaciones deben ser mencionados
> en la nota de origen.**

Checked term by term against that text: commercial use ✓, redistribution
(`distribuidos`) ✓, publication ✓, adaptation (`adaptados`) ✓, transformation
(`transformados`) ✓, derived datasets ✓, attribution required ✓, change note **required**
✓.

That is an attribution-plus-change-note grant covering commercial use, redistribution and
derivative works. It clears "an equivalent open government licence".

**Not upgraded to CC.** `spdx: null`, `cc_compatible_claim: null`. No equivalence analysis
has been done and none is asserted — the same discipline
`ch_swisstopo_free_geodata` and `it_iodl20` get (design §6.5). The change note is
mandatory and is in the attribution string, because we cut and downsample.

Archived as `uy_ideuy_lda@2026-08-03`; `text_sha256` is the hash of the extracted text
(what `LicenceStore` verifies), and the PDF's own byte digest is asserted on every run of
`scripts/fetch_southern_licences.py`, so a re-issued instrument **stops the fetch** rather
than being re-archived silently.

---

## 2. The Queensland filter: structural, and proven against the live index

### 2.1 What "structural" means here — three independent points

`data/aerial/drivers/arcgis_mosaic.py` is the one place the clause exists in the process.
Both drivers import it; neither carries a copy.

1. **`where_clause()` takes no argument that can weaken it.** A parameter that can turn a
   licence filter off is a licence filter that eventually will be. `combine_where()` AND-s
   a caller's narrowing on and parenthesises both sides, so a trailing `OR` cannot
   re-admit what the filter just excluded. There is no code path that *replaces*.
   `ArcgisImageCatalogDiscovery.__init__` and `ArcgisExportImageRaster.__init__` expose no
   `where` / `mosaic_rule` / `include_satellite` keyword at all — asserted by test.
2. **`assert_open_aerial()` re-checks every returned catalogue row.** This is the guard
   that fires *if the clause is ever dropped from the request*: the service would answer
   with the Planet row and the driver raises `RestrictedRightsScene` instead of mapping it
   to a `SourceTile`. It also fails closed on **absence** — a row with no `acq_platform`
   or no `lowps` is refused, not assumed open, the same rule `legal_gate` applies to
   rights. The filter's two fields are requested **explicitly** rather than via
   `outFields=*`, so a service that stopped returning them makes the guard refuse
   everything, which is the correct direction to fail.
3. **`assert_request_filtered()` inspects the `exportImage` parameter dict before it is
   sent.** On the pixel path there is no row left to check. It runs on the object about to
   go on the wire, not on a copy or on the intention.

The test that matters most is
`test_a_read_whose_rule_was_weakened_never_reaches_the_network`: it monkeypatches the rule
builder to return `acq_platform IN (1, 2)` — the exact future change this exists to catch
— and asserts both that the read raises **and** that `transport.urls == []`, i.e. nothing
was sent first.

### 2.2 Proof against the live index (2026-08-03), with counts

```
raw index                                       483 items
kept by `acq_platform = 1 AND lowps <= 1.0`     481 items
excluded                                          2 items

the excluded set, in full:
  objectid 4790  QSat_2017_240cm_Planet_Q3_v2         platform=2  lowps=2.38866  year=2017
  objectid 5035  Raine_Island_2019_0411_0p5cm_Island  platform=3  lowps=0.00503  year=2019

acq_platform coded-value domain (the service's own):
  {1: 'Aeroplane', 2: 'Satellite', 3: 'Drone', 4: 'Terrestrial',
   5: 'Helicopter', 6: 'Multiple Platforms'}

Planet-attributed / satellite records in the raw index: 1
  QSat_2017_240cm_Planet_Q3_v2  platform=2 (Satellite)  lowps=2.38865713
  -> in the KEPT set?  False

every kept record is platform 1:  True
every kept record is <= 1.0 m:    True (max lowps 0.4)
```

So the excluded set **does** contain the Planet-attributed record, and it is the only one
in the mosaic. The second exclusion is the single drone capture at 0.005 m — which is also
the explanation for the survey's unresolved GSD QA flag: the service-level
`pixelSizeX = 0.00503165` is that one scene's cell size, not a product GSD. The product's
declared `native_gsd_m` is the admitted scenes' own `lowps` range, **0.05–0.4 m**.

### 2.3 Proof against pixels

A catalogue that agrees with itself is not enough — the mosaic rule has to change what
comes back. Same 256 m window, `exportImage` twice:

| site | covering scenes | unfiltered | filtered |
|---|---|---:|---:|
| Brisbane CBD (153.026, −27.470) | SISP aerial + Planet | mean 118.377, std 70.627 | **mean 118.377, std 70.627** (identical, 198,114 B both) |
| Winton (142.900, −22.600) | **Planet only** | mean 135.291, std 40.015 | **mean 0.000, std 0.000** (1,506 B) |
| Boulia (140.500, −23.500) | **Planet only** | mean 130.880, std 33.818 | **mean 0.000, std 0.000** (1,506 B) |

The filter costs nothing where SISP flew and returns nothing where only Planet exists.

This is re-run on **every probe** — `licence_filter` is a check in
`measure_au_qld.py` and it does all three things: asserts every filtered row is
admissible, asserts the Planet row **is** present unfiltered (so the predicate is
excluding something real rather than passing vacuously once the mosaic changes), and
compares the two exports. The middle one is the part that is easy to leave out and is the
part that would matter: a filter tested only against filtered output passes just as
happily when the predicate has become a no-op.

### 2.4 The route choice is part of the filter

The same Queensland service publishes an **OGC WMS 1.3.0** endpoint that answers
`GetCapabilities` 200 anonymously. It is deliberately not registered: a `GetMap` cannot
carry a mosaic rule, so it would compose the whole mosaic including the all-rights-reserved
scene. `exportImage` is the **only** anonymous route on this service that can express the
filter, which makes it the only one this project may use. That is recorded as a route
property in the registry notes, in the probe record, and in
`test_the_queensland_route_is_the_export_not_the_wms`.

The same conditionality applies to the attribution string. It names only the Queensland
half — which is true **only while the route excludes Planet scenes** — and
`attribution.condition` says so, quoting the clause, so a future route on the same service
cannot inherit a silently false attribution.
`test_the_attribution_drops_the_planet_clause_only_because_the_route_does` pins it.

### 2.5 The blank response is a refusal, not black ground

Filtered, over unflown ground, the service answers **HTTP 200 with a well-formed GeoTIFF
of zeros** — the same class of trap as `es_pnoa`'s reversed-axis white raster, dark
instead of white. `ArcgisExportImageRaster` refuses a constant response
(`ArcgisBlankExportError`) and folds an all-zero pixel into `valid` for the partial case (a
crop straddling the edge of a project area). But the drop that actually matters happens
earlier — see §5.

---

## 3. The southern census, before and after

Measured with **this repo's own `strata.census`** against its own
`built_s_1km.tif`, on the GHS-BUILT-S 1 km Mollweide equal-area grid at the
`BUILT_FRACTION_THRESHOLD = 0.10` the design binds on, so a cell count is a km² count.
Boundaries are the Natural Earth admin-1 polygons, with the same unit filters
`NATIONAL_COVERAGE` declares.

| unit | ≥10% built km² |
|---|---:|
| `nz_linz` — New Zealand, 21 units (Chatham + Kermadec excluded) | 2,153 |
| `au_qld` — Queensland | 3,145 |
| `uy_ideuy` — Uruguay, 19 departments | 963 |

| | built km² | vs 50k pilot (2,831) | vs 250k Tier 1 (14,156) |
|---|---:|---:|---:|
| **before** (NZ only) | **2,153** | **0.76×** ✗ | 0.15× |
| **after** (NZ + QLD + UY) | **6,261** | **2.21×** ✓ | 0.44× |

The New Zealand figure reproduces the design's own to the cell (2,153), so the two new
figures are on the same footing. The "after" total is independently confirmed by the
national draw's own census line: `census southern … built=6261`.

**The Tier 1 verdict is unchanged and I am not softening it.** At 250,000 crops the block
reaches 0.44×, and the ≥20% measure is worse. Design §7.2 also caps any single
administrative region at 20% of the block target, and Queensland is **one** Natural Earth
admin-1 unit — so Queensland alone cannot rescue the block by construction, not merely by
shortfall. That is recorded in the registry notes, in `REQUIRED_GRANULARITY["au_qld"] =
"state"`, and in `test_queensland_is_split_per_mga_zone_not_pinned_to_one`. Rebalancing
`southern` below 15% for Tier 1, or resolving South Africa's licence, remains an owner
decision this task does not make.

---

## 4. Discovery route chosen, per source

| | Queensland | Uruguay |
|---|---|---|
| discovery | `arcgis_image_catalog` (new) | `static_manifest` (declared since Phase 0, implemented here) |
| transport | `https`, anonymous, host-pinned | `https`, anonymous, host-pinned |
| raster | `arcgis_export_image` (new) | `cog`, ranged `/vsicurl` |
| index cost | **1 request, 483 rows** | **1 request, 6,597 sheets, 8.6 MB** |
| cached as | `au_qld__qld_sisp.jsonl.gz`, 490 items, 47,555 B | `uy_ideuy__ideuy_cn_032.jsonl.gz`, 6,597 items, 367,079 B |

Both went into `fetch_item_indexes.INDEXED_ROUTES` with their measurement, per Task 16's
discipline that a route in neither table is a route nobody measured. Queensland's entry
carries a second reason the others do not have: every live query is another chance for the
filter to meet a catalogue that has changed underneath it, and **one cached, locked,
checksummed answer is one thing to verify rather than ~17,000**.

**Queensland is emitted once per MGA zone its footprint reaches** (490 tiles from 481
scenes, so only 9 straddle a boundary: 112 in EPSG:7854, 227 in 7855, 151 in 7856). This
is not tidiness. Pixels arrive through `exportImage`, which renders into whatever
`imageSR` is asked for, so the CRS is a *choice*: pinning zone 56 would put Cairns seven
degrees off its central meridian (~8 m of transverse-Mercator scale error across a 1024 m
crop) and pinning EPSG:3857 would misstate every ground distance by 1/cos(latitude),
1.13× at Brisbane. The footprint is clipped to the zone band **before** reprojection —
unclipped, the zone 56 tile's western edge lands 51 km too far west and claims ground the
zone 55 plan draws over.

Uruguay needs no split: EPSG:5383 (SIRGAS-ROU98 / UTM 22S) is the frame the files
themselves are written in, so nothing reprojects at read time.

**The 16-bit question.** The manifest offers `RGBI_16bit`, `RGBI_8bits`, `RGB_JPG` and
`RGB_JGW`. Both RGBI files were opened over `/vsicurl` and are the same raster twice —
EPSG:5383, 19014×17068, 0.32 m, 4 bands, `colorinterp` red/green/blue/**undefined**, tiled
512, no overviews, no nodata, uncompressed — differing only in dtype. The route registers
the **8-bit** one, because `corpus.fetch` already refuses `bit_depth != 8` and drops the
crop under `unsupported_bit_depth` (rescaling per crop inside a driver would be
dataset-level radiometric harmonisation, parent §5). So the 16-bit variant is **rejected
loudly today** — that is the required behaviour, already present, and it is exactly what
would make registering it dishonest, since every crop would be dropped. The probe measures
both files rather than asserting the claim, and
`test_uruguay_registers_the_asset_the_fetch_gate_can_actually_ingest` pins the pair.
Band 4 was checked, not assumed: `undefined`, 231 distinct values over a 256×256 window,
therefore NIR and not the two-valued coverage mask Slovenia's DOF has.

---

## 5. Requirement 4 — a cell that cannot be resolved is dropped with a counted reason

The first national draw with both sources in it reported `au_qld` as
*"rendered: this route has no item index and needs none"*. That was false, and false in
the direction that matters. `route_rendered` was answering two different questions, and
Queensland is the first route this project has met where the answers differ: its pixels
are genuinely re-rendered per request, **and** its coverage comes from a real per-scene
catalogue.

Conflating them is a counted-drop bug, not a cosmetic one. Queensland is 1.73 M km² and
SISP has flown a small fraction of it. Treated as rendered, every cell over the rest is
minted as a *fetchable* entry, sent to the service, and answered HTTP 200 with a blank
raster — so the drop lands at **fetch**, as a read failure, instead of at **discovery** as
`no_covering_item`. That is the seventh silent-starvation bug, and it is fixed rather than
shipped.

`DiscoveryPlan` gained `has_item_index`, defaulting to `None` meaning *the old rule: index
iff not rendered*, so every pre-existing plan behaves bit-identically.
`national_plans` sets it from whether the harness plan has a discovery driver at all —
`es_pnoa`, `nl_pdok` and `it_fvg` have none, get `False`, and keep skipping the index
exactly as before (`test_the_three_rendered_wave_a_products_still_skip_the_index`).

After the fix, both new sources resolve through their own catalogues, with drops counted
by name:

```
resolve au_qld/qld_sisp                  308/315 resolved, dropped {'no_covering_item': 7}
resolve uy_ideuy/ideuy_cn_032            124/125 resolved, dropped {'no_covering_item': 1}
```

Two more named refusals were added rather than defaulted, both of which fired during this
task and were fixed by adding data, not by loosening a check:

* `attribution.provider_for` refused to proceed with `"source 'au_qld' has no provider
  entry; the provider cap (design §7.2) is computed over this value and must not be
  guessed"`. Both sources now have `PROVIDER_BY_SOURCE` and `REQUIRED_GRANULARITY`
  entries.
* `StaticManifestDiscovery.search` was silently skipping a feature with no geometry —
  found by its own unit test. "This sheet is somewhere else" and "this sheet says nowhere
  at all" are different statements; it now raises with the sheet named.

---

## 6. Requirement 5 — no existing product's behaviour changes

* All **1,667** baseline tests still pass. Nothing weakened, skipped or deleted.
* Two roster tests were re-pointed, which is the sanctioned mechanism
  (`test_first_source_set_is_exactly_as_planned` says so in its own docstring): the source
  set and the `usable_products` enumeration each gained exactly the two new entries.
* `test_loader.py`'s declared-but-unimplemented fixture named `static_manifest` and
  `geotiff`. Both are implemented now, so it names `tile_index` and `mrf` instead; the
  property under test and every assertion are unchanged.
* `test_corpus_boundaries.py` kept its hand-kept Wave A list untouched and **gained** a
  test that derives the same rule from the registry, so the next promotion cannot forget a
  boundary layer and discover it on a national pass.
* The boundary layer went 479 → 510 features. The eight existing countries keep their
  exact counts (SI 193, IT 110, ES 52, US 51, CH 26, NZ 23, NL 15, AT 9); the 31 new ones
  are AU's 12 and UY's 19.
* In the national draw, `ch_swisstopo`, `de_niedersachsen` and `us_naip` produce
  **identical** offered/resolved/dropped numbers before and after. `nz_linz` changes
  (210→185 offered) because a third source now competes for the same block quota — that is
  the intended effect of adding sources to a block, not a change in `nz_linz`'s own
  behaviour.
* `data/aerial/corpus/fetch.py`, its tests, and the GDAL transport were not touched.

---

## 7. TDD evidence

The first commit is a **failing test file with no implementation behind it** — the
Queensland filter pinned before it was written, because that is the one thing in this task
that cannot be undone after publication:

```
241aee5 sources: pin the Queensland licence filter before writing it
        ImportError: cannot import name 'arcgis_mosaic'
245c47f drivers: the three the southern block was missing, filter first
5ef91e2 sources: promote Queensland SISP and IDEuy Uruguay to release_ready
8f3e365 discovery: separate "has an index" from "renders its pixels"
7d79469 tests: cover the two new drivers, and fix the silent drop one found
```

Three tests failed as designed and drove real changes rather than being adjusted away:

* `test_a_feature_with_no_geometry_is_refused` → found a silent drop in
  `StaticManifestDiscovery.search`; the **driver** was fixed.
* `test_no_allow_right_cites_evidence_belonging_to_another_licence` (pre-existing) →
  found that I had cited the CKAN binding under `rights`; the **registry** was fixed, and
  two `_grant_` evidence records added.
* `test_the_zone_tiles_are_clipped_to_their_band_not_the_whole_footprint` → the **test**
  was wrong (it compared against the mid-latitude width; a bbox must envelope the widest),
  and was rewritten to assert the envelope exactly *plus* the 51 km property the clip
  actually exists for.

99 tests added, none reaching the network. Fixtures are rows copied verbatim from the live
services, so a fixture cannot drift into agreeing with a driver that has stopped working.

---

## 8. Concerns

1. **Tier 1 is still unfillable and this task does not change that.** 0.44×, and 0.64× on
   the stricter ≥20% measure. The §7.2 20% region cap on Queensland (one admin-1 unit)
   means it cannot be closed by drawing harder. This needs an owner decision:
   rebalance `southern` toward ~4%, or resolve South Africa's licence (17,661 km²).
2. **Nothing has been fetched end-to-end yet.** Both routes are verified by live probes at
   probe windows, and both draw in a pool, but I stopped at `--stop-after discovery`. The
   first real Queensland fetch will exercise the blank-response refusal at scale, and I
   would expect a non-trivial `read_failed` rate on crops that straddle project-area
   edges — honest, counted, but not yet measured.
3. **Uruguay's sheets are 2.5 GB uncompressed with no overviews.** A ranged read of a
   1024 m crop is fine (measured: 1 MiB in 4.3 s), but there is no overview path to fall
   back on and this is the slowest host of the ten. `overview_fidelity: unknown` is
   accurate; there is genuinely nothing to measure.
4. **Uruguay's imagery is 2017–2018**, nine years old at ingest and the oldest thing in
   the corpus, with `precision: range` from a catalogue record rather than per sheet. Its
   `metadata_completeness` check **fails** in the probe record, deliberately and
   non-gating, exactly as `nz_linz`'s does — I did not claim an external date table that
   does not exist.
5. **The Queensland catalogue is small enough to fit in one page today (483 rows).** The
   harvester pages on `exceededTransferLimit` and is bounded, but the single-request
   figure in the `INDEXED_ROUTES` measurement will stop being true as SISP flies more, and
   the note should be re-measured rather than trusted indefinitely.
6. **`admin_ne10m.geojson` is a worktree-local rebuild.** The shared checkout's copy still
   has 479 features and no AU/UY, so a merge needs
   `python scripts/fetch_admin_boundaries.py` re-run once. The lockfile diff (479 → 510)
   is the flag for that.
