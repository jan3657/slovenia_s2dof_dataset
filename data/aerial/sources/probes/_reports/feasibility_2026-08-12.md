# Phase 0 feasibility report

Generated: 2026-08-12
Uses evaluated: train_research, redistribute_pixels_crops

Tier 1 target: **250,000 crops = 262,144 km²** of unique ground (1.048576 km² per crop).

## Reachable area by block

| Block | Target km² | Allow-only km² | Total km² | Status |
|---|---:|---:|---:|---|
| si_neighbours | 52,429 | 20,273 | 20,273 | **UNMET** |
| eu_rest | 78,643 | 0 | 0 | **UNMET** |
| naip | 91,750 | 0 | 0 | **UNMET** |
| southern | 39,322 | 0 | 0 | **UNMET** |

Allow-only counts products whose every evaluated use is unconditionally `allow`. Total additionally counts products relying on a satisfied `conditional`. A block is UNMET when no gated product can supply its target.

## Per-route throughput (design §12)

Measured km²/hour comes from the latest probe record's passing `throughput` check. A route with no probe record, or none that measured throughput, reads **not measured** - never a bare 0, which would read as a real (if bad) measurement rather than the absence of one.

| Route | Measured km²/hour | Hours to move the Tier 1 target |
|---|---:|---:|
| us_naip/naip_visualization/s3_cog | not measured | not measured |
| us_naip/naip_analytic/s3_cog | not measured | not measured |
| us_naip/naip_source/s3_geotiff | not measured | not measured |
| us_naip/naip_pc/pc_blob_cog | 1,407.7 | 186.2 |
| si_dof/dof050/jv_download_dof | 2,451.8 | 106.9 |
| si_dof/dof050/gurs_wms | 366.3 | 715.7 |
| si_dof/dof050/jgp_bulk | not measured | not measured |
| at_basemap/bmaporthofoto30cm/wmts_z19 | 18.0 | 14,559.0 |
| de_niedersachsen/dop20/stac_cog | 2,482.2 | 105.6 |
| ch_swisstopo/swissimage_dop10/stac_cog | 5,163.3 | 50.8 |
| es_pnoa/pnoa_ma/ign_wms | 932.3 | 281.2 |
| nl_pdok/ortho25/pdok_wmts_rd | 150.2 | 1,745.1 |
| it_fvg/trueorto_1720/irdat_wms | 58.7 | 4,464.5 |
| nz_linz/nz_imagery/s3_static_cog | 358.4 | 731.4 |
| at_bev/dop_rgb/grid_cog | not measured | not measured |

## Products not yet release_ready

- `us_naip/naip_visualization` — route s3_cog: verification is pending and can never be probed
- `us_naip/naip_analytic` — route s3_cog: verification is pending and can never be probed
- `us_naip/naip_source` — route s3_geotiff: verification is pending and can never be probed
- `at_basemap/bmaporthofoto30cm` — route wmts_z19: verification is pending and can never be probed
- `at_bev/dop_rgb` — redistribute_pixels_crops: unknown

## Pending candidates (recorded, not usable)

- fr_ign: BD ORTHO, Etalab 2.0. geoservices.ign.fr closed 2026-03-26; cartes.gouv.fr endpoint unverified (ev_ign_migration_01)
- de_nrw: DOP20 believed dl-de/zero; instrument unconfirmed
- it_veneto: WMS endpoints exist; licence entirely unverified
- dk_sdfi: nothing verified
- fi_nls: nothing verified
- ee_maaamet: nothing verified
- lu_act: nothing verified
- es_icgc: Catalonia ICGC, nothing verified
- au_states: QLD/NSW/VIC fragmented; QLD believed CC-BY-4.0 only for imagery >3 years old

## Excluded

- `hr_dgu` — DOF5 is cost-recovery purchase, not open data
- `hu_lechner` — imagery under 10 years old restricted to 12.5 m downloads
- `de_bkg_dop20` — third parties license via ZSGT under AdV fee schedules (ev_bkg_closed_01)
- `eurostat_gisco_nuts` — boundary layer rejected: GISCO download terms state 'the data will not be used for commercial purposes' (verified 2026-07-30); Europe-only in any case
- `gadm` — boundary layer rejected: explicitly non-commercial licence
