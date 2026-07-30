# Aerial Source Registry — Phase 0 Design

Date: 2026-07-29
Status: design approved in principle; not yet implemented
Scope: source discovery, licensing and fetchability for the SD3.5L Aerial Adaptation
Dataset (`Sd35l_aerial_dataset_v1.1.md`). Phase 0 ships **no image crops**.
Location: `data/aerial/` in this repository.

---

## 1. Purpose and non-goals

Phase 0 answers one question with evidence: **which imagery sources can we actually
use, for which purposes, at what cost, and how do we know?**

It delivers:

1. A hand-authored, machine-validated **source registry**.
2. A **licence evidence store** with archived snapshots.
3. A **probe harness** that verifies pixel semantics, metadata, fidelity and
   reproducibility — not merely that an endpoint responds.
4. A **feasibility report**: is 250,000 crops reachable, from which products, under
   which rights, in how many transfer-hours.

Non-goals for Phase 0: bulk fetching, crop generation, captions, the 0.25 m PiD
corpus, scene classification, dedup at scale.

### 1.1 Corrections to the parent spec

Two decisions in this design deviate from `Sd35l_aerial_dataset_v1.1.md` and require a
**V1.2 bump with a changelog entry** before implementation:

- **§4 "Archive all native-resolution source imagery" is withdrawn.** V1 keeps only the
  1 m corpus (~450 GB lossless). Native pixels are not archived. A per-crop re-fetch
  record is stored instead (§7.3), so a future 0.25 m cut is cheaper than a full
  re-ingest but is not free.
- **§3's "morphological neighbours" block cannot be composed as written.** Croatia and
  Hungary are excluded on licence grounds (§5.5). The block is re-composed from
  Slovenia, Austria, Switzerland and NE Italy. See §5.6.

**Status: reconciled.** Both changes are now carried in `Sd35l_aerial_dataset_v1.3.md`,
alongside two further changes this design implies — the native/delivered GSD distinction
(§5.1) and the route-and-level restatement of the §9 watermark rule (§5.7). The two
specifications no longer conflict.

---

## 2. Sizing

250,000 non-overlapping 1024²@1 m crops = **262,144 km²** of unique ground.

| Item | Value |
|---|---|
| 1 m corpus, lossless | ~450 GB |
| Native pixels fetched to produce it | ~3–12 TB depending on source GSD |
| Bandwidth saving if overview reads are fidelity-safe | 4–16× on qualifying routes only |

The overview saving is **per-route and measured**, never assumed (§8.2). At least one
verified source (LINZ) has lossy overviews and does not qualify.

---

## 3. Repository layout

```
data/aerial/
  sources/
    registry.yaml                 # hand-authored, git-tracked, never machine-written
    registry_schema.py            # pydantic models + validators
    licences/
      <licence_id>@<date>.txt     # archived licence text
      <licence_id>@<date>.json    # url, retrieved_on, sha256
    evidence/
      <evidence_id>.json          # url, quote, retrieved_on, sha256, archived_path
      <evidence_id>.html          # archived snapshot
    probes/
      <source>/<product>/<route>/<run_id>.json   # machine-written
      <source>/<product>/<route>/<run_id>.png    # evidence crop
  drivers/
    discovery/  transport/  raster/
  grid/
    resample.py                   # the only resampling code
  probe.py
  plan.py
```

The registry is **never** mutated by a machine. Probe output lives entirely under
`probes/`. The join between them is by `(source, product, route)` path convention.

---

## 4. Validation levels

The earlier draft both required a probe for every route and permitted unverified routes.
That contradiction is resolved by three independent levels.

| Level | Subject | Meaning | Enforced by |
|---|---|---|---|
| `schema_valid` | registry file | Parses; enums valid; all refs resolve; every declared driver has an implementation or an explicit `not_implemented` marker; every licence ref has an archived snapshot | pytest, every commit |
| `route_probed` | one access route | A probe record exists on disk and all gating checks passed (§8.3) | probe harness |
| `release_ready` | one product | ≥1 route is `route_probed`, **and** the legal gate passes for every intended use (§6.4), **and** acquisition-date availability meets §9 | `plan.py` |

A route with `verification: pending` is `schema_valid` and therefore legal to record in
the registry. It can never be `route_probed`, so its product can never be
`release_ready`, so `plan.py` cannot draw from it. Unverified sources are visible without
being usable.

---

## 5. Source model

### 5.1 Structure

`source → products → access_routes`. A source is an organisation or programme; a product
is a specific imagery dataset with its own GSD, bands and compression; an access route is
one way to obtain that product.

Product-level required fields:

| Field | Notes |
|---|---|
| `geometry` | `ortho` \| `true_ortho` \| `rendered_mosaic` \| `frame` |
| `native_gsd_m` | `{min, max}` — true GSD of the source imagery. A range, because real products vary by terrain. **Admission to the 0.25–1.0 m rule binds on this.** |
| `bands`, `bit_depth` | declared, and verified by probe |
| `compression` | `{codec, quality, lossy}` — at source, not in transit |
| `licence` | ref of the form `<licence_id>@<snapshot_date>` |
| `training_suitability` | `{rating, reasons[]}` — `preferred` \| `good` \| `fallback` \| `unsuitable` |
| `acquisition` | see §9 |

Route-level required field:

| Field | Notes |
|---|---|
| `delivered_gsd_m` | the grid this route actually delivers on. May be **finer** than `native_gsd_m` (tile pyramid oversampling) or coarser. Recorded per crop; never used for admission. A route delivering an upsampled intermediate is permitted only when `native_gsd_m` is still finer than 1.0 m, so the 1 m output remains a genuine downsample of real information. |

### 5.2 Composable drivers

Three independent axes. STAC is discovery; it is not a transport or a decoder.

| Axis | Drivers |
|---|---|
| discovery | `stac`, `tile_index`, `s3_prefix_listing`, `static_manifest`, `http_catalogue`, `ogc_wms_caps`, `ogc_wmts_caps` |
| transport | `https`, `s3` — with `auth: none \| requester_pays \| sigv4 \| token` |
| raster | `cog`, `geotiff`, `mrf`, `jpeg2000`, `ecw`, `wms_getmap`, `wmts_tile` |

This removes the `http_bulk` orphan of the earlier draft: bulk download is
`static_manifest` + `https` + `geotiff`. No delivery kind exists without a driver behind
it, and `schema_valid` enforces that.

### 5.3 Verified sources

Every row below was checked against provider documentation on 2026-07-29; each has an
evidence record.

| Source / product | GSD | Licence instrument | Route | Notes |
|---|---|---|---|---|
| NAIP `naip-visualization` | 0.6 m | US Public Domain **with attribution** | `s3_prefix_listing`/`stac` + `s3(requester_pays)` + `cog` | us-west-2, 3-band RGB |
| NAIP `naip-analytic` | 0.6 m | same | `s3(requester_pays)` + `mrf`/`cog` | 4-band RGB+NIR |
| NAIP `naip-source` | 0.6 m | same | `s3(requester_pays)` + `geotiff` | 4-band, uncompressed |
| LINZ `nz-imagery` | 0.05–0.5 m | CC-BY-4.0 | `stac` + `s3(none)` + `cog` | ap-southeast-2, no-sign-request; **lossy WEBP overviews** |
| swisstopo SWISSIMAGE 10cm | 0.10 / 0.25 m | custom swisstopo OGD | `stac` + `https` + `cog` | JPEG95 at source; some vintages carry Planet attribution |
| ES PNOA (6 products) | 0.10–0.50 m | Orden FOM/2807/2015 | `http_catalogue` + `https` + `cog` | MTN25 and MTN50-8×8 sheet cuts |
| SI DOF `DOF050` | 0.5 m | CC-BY-4.0 | `ogc_wms_caps` + `https` + `wms_getmap` | D96/TM (EPSG:3794); WMS route already proven in `data/slovenia/build_pair.py`. Individual JGP downloads confirmed for this product; larger areas via NNP (requires SI-PASS + certificate) |
| NL PDOK luchtfoto RGB | 0.08 winter / 0.25 summer | CC-BY-4.0 | `ogc_wmts_caps` + `https` + `wmts_tile` | PDOK offers **no bulk download**; bulk only via opendata.beeldmateriaal.nl |
| DE Hessen DOP20 | 0.2 m | `dl-de/zero-2.0` | `http_catalogue` + `https` + `geotiff` | |
| DE Bayern DOP20 | 0.2 m | CC-BY-4.0 | `http_catalogue` + `https` + `geotiff` | true-ortho since 2018 |
| AT basemap.at `bmaporthofoto30cm` | 0.29 / 0.15 m native | CC-BY-4.0 (OGD Austria) | `ogc_wmts_caps` + `https` + `wmts_tile`, **level 19 candidate** | Licence and watermark status verified. EPSG:3857 rendered cache; watermark z17–z18, clean z19–z20 (§5.7). **Fidelity unmeasured — candidate route, not yet usable** |
| ESA WorldCover (stratification) | 10 m | CC-BY-4.0 | `s3_prefix_listing` + `s3(none)` + `cog` | v100 (2020), v200 (2021); separate `stratification_sources` block |

### 5.4 Pending — recorded, not usable

Claims below are **unverified**. They are registry entries with
`verification: pending` and are excluded from planning until probed and licence-checked.

| Candidate | What is unverified |
|---|---|
| SI DOF `DOF025` (0.25 m) | Product exists and is documented; **its own JGP availability, area limits and format are not confirmed**. Do not assume it follows `DOF050`. |
| SI DOF `DOF050IR` (NIR) | Documented product. Out of V1 scope (parent §13 excludes NIR) and separately blocked — see `dof050ir-nir-source-blocker`. Recorded, not planned. |
| SI DOF non-interactive access | Whether JGP or NNP exposes **any** scriptable endpoint. Confirmed: JGP serves individual `DOF050` downloads without registration; NNP handles larger orders but requires SI-PASS and a digital certificate. **Whether either can be automated is unverified.** |
| SI DOF `jgp_bulk` route | **Hypothetical.** Encoded with `verification: pending` and cannot reach `route_probed`. The verified WMS route is the only usable SI route today. |
| FR IGN BD ORTHO | Licence is Etalab 2.0, but geoservices.ign.fr closed 2026-03-26; the cartes.gouv.fr replacement endpoint and its download API are unverified |
| DE NRW DOP | Licence instrument believed dl-de/zero; not confirmed against NRW documentation |
| IT FVG / Veneto | WMS endpoints exist; licence entirely unverified |
| DK SDFI, FI NLS, EE Maa-amet, LU, Catalonia ICGC | Nothing verified |
| AU QLD / NSW / VIC | Fragmented per-state; QLD believed CC-BY-4.0 only for imagery >3 years old; unconfirmed |

### 5.5 Excluded

| Source | Reason |
|---|---|
| DE BKG DOP20 nationwide | Not open data. Third parties license via ZSGT under AdV fee schedules; royalty-free only for federal/state agencies |
| HR DGU DOF5 | Cost-recovery purchase |
| HU Lechner | Imagery under 10 years old restricted to 12.5 m downloads |

### 5.6 Re-composed neighbour block

With Croatia and Hungary excluded, the parent spec's 20% block (52,400 km²) is drawn
from Slovenia (~20k km²), Austria (~84k), Switzerland (~41k) and NE Italy (~26k, pending
licence verification) — about 171k km² of candidate area, so roughly 30% sampling
density. Alpine, Pannonian-fringe and N-Adriatic/Karst morphologies all remain
reachable; the named countries change, the morphological target does not.

### 5.7 Austria — probe result, 2026-07-29

Austria was provisionally excluded on a watermark claim taken from provider prose. That
claim was tested against real pixels and is **wrong as stated**; Austria is admissible.

Probed: `bmaporthofoto30cm`, WMTS `google3857` (levels 0–20), JPEG, over Vienna centre
(48.2082, 16.3738) and rural Burgenland (47.84, 16.53), 4×4 tile mosaics per level.

| Level | Ground res @ lat 48.2 | Watermark | Median tile bytes |
|---|---|---|---|
| z17 | 0.796 m/px | **present** — "2024" repeated | 18,904 |
| z18 | 0.398 m/px | **present** — "2024" repeated | 15,625 |
| z19 | 0.199 m/px | **absent** | 14,301 |
| z20 | 0.0995 m/px | **absent** | 10,156 |

Rural Burgenland at z19 is also watermark-free, so the property is not urban-only.
Alpine coverage at z19 confirmed present (Grossglockner, Innsbruck).

**Consequence for route selection.** The level whose ground resolution naturally suits a
1 m output is z17 (0.796 m) — and z17 is watermarked. The usable candidate route is
therefore **z19**, area-downsampled ~5.07× to 1.0 m.

Whether z19→1 m is also *better* than z17→1 m would have been is **an open measurement,
not an established fact**. More samples per output pixel is a plausible mechanism, but
z19 is itself oversampled from 0.29 m native and carries an extra JPEG generation, which
cuts the other way. The comparison must be measured against a non-rendered reference
before any fidelity claim is made. Until then z19 is a *candidate* route, not a preferred
one, and its `route_quality` is unset.

Cost: ~441 tiles per 1024²@1 m crop, ≈6.2 MB per crop. For a plausible ~25,000 km²
Austrian contribution that is ≈143 GB of transfer — acceptable.

Note `native_gsd_m` is 0.29 m (0.15 m in detail areas) while z19 delivers 0.199 m/px, so
the route delivers an **oversampled** intermediate. Permitted, because native GSD remains
finer than 1.0 m and the final product is still a genuine downsample (§5.1).

Two caveats recorded against the route:

- The provider page states an update cycle of "annual, last update 15.09.2021", but the
  probed imagery is watermarked 2024. **Provider prose is unreliable; the probe is
  authoritative.** Acquisition date must come from §9 machinery, not this page.
- The offline product (`ESRI Compact Cache`, `MBTiles`) is the **same rendered pyramid**,
  not original imagery. It offers no fidelity advantage over the online route — only
  different packaging. It is recorded as an alternative transport, not a better source.

### 5.8 Environment findings from probing

Two facts about this environment, discovered while probing, that the harness must handle:

- **Python's SSL trust store differs from curl's here.** `urllib` failed every request
  with `CERTIFICATE_VERIFY_FAILED` while `curl` succeeded against the same hosts. The
  harness must configure an explicit CA bundle (`certifi` / `REQUESTS_CA_BUNDLE`) rather
  than rely on defaults.
- **Backend rotation is not uniformly reachable.** `maps.wien.gv.at` succeeded;
  `maps2.wien.gv.at` returned `503` *from the proxy*. Routes advertising multiple backend
  hosts must pin one and treat sibling-host failures as an environment property, not a
  source failure.

Neither affects the `s2-proxy-cog-blocker` question, which concerns multi-MB range
requests and remains untested. Small-object HTTPS through the proxy works.

---

## 6. Rights model

### 6.1 Four decision states

`allow` · `conditional` · `deny` · `unknown`

**`unknown` is the default.** Absence of evidence is not permission.

### 6.2 Seven rights, evidenced individually

Every right carries its own evidence, because a single licence document rarely speaks to
all of them:

```yaml
rights:
  train_research:             {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: 2026-07-29}
  train_commercial:           {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: 2026-07-29}
  redistribute_pixels_source: {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: 2026-07-29}
  redistribute_pixels_crops:  {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: 2026-07-29}
  redistribute_examples:      {decision: allow, evidence: [ev_naip_pd_01], reviewed_on: 2026-07-29}
  redistribute_model_outputs: {decision: unknown, derivation: reviewed_conclusion}
  redistribute_weights:       {decision: unknown, derivation: reviewed_conclusion}
```

An evidence ref resolves to `sources/evidence/<id>.json` carrying `url`, verbatim
`quote`, `retrieved_on`, `sha256` and the archived snapshot path.

### 6.3 Weights and outputs are never inferred

`redistribute_model_outputs` and `redistribute_weights` **must not** be derived from
imagery redistribution rights. Whether trained weights constitute a derivative work of
the training imagery is legally unsettled and varies by jurisdiction and by licence.

Schema rule enforced by `registry_schema.py`: for these two rights, a decision other than
`unknown` requires `derivation: reviewed_conclusion` **and** a non-empty `reviewed_by`
**and** at least one evidence ref recording the basis of the conclusion. Otherwise
validation fails. The registry may not quietly promote itself to permission.

### 6.4 The legal gate

For a product to be `release_ready` for a given use, that use's right must be either
`allow`, or `conditional` with a recorded `condition_satisfied: true` and the satisfying
evidence. `deny` and `unknown` both block. `unknown` blocking is the point: it converts
unresearched licences into visible work rather than silent risk.

The planner reports **allow-only reachable corpus size** — the km² available using only
products whose relevant rights are unconditionally `allow` — alongside the total
including satisfied `conditional` products, so the cost of relying on conditional sources
is always explicit.

### 6.5 Licence identity

Refs are `<licence_id>@<snapshot_date>`, backed by archived text and its sha256. When
terms change, validation surfaces a diff rather than a surprise. Licence instruments are
recorded verbatim and never upgraded:

- NAIP is **"Public Domain with Attribution"**, `spdx: null`. It is **not** CC0.
- PNOA is Orden FOM/2807/2015, recorded as-is with a separate
  `cc_compatible_claim` field carrying its own evidence. It is not literally CC-BY-4.0.
- swisstopo is a custom OGD instrument, not a Creative Commons licence.

---

## 7. Read path

### 7.1 Native read, separated from resampling

```python
@dataclass(frozen=True)
class NativeRead:
    pixels: np.ndarray      # native CRS, native grid — no resampling applied
    valid: np.ndarray       # bool: nodata, tile edge, off-footprint
    radiometry: Radiometry  # dtype, bit_depth, nodata, colour_interp, colour_space/ICC,
                            # per-band scale+offset, source codec
    provenance: Provenance

class NativeReader(Protocol):
    def read_native(self, tile: SourceTile, window: Window) -> NativeRead: ...
```

### 7.2 One resampling module

```python
# data/aerial/grid/resample.py
def to_target_grid(reads: list[NativeRead], target: GridSpec) -> TargetRead: ...
```

All reprojection and area-antialiased resampling happens here, once, testable without a
network. `valid` propagates through the same kernel, making partial coverage and source
borders measurable rather than eyeballed.

### 7.3 Content identity — four distinct hashes

The earlier draft claimed a decoded-pixel hash "survives re-encoding". **That is wrong**
and is corrected here: if a provider re-encodes lossily, decoded pixels change and every
pixel-derived hash changes.

| Identifier | Computed over | Invariant to | Breaks on | Used for |
|---|---|---|---|---|
| `source_file_sha256` | raw fetched file bytes | nothing | any re-upload, re-encode, or multipart change | exact file identity |
| `native_window_hash` | decoded native window, canonicalised (declared dtype, band order, nodata→sentinel, C-order) | container/metadata changes that leave pixels identical | **any lossy re-encode by the provider** | detecting provider re-processing |
| `canonical_crop_hash` | our final 1 m crop in fixed CRS, grid, dtype, band order | upstream container changes | any upstream pixel change | our own pipeline reproducibility |
| `geo_identity` | `(crs, bbox snapped to fixed precision, acquisition window)` | all pixel and encoding changes | nothing pixel-related | cross-provider dedup, split-leak prevention (parent §10) |

`geo_identity` is the one that matters for §10 split hygiene: the same ground on the same
date from two different providers has different pixels and therefore different hashes at
every other level, but is the same location and must not straddle a train/test boundary.

Near-duplicate detection under re-encoding requires perceptual hashing or embeddings —
explicitly **not** any of the four above. That belongs to the dedup work, not Phase 0.

`etag` and `last_modified` are recorded as **weak hints only** and are never used alone
for dedup or re-fetch validation.

### 7.4 Re-fetch record

Per crop: `source_id`, `product_id`, `route_id`, `tile_id`, native pixel window, overview
level used, transform, `source_file_sha256`, `licence_ref`, `route_rendered`. This is the
hedge that makes a future 0.25 m cut cheaper than re-ingesting from scratch.

---

## 8. Probes

### 8.1 Scope

One probe run per `(product, route)`. Each check emits pass / fail / skip with evidence.

| Check | Proves |
|---|---|
| `reachability` | endpoint resolves; auth path works |
| `discovery` | search returns ≥1 item for a known AOI with required fields |
| `native_read` | decodes; shape/dtype/bands/nodata match declared values |
| `pixel_semantics` | band order really is RGB — not BGR, CIR or palette; declared bit depth is real |
| `georeferencing` | CRS/transform round-trip; corners land in the requested AOI within tolerance |
| `radiometry` | no constant or empty bands; saturation fraction; histogram sanity |
| `overview_fidelity` | overview read vs full-res-then-area-average → PSNR/SSIM → `safe` \| `lossy` \| `unusable` |
| `resample_equivalence` | final 1 m crop via overview path vs full path |
| `reproducibility` | see §8.4 |
| `metadata_completeness` | acquisition date retrievable at the level §9 requires |
| `throughput` | bytes and wall time → km²/hour, feeds feasibility |
| `watermark_by_level` | for pyramid routes: sample **every** candidate level, in **both** urban and rural AOIs, and record watermark presence per level. Watermarks are a route-and-level property (§5.7), so a source is rejected only if the level actually used fails |
| `qc_smoke` | remaining parent §9 rejection checks on the probe crop — borders, seams, haze |

### 8.2 Overview fidelity gates the bandwidth optimisation

Reading a coarser overview instead of full resolution saves 4–16× bandwidth, but only if
overviews were built with an averaging kernel and lossless or near-lossless encoding.
LINZ COGs use lossless WEBP for the main image and **lossy WEBP for overviews**
(evidence: `ev_linz_webp_01`), so LINZ does not qualify. The optimisation is therefore
enabled per route from measured PSNR/SSIM, never globally.

### 8.3 Gating checks

A route reaches `route_probed` only when `reachability`, `discovery`, `native_read`,
`pixel_semantics` and `georeferencing` all pass, **and** `metadata_completeness` passes or
the source has an external date table. For SI DOF that external table is the verified
TTN5 sheet-name → EPSG:3794 decode already established in this repository.

### 8.4 Reproducibility without waiting

The earlier draft proposed a +24 h re-fetch. Replaced: each probe run compares its hashes
against the **previous scheduled probe run** for the same `(product, route)`, reporting
`changed_since: <run_id>` and which hash level changed. This detects rolling mosaics and
non-deterministic servers without any wall-clock wait, and improves with run history.
A first run records `changed_since: null`.

### 8.5 Route ranking is measured, not protocol-based

The earlier rule "WMS/WMTS is fallback-only" is withdrawn. Protocol does not determine
quality. `rendered` is retained as **metadata** — recorded per route and per crop so
rendered-source crops can be ablated later — but it does not by itself demote a route.

Ranking is a composite `route_quality` computed from measured and declared values:

| Term | Source |
|---|---|
| pixel fidelity | measured `overview_fidelity` + `resample_equivalence` |
| compression penalty | product `compression` (codec, lossy, quality) |
| reprojection penalty | count of resampling steps between source grid and target grid |
| reproducibility | measured, per §8.4 |
| metadata completeness | measured, per §9 |

A well-behaved WMTS route in the target CRS can outrank a poor bulk route, and will.

---

## 9. Acquisition dates

Product-level vintage ranges are insufficient: the parent spec's §6 requires a per-crop
acquisition date and §8 enforces seasonal quotas within geographic blocks.

```yaml
acquisition:
  level: asset            # asset | tile | product
  start: 2023-04-12
  end: 2023-04-12
  precision: day          # day | month | season | year | range
  footprint: <geometry ref>   # where this date applies
  seam_source: <ref>          # flight-line or mosaic seam metadata, where available
  provenance: stac_datetime | sidecar | external_table | ttn5_formula
```

Rules:

- Asset- or tile-level dates are required wherever the provider exposes them.
- `level: product` with `precision: range` is a **fallback** and is flagged.
- Season quotas (parent §8) **may not** be computed from `precision: range` alone.
- Where a product is a mosaic of multiple flights, `seam_source` records the seam or
  flight-line metadata if the provider publishes it; absence is recorded explicitly
  rather than silently assumed uniform.

---

## 10. Evidence store

Every non-obvious technical or legal claim resolves to an evidence record with `url`,
verbatim `quote`, `retrieved_on`, `sha256` and an archived snapshot. Required at minimum:

| Evidence | Claim |
|---|---|
| `ev_linz_webp_01` | LINZ COGs: lossless WEBP main image, lossy WEBP overviews |
| `ev_ign_migration_01` | geoservices.ign.fr closed 2026-03-26; cartes.gouv.fr is the replacement |
| `ev_naip_pd_01` | NAIP licence is "Public Domain with Attribution", not CC0 |
| `ev_naip_rp_01` | all three NAIP buckets are requester-pays, us-west-2 |
| `ev_bkg_closed_01` | BKG DOP20 licensed to third parties via ZSGT/AdV fee schedules |
| `ev_basemap_wm_01` | basemap.at `bmaporthofoto30cm` watermark present z17–z18, absent z19–z20 — **probe evidence** (stitched mosaics, urban + rural), supersedes provider prose |
| `ev_basemap_offline_01` | basemap.at offline product is ESRI Compact Cache / MBTiles — same rendered pyramid, not original imagery |
| `ev_si_jgp_01` | JGP serves individual DOF050 downloads without registration; NNP requires SI-PASS + digital certificate |
| `ev_swisstopo_planet_01` | swisstopo attribution exception for Planet-derived material |
| `ev_pdok_nobulk_01` | PDOK serves web services only; bulk via opendata.beeldmateriaal.nl |
| `ev_si_ccby_01` | SI orthophoto published CC-BY-4.0 per podatki.gov.si |

---

## 11. Phase 0 implementation scope

**Interfaces for all drivers; implementations only for the first approved source set.**
Unimplemented drivers are declared in the registry enum and raise a clear
`NotImplementedError`; `schema_valid` permits their declaration only when no
`release_ready` product depends on them.

First approved source set: **NAIP** (bulk diversity, verified, trivially automatable) and
**SI DOF** (target-domain anchor, connector already proven in this repo), plus **ESA
WorldCover** for stratification.

Drivers implemented in Phase 0:

| Axis | Implemented | Declared only |
|---|---|---|
| discovery | `stac`, `s3_prefix_listing`, `ogc_wms_caps` | `tile_index`, `static_manifest`, `http_catalogue`, `ogc_wmts_caps` |
| transport | `https`, `s3` (`none`, `requester_pays`) | `s3` (`sigv4`, `token`) |
| raster | `cog`, `wms_getmap` | `geotiff`, `mrf`, `jpeg2000`, `ecw`, `wmts_tile` |

Everything else — PNOA, swisstopo, PDOK, the German Länder, the pending long tail — is
registry configuration plus, at most, one new driver each, added when that source is
approved.

---

## 12. Deliverables and acceptance

| Deliverable | Acceptance |
|---|---|
| `registry.yaml` + schema | `schema_valid` passes in pytest; verified/pending/excluded clearly separated |
| Licence + evidence stores | Every licence ref and evidence ref resolves to an archived snapshot with matching sha256 |
| Probe harness | Produces a complete probe record for every route of the first approved source set |
| Feasibility report | States allow-only and total reachable km²; per-route km²/hour; whether 262,144 km² is reachable and from where |

The single most important early result is the probe against NAIP over S3 — this
environment has a recorded history of its proxy failing on multi-MB COG range requests
(`s2-proxy-cog-blocker`, ruled out as concurrency, GDAL tuning and availability on
2026-07-29). NAIP, PNOA, LINZ and swisstopo all deliver by exactly that mechanism. If it
fails here, it fails for most of the corpus, and Phase 0 exists to discover that before
terabytes move rather than after.

---

## 13. Open questions

No question below can block Phase 0: each is either closed, or deferred behind a default
that cannot reach `release_ready`.

### Closed

| # | Question | Resolution |
|---|---|---|
| 3 | Is the basemap.at watermark in the raster or a separate overlay? | **Closed.** In the raster, at levels z17–z18 only; z19–z20 are clean in both urban and rural samples (§5.7). Austria is admissible via the z19 route. Original claim that it spanned z17–z20 was provider prose and is wrong. |
| 5 | Does the parent spec conflict with this design? | **Closed.** Reconciled in `Sd35l_aerial_dataset_v1.3.md` — native archive withdrawn, neighbour block re-composed, route provenance required, watermark rule restated as route-and-level. |

### Deferred, with a safe default

| # | Question | Default until answered |
|---|---|---|
| 1 | Can SI DOF `DOF050` be fetched non-interactively via JGP, and does `DOF025` behave the same? | `jgp_bulk` stays `verification: pending` and cannot be selected. The **verified WMS route** is the only usable SI route. `DOF025` and `DOF050IR` are recorded but not planned. Corpus impact: none — SI is reachable today at 0.5 m, which is within the 0.25–1.0 m admission band. |
| 2 | What replaces geoservices.ign.fr for programmatic BD ORTHO download? | France stays `verification: pending` and contributes **zero** km² to the plan. Impact: the "rest of Europe" 30% block loses its single largest candidate (~552k km²), but ES PNOA (~506k), DE Hessen/Bayern and NL PDOK cover the 78,600 km² needed without it. Not load-bearing. |
| 4 | Are weights/output rights resolved per-source or by one project-wide policy? | Both stay `unknown` for every source, which **blocks those two uses only** (§6.3–6.4). Training and internal use are unaffected. No corpus decision depends on this until release, so it is deferred to a licence review rather than guessed now. |
| 6 | Does the proxy handle multi-MB COG range requests? (`s2-proxy-cog-blocker`) | **Untested — small-object HTTPS works, ranges do not imply.** No source is assumed COG-fetchable. The first Phase 0 probe is NAIP over S3 precisely to settle this. If it fails, NAIP, PNOA, LINZ and swisstopo all need a fallback transport, and the feasibility report must say so before any bulk fetching starts. |

Question 6 is the only one whose answer could materially reshape the plan, which is why
it is the first probe run rather than a background concern.
