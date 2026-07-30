# Wave A source expansion — coverage close-out

Date: 2026-07-30
Registry: `data/aerial/sources/registry.yaml`
Gate: `data.aerial.gate.usable_products` for uses
`train_research`, `train_commercial`, `redistribute_pixels_crops`.
Acceptance test: `data/aerial/tests/test_wave_a_blocks.py`.

Every table below is derived from the shipped registry, the probe records under
`data/aerial/sources/probes/` and `gate.release_ready` — read out of those
artefacts on 2026-07-30, not transcribed from the plan. Where a figure here
disagrees with an earlier document, the disagreement is stated rather than
smoothed over (see §9).

## 1. Claim

Every geographic block of `Sd35l_aerial_dataset_v1.3.md` §3 now holds at least
one `release_ready` product reachable with **no credential of any kind**, and
`eu_rest` and `si_neighbours` each hold enough providers to fill their pilot
quota under the anti-dominance caps of
`docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md` §7.2.

The claim is a test, not a statement: `test_wave_a_blocks.py` re-derives block
coverage from the registry, the probe store and the gate on every run. It holds
no list of sources of its own, so it cannot drift away from what the registry
actually says. Pointed at an empty probe store the same code yields zero usable
products, which is what makes its passing verdict worth something.

## 2. Release-ready products by block

Eight `(source, product)` pairs pass the gate. All four blocks are covered.

| Block | Source / product | Native GSD (m) | Route (auth) | Delivered (m) | Licence | Reachable km² (measured) |
|---|---|---|---|---|---|---|
| `naip` | `us_naip/naip_pc` | 0.3–1.0 | `pc_blob_cog` (**none**) | 0.6 | `us_naip_pd_attrib@2026-07-29` | ~92,000 sampled from CONUS 2010–2023 |
| `eu_rest` | `de_niedersachsen/dop20` | 0.2 | `stac_cog` (**none**) | 0.2 | `de_ni_lgln_ccby40@2026-07-30` | ~47,600 |
| `eu_rest` | `es_pnoa/pnoa_ma` | 0.15–0.5 | `ign_wms` (**none**) | 0.5 | `es_ign_ccby40@2026-07-30` | ~505,000 |
| `eu_rest` | `nl_pdok/ortho25` | 0.25 | `pdok_wmts_rd` (**none**) | 0.42 | `nl_beeldmateriaal_ccby40@2026-07-30` | ~41,500 |
| `si_neighbours` | `si_dof/dof050` | 0.5 | `jv_download_dof` (**none**), `gurs_wms` (**none**) | 0.5 | `si_gurs_ccby40@2026-07-29` | 20,271 |
| `si_neighbours` | `ch_swisstopo/swissimage_dop10` | 0.1 | `stac_cog` (**none**) | 0.1 | `ch_swisstopo_free_geodata@2026-07-30` | 41,291 |
| `si_neighbours` | `it_fvg/trueorto_1720` | 0.2 | `irdat_wms` (**none**) | 0.2 | `it_iodl20@2026-07-30` | ~7,932 |
| `southern` | `nz_linz/nz_imagery` | 0.25 | `s3_static_cog` (**none**) | 0.25 | `nz_linz_ccby40@2026-07-30` | 299,705 |

Corpus requirement (design §7.1): 50,000 crops = **52,429 km²** of unique
ground, split 20 / 30 / 35 / 15 across `si_neighbours` / `eu_rest` / `naip` /
`southern`.

## 3. Credential-free, and what was rejected to keep it that way

**Every route in the table above has `transport.auth: none`.** Nine verified
routes across eight products, and not one of them sends a credential: no API
key, no SAS token, no bearer token, no AWS access key, no account of any kind,
and no cost at the point of access. This is measured per route by the probe's
`reachability` check, not inferred from documentation:

- `us_naip/naip_pc` — anonymous ranged GET to `naipeuwest.blob.core.windows.net`
  returns TIFF magic. The Planetary Computer SAS endpoint
  (`/api/sas/v1/token/naip`) is deliberately **not** called: it is redundant for
  this container and is the only rate-limited part of the service
  (`ev_naip_pc_anon_01`).
- `nz_linz/nz_imagery` — **unsigned** ranged GET to `nz-imagery` returns 206. A
  requester-pays bucket refuses an unsigned request with 403, so this same
  measurement is the proof the bucket is not requester-pays.
- `ch_swisstopo`, `de_niedersachsen` — anonymous ranged GETs, no API key.
- `es_pnoa`, `it_fvg`, `si_dof` (WMS and the JV download API), `nl_pdok` —
  keyless OGC services; PDOK's capabilities declare `<ows:Fees>none</ows:Fees>`
  (recorded as `ev_nl_pdok_keyless_01` on the transport, **not** as a rights
  grant — see §7).

**Routes rejected for needing a credential.** All three AWS NAIP buckets —
`naip-visualization`, `naip-analytic`, `naip-source` — are requester-pays. They
serve the same or a better product (`naip-analytic` is uncompressed 4-band
originals), and they **403 anonymously**; the mandatory
`x-amz-request-payer: requester` header must be inside a SigV4 signature, which
needs an AWS account, and the requester pays request + egress (~$70 for a
92,000 km² pull at 0.6 m, ~$314 at 0.3 m). They stay in the registry as
`preference: 2`, `verification: pending`, `auth: requester_pays`, evidenced by
`ev_naip_rp_01`, and the gate refuses them. The credential-free Azure blob route
was preferred instead, which is why the `naip` block costs nothing to reach.

## 4. Provider counts against the 50% provider cap

Design §7.2 caps any one provider at **≤ 50% of its block's target**, which is
what forces ≥ 2 real providers into a block. Counted from the gate:

| Block | Target (crops) | Release-ready providers | Max one provider may contribute | Feasible? |
|---|---:|---:|---:|---|
| `si_neighbours` | 10,000 | **3** (`si_dof`, `ch_swisstopo`, `it_fvg`) | 5,000 | yes |
| `eu_rest` | 15,000 | **3** (`de_niedersachsen`, `es_pnoa`, `nl_pdok`) | 7,500 | yes |
| `naip` | 17,500 | **1** (`us_naip`) | cap does not apply | yes |
| `southern` | 7,500 | **1** (`nz_linz`) | cap does not apply | yes |

**The cap cannot apply to `naip` or `southern`.** Parent §3 *defines* those two
blocks as single programmes (USDA NAIP; NZ LINZ / verified-open southern), so a
provider cap there would make the block infeasible by construction. This is not
an exemption granted to make the numbers work — it is design §7.2's own stated
calibration. Anti-dominance in those two blocks is carried entirely by the
survey (≤15%), administrative-region (≤20%), source-tile (≤4 crops),
spatial-cell (≤12 crops) and 2 km minimum-separation caps. The acceptance test
encodes exactly this asymmetry: `MIN_PROVIDERS = {si_neighbours: 3, eu_rest: 3,
naip: 1, southern: 1}`.

Capacity, from design §7.3 (`floor(km² / 100) × effective_cell_cap`, clipped by
the provider cap; effective cell cap 12, and **25 not 30** for `si_neighbours`,
because at 2 km separation a 10 km cell admits only ~25 centres):

| Block | Target | Providers and capacity | Total | Slack |
|---|---:|---|---:|---:|
| `si_neighbours` | 10,000 | SI GURS 5,000 · CH swisstopo 5,000 · IT FVG 1,975 | 11,975 | +1,975 |
| `eu_rest` | 15,000 | DE Niedersachsen 5,712 · ES PNOA 7,500 · NL PDOK 4,980 | 18,192 | +3,192 |
| `naip` | 17,500 | USDA NAIP (no provider cap, §7.2) | 960,000 | +942,500 |
| `southern` | 7,500 | NZ LINZ (no provider cap, §7.2) | 35,964 | +28,464 |

Without Tasks 10–12, `eu_rest` would cap at 5,712 against 15,000 and
`si_neighbours` would land on exactly 10,000 with zero slack for QC rejection
and dedup attrition. That is the whole reason ES PNOA, NL PDOK and IT FVG exist.
Both European blocks still carry only ~20% slack, which design §7.6 names as a
live attrition risk with IT Südtirol and AT Tirol/Styria as the contingency.

## 5. Season reachability — an unmet parent requirement, quantified

Parent §8 asks for "all seasons represented". **Wave A does not meet it, and
this section states the shortfall rather than relabelling it.**

Season is derived by `data/aerial/acquisition.py`, hemisphere-aware, returning
`"unknown"` for year precision, for missing dates, for any span longer than a
season, and for any range whose endpoints fall in different seasons. `"unknown"`
is a first-class label, counted as its own category — it is never rounded to a
neighbouring season.

| Product | Date quality (measured) | Season outcome |
|---|---|---|
| `us_naip/naip_pc` | day, from STAC `properties.datetime` | usable, **but 61% Jun–Aug** |
| `si_dof/dof050` | day, via the verified TTN5 sheet-name decode (718/730) | usable |
| `de_niedersachsen/dop20` | day, from STAC `properties.datetime` | usable (probed tiles 2025-03-06/08 → `spring`) |
| `es_pnoa/pnoa_ma` | month, via `OI.MosaicElement` GetFeatureInfo | usable except months straddling a boundary (probed 2023-07, 2023-08, 2024-07, 2025-06 → all `summer`) |
| `ch_swisstopo/swissimage_dop10` | **`YYYY-01-01T00:00:00Z` sentinel** — year only | **every crop `unknown`** |
| `nl_pdok/ortho25` | year, from the pinned layer name `2024_ortho25` | **every crop `unknown`** |
| `it_fvg/trueorto_1720` | **genuinely dateless** — a 2017–2020 range from the layer id | **every crop `unknown`** |
| `nz_linz/nz_imagery` | range — the collection's whole flying season, repeated on every item | **mostly `unknown`** |

Four of eight release-ready products can carry a season at all; four can never
carry one. Detail behind the four that cannot:

- **swisstopo** publishes `properties.datetime == "YYYY-01-01T00:00:00Z"` on
  every item, a year-start sentinel the item id repeats
  (`swissimage-dop10_2019_2680-1246`). `acquisition.trust_date` recognises the
  1-January-midnight placeholder and downgrades the tile to `year`, so nothing
  downstream can read it as a flight day. The registry declares
  `precision: year` for the same reason. Consequence: this product cannot fill
  any parent §8 season quota cell, and the allocator must not treat 1 January as
  a flight date.
- **NZ LINZ** items have `properties.datetime: null` and
  `start_datetime`/`end_datetime` that repeat the collection's whole flying
  season, identical for every item. Probed live: `southland_2023_0.25m` spans
  463 days (too long to be a season at all); `canterbury_2025_0.25m` spans only
  63 days but crosses an austral season boundary (early February is summer,
  early April is autumn). Both → `unknown`, for two different reasons. Latitude
  is taken per AOI so the southern hemisphere is inverted, never labelled with
  northern months.
- **IT FVG** carries no date signal beyond the layer identifier
  `trueorto_FVG_1720`. There is no per-block date index to join against: the
  same GeoServer workspace's WFS `GetCapabilities` returns HTTP 200 with 511
  bytes and **zero feature types**, and IRDAT's per-dataset metadata records
  carry no acquisition field. Recorded as `level: product, precision: range`.
- **NL PDOK** carries only the pinned layer year. Pinning `2024_ortho25` instead
  of the moving `Actueel_ortho25` alias buys reproducibility and a knowable
  year, at the cost of the season.

**No Wave A source can supply northern-hemisphere winter.** NAIP's month
histogram over 525 items sampled across ten geographically spread CONUS sites is
Jan 6, May 18, Jun 86, Jul 163, Aug 73, Sep 103, Oct 46, Nov 24, Dec 6 — Jun–Aug
is 61%, and **Dec–Feb is 12 items in 525 (2.3%)**. National mapping agencies
deliberately avoid snow, cloud and low sun, so the European day-dated sources do
not close the gap either: Niedersachsen's probed tiles are early-March
(leaf-off, but `spring` under the meteorological definition) and PNOA's probed
mosaic elements are all June–August. The `southern` block is entirely
`unknown`-seasoned and is austral in any case.

Therefore: **parent §8's "all seasons represented" is UNMET.** The pilot will
report season as a distribution including its `unknown` category and will not
claim winter coverage. Snow that does occur — alpine terrain in summer surveys —
is labelled as snow per §8 and is **not** counted as winter. Closing this needs
a source Wave A does not have, not a looser season definition.

## 6. Fidelity caveats

Overview reads are a bandwidth optimisation (design §8.2) and are only taken
where the measured PSNR/SSIM supports them. Thresholds: `safe ≥ 45 dB`,
`lossy ≥ 30 dB`, below that `unusable`. All comparisons snap the window onto the
overview's own pixel grid first — unsnapped, the same NAIP file scores 27.28 dB
("unusable") against 44.47 dB snapped, so an unsnapped verdict measures
registration error, not fidelity.

| Product | Measured | Recorded |
|---|---|---|
| `ch_swisstopo/swissimage_dop10` | alpine_zermatt 33.50 dB / 0.9913; urban_zurich 31.35 dB / 0.9896; **arable_seeland 29.07 dB / 0.9731** | `overview_fidelity: unusable` |
| `us_naip/naip_pc` | 44.47, 44.52, 54.79 dB | `overview_fidelity: lossy` |
| `de_niedersachsen/dop20` | 31.01, 33.15, 33.46 dB (JPEG at source: `compress=jpeg`, `photometric=ycbcr`) | `overview_fidelity: lossy` |
| `nz_linz/nz_imagery` | not measured: LINZ builds overviews with **lossy WEBP** (`ev_linz_webp_01`) | `overview_fidelity: lossy` |
| `si_dof/dof050` `jv_download_dof` | nothing to measure — the delivered file declares **no overviews at all** (`src.overviews(1) == []`) | `overview_fidelity: unknown` |

**`ch_swisstopo` is the one that costs something.** One of three AOIs
(arable_seeland) came in at **29.07 dB, below the 30 dB floor**, so the whole
route is recorded `overview_fidelity: unusable` — the worst AOI decides, not the
mean. Every read on this route is therefore at **native 0.1 m**, with no
overview shortcut. At 0.1 m over 1 km² COGs that is the most expensive read in
the corpus per unit ground; the corpus fetch stage must budget for it. The
verdict was not softened to `lossy` on the strength of the two AOIs that passed.

Two further reads are full-resolution by necessity rather than by measurement:
`si_dof/dof050` `jv_download_dof` has no overviews *and* no byte ranges — a
`Range: bytes=0-2047` header was sent on 2026-07-30 and **ignored**, the server
returning the full 113,247,476-byte body with `Transfer-Encoding: chunked`. Cost
is ~16.8 MB per km² regardless of crop size, so the fetch stage must cut every
crop it wants out of a sheet it already holds.

## 7. Licence-strength caveats

All eight products' `train_research`, `train_commercial` and
`redistribute_pixels_crops` rights are explicit `allow`s, each citing archived
evidence whose quote is verified to be a literal substring of *that licence's
own* archived text (`test_no_allow_right_cites_evidence_belonging_to_another_licence`).
Two bindings are nonetheless weaker than the rest and are recorded as such:

- **`it_fvg` — catalogue-level, not in-band.** The WMS declares
  `<AccessConstraints>NONE</AccessConstraints>`, which is *not* a grant, and the
  per-dataset IRDAT metadata records carry no licence field. The chain is: the
  IRDAT catalogue that serves this WMS declares IODL 2.0 as the Region's
  *standard* licence (`ev_it_fvg_adoption_01`), and the regional rules it links
  mandate it and permit commercial reuse (`ev_it_fvg_dgr_01`). That is a weaker
  chain than an in-band per-layer declaration, and it is the weakest licence
  binding among the eight release-ready products. It is recorded in the source
  `notes` rather than left to be discovered later.
- **`ch_swisstopo` — a `proprietary` STAC field that is not the licence.** The
  STAC collection declares `"license": "proprietary"`, a STAC-0.9 artefact
  meaning "no SPDX identifier applies" (all 502 collections in the catalogue say
  it). The governing instrument is swisstopo's Terms of use for free geodata, a
  Swiss statutory open-data licence — **not** Creative Commons, and it is
  recorded under its own name (`ev_swisstopo_ogd_01`,
  `ev_swisstopo_stac_proprietary_01`).

Also worth stating plainly: **`nl_pdok` is not public domain.** The capabilities'
`Fees: none` / `AccessConstraints: none` mean the service is free to *call*.
Attribution to Beeldmateriaal.nl is mandatory under CC BY 4.0
(`ev_nl_pdok_ccby_01`). Any characterisation of PDOK as CC0-grade is wrong.

Across every licence, `redistribute_model_outputs` and `redistribute_weights`
remain `unknown` and therefore **blocked** — absence of evidence is not
permission.

## 8. Attribution obligations Wave A creates

Attribution is `required: true` on all eight licences. The exact strings are in
the licence records; the obligations that are easy to get wrong:

| Source | Obligation |
|---|---|
| `us_naip` | `USDA Farm Service Agency / Aerial Photography Field Office (APFO), National Agriculture Imagery Program; accessed via [route]`. Do **not** use the AWS Open Data Registry's `"NAIP on AWS was accessed on DATE from …"` string: it is auto-generated by the registry site template for every dataset (upstream `naip.yaml` has no Citation field), so it is not USDA-authored, and it names a host this route does not use. |
| `nz_linz` | `Sourced from [collection_url] and licensed by [licensor] for re-use under the Creative Commons Attribution 4.0 International licence.` **`[licensor]` must come from that survey's own `collection.json`, `providers[]` entry with role `licensor` — never a blanket "LINZ".** Measured over all 823 collections: of the 436 declaring a GSD in [0.25, 1.0] m there are **37 distinct licensors** (Environment Southland, Environment Canterbury, Tasman District Council, BOPLASS, NIWA, Auckland Council, …). Toitū Te Whenua is itself the licensor for **279** of those 436 and holds only `host`/`processor` roles on the other **157** — so "LINZ" is right for 279 surveys and **wrong for 157**, and only the survey's own `collection.json` says which. A collection declaring no licensor is a compliance finding, not something to fill in with the host's name; none was observed. Ship a NOTICE file enumerating every licensor actually used. |
| `ch_swisstopo` | `Federal Office of Topography swisstopo` (or `©swisstopo`). Source reference is mandatory for representations, publications **and** dissemination. Some SWISSIMAGE vintages carry Planet-derived material requiring the distinct wording `Includes material © (2016-2018) Planet. All rights reserved` (`ev_swisstopo_planet_01`). |
| `de_niedersachsen` | `LGLN ([year]) Creative Commons Namensnennung – 4.0 International (CC BY 4.0)`, where `[year]` is the year of data access. A bare "LGLN" does **not** satisfy the instrument. |
| `si_dof` | `© Geodetska uprava Republike Slovenije`. |
| `es_pnoa` | Crops are an *obra derivada*, so clause 4 applies: `Obra derivada de PNOA [date-range] CC-BY 4.0 scne.es`. A bare "PNOA CC-BY 4.0 scne.es" without `Obra derivada de` and without the date range does not satisfy it. Clause 5 additionally requires the **same string repeated** in the derived dataset's abstract, lineage and access-constraints metadata. |
| `nl_pdok` | `Beeldmateriaal.nl / CC BY 4.0` — attribution is **mandatory** (`Naamsvermelding verplicht`). PDOK is the platform, not the licensor, and the data is **not** public domain. |
| `it_fvg` | `Regione Autonoma Friuli Venezia Giulia - IRDAT FVG, IODL 2.0 (https://www.dati.gov.it/content/italian-open-data-license-v20)` — both the source **and** the Licenziante, with a link to the licence. IODL 2.0 §2 forbids reuse suggesting official character, so the dataset card must additionally state that **the Region does not endorse the derived work**. |
| `esa_worldcover` (stratification only, no pixels) | `© ESA WorldCover project [year] / Contains modified Copernicus Sentinel data ([year]) processed by ESA WorldCover consortium`. |

## 9. Products not release-ready, and why

Read straight out of `gate.release_ready`:

| Product | Refusal |
|---|---|
| `us_naip/naip_visualization` | `route s3_cog: verification is pending and can never be probed` (requester-pays, 403 anonymously) |
| `us_naip/naip_analytic` | `route s3_cog: verification is pending and can never be probed` (requester-pays) |
| `us_naip/naip_source` | `route s3_geotiff: verification is pending and can never be probed` (requester-pays) |
| `at_basemap/bmaporthofoto30cm` | `route wmts_z19: verification is pending and can never be probed` — z19 fidelity measured `unusable` (worst AOI alpine_innsbruck 23.91 dB against z17); watermark verified present at z17–z18 and absent at z19–z20; `route_quality` stays null |

`si_dof/dof050`'s third route `jgp_bulk` is likewise pending (`auth: token`);
the product is release-ready through its two credential-free routes instead.
No block depends on any of these.

## 10. Measured limitations carried forward, not resolved

| Source | Limitation | Where it is recorded |
|---|---|---|
| `us_naip/naip_pc` | Jun–Aug is 61% of items and Dec–Feb is 2.3%; the block can offer leaf-on vs late-season, not four seasons | probe check `season_skew_note` |
| `ch_swisstopo/swissimage_dop10` | year-start date sentinel; overview fidelity `unusable` at one of three AOIs so all reads are native 0.1 m | registry `acquisition.precision: year`, `overview_fidelity: unusable`; probe checks `acquisition_precision_note`, `overview_fidelity` |
| `nz_linz/nz_imagery` | per-tile dates are the whole flying season; overviews are lossy WEBP so reads must be full-resolution; band 4 is **alpha, not NIR**, and `CogRaster._BAND_NAMES` would label it `"N"` | registry `acquisition.precision: range`, `overview_fidelity: lossy`; probe checks `acquisition_precision_note`, `overview_fidelity`, `alpha_band_note` |
| `si_dof/dof050` `jv_download_dof` | no byte ranges and no overviews: ~16.8 MB per km² regardless of crop size, so the fetch stage must cut every crop from a sheet it already holds | probe checks `whole_file_note`, `no_overviews_note` |
| `de_niedersachsen/dop20` | JPEG-compressed at source; overview reads are `lossy`, not `safe` | registry `compression: {codec: jpeg, lossy: true}`; probe check `overview_fidelity` |
| `es_pnoa/pnoa_ma` | mixed-resolution rendered mosaic (0.15 / 0.25 / 0.50 m measured), so `delivered_gsd_m` is pinned to 0.5 m and the 0.15 m zones are downsampled; month precision only; the layer substitutes Sentinel-2 below ~1:70,000 and Melilla is Pléiades Neo | registry `native_gsd_m: [0.15, 0.5]`, `acquisition.precision: month`; probe checks `mixed_resolution_note`, `no_upsample`, `satellite_fallback_note` |
| `nl_pdok/ortho25` | the RD tile ladder has no 0.25 m level (13 is 0.42 m, 14 is 0.21 m), so the route delivers 0.42 m from a 0.25 m source rather than upsampling; year precision, so every crop is season `unknown` | registry `delivered_gsd_m: 0.42`, `acquisition.precision: year`; probe checks `no_upsample_level_note`, `vintage_pinning_note` |
| `it_fvg/trueorto_1720` | no per-block date index exists (the workspace's WFS declares zero feature types), so every crop is season `unknown`; EPSG:3045 is northing-first and returns a blank white 4-band raster with HTTP 200, so the route pins EPSG:32633; licence binding is catalogue-level, not in-band | registry `acquisition.precision: range` and source `notes`; probe check `acquisition_precision_note` |

Throughput figures in the probe records are **single-window** measurements
(`km2_per_hour` from one probe window's ground area) and are not bulk ingest
rates — the one exception is `si_dof`'s `jv_download_dof`, where a whole
6.75 km² sheet is the atomic unit and 2,452 km²/h *is* the real rate.

Registry-level driver parameters (collection, asset key, layer, tile matrix,
URL template) are still hardcoded in each probe harness. `nl_pdok` in
particular is reachable *only* through its harness until Wave B moves `matrix`,
`tms` and `template` into the registry — `raster_for_route` builds its
`WmtsTileRaster` with `template=""`, which fails loudly rather than silently
ingesting Web-Mercator pixels. `at_basemap` has the same gap today.

## 11. Discrepancies found against earlier documents

Recorded rather than silently corrected:

1. **Capacity figures.** The Wave A plan's Task 13 template gives
   `si_neighbours` 12,370 (IT FVG 2,370). Design §7.3 was corrected on
   2026-07-30 for the 2 km-separation / cell-cap interaction: the effective cell
   cap for `si_neighbours` is 25, not 30, giving IT FVG 1,975 and a block total
   of **11,975**. This report uses the corrected §7.3 figures.
2. **Corpus requirement.** The plan template says "262,144 km² of unique
   ground". Design §7.1 says 50,000 crops = **52,429 km²**. This report uses
   §7.1.
3. **NAIP summer share.** Design §7.4 states 64% Jun–Aug; the live probe of 525
   items on 2026-07-30 measured **61%**. This report uses the measurement.
4. **swisstopo overview fidelity.** The plan's limitations table describes only
   the date sentinel for swisstopo. The measured `unusable` overview verdict
   (29.07 dB) is an additional, independent limitation and is reported in §6.

## 12. What Wave A does not do

No crops are cut. Wave A extends the registry and the drivers only; every corpus
decision remains behind `gate.release_ready`, which is called at pool
construction and again at packaging (Phase 1 design §5). Coverage is not
capacity, and capacity is an upper bound on *selected* crops, not a promise
about pool survival after QC and dedup.
