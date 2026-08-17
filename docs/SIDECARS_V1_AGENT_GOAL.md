# Agent Goal — Sidecar Enrichment of the SD3.5 V1 Export

**Spec:** `docs/SIDECARS_V1_SPEC.md` (must be frozen before Phase 2 starts)
**Corpus:** 64,626 crops, `/ceph/projects/e7/jd3099/s2dof/exports/sd35_v1`

## The goal (verbatim, for the agent)

> Enrich all 64,626 crops of the sd35_v1 export with two additive sidecars
> exactly as frozen in `docs/SIDECARS_V1_SPEC.md`: `S_core_v3.0` (6-channel
> 1024²@1 m OSM structural raster, HR-independent, with completeness flag)
> and `s2stack_v1.0` (T=10 Sentinel-2 L2A stack, 10 bands, native +
> conditioning grids, per-frame masks, registration + change/confidence
> metadata). Success = all six acceptance gates in spec §3 pass and a
> `SIDECARS_COMPLETE.json` report exists giving joined/missing/rejected/
> usable counts per source and split, with every one of the 64,626 crop_ids
> accounted for. The HR export is read-only throughout: no PNG, metadata
> row, or split may change (gate 6). Work idempotently and resumably: every
> stage skips already-usable outputs, failures are recorded per crop and
> retried by a bounded mopup loop, and no sidecar file is ever overwritten
> after being marked usable. Do not weaken a gate, threshold, or channel
> definition to make numbers pass — a gate that cannot be met is a finding
> to report, not a constant to edit.

## Phase plan

**Phase 0 — census (cheap, before any bulk build):**
- OSM: enumerate the Geofabrik extracts covering all crop bboxes (regional
  extracts, not continent files); download the same-date snapshot set;
  record date/sequence/sha256.
- S2: STAC-search a 500-crop stratified sample (all 8 sources, all date
  precisions, incl. NZ); report candidate-frame counts and predicted
  ok/degraded/rejected rates before committing to the fleet run.
- Transport soak: ≥ 1 h sustained direct-IPv6 COG reads from a compute node
  at target concurrency (dualstack endpoint), confirming no throttling or
  drops; re-verify the 2026-08-17 single-stream measurements.
- Storage preflight: confirm ≥ 250 GB free under the home quota
  (`ceph.quota.max_bytes − ceph.dir.rbytes`, NOT `df`); re-check before
  each bulk stage, abort below 100 GB.

**Phase 1 — S_core_v3.0 (local, fast, no network risk):**
- Build per-region gpkg caches from the PBF extracts (osmium + geopandas),
  keyed by product region; then rasterize per crop (parallel, CPU).
- Pilot 500 → visual gate 3 → full 64,626 → gates 1,2,5,6.

**Phase 2 — s2stack_v1.0 fetch (the long pole, but days not weeks):**
- Control plane: STAC searches batched per MGRS tile × product survey via
  the IJS proxy (element84 has no IPv6), prescreened on scene-level cloud
  metadata before any pixel read.
- Data plane: **direct IPv6 to the dualstack COG endpoint, no proxy**
  (measured 2026-08-17: 2 MB in 1.9 s, 20 MB in 3.1 s from vfp002).
  Organise reads as **per-scene sweeps**: open each needed COG once, read
  all crop windows in that granule on the warm handle (amortises IFD/header
  fetches), then SCL-screen candidates before reading reflectance bands.
- Reuse `data/slovenia/s2_temporal.py` selection logic; driver modelled on
  `enrich_temporal.py --drive` (per-unit subprocess, hard OS timeout,
  resumable, /dev/shm temp) with the unit being a granule sweep, not a crop.
- Run as SLURM array (`--account=e7`), 4–8 nodes × 8–16 concurrent streams.
  Mopup loop for the residual pending set. If IPv6 egress fails mid-run,
  fall back to the proxy path with reads ≤ 1 MB — do not stall the fleet.

**Phase 3 — registration + change/confidence pass** (needs HR reads, but
writes only sidecar fields; CPU, parallel).

**Phase 4 — freeze:** run all gates, write `SIDECARS_COMPLETE.json`, update
the export `DATASET_CARD.md` with a sidecar section (additive), git-tag
`sidecars_v1.0`.

## Hardware / operational requirements

| Resource | Requirement |
|---|---|
| Storage | **~200 GB peak / ~150 GB retained, all under the home quota** (measured ~402 GB free 2026-08-17): ~90–105 GB s2stack (native-only storage, ~1.3–1.6 MB/crop compressed) + ~25 GB S_core (binary masks compress hard) + ~40–50 GB OSM PBFs/gpkg caches (gpkg deletable after build) + temp. Preflight-gate every stage on quota headroom |
| S_core compute | 1 CPU node, 32 cores, 64 GB RAM (gpkg cache build is the RAM peak); ~1–2 s/crop rasterize → hours, ≤ 1 day wall-clock |
| S2 fetch | 4–8 SLURM jobs (`--account=e7`), 4–8 cores + 8–16 GB RAM each, **no GPU**; data plane is direct IPv6 (measured ~6.5 MB/s/stream, ~1 s/window) with per-scene sweeps amortising COG opens ⇒ **~1–3 days wall-clock at 4–8 nodes × 8–16 streams**; STAC control plane via proxy is not rate-limiting |
| Registration pass | 1 CPU node, 16–32 cores, ~1 day |
| Known hazards | STAC via proxy can hang → hard subprocess timeouts stay mandatory even on the direct path; direct IPv6 is the data plane — if it regresses, fall back to proxy with reads ≤ 1 MB (proxy fails multi-MB ranges); ceph false `-1 IFree` under parallel load → retry, don't abort; `pkill -f` self-match → use `pkill -f "[p]attern"`; home quota is shared with everything else the user does → check headroom, never `df` |

## What the agent must NOT do

- Touch `S_core_v2.1` sidecars, the pilot50k store, or anything under the
  export except adding the sidecar section to `DATASET_CARD.md` in Phase 4.
- Use Overpass as a build source, or an undated OSM download.
- Fill missing frames by duplication/interpolation, or apply registration
  shifts to stored rasters.
- Treat `osm_incomplete` or `degraded` as removal criteria.
- Re-diagnose settled infrastructure (proxy range failures, egress routing,
  lane concurrency) — the memory/docs record the root causes.
