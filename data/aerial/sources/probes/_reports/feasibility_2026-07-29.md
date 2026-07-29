# Phase 0 feasibility report

Generated: 2026-07-29
Uses evaluated: train_research, redistribute_pixels_crops

Tier 1 target: **250,000 crops = 262,144 km²** of unique ground (1.048576 km² per crop).

## Reachable area by block

| Block | Target km² | Allow-only km² | Total km² | Status |
|---|---:|---:|---:|---|
| si_neighbours | 52,429 | 0 | 0 | **UNMET** |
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
| si_dof/dof050/gurs_wms | not measured | not measured |
| si_dof/dof050/jgp_bulk | not measured | not measured |
| at_basemap/bmaporthofoto30cm/wmts_z19 | not measured | not measured |

## Products not yet release_ready

- `us_naip/naip_visualization` — route s3_cog: verification is pending and can never be probed
- `us_naip/naip_analytic` — route s3_cog: verification is pending and can never be probed
- `us_naip/naip_source` — route s3_geotiff: raster driver 'geotiff' is not implemented; route s3_geotiff: verification is pending and can never be probed
- `si_dof/dof050` — route gurs_wms: no probe record; route jgp_bulk: discovery driver 'static_manifest' is not implemented; route jgp_bulk: raster driver 'geotiff' is not implemented; route jgp_bulk: verification is pending and can never be probed
- `at_basemap/bmaporthofoto30cm` — route wmts_z19: verification is pending and can never be probed

## Pending candidates (recorded, not usable)

- fr_ign: BD ORTHO, Etalab 2.0. geoservices.ign.fr closed 2026-03-26; cartes.gouv.fr endpoint unverified (ev_ign_migration_01)
- de_nrw: DOP20 believed dl-de/zero; instrument unconfirmed
- it_fvg: FVG + Veneto WMS endpoints exist; licence entirely unverified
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
