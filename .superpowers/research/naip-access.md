# NAIP bulk access research

Research date: **2026-07-30**. Target: ~91,750 km² of unique US ground, native-resolution NAIP, spread across many states and seasons.

Evidence tags: **VERIFIED** = HTTP test run in this environment today. **DOCUMENTED** = read on provider's page today, not tested. **UNVERIFIED** = neither.

Environment note: all HTTP goes through `http://www-proxy.ijs.si:8080`, which MITMs TLS. `curl` has the CA and works; bare Python `urllib`/`requests` fail with `CERTIFICATE_VERIFY_FAILED` unless pointed at the proxy CA bundle. All tests below were run through `curl`. **This matters**: the proxy that broke multi-MB COG ranges for the S2 route (see memory `s2-proxy-cog-blocker`) did **not** break here — 32 MiB single ranges and 300-request bursts against Azure Blob all succeeded.

---

## TL;DR

**Microsoft Planetary Computer's NAIP blob container is fully anonymous, needs no SAS token, no subscription key, and no account.** It serves native, unrendered, 4-band RGB+NIR COGs at native GSD in native UTM. Measured 41 MB/s at 16 concurrent streams with zero throttling. Cost: **$0**. This is the recommended route by a wide margin.

At 0.6 m the full 92,000 km² pull is **0.88 TB / ~2,120 quarter-quads / ~6 hours**. Two things to know going in: coverage stops at **2023**, and NAIP is a growing-season program so it is **strongly summer-weighted** — plan for "leaf-on vs late-season", not four seasons.

---

## 1. AWS requester-pays S3

### Buckets and status — VERIFIED

All three buckets exist today, all in `us-west-2`, all requester-pays:

| Bucket | Region | Contents |
|---|---|---|
| `s3://naip-analytic` | us-west-2 | 4-band RGB+NIR, MRF + COG, LERC/Deflate **lossless** |
| `s3://naip-source` | us-west-2 | 4-band RGB+NIR **uncompressed** raw GeoTIFF, no overviews |
| `s3://naip-visualization` | us-west-2 | 3-band RGB COG, **YCbCr JPEG q85 (lossy)** |

Live test (VERIFIED):
```
GET https://naip-analytic.s3.us-west-2.amazonaws.com/?list-type=2&max-keys=2
→ HTTP/1.1 403 Forbidden
   x-amz-bucket-region: us-west-2
   <Error><Code>AccessDenied</Code><Message>Anonymous users cannot invoke requests
   against Requester Pays buckets. Please authenticate.</Message></Error>
```
Error code is `AccessDenied`, **not** `NoSuchBucket` — the buckets are alive; anonymous access is structurally impossible. Same response for all three buckets.

### Credential — DOCUMENTED

- **Plain IAM user access key id + secret is sufficient.** No program membership, no allowlist, no application. Any AWS account with a card on file works.
- IAM action: `s3:GetObject` (plus `s3:ListBucket` for listing).
- **Mandatory extra header**: `x-amz-request-payer: requester` on every GET/HEAD (CLI: `--request-payer requester`). Docs, verbatim: *"If `x-amz-request-payer` is not in the request, Amazon S3 returns a 403 error and charges the bucket owner for the request."* It must be **included in the SigV4 signature calculation**. Success is confirmed by `x-amz-request-charged: requester` in the response.
- Signup: https://portal.aws.amazon.com/billing/signup (VERIFIED HTTP 200 today).
- **UNVERIFIED**: I hold no AWS credentials, so no signed GET was executed. Everything past the anonymous 403 is documentation-only.

### Requester-pays semantics — DOCUMENTED

https://docs.aws.amazon.com/AmazonS3/latest/userguide/RequesterPaysBuckets.html, verbatim:
> "With Requester Pays buckets, the requester instead of the bucket owner pays the cost of the request and the data download from the bucket. **The bucket owner always pays the cost of storing data.**"

So the requester pays **requests + egress only**, never storage.

### Pricing, us-west-2 — DOCUMENTED (AWS Price List API, publicationDate 2026-07-28)

The HTML pricing page renders tables in JS and yields nothing; figures below come from AWS's authoritative Price List API.

| Item | Price |
|---|---|
| GET and all other requests (`USW2-Requests-Tier2`) | **$0.0004 per 1,000** ($0.004/10,000) |
| PUT/COPY/POST/LIST (`USW2-Requests-Tier1`) | $0.005 per 1,000 |
| Data transfer OUT to internet, first 10 TB/mo | **$0.090/GB** |
| next 40 TB/mo | $0.085/GB |
| next 100 TB/mo | $0.070/GB |
| > 150 TB/mo | $0.050/GB |
| Free tier | 100 GB/month egress, account-wide across all services/regions |
| **S3 → EC2 same region (us-west-2)** | **$0.00** |

Same-region-free is VERIFIED two ways: Price List entry `USW2-DataTransfer-Out-Bytes` with empty operation = `0.0000000000 USD/GB`, and the S3 pricing page text *"Data transferred from an Amazon S3 bucket to any AWS service(s) within the same AWS Region"*.

Note: the brief assumed "GET/SELECT" is one line item. It is not — S3 Select is billed per GB scanned ($0.002/GB) / returned ($0.0007/GB) and is irrelevant to COG downloads.

---

## 2. Microsoft Planetary Computer — **RECOMMENDED**

### Endpoints (all VERIFIED HTTP 200 anonymously today)

| Endpoint | Result |
|---|---|
| `https://planetarycomputer.microsoft.com/api/stac/v1` | 200 |
| `.../api/stac/v1/collections/naip` | 200 |
| `POST .../api/stac/v1/search` | 200 |
| `.../api/sas/v1/token/naip` | 200, token issued anonymously |
| `https://naipeuwest.blob.core.windows.net/naip/...` | 200 / 206 **with no token at all** |

### The headline finding — VERIFIED

**The SAS token is not needed.** The `naipeuwest/naip` container is anonymously readable.

```
HEAD  https://naipeuwest.blob.core.windows.net/naip/v002/co/2023/co_030cm_2023/39105/
      m_3910524_ne_13_030_20230925_20240104.tif        (NO token)
→ HTTP/1.1 200 OK   Content-Length: 1950569945   Content-Type: image/tiff

GET   same URL, Range: bytes=0-33554431          (NO token)
→ HTTP 206, 33,554,432 bytes received, 1.53 s, 21.9 MB/s
   first 4 bytes = 49492a00  (II*\0 — valid little-endian TIFF)
```
Byte-for-byte identical to the same range fetched **with** a SAS token (compared in Python: `True`). Mid-file range `bytes=1000000000-1000065535` also returned 206. Anonymous container listing (`?restype=container&comp=list`) returned 200.

The SAS endpoint does work anonymously if you want it — sample response:
```json
{"msft:expiry":"2026-07-30T05:48:16Z","token":"st=...&se=...&sp=rl&sv=2025-07-05&sr=c&..."}
```
`sp=rl` (read+list), container-scoped (`sr=c`), ~45 min expiry. **But it is redundant for this container.**

### Throttling / rate limits — VERIFIED

| Concurrency | Result |
|---|---|
| 1 | 18.3 MB/s |
| 4 | 28.7 MB/s |
| 8 | 31.1 MB/s |
| 16 | **41.1 MB/s**, 16/16 HTTP 206 |

Sustained burst: **300 anonymous ranged GETs at concurrency 24 → 300/300 HTTP 206 in 4.1 s (73.7 req/s), zero 429, zero 503.**

Full-file end-to-end download: 438,040,658 bytes in 15.3 s (28.6 MB/s), HTTP 200.

DOCUMENTED (github.com/microsoft/PlanetaryComputer discussion #246): *"We don't have rate limiting per-se on the STAC search endpoints, but it is a shared resource."* Rate limiting **is** applied to the **asset-signing (SAS) API** — a free subscription key raises that tier, and requests from Azure West Europe get the highest rates. **Since we do not need the SAS API at all, the subscription-key rate tier is moot for this route.** Subscription key signup is free via the PC portal; it changes SAS-endpoint rate limits only.

### Pixel fidelity — VERIFIED

Downloaded a full 0.6 m quarter-quad and opened it with rasterio:
```
ca_m_3611919_nw_11_060_20220702.tif
10310 x 12490, bands=4, dtype=uint8
crs=EPSG:26911 (UTM 11N), res=(0.6, 0.6)
compress=deflate, tiled=True, blocksize=512, overviews=[2,4,8,16,32]
```
**Native GSD, native UTM projection, 4-band RGB+NIR, lossless deflate, uint8, COG with overviews.** Not rendered, not reprojected, not 8-bit-stretched. Exactly the source product.

### Coverage — VERIFIED

Collection `naip`: temporal extent **2010-01-01 → 2023-12-31**; `gsd` summary `[0.3, 0.6, 1.0]` (0.5 also observed in 2015 NY); bands Red/Green/Blue/NIR. Spatial bbox covers CONUS + Hawaii + Puerto Rico + USVI.

STAC searches at 10 geographically spread sites all returned items (440 items total):

| Site | Items | Years : GSD |
|---|---|---|
| CA Fresno | 36 | 2012:1.0 2014:1.0 2016:0.6 2018:0.6 2020:0.6 2022:0.6 |
| TX Austin | 32 | 2012:1.0 2014:1.0 2016:1.0 2018:0.6 2020:0.6 2022:0.6 |
| FL Orlando | 42 | 2010–2017:1.0 2019:0.6 2021:0.6 2023:0.3 |
| NY Albany | 42 | 2011:1.0 2013:1.0 2015:0.5 2017:1.0 2019:0.6 2021:0.6 2022:0.6 |
| WA Spokane | 42 | 2011–2017:1.0 2019:0.6 2021:0.6 2023:0.6 |
| IA Des Moines | 48 | 2011–2017:1.0 2019:0.6 2021:0.6 2023:0.3 |
| MT Billings | 60 | 2011–2015:1.0 2017:0.6 2019:0.6 2021:0.6 2023:0.6 |
| GA Macon | 42 | 2010–2017:1.0 2019:0.6 2021:0.6 2023:0.6 |
| ME Portland | 54 | 2011–2015:1.0 2018:0.6 2021:0.6 2023:0.3 |
| AZ Tucson | 42 | 2010–2015:1.0 2017:0.6 2019:0.6 2021:0.6 2023:0.3 |

**Seasonal spread** (acquisition month histogram over the 440 sampled items):
```
Jan  6 | May 12 | Jun 82 | Jul 133 | Aug 67 | Sep 56 | Oct 46 | Nov 28 | Dec 10
```
NAIP is a growing-season program, so it is **strongly summer-weighted (Jun–Aug = 64%)**. Real seasonal diversity is limited: there is a usable Sep–Dec leaf-off/late-season tail (~31%) and a thin Jan tail, but no true winter/spring coverage. Plan for "leaf-on vs late-season" rather than four seasons. (Directly relevant to the leaf-off registration failure noted in memory `v4-temporal-schema`.)

### Measured file sizes — VERIFIED (42 live `Content-Length` reads)

| GSD | n | Median size | Median area | **MB/km²** |
|---|---|---|---|---|
| 0.3 m | 12 | 1,809 MB | 46.5 km² | **39.0** |
| 0.5 m | 6 | 623 MB | 45.4 km² | **13.7** |
| 0.6 m | 12 | 408 MB | 43.4 km² | **9.60** |
| 1.0 m | 12 | 172 MB | 47.7 km² | **3.60** |

Quarter-quads are ~43–48 km², consistent with the 3.75′ × 3.75′ expectation. Note the brief's "100–500 MB" estimate holds **only for 0.6 m**; 0.3 m quarter-quads are ~1.6–2.1 GB.

A second, independent measurement (six 2023 Maine 0.3 m quads) gave 40.6 MB/km², within 6% — the density figures are solid.

### Volume and cost for 92,000 km²

~**2,120 quarter-quads** regardless of GSD (area per quad is GSD-independent).

| GSD | Total volume | PC cost | AWS egress cost | Wall time @ 41 MB/s |
|---|---|---|---|---|
| 0.3 m | 3.59 TB | **$0** | ~$314 | ~24 h |
| 0.5 m | 1.26 TB | **$0** | ~$104 | ~8.5 h |
| **0.6 m** | **0.88 TB** | **$0** | ~$70 | **~6 h** |
| 1.0 m | 0.33 TB | **$0** | ~$21 | ~2.2 h |

AWS egress = `max(0, GB − 100 free) × $0.090`. AWS request cost is noise (~2,120 GETs = $0.001; even 1M range-GETs = $0.40). If the pull ran on EC2 **inside us-west-2**, AWS egress would be $0.00 too — but that requires standing up EC2 and paying instance/EBS time, and still needs an account.

### Licence

STAC collection reports `"license": "proprietary"` — this is a **STAC placeholder, not a legal claim**; the collection's `license` link points to https://www.fsa.usda.gov/help/policies-and-links/. Treat the AWS registry statement (below) as authoritative.

---

## 3. NAIP licence status

https://registry.opendata.aws/naip/ fetched today, cross-checked against the source-of-truth YAML at `https://raw.githubusercontent.com/awslabs/open-data-registry/main/datasets/naip.yaml`.

**Licence line, VERBATIM** (rendered page and YAML agree):

> **Public Domain with Attribution**

That is the complete string — no SPDX identifier, no URL, no linked licence deed. **So yes, NAIP's licence status is still "public domain, attribution requested"** (VERIFIED as the registry's current wording).

**Prescribed citation, VERBATIM** (page heading "How to Cite"):

> NAIP on AWS was accessed on DATE from https://registry.opendata.aws/naip.

**Important caveat**: the YAML has **no `Citation:` field** — that string is auto-generated by the registry site template for every dataset. It is a generic AWS-registry citation, **not** a USDA/FSA-authored attribution requirement. What attribution USDA/FSA itself mandates is **UNVERIFIED**; the registry does not say. Since we would source from Microsoft rather than AWS, citing "NAIP on AWS" would be inaccurate. Recommended attribution: credit **USDA Farm Service Agency / Aerial Photography Field Office (APFO)** as originator and note the access route used.

Other registry facts (DOCUMENTED): **Managed By: Esri** (not USDA — Esri does the reprocessing); contact `imagerycontent@esri.com`; update cycle "every two to three years for each state"; *"This catalog currently includes NAIP imagery from 2010 through 2023 for most products."*

---

## 4. Esri / USDA APFO ImageServer — **rejected on fidelity**

Discovered and live-tested (VERIFIED):

```
https://gis.apfo.usda.gov/arcgis/rest/services?f=json
→ 200  folders: ["BASE","NAIP","NonCONUS","StatusMaps"]

https://gis.apfo.usda.gov/arcgis/rest/services/NAIP?f=json
→ 200  services: [{"name":"NAIP/USDA_CONUS_PRIME","type":"ImageServer"}]
```

Service metadata (VERIFIED):
```
pixelSizeX/Y   : 1          <-- 1 metre, NOT native 0.6/0.3 m
spatialReference: wkid 102100 / latestWkid 3857   <-- Web Mercator, REPROJECTED
bandCount      : 4          pixelType: U8
maxImageWidth  : 15000      maxImageHeight: 4100
exportTilesAllowed: False   allowRasterFunction: True
copyrightText  : (empty)
```

Live `exportImage` test returned HTTP 200, 4.2 MB TIFF, which rasterio reports as:
```
1024 x 1024, bands=4, crs=EPSG:3857, res=(0.9765625, 0.9765625)
```

**Verdict: lower fidelity, as feared.** Pixels are resampled to ~1 m and reprojected into Web Mercator — a double resampling away from the native 0.6 m UTM source. `maxImageHeight` of 4,100 px also caps each request at a small footprint, and tile export is disabled. Unsuitable for a super-resolution training corpus where HR pixel fidelity is the whole point. Useful only for quick-look/QA.

---

## 5. Other routes discovered

### AI2-S2-NAIP (Hugging Face) — highly relevant reference

`allenai/s2-naip` — VERIFIED via HF API today: **licence `apache-2.0`**, 1,521 downloads, 99,929 files, last modified 2026-05-06.

Per its README (fetched today): aligned **NAIP + Sentinel-2 (L1C) + Sentinel-1 + Landsat-8/9 + OpenStreetMap + WorldCover**, spanning the **entire continental US**. Tiles are 512×512 at **1.25 m/pixel** in 10 UTM zones. NAIP imagery is from **2019–2021**; each tile carries 16–32 Sentinel-2 images at 10 m captured within a few months of the NAIP image. Explicitly aimed at *"super-resolution (e.g. NAIP -> Sentinel-2)"*.

**This is the closest public analogue to the S2↔DOF pairing this project is building** — same task, same modality pair, CONUS-wide, permissively licensed. Two caveats: (a) NAIP there is **resampled to 1.25 m**, not native 0.6 m, so it is not a substitute if native HR pixels matter; (b) the S2 side is L1C, not L2A.

Worth using as a **baseline/benchmark and as a design reference** (their OSM + WorldCover sidecar layout parallels our own), not as the HR source.

### Source Cooperative
`https://source.coop/` returns 200 but is a Next.js SPA with no usable JSON API at the paths tried; `?search=` returns HTML. Search surfaced `source.coop/clay/clay-v1-5-naip`, which is **Clay v1.5 embeddings derived from NAIP**, not raw imagery. **UNVERIFIED** whether Source Cooperative hosts a raw NAIP mirror; no evidence found that it does. Not a viable bulk-pixel route.

### Other HF NAIP datasets
Small/derived: `dpanangian/naip-segmentation`, `StonyBrook-CVLab/ZoomLDM-demo-dataset-NAIP`, `gdurkin/naip-16d-city-cubes`, `namelesscoder/L8-S2-NAIP`. None is a bulk native-resolution mirror.

---

## 6. Google Earth Engine — quota-bound, and two years stale

Collection `ee.ImageCollection("USDA/NAIP/DOQQ")`, bands R/G/B/N, "Pixel size: 0.6 meters (all bands)" (DOCUMENTED).

**Dataset availability: 2002-06-15 → 2023-11-17** — ⚠️ **no 2024 or 2025 NAIP** (DOCUMENTED).

**Credential**: Google Account **+ a Google Cloud project with the Earth Engine API enabled and registered** at `https://code.earthengine.google.com/register?project=my-project`. Noncommercial: no billing required. Commercial: billing + paid plan required.

**Licence** (DOCUMENTED): "Most information presented on the FSA Web site is considered public domain information. Public domain information may be freely distributed or copied…" Attribution requested to *USDA Farm Production and Conservation - Business Center, Geospatial Enterprise Operations*. **No licence obstacle.**

⚠️ **Commercial-use trap**: https://earthengine.google.com/noncommercial/ explicitly prohibits "fee-for-service activities, including fulfilling a deliverable, output, result, or task paid for" and receiving "compensation from commercial entity for applications or data created". **If the resulting dataset or model is ever commercially exploited, the free tier does not cover it.** Commercial pricing (VERIFIED, scraped today): Basic **$500/mo** (100 EECU-h, up to 8 concurrent batch tasks), Professional **$2000/mo** (500 EECU-h, up to 20 concurrent tasks); on-demand compute $0.40/EECU-hour for the first 10,000 h.

**Export limits** (DOCUMENTED):
- Noncommercial Community tier: **150 EECU-hours/month**; Contributor 1,000 (needs billing); Partner 100,000 (application-based).
- **Concurrent batch tasks: "2 tasks (on average)" by default.** Task queue capped at **3,000 READY tasks**; each batch task has a **ten-day maximum lifetime**.
- `Export.image.toDrive` `maxPixels` defaults to **1e8** — that is only **36 km² at 0.6 m**, so it must be raised by ~4 orders of magnitude.
- Request payload hard cap 10 MB (non-adjustable).

**Resampling** (DOCUMENTED, and the decisive point): "Simply setting the scale of an image does not specify the origin of the projection, and may result in an image that is **shifted**"; when `crsTransform` doesn't match the source "**the output pixels will be resampled (using nearest neighbor by default)**"; Earth Engine "chooses a level of the pyramid with the closest scale … and **resamples … as necessary**". Native pixels *can* be preserved, but only by exporting each source image with its own `crs` + `crsTransform`, one UTM zone at a time. Any mosaic or `scale=0.6` export across zones forces a resample.

**Verdict**: ~2,400 export tasks against a **2-concurrent-task** default and a 150 EECU-h/month quota. **EECU-hours per TB of export is UNVERIFIED — Google publishes no figure**, so the true cost is unpriceable from docs. Not viable for a 92,000 km² bulk pull.

---

## 7. USGS EarthExplorer / M2M — viable, free, but gated and slower to start

**NAIP still served** (DOCUMENTED, no retirement notice found): USGS EROS "**distributes NAIP products in GeoTIFF and JPEG2000 format**", 2003–present; 1 m for 2003–2017; "In 2018, the ground resolution standard changed to .6 meter with the option for .3 meter data … over coastal states." **JPEG2000 is 10:1 lossy; GeoTIFF is the native uncompressed product.** `https://earthexplorer.usgs.gov/` returns HTTP 200 today (VERIFIED).

**M2M API base**: `https://m2m.cr.usgs.gov/api/api/json/stable/` (VERIFIED by live probe):
- `POST .../login` → `{"errorCode":"NOT_FOUND","errorMessage":"Invalid Endpoint"}` — **the plain username+password endpoint is gone.**
- `POST .../login-token` → `{"errorCode":"AUTH_INVALID",...}` — **live, and the current auth path.**
- API docs at `/api/docs/json/` **302-redirect to ERS login** — parameter-level quotas are not publicly readable.

**Credential** (two steps, and the second is the friction):
1. **ERS account** — free, self-service, instant: https://ers.cr.usgs.gov/register (VERIFIED HTTP 200).
2. **M2M access is a separate approved request** at https://ers.cr.usgs.gov/profile/access — "choose the M2M API option, complete all questions and submit… **Requests are reviewed within 24 to 48 business hours.**" (DOCUMENTED)

**Bulk**: Bulk Download Web Application, documented cap **"The limit is 10,000 products."** ~2,400 DOQQs fits in one or two orders. **Cost: free.** Concurrent-download caps and rate limits: **UNVERIFIED** (docs login-gated).

**Verdict**: the only *other* route that yields native, unresampled GeoTIFF pixels at bulk scale. Costs nothing but requires an approval wait and gives no throughput guarantees. Good fallback; not better than PC.

---

## 8. USDA NRCS — Gateway is dead; Box is live but lossy

**Geospatial Data Gateway is DECOMMISSIONED** — VERIFIED live today. `https://datagateway.nrcs.usda.gov/` 301→`https://gdg.sc.egov.usda.gov/index.html`, serving verbatim:

> "**Service Notice: Geospatial Data Gateway Decommissioning.** The USDA NRCS Geospatial Data Gateway has been **permanently taken offline as of March 31, 2026.** … Direct data download for many USDA supported geospatial datasets are available on Box.com at https://nrcs.app.box.com/v/gateway/."

The entire order-and-email-delivery model is gone. No API, no orders, no size caps — because there is no service.

**NRCS Box NAIP distribution is LIVE and fully ANONYMOUS** — VERIFIED:
- `https://nrcs.app.box.com/v/naip` → HTTP 200, no credentials.
- Years present today (VERIFIED by parsing the Box payload): `2003, 2004, 2005, 2008, 2009, 2011, 2013–2025`.
- **This is the only route carrying 2024 and 2025 NAIP.** PC, AWS and GEE all stop at 2023.
- Volume: 2025 = 5.93 TB / 2,015 files; 2024 = 2.98 TB / 1,445 files; 2023 = 7.86 TB / 3,506 files.
- Structure `<year>/<STATE>/<state>_m|_n|_c/`, delivered as **county mosaics (CCMs)**, one zip per county FIPS.
- Anonymous download VERIFIED: a 164 MB county zip pulled at ~4.3 MB/s, no token, no login.

⚠️ **DISQUALIFYING FIDELITY FINDING** — VERIFIED by downloading and opening a file. The zips contain **MrSID**, not GeoTIFF. The encode log states verbatim:
```
Input file type: TIFF     Input image size: 6.1 GB (6578748176 bytes)
Output format: MrSID Generation 4 (Raster)
Target compression ratio: 40.00:1     Actual compression ratio: 39.93:1
```
and the FGDC metadata: *"The target value for the compression ratio is 40:1 for imagery."* The `.sid.aux.xml` records `IMAGE__MODIFICATIONS = COMPRESSED CROPPED EMBEDDED MOSAICKED REPROJECTED`.

So the grid is 0.6 m and 4-band, but the pixels are **lossy MrSID at ~40:1**, and the product is **mosaicked and reprojected**. The `1-1` in filenames does **not** mean uncompressed. That is ~4× more lossy than EarthExplorer's JPEG2000 (10:1) and not comparable to a lossless COG. **Route fails the fidelity requirement** — useful only as a coverage-scouting index or if 2024/2025 recency outweighs pixel quality.

---

## Ranked routes

| # | Route | Endpoint | Credential | Cost (92,000 km² @0.6 m) | Native pixels | Status |
|---|---|---|---|---|---|---|
| 1 | **MS Planetary Computer blob** | `naipeuwest.blob.core.windows.net/naip` + STAC at `planetarycomputer.microsoft.com/api/stac/v1` | **NONE — anonymous** | **$0** | **Yes** (0.6 m, EPSG:269xx, 4-band, lossless deflate) | **VERIFIED** |
| 2 | AWS requester-pays S3 | `s3://naip-analytic` (us-west-2) | AWS access key id + secret, `s3:GetObject`, `x-amz-request-payer: requester` | ~$70 egress (0.6 m) / ~$314 (0.3 m); $0 from EC2 in-region | Yes (lossless COG/MRF) | Buckets+403 VERIFIED; download UNVERIFIED (no creds) |
| 3 | USGS EarthExplorer / M2M | `https://m2m.cr.usgs.gov/api/api/json/stable/` | ERS account (free) **+ separately approved M2M access, 24–48 business-hr review** | $0 | Yes — native GeoTIFF | Endpoints VERIFIED; quotas UNVERIFIED (docs login-gated) |
| 4 | AI2-S2-NAIP on HF | `huggingface.co/datasets/allenai/s2-naip` | None (HF anonymous) | $0 | **No** — resampled to 1.25 m | VERIFIED (metadata + README) |
| 5 | NRCS Box | `https://nrcs.app.box.com/v/naip` | **None — anonymous** | $0 | **No** — MrSID **40:1 lossy**, mosaicked + reprojected | **VERIFIED (rejected on fidelity)**; only route with 2024/2025 |
| 6 | Google Earth Engine | `USDA/NAIP/DOQQ` | Google account + registered GCP project | free noncommercial (150 EECU-h/mo) / **$500–2000/mo commercial** | resamples unless `crsTransform` pinned per-zone | DOCUMENTED; **stops at 2023**; 2 concurrent tasks |
| 7 | USDA APFO ImageServer | `gis.apfo.usda.gov/.../NAIP/USDA_CONUS_PRIME/ImageServer` | None | $0 | **No** — 1 m, EPSG:3857 | **VERIFIED (rejected)** |
| 8 | USDA NRCS Data Gateway | `datagateway.nrcs.usda.gov` | — | — | — | **VERIFIED DEAD — offline 2026-03-31** |
| 9 | Source Cooperative | `source.coop` | None | $0 | n/a — embeddings only | UNVERIFIED / not a mirror |

## Recommendation

**Route 1: Microsoft Planetary Computer, hitting the blob container directly and skipping the SAS endpoint entirely.**

Reasons, all verified today:
- **Zero credentials, zero cost, zero account.** No card, no IAM, no signup. AWS costs ~$70–314 for identical pixels and forces an AWS account.
- **Native fidelity confirmed by opening a real file**: 0.6 m, EPSG:26911, 4-band RGB+NIR, uint8, lossless deflate, tiled 512 with overviews.
- **Throughput is sufficient**: 41 MB/s at concurrency 16 → the full 0.88 TB (0.6 m) pull finishes in ~6 hours. 300/300 requests succeeded at 73.7 req/s with zero throttling.
- **STAC gives clean spatial/temporal selection** for spreading the sample across states, years (2010–2023) and the available season range.
- **It works through our TLS-MITM proxy** — the one that defeated the S2 COG route.

Implementation notes:
1. Use STAC `POST /search` to select quarter-quads; filter `gsd == 0.6` for the 100–500 MB/native-0.6 m target, or `gsd == 0.3` if you want maximum HR detail at 4× the volume/time.
2. **Do not call the SAS endpoint** — it is unnecessary, and it is the only rate-limited part of the system. Hitting it 2,120 times would create a throttling problem that does not otherwise exist.
3. Use `curl`-equivalent HTTP with the proxy CA (or set `REQUESTS_CA_BUNDLE`); bare Python TLS fails in this environment.
4. Concurrency 16 is the measured sweet spot; retry with backoff on 503 per Microsoft's guidance.
5. Attribute to **USDA Farm Service Agency / APFO**, noting access via Microsoft Planetary Computer. Do not use the "NAIP on AWS was accessed on DATE" string unless actually sourcing from AWS.

### One caveat to accept up front: the 2023 ceiling

**PC, AWS and GEE all stop at 2023.** The only route carrying 2024 and 2025 NAIP is the NRCS Box distribution — and that is lossy MrSID at 40:1, mosaicked and reprojected (VERIFIED). There is therefore **no lossless route to 2024/2025 NAIP** among the routes tested.

For a 92,000 km² sample spread across states and seasons this is a non-issue: 2010–2023 gives 14 years and ~2,120 quarter-quads is a small fraction of what is available. Only revisit this if the project specifically needs current-year imagery, in which case USGS EarthExplorer GeoTIFF (route 3) is the one to check, since EROS distributes "2003–present".

### Fallbacks, in order

1. **AWS requester-pays `naip-analytic`** — same lossless product, ~$70 for the 0.6 m pull, or $0 from EC2 in us-west-2. Needs an AWS account.
2. **USGS EarthExplorer / M2M** — free and native GeoTIFF, but needs ERS registration plus a separately approved M2M request (24–48 business-hour review) and publishes no throughput guarantees. Worth registering *now* in parallel so the approval is banked before it is ever needed.

Do **not** fall back to NRCS Box or the APFO ImageServer for pixels — both are verified lossy/resampled.
