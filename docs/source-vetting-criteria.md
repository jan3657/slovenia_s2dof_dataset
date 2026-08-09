# Vetting an imagery host: what to measure, and what disqualifies

Written 2026-08-08 from the pilot50k acquisition, where eight hosts behaved
differently enough that the corpus is 70% done after four days. Every threshold
below is either a hard property of the pipeline or a number we measured on a
real host; none are invented.

The intended consumer is an agent that, given a candidate source, produces one
`HostVerdict` record per host. Same schema for every host so they can be sorted.

---

## How to use this

Run the gates in order. **A gate failure ends the evaluation** — do not spend a
throughput probe on a host whose licence forbids redistribution.

    Gate 0  legal            → disqualifying
    Gate 1  reachability     → disqualifying, and per (node, host) PAIR
    Gate 2  semantics        → disqualifying
    Gate 3  cost per crop    → scored
    Gate 4  behaviour        → scored

Gates 0–2 are yes/no. Gates 3–4 produce the numbers that decide whether a host
is cheap enough to be worth its ground.

---

## Gate 0 — legal

Disqualifying, and cheapest to check, so it goes first.

| Check | How | Fail |
|---|---|---|
| Licence is identifiable | resolve to an SPDX id or a named instrument | no identifiable licence |
| Redistribution of derived imagery | read the licence text, not the portal blurb | forbidden |
| Attribution requirement | record the exact required string | unstatable |
| Snapshot the licence | store text + sha256 + retrieval date | cannot retrieve |

Record the licence **text hash**, not a URL. Portals rewrite pages; a hash is
what lets a future run prove what was agreed to.

---

## Gate 1 — reachability, measured from the node that will fetch

**Reachability is a property of the (node, host) PAIR, not of the host.** This
cost us a day. From one compute node, `data.geo.admin.ch`, `service.pdok.nl`
and `www.ign.es` answer in under 0.3 s while `naipeuwest`, `nz-imagery`,
`dop20`, `eprostor` and `fvg.it` all time out — and PDOK and NAIP are both
Azure, so it is not a provider rule. It looks like a firewall allowlist.

Consequences for the probe:

- Probe **every** candidate host from **every** node class you might fetch
  from (login, compute, compute+proxy). One host answering proves nothing
  about the others.
- Never conclude from a single probe host that "this node has egress".
- Report a matrix, not a boolean:

      reachable_from: {login: true, compute_direct: false, compute_proxy: true}

- Trust curl's **exit code**, not the status line. A failed request still
  prints an `http_code`, and on retry prints one per attempt (`000000`), which
  an equality test against `"000"` silently passes.

Also measure, from a reachable node:

| Metric | Probe | Note |
|---|---|---|
| `dns_ms` | `getaddrinfo` cold, then 32 concurrent | our resolver gives up at 15 s |
| `tls_ok` | full handshake | SSL EOF mid-stream is a real failure mode we saw |
| `range_supported` | `curl -r 0-1048575`, expect **206** | see Gate 3 — this is the big one |

---

## Gate 2 — semantics the pipeline cannot guess

Each of these has produced a real bug or a rejected crop.

| Check | Fail condition | Why |
|---|---|---|
| **Band order declared** | bands not stated by the publisher | identity must never be inferred from band count; a 4-band file read as RGB+N fabricated a NIR band, and a genuine RGBN read as RGB ate its N band as a footprint mask |
| **Bit depth** | not 8-bit | rescaling 16-bit is harmonisation, which the corpus refuses; it is a rejection, not a conversion |
| **Nodata / footprint** | absent or undocumented | without it, tile-edge padding is ingested as real ground |
| **Native CRS stated** | absent | reprojection needs the true CRS, not a guess |
| **Acquisition dates** | absent or coarser than year | temporal stratification needs at least a year |
| **URL stability** | templated/expiring URLs | every crop stores a re-fetch record; a URL that expires makes the crop unrebuildable |
| **GSD ≤ target** | native GSD coarser than the corpus target | **never upsample** — a coarser source is not a source |

---

## Gate 3 — cost per crop, the metric that actually predicts throughput

This is where hosts diverge by more than an order of magnitude, and it
decomposes into two independent factors. Measure both.

### 3a. Pixels read per crop

    pixels_per_crop = (crop_size_m / effective_gsd_m)^2

`effective_gsd_m` is the **overview** GSD if the host has usable overviews,
otherwise the native GSD. Measured on our own products, for a 1024 m crop
producing an identical 1024×1024 output:

| product | GSD | pixels/crop | ratio |
|---|---|---|---|
| naip_pc | 0.6 m | 2.9 Mpx | 1× |
| pnoa_ma | 0.5 m | 4.2 Mpx | 1.4× |
| ortho25 | 0.42 m | 5.9 Mpx | 2× |
| nz_imagery | 0.25 m | 16.8 Mpx | 5.8× |
| swissimage_dop10 | **0.1 m** | **104.9 Mpx** | **36×** |

A 0.1 m source reads 36× the data of a 0.6 m source to produce the same crop
and discards 99% of it. **Higher resolution is a cost, not a feature**, once it
is finer than the target.

### 3b. Delivery mechanism

Resolution alone does not explain everything: `pnoa_ma` is only 1.4× NAIP in
pixels and was ~5× slower, because the server renders every request.

| mechanism | cost | verdict |
|---|---|---|
| **COG + HTTP range** | one range read per tile, no server work | **preferred** |
| whole-file GeoTIFF | full file per tile, cacheable | acceptable for small tiles |
| **WMS GetMap** | server renders per request | expensive, rate-limited |
| **WMTS tiles** | many small requests mosaicked per crop | expensive, request-count bound |

So: **`range_supported == true` is close to decisive.** A COG at 0.6 m and a
WMS at 0.5 m are not comparable products.

### 3c. Overviews — measure fidelity, never assume it

If a COG has overviews, reading the coarsest level still at or finer than the
target saves the whole ratio in 3a. But overviews are only usable if they were
built with an averaging kernel and a near-lossless codec.

**Measure it**: read a window at full resolution, area-average it down to the
overview's grid, compare against the overview itself over the same window
snapped to the overview pixel grid. Report PSNR at ≥3 spread AOIs.

    usable    ≥ ~40 dB and no structural artefacts   (we recorded 44.47 dB)
    unusable  visible degradation
    unknown   probe not run — treat as unusable

`unknown` must never enable an overview read. Absence of evidence is not
evidence of fidelity. Of our COG routes, two measured usable and one measured
**unusable** — and that one is the 0.1 m source where the saving would have
been largest. That is the normal case, not bad luck.

### 3d. The number to report

Fetch ~20 crops serially, no concurrency, and report:

    seconds_per_crop_serial
    bytes_per_crop
    requests_per_crop

Our observed range: **0.7 s/crop** (NAIP, COG, 0.6 m) to **>10 s/crop**
(WMS/WMTS remainder). A host above ~5 s/crop needs a reason to be included.

---

## Gate 4 — behaviour under sustained load

A host that is fast for one crop and unusable for ten thousand is the failure
mode that cost us the most. Probe it deliberately.

### 4a. Concurrency tolerance

Ramp concurrency 1 → 2 → 4 → 8, ~5 minutes at each step, and record
`seconds_per_crop` and the error mix at each. Report:

    max_healthy_concurrency

Public national mapping services are the sensitive ones. Treat per-host
concurrency as a **politeness limit, not a throughput dial** — we default to 8
and have no evidence that more is ever safe on a government WMS.

### 4b. Sustained-load stability

Run at `max_healthy_concurrency` for **≥90 minutes**. This is the single most
predictive probe, because short tests pass on hosts that fail in production:
our runs went fine for 90 minutes and then all four hosts degraded at once.

Report:

    minutes_to_first_degradation   (null if none in 90)
    error_mix_at_degradation

### 4c. Failure taxonomy — the ratio that matters

Classify every failure as **endpoint** or **resource**:

| class | examples | meaning |
|---|---|---|
| endpoint | connection timeout/refused/reset, `Connection broken`, TLS `UNEXPECTED_EOF`, 502/503/504, DNS timeout | retryable; says nothing about the crop |
| resource | 404, "not recognized as a supported dataset", blank image, in-band service exception, 500 from a WMS | the crop is genuinely unavailable |

Report `resource_failure_rate` over ≥500 crops. Ours is **0.19%** corpus-wide,
and a healthy run showed **2 resource failures in 3,530 crops**. A host above
~2% is shipping you holes.

Two implementation warnings this taxonomy earned:

- Do **not** classify by exception type alone. `requests.SSLError` and
  `ChunkedEncodingError` are `IOError`, not `ConnectionError`, and their causes
  bottom out in `SSLEOFError` / `IncompleteRead` — neither is a connection
  error by type. GDAL is worse: it reports through `RasterioIOError` with
  libcurl's message as **text and no typed cause at all**.
- A `500` from a WMS is usually a request it will refuse identically forever
  (resource). `502/503/504` mean the edge failed (endpoint). Do not merge them.

### 4d. Group-budget fit

A crop that cannot finish inside the pipeline's per-group budget will never
succeed, and will burn a worker for the full budget each time.

    p99_seconds_per_group  vs  group_timeout_s (ours: 900 s)

Our 0.1 m source exceeds it, which is why that host exhausts its permits and
trips every run. Report `fits_group_budget: bool`.

---

## Output schema

One record per (host, node-class). Machine-comparable is the point.

```json
{
  "host": "data.geo.admin.ch",
  "product": "swissimage_dop10",
  "node_class": "compute_direct",
  "gate0_legal": {"pass": true, "spdx": "CC-BY-4.0", "text_sha256": "..."},
  "gate1_reach": {"pass": true, "dns_ms": 44.6, "range_supported": true,
                  "reachable_from": {"login": true, "compute_direct": true}},
  "gate2_semantics": {"pass": true, "bands": ["R","G","B"], "bit_depth": 8,
                      "native_gsd_m": 0.1, "crs": "EPSG:2056",
                      "date_precision": "year", "url_stable": true},
  "gate3_cost": {"delivery": "cog_range", "pixels_per_crop": 104857600,
                 "overview_fidelity": "unusable", "effective_gsd_m": 0.1,
                 "seconds_per_crop_serial": 11.4, "requests_per_crop": 4},
  "gate4_behaviour": {"max_healthy_concurrency": 8,
                      "minutes_to_first_degradation": 90,
                      "resource_failure_rate": 0.002,
                      "fits_group_budget": false},
  "verdict": "marginal",
  "why": "COG with range reads, but 0.1 m native and overviews measured
          unusable, so 104.9 Mpx per crop and groups exceed the 900 s budget"
}
```

---

## Triage

| verdict | criteria |
|---|---|
| **preferred** | all gates pass · COG range reads · `effective_gsd` within ~2× of target · ≤2 s/crop · no degradation in 90 min · `resource_failure_rate` < 1% |
| **acceptable** | all gates pass · ≤5 s/crop · fits the group budget · degradation only above concurrency 4 |
| **marginal** | passes gates but is expensive: rendered route, or `effective_gsd` ≥5× target, or does not fit the group budget. Include only if the ground is not otherwise covered, and budget several passes |
| **reject** | any gate 0–2 failure · `resource_failure_rate` > 5% · unreachable from every node class · GSD coarser than target |

---

## The three shortcuts that will cost you a day each

1. **Probing one host and concluding the node has egress.** Reachability is per
   pair. We refused a node that could reach 80% of the outstanding work because
   the single hardcoded probe host happened to be the blocked one — and the same
   bug would have certified a proxied node as direct if the probe host had been
   a reachable one. Wrong in both directions, both observed within an hour.

2. **Judging a host on a short test.** 90 minutes minimum. Everything looks
   healthy for the first ten.

3. **Believing a fast first crop.** Measure the *pixels*, not the wall clock of
   one warm read. Re-fetching the same crop warms the source's cache and fakes
   any result — every arm of a comparison must use a **disjoint, never-fetched
   slice**, in counterbalanced order. A first A/B of ours "showed" a 3.4×
   effect that was pure cache warming.
