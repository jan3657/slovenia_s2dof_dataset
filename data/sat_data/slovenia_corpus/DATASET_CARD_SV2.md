# DATASET CARD — S_struct v2 sidecars (`pairs/<cell>.sv2.npz`)

**Status: `S_core_v2.1` — G2 APPROVED (USER, 2026-07-06). v2.1 (builder module hash
`5d7164c969212f5d`) is the FROZEN conditioning reference for collapse-v2, the G1 swap probe, and
the G3 warm-start arm. The koper_01 wetland exception stands as documented. No further map work:
any change to S requires a new plan and sign-off.** Decisions 1–12: user-approved (7 explicitly
as an estimator fix, pass bar unchanged); addendum decisions 13–18: user-approved with the notes
recorded below.

> **The one-line rule: v1 (`S_oracle_core` inside `pairs/<cell>.npz`) remains the frozen
> reference — sidecars are additive, never touch the pair npz, and are deletable without trace.**

> **Freeze contract (from this sign-off forward):** `meta_v2.version == "S_core_v2.1"` is a
> LOAD-TIME CONTRACT for all consumers. Any future sidecar change writes NEW paths under a bumped
> version; **overwriting `pairs/<cell>.sv2.npz` is prohibited** (the in-place v2.0→v2.1 overwrite
> was approved for that transition only — v2.0 was defective and consumer-free, so no skew was
> possible). The builder tree is version-controlled (git tag `sv2.1`).

This card is append-only and separate from `DATASET_CARD.md` (which is not modified). It
documents the v2 structure-conditioning raster set built as "Layer A" of the downstream plan
`satellite_upscaling_new/docs/plans/s_struct_v2.md`.

## What v2 is

An improved structure-conditioning oracle fixing six diagnosed v1 defects:
(a) buildings merged into one mask with a thick merged-blob boundary → **per-instance
occupancy + 1-px walls**; (b) open sea absent (koper) → **osmdata sea polygons unioned into
water**; (c) vegetation = RGB ExG speckle with the landuse layer unused → **landuse ∪ ExG,
de-speckled**; (d) rail width a blur artifact → **3.5 m half-width buffered track centerlines**;
(e) service ways/parking aisles polluting the main road class → **own `road_service` channel**;
(f) `all_touched=True` fattening every area feature ~1 px → **`all_touched=False` for areas**
(True only for centerlines and walls).

## Sidecar format

One `pairs/<cell>.sv2.npz` per manifest cell (**903/903** as of v6.0), ~0.4–1 MB compressed, written
atomically (`data/slovenia/npz_io.py`). Keys:

| key | type | content |
|---|---|---|
| `S_oracle_core_v2` | uint8 `[12,512,512]` | channels below, 0–255 (=value×255), on `affine_from_bounds(*meta.bbox_core, 512, 512)` @2.5 m — the identical grid to v1 `osm_raster`/`S_oracle_core` |
| `channels` | str array `[12]` | channel names, in order |
| `meta_v2` | JSON str | builder sha256 (repo is not git-tracked), pbf mtime, gpkg layers, sea provenance, build timestamp, per-cell params & stats |

## Channel semantics

| # | name | definition |
|---|---|---|
| 0 | `building_occupancy` | per-instance footprint interiors, each polygon shrunk `buffer(-1.25 m)`; shrunk area < 4 px → burned un-shrunk (small houses never vanish) |
| 1 | `building_wall` | 1-px binary per-polygon boundary linework (exterior + interior rings, `all_touched=True`, no softening); shared walls between adjacent instances included |
| 2 | `building_boundary` | gaussian σ=1 of ch 1, peak-normalized (thin per-polygon aux target — NOT the v1 merged-blob gradient) |
| 3 | `road_corridor` | class-half-width buffered highways EXCLUDING `highway=service`; v1 half-width table kept; OSM `width=*` → `max(table, width/2)`, else `lanes=*` → `max(table, lanes×1.75 m)`; cap 25 m |
| 4 | `road_service` | `highway=service` (incl. `service=parking_aisle` etc.), 3 m half-width (same override rule) |
| 5 | `road_centerline` | unbuffered lines, ALL classes incl. service (`all_touched=True`) |
| 6 | `rail` | `railway ∈ {rail, light_rail, narrow_gauge, tram, subway, funicular, monorail}` buffered 3.5 m half-width, no blur |
| 7 | `water` | (`natural=water` ∪ waterways buffered 2.5 m ∪ SEA polygons ∪ landuse ∈ {basin, reservoir, salt_pond} ∪ `data/osm/local_water_patches.geojson`) × free (v1 ownership semantics kept). NDWI is NOT a water source (gate-4 lessons stand) |
| 8 | `vegetation` | v2.1 recipe: `max(perennial_landuse, ExG_v1) × free × (1 − water)`; ExG zeroed where NDWI > 0.1 (suppressor only); then supra-threshold speckle removed by binary opening (disk 1). Perennial (may burn directly) = landuse ∈ {forest, meadow, grass, village_green, recreation_ground} ∪ natural ∈ {wood, scrub, grassland}. Annual/permanent-crop (NO direct burn; ExG alone decides state) = landuse ∈ {farmland, greenfield, vineyard, orchard} |
| 9 | `bare_or_other` | `clip(free − max(veg, water), 0, 1)` (as v1) |
| 10 | `ag_row_hint` | landuse ∈ {vineyard, orchard} (unused downstream for now; enables a later orientation arm) |
| 11 | `confidence` | v1 recipe (`pack_S.py:70-74`) with ownership extended to wall + `road_service` |

`free = 1 − clip(occupancy + wall + road_corridor + road_service, 0, 1)`.

## Sources & provenance

- **OSM**: same local Geofabrik PBF as v1 (`data/osm/slovenia-latest.osm.pbf`); v2 uses its own
  cache `data/osm/slovenia_osm_3794_v2.gpkg` (adds parsed `width`/`lanes`/`service` tags,
  `natural=wood/scrub/grassland` polygons, coastline). **ODbL share-alike carries over.**
- **Sea polygons**: osmdata.openstreetmap.de **water polygons (split, EPSG:3857, NON-simplified)**,
  downloaded 2026-07-06 via the institute proxy (926.8 MB zip, deleted after clipping), clipped to
  Slovenia bbox + 5 km, reprojected → `data/osm/sea_polygons_3794.gpkg` (+ `.provenance.json`).
  Derived from OSM coastline → ODbL. Coastline fallback was NOT needed. *(History: the v2.0 build
  used the simplified variant, 23.7 MB — replaced in v2.1 per the G2 HOLD because the low-zoom
  generalization clipped nearshore strips.)*
- **Local water patches**: `data/osm/local_water_patches.geojson` (WGS84, provenance in feature
  properties), unioned into channel 7. Seeded with the koper_02 wastewater-plant basin, digitized
  2026-07-06 from S2 NDWI (largest connected component; the basin is unmapped in OSM).
- Builder code: `data/structure/v2/` (osm_cache_v2, sea_polygons, build_sv2, gates_sv2,
  qc_sheets_sv2). v1 code paths untouched.

## G0 gate results (full corpus)

v2.1 run 2026-07-06 over all 730 cells then in the corpus (`python -m data.structure.v2.gates_sv2`).

> **Scope of these numbers.** The gate results below are the **730-cell v2.1 run** and are reported
> unchanged — they are the evidence the G2 approval rests on. The 173 v6 expansion sidecars were built
> later (2026-07-21) by the **same frozen builder** (`builder_sha256 = db759bbe708410ca`, identical to the
> approved v2.1 build) from the same OSM snapshot, so the contract and channel semantics carry over; but
> **the gates have not been re-run over all 903 cells.** Re-running `gates_sv2` is the outstanding item
> if you need corpus-wide gate figures for the expanded corpus. S_struct v2.1 itself remains **frozen**:
> sidecars are never overwritten and any change to S requires a new version and a new plan.

| gate | result | headline numbers |
|---|---|---|
| 1 alignment | **PASS** | median \|shift\| v2 = **0.0 px** vs v1 = 1.0 px (719 tiles with ≥50 wall px; bound ≤ 1.5 px met) |
| 2 instance fidelity | **PASS** | median \|rel err\| = **3.4%** (limit 10%; 715 tiles with ≥5 footprints; 89.9% of tiles within ±10%) |
| 3 width fidelity | **PASS** | per-class \|err\| ≤ **0.28 px** on all classes with ≥500 m of way (worst overall: trunk +0.87 px on a 49-px sample); limit ±1 px |
| 4 koper water | **FAIL on 1/4 (root-caused, not relaxed)** | koper_00 PASS (13.9% ≥ 0.9×NDWI 6.9%), **koper_02 PASS in v2.1** (4.1% ≥ 2.0%, via the local basin patch), koper_04 PASS. koper_01 remains FAILED: NDWI counts the Škocjanski zatok lagoon, mapped `natural=wetland` (35% of tile) — painting marsh as open water would mislabel the conditioning (root cause stands, user-acknowledged). Diags: `reports/sv2_qc/_diag_water_koper_0{1,2}.png` |
| 5 veg speckle | **PASS** | small-component count inside dilated built∪road: v1 = 263,485 → v2.1 = **0** (ratio 0.00; limit ≤ 0.20) |
| 6 class shares | report-only | val-split shares v1→v2.1: building 7.9→4.7% (+3.6% walls), road 12.9→7.6% corridor + 2.0% service, rail 1.6→0.8%, veg 48.4→**51.7%** (v2.0's 65.2% was the farmland auto-burn, removed by the annual/perennial split), bare 30.7→28.4%, water 2.9→2.9% |
| 7 contradiction audit (v2.1) | **PASS** | val-median veg∧water / water = **0.0** (limit ≤ 0.5%; 61 val tiles with ≥100 water px; worst tile 0.0) · val-median IoU(veg, ExG) over annual∧¬built∧¬water pixels = **0.952** (limit ≥ 0.8; 67 val tiles). Corpus-worst IoU tiles ~0.39–0.55 (NDWI-wet fields), median-based pass per spec |

Full JSON: `reports/sv2_gates.json`. Visual QC sheets (G2 evidence, 12 tiles):
`reports/sv2_qc/` — verdict **APPROVED (USER, 2026-07-06)**; koper_01 wetland exception stands.

## Build decisions not covered by the spec (need review)

1. Repo is not a git repository → `meta_v2.builder_sha256` = sha256 over the `data/structure/v2/*.py`
   sources instead of a git hash.
2. `width=*` wins over `lanes=*` when both are tagged (measured beats derived); override half-width
   capped at 25 m (tag-vandalism guard); overrides also apply to `road_service` ways ("true width"
   reading of the spec).
3. Rail restricted to actual track classes (v1 burned every `railway=*`, incl. `platform`/
   `abandoned`); excluded: platform, station, abandoned, disused, construction, razed, etc.
4. Veg "binary opening" on a continuous channel interpreted as: zero only the supra-threshold
   (>0.5) pixels rejected by `opening(veg>0.5, disk 1)`; sub-threshold soft values untouched.
5. Gate 5 region: the literal built∪road area has veg≡0 by construction (×free) in BOTH versions,
   so the region is `dilate(occ∪wall∪corridor∪service, 8 px)`, applied identically to v1 and v2.
6. Gate 2 aggregation: PASS = median |rel err| ≤ 10% over tiles with ≥5 footprints (a strict
   per-tile ±10% is noise-dominated on near-empty tiles); worst-10 tiles reported. Overlapping OSM
   footprints (digitization overlaps) may merge into one component and are counted as-is.
7. Gate 3 estimator: EDT-at-centerline quantizes DOWN for 2–3 px corridors, so width is measured
   as `corridor_px / centerline_px` (area/length) in a 6-px interior window — an estimator fix,
   not a tolerance change; the buffer polygons themselves are burned exactly (`all_touched=False`).
8. Clip window for line layers padded by 30 m so corridors of ways just outside a tile reach in
   (v1 clipped at the exact bbox and missed those pixels).
9. Water keeps v1's `× free` ownership (a road/building over water wins the pixel), so
   `bare_or_other` stays exactly v1-residual.
10. Multi-part OSM footprints (MultiPolygon relations) are exploded; each part is an instance.
11. Gate 4 marked FAILED with root causes rather than "fixed": adding `natural=wetland` (koper_01)
    to the water channel would paint marsh texture as open water, and koper_02's basin is simply
    unmapped in OSM — both are gate-premise limits (NDWI ≠ open water), not map errors.
12. `meta_v2.builder_sha256` hashes ALL of `data/structure/v2/*.py` at build time
    (`fe686ef7807f67c3` for this build); later edits to the gate/QC scripts (gate-4 root-cause
    annotations, a QC tile-pick fix) change the current module hash but not sidecar content —
    the build-path files (osm_cache_v2, sea_polygons, build_sv2) are unchanged since the build.

**Decisions 1–12: USER-APPROVED 2026-07-06** (7 explicitly as an estimator fix, pass bar
unchanged).

### v2.1 addendum (G2 HOLD deltas) — decisions 13–18, USER-APPROVED 2026-07-06

13. "Landuse acts only as the denoising region for the opening" implemented as: the binary
    opening remains GLOBAL (as v2.0 — gate 5 requires speckle removal near built∪road too);
    within annual polygons the landuse's only role is that ExG output gets that same denoising —
    there is no direct burn there. **Approved as clarified. Note (user): the global opening
    deliberately removes sub-3-px vegetation (isolated tree crowns) everywhere — accepted by
    design; that scale is renderer texture, not S structure.**
14. Gate 7 IoU region = annual ∧ ¬built ∧ ¬water, compared against RAW ExG (before NDWI zeroing):
    ownership suppressions (road/water wins the pixel) and the NDWI suppressor are intended
    behavior, not recipe contradictions; the audit isolates the landuse-burn failure mode.
    **Approved as clarified — the raw-ExG reference correctly isolates the landuse-burn failure
    mode.**
15. `water_basin` extraction classes = landuse ∈ {basin, reservoir, salt_pond} (235 features
    nationally). **Approved, with the read-only close-out audit below
    (`reports/sv2_basin_audit.json`, `data/structure/v2/audit_basins.py`).**
16. `local_water_patches.geojson` is stored RFC-7946 WGS84 and reprojected on load; each feature
    carries `name/source/date/note` provenance properties. Seed feature: koper_02 basin,
    digitized from S2 NDWI > 0.1 (largest connected component, 36,700 m²), simplified 2.5 m.
    **Approved. Note (user): NDWI as a digitization aid + human sign-off + static
    provenance-carrying geometry complies with the "no NDWI in the water channel" rule;
    automatic NDWI burning remains prohibited.**
17. NDWI suppression is skipped gracefully (with `ndwi_available=false` in `cell_stats`) if a
    pair npz lacks `lr_coreg`/`lr_nir_coreg` — in this build all 730 had them. **Approved.
    Note (user): any future cell with `ndwi_available=false` requires a veg review before use —
    the flag marks exposure to the v2.0 seawater-ExG defect class.**
18. v2.1 sidecars overwrote the same `pairs/<cell>.sv2.npz` paths (version bumped to
    `S_core_v2.1` in `meta_v2`); v2.1 build-time module hash `5d7164c969212f5d`. **Approved for
    that transition ONLY — see the freeze contract at the top: from this sign-off forward,
    overwriting sidecars is prohibited and any change writes new paths under a bumped version.
    The repo is now under git (tag `sv2.1`), closing the no-git reproducibility gap (v2.0 is
    acknowledged unreproducible — its hash proves, but cannot recover, its sources).**

### Basin-class audit (decision-15 close-out; READ-ONLY, 2026-07-06)

Of 235 basin-class features nationally, **19 intersect the 730 tile footprints**; only 4 features
nationally carry a `basin=*` subtag at all (all `detention`). **Tag-based dry-subtype basins on
train/val tiles: 0** (the single on-corpus `basin=detention` lies on the TEST tile nat_u_069_075,
6 px) — per the decision rule, no known-contradiction entry is required. Informational: 17/19
on-tile features read NDWI < 0.2 at the S2 acquisition — most are ≤131 px where 10-m mixed pixels
suppress NDWI; the largest low-NDWI case is an 898-px reservoir on train tile nat_u_137_032
(osm_id 103182783, NDWI 0.000). The two wet reads (NDWI 0.56/0.69) are on val tiles
nat_s_134_088/nat_s_139_088. Full table: `reports/sv2_basin_audit.json`. No rebuild, no
threshold change.

### S provenance classes (recorded at sign-off)

- **HR-derived**: vegetation **state** (ExG from `hr_2.5`) — ch 8. **Flagged as a train-time
  oracle pending an NDVI-substitution arm** (deploy-time inference has no HR).
- **Vector-derived**: ch 0–7 and 10 (OSM geometry + sea polygons + local patches).
- **LR-derivable**: the NDWI suppressor input (S2 `lr_coreg`/`lr_nir_coreg`) and the confidence
  channel (ch 11).

## How to consume

```python
z  = np.load(f"pairs/{cell}.sv2.npz")          # sidecar
S2 = z["S_oracle_core_v2"].astype(np.float32) / 255.0   # [12,512,512]
ch = list(z["channels"])                        # names, order as documented
```
Downstream (satellite_upscaling_new) selects v1/v2 by loader flag (`--s_version v2`, Layer B of
the plan); v1 training results remain reproducible because v1 is bit-identical.
