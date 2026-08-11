# Multi-source expansion to 200k crops

**Date:** 2026-08-11
**Status:** approved (approach B), implementation in progress

## Why

The corpus has been stuck at ~59k crops since 2026-08-10. Two separate problems
were tangled together and are now known to be distinct:

1. **The fetch had no route.** Not a source problem at all — see "Egress" below.
2. **The registry has 9 sources**, four of which reach their imagery through
   *rendered* WMS/WMTS routes. Reaching 200k needs more sources and better
   routes into the ones we have.

The sibling repository `aerial_imagery_survey` resolved 64 legal, reachable,
in-band sources by hand and published `reports/vetting/SOURCES_FOR_S2DOF.md`, a
handoff addressed to this consumer: **27 produced a fetchable, measured raster**,
each with a host-published URL, a route class, and a measured s/crop.

## Decisions taken

| decision | choice | consequence accepted |
|---|---|---|
| source selection | maximum domain breadth | slow/exotic sources included where they can pair with S2 |
| diversity mechanism | **uncapped**, take what each source yields | NAIP and the cheap COG routes will stay the largest share; the corpus stays skewed |
| fetch structure | **one detached job per source** | strongest isolation; costs a merge step and N resume states |
| rollout | **approach B** — launch what needs no new code, build drivers in parallel | some lane churn over days |

Three of the 27 are pre-Sentinel-2 (IS 1993, GH 2006, CY 2014) and are excluded
structurally: there is no LR side to pair them with. Four more are too slow to
matter (IS Frummyndir at 540,895 s/crop, MX 358, DE NRW 285, NZ Auckland 127).
That leaves ~19 candidates.

## Egress: the actual cause of the stall

Measured 2026-08-11 from `nsc-vfp004`, ranged GETs over all 17 shortlist hosts,
judged on **raster magic bytes** rather than status line (the survey recorded
hosts that answer 200 with a WAF block page, and hosts whose HEAD contradicts
their ranged GET):

| egress | hosts answering with a raster |
|---|---|
| direct | **3 of 17** |
| proxy (`www-proxy.ijs.si:8080`) | **17 of 17** |

`scripts/fetch_on_login_node.sh` unset every proxy variable and set
`NO_PROXY='*'`. That is correct for a login node, which the script was written
for. The 2026-08-10 run executed it on **vfp004, a compute node**, so 14 of 17
hosts had no route, timed out, and tripped `consecutive_timeouts` — 16,494 crops
shed as `host_circuit_open`, 3,080 written.

Scope of that explanation, stated honestly: it accounts for `nz-imagery` and
most likely `service.pdok.nl` / `www.ign.es`. It does **not** account for
`data.geo.admin.ch`, which answers a single direct ranged read from vfp004 and
still tripped. That remains consistent with the unresolved proxy-at-concurrency
wedge and is not closed by this work.

### Design: `data/aerial/drivers/transport/egress.py`

One home for the decision, composed by both transports, following the pattern
`gdal_net.py` already sets.

- `mode_for_node()` — `direct` for `nsc-login*`, `proxy` otherwise. Unknown
  means unmeasured, and proxy is the measured-safe default. `AERIAL_EGRESS`
  overrides; an unrecognised value raises rather than falling back, because a
  silent fallback here *is* the 2026-08-10 stall.
- `proxies_for_url(mode, url)` — per-request, because the transport sets
  `trust_env = False` (so an ambient proxy cannot silently redirect a run),
  which also makes `requests` skip `merge_environment_settings` where a
  `no_proxy` key would have been applied.
- `apply_process_env(mode)` — **required**, not a convenience. `GDAL_HTTP_PROXY`
  alone is not sufficient: libcurl reads `no_proxy` from the process
  environment and lets it override the proxy GDAL configured. With
  `NO_PROXY='*'` present, a COG read timed out after 30 s despite
  `GDAL_HTTP_PROXY` being set and verified; clearing it turned the same read
  into a **0.6 s** success against a 250000×250000 BigTIFF COG.
- Loopback (`127.0.0.1`, `localhost`, `::1`) is never proxied. Proxying it
  converts a locally refused connection into a third party's gateway error,
  which `faults.is_connect_failure` classifies differently — the exact
  mechanism by which good crops were permanently retired in the past. The
  existing fetch suite caught this within one run of the first implementation.

## The source gap is discovery, not raster

Sorting the ~19 candidates by what they actually need:

| need | sources | status |
|---|---|---|
| nothing — registry row only | US NGS ERI, CA NRCan, OAM (MA) | drivers implemented |
| **`tile_index`** (grid → filename) | AT BEV, LV LGIA, PH Taal, DE Bayern, DE RLP, IS Grunnkort, CA Portneuf | declared in schema, not implemented |
| **`http_catalogue`** (directory walk) | ES ITACyL, DE Schleswig-Holstein | declared, not implemented |
| **`wcs_subset`** (new raster driver) | HR DGU DOF5, FI HSY | not declared |
| `jpeg2000` | DE RLP | **JP2OpenJPEG present** in GDAL 3.10.3 — viable |

ECW and MrSID are absent from this GDAL build, so NL Beeldmateriaal and ES ICGC
stay blocked. That is a build decision, not a source defect.

`tile_index` is the highest-leverage single piece: seven sources address rasters
by a filename computed from a grid.

`wcs_subset` inverts the cost model — a range-read COG makes you read every
native pixel under the crop and discard the rest, while a WCS subset is
requested at the output grid, so you pay for the pixels you keep. It answers 200
and ignores `Range`; that is correct for the class, not a defect.

## The fixed-output trap, and why it needs a guard

Slovenia's `POST ipi.eprostor.gov.si/jv-api/v1/download-dof` **always returns
4500×6000 pixels whatever bbox is sent**, so the caller sets the GSD by choosing
the box. Only 2250×3000 m yields native 0.5 m; 1125×1500 m yields pixels that
look like DOF025 and are pure interpolation (verified by the sibling:
area-averaged back down, mean |difference| 0.000).

This repo is **already correct by construction** — discovery is `wfs_feature`
over the TTN5 sheet grid, and TTN5 sheets are exactly 2250×3000 m — but nothing
asserts it. A grid change would silently start producing interpolated HR
targets, which is worse than a failure: the model learns an interpolator. The
route gains an assertion that delivered GSD matches `delivered_gsd_m`.

Band 4 of that product is **alpha**, not NIR. This agrees with the existing
DOF050IR blocker: there is still no NIR route.

## Per-source lanes

Each source fetches in its own lane under the output root, with its own lock,
resume state and report. Crops continue to land in the shared `crops/` tree —
filenames are already `<product>__<crs>__<tile>`, so two lanes cannot collide.
Only the index and report files are per-lane, and a merge step folds them.

## Testing

- `egress` unit tests pin node→mode, the loopback bypass, the refusal of a
  typo'd override, and that proxy mode never emits a wildcard `no_proxy`.
- The existing fetch suite is the regression net for fault classification; it
  already caught the loopback defect.
- Live reads are validated against real hosts before a lane is launched, judged
  on the raster opening, not on a status code.
