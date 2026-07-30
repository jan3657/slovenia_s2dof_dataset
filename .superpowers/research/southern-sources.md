# Southern-Hemisphere open sub-metre aerial ortho — source survey

Investigated 2026-07-30. Target: ~39,322 km² of unique ground, valued for reversed
seasonality and morphological outliers.

**Evidence tags:** `VERIFIED` = a command was run from this environment and the output
observed. `DOCUMENTED` = read today on the provider's own page/API. `UNVERIFIED` = believed
but not confirmed.

Hard requirements screened against: native GSD 0.25–1.0 m; RGB; orthorectified nadir;
open licence permitting research training, commercial training **and redistribution of
derived crops**; a programmatic bulk route (no click-through portal).

---

## 0. Verdict up front

**New Zealand `s3://nz-imagery` is the answer, and it is better than we hoped.**
Anonymous, no credential of any kind, no requester-pays, CC-BY-4.0 International,
STAC-indexed lossless-WebP COGs in EPSG:2193, **299,705 km² of unique ground already at
0.25–1.0 m** — 7.6× the entire requirement, from one bucket, with zero API keys.

Everything else is a distant second. Queensland is the only usable Australian source and
it is request-per-crop OGC, not bulk files. No other southern-hemisphere country has an
open sub-metre national ortho with a redistributable licence.

---

## 1. New Zealand — LINZ

### 1.1 Licence — CC-BY 4.0 **International**, not the NZ port

The premise in the brief ("CC-BY 4.0 New Zealand") is **wrong, in our favour**. It is the
unported International instrument.

`VERIFIED` — LINZ Data Service API, anonymous, HTTP 200:

```
curl -s "https://data.linz.govt.nz/services/api/v1/layers/121056/"
```
```json
"license": {"id": 171, "title": "Creative Commons Attribution 4.0 International",
            "type": "cc-by", "jurisdiction": "", "version": "4.0",
            "url_html": "https://data.linz.govt.nz/license/attribution-4-0-international/"}
```
`jurisdiction` is empty — International, no NZ port.

`VERIFIED` — the S3 bucket carries the licence as an object at its root.
`https://nz-imagery.s3.ap-southeast-2.amazonaws.com/LICENSE` → HTTP 200,
Content-Length 18657, first line verbatim: `Attribution 4.0 International`
(the full CC-BY-4.0 legal code).

`VERIFIED` — every one of the **309** modern RGB STAC collections parsed declares
`"license": "CC-BY-4.0"`. Not one exception, no per-dataset variation.

`DOCUMENTED` — AWS Open Data Registry entry
(`raw.githubusercontent.com/awslabs/open-data-registry/main/datasets/nz-imagery.yaml`,
HTTP 200), `License:` field verbatim:

> Toitū Te Whenua Land Information New Zealand does not own the copyright for all of the
> imagery that is available in this bucket. Licensors are contained in the STAC Collection
> file accompanying each imagery survey. Licensed for re-use under
> "[CC-BY-4.0](https://creativecommons.org/licenses/by/4.0/)".

**Attribution obligation — the one real compliance task.** `DOCUMENTED` from
`linz.govt.nz/products-services/data/licensing-and-using-data/attributing-elevation-or-aerial-imagery-data`:

> Toitū Te Whenua does not own the copyright of the elevation data or aerial imagery that
> is available through the LINZ Data Service and requires you to use a different
> attribution statement.

Required form:

> Sourced from the LINZ Data Service *(insert the URL to the layer)* and licensed by
> *(insert the licensor)* for re-use under the Creative Commons Attribution 4.0
> International licence.

So attribution must **name the per-survey licensor**, not LINZ. This is fully machine-readable:
each `collection.json` has `providers[]` with a `licensor` role. `VERIFIED` — across the
rural 0.25–1.0 m datasets there are 29 distinct licensors, e.g. Tasman District Council (13
datasets), Environment Canterbury (7), Marlborough District Council (6), BOPLASS (6),
Canterbury Aerial Imagery Consortium (6), NIWA (5), Northland Regional Council (4).
**Action for our release: emit a per-crop `licensor` field from the STAC providers and ship
a NOTICE file.** No blocker, just bookkeeping.

CC-BY-4.0 permits commercial training and redistribution of derived crops. No NC, no SA,
no additional terms. **Passes all three licence requirements.**

### 1.2 Access route A — `s3://nz-imagery`, anonymous, no credential — RECOMMENDED

`VERIFIED`, anonymous listing:
```
curl "https://nz-imagery.s3.ap-southeast-2.amazonaws.com/?list-type=2&max-keys=5"
→ HTTP 200, valid ListBucketResult XML
aws s3 ls s3://nz-imagery/ --no-sign-request
→ HTTP 200, 18 region prefixes + LICENSE + catalog.json
```

`VERIFIED`, anonymous ranged GET on a real COG:
```
curl -I  https://nz-imagery.s3.ap-southeast-2.amazonaws.com/auckland/auckland-central_2023_0.06m/rgb/2193/BA31_2000_1625.tiff
→ HTTP 200  Content-Length: 3032612
            Content-Type: image/tiff; application=geotiff; profile=cloud-optimized
            Accept-Ranges: bytes

curl -H "Range: bytes=0-32767" <same URL>
→ HTTP 206 Partial Content  Content-Range: bytes 0-32767/3032612  Content-Length: 32768
```

**No requester-pays.** A requester-pays bucket returns 403 to an unsigned GET; we got 200
and 206. The ODR yaml has no `RequesterPays` key (absent = false). Region `ap-southeast-2`,
ARN `arn:aws:s3:::nz-imagery`. Cost to us: **zero** — no AWS account, no key, no egress
charge to the requester (LINZ pays, it is an Open Data Sponsorship bucket).

`VERIFIED` COG structure, opened remotely through `/vsicurl` with rasterio 1.4.4 / GDAL 3.10.3:
```
CRS            EPSG:2193 (NZGD2000 / NZ Transverse Mercator)   <- projected, native, not Web Mercator
size           16000 x 24000, 4 bands, uint8 (R,G,B,Alpha)
compression    WEBP (lossless for full res; lossy for overviews only)
tiled          yes, 512x512 blocks
overviews      [2, 4, 8, 16, 32, 64]
```
This is a **true native COG**, not a rendered tile cache. Full random access, native CRS,
lossless full-resolution pixels.

**STAC index.** `catalog.json` at bucket root — HTTP 200, 246,720 bytes, **updated
2026-07-29** (i.e. yesterday; it is maintained daily). 823 child collections. Each
`collection.json` carries `gsd`, `linz:region`, `linz:geospatial_category`,
`linz:lifecycle`, `providers` (incl. licensor), spatial bbox, temporal interval, and a
`capture-area.geojson` asset giving the exact survey footprint excluding nodata
(`VERIFIED` HTTP 200, 8620 bytes).

**Tile-ID → EPSG:2193 decode (solved, VERIFIED).** Item IDs are `{sheet}_{scale}_{index}`
on the NZ Topo50 sheet grid. Decode:

- 24000 × 36000 m sheets, NW origin of sheet `AS00` = **(988000, 6234000)** in EPSG:2193
- sheet letter pair uses a **24-letter alphabet that skips `I` and `O`**:
  `row = idx(L1)*24 + idx(L2) - idx("AS")` over `ABCDEFGHJKLMNPQRSTUVWXYZ`
- `col = int(sheet[2:])`
- within a sheet, `n = 50000/scale` tiles per edge; index is `RRCC` (2 digits each) for
  scales 1000/2000/5000/10000 and `RRRCCC` (3 each) for 1:500; 1-based, from the NW corner

Validated against real COG bounds: **45/45 exact match** across 21 distinct sheet
letter-pairs spanning both islands (AX…CH). Then applied to the whole corpus:
**551,388 tiles placed, 0 errors, 0 out-of-bounds.** This gives per-tile geometry with no
network calls — the analogue of our TTN5 sheet formula, and it removes any need to fetch
551k item JSONs. Reference implementation saved alongside this file as
`.superpowers/research/nz_tile_decode.py`; port it into the pipeline if we proceed.

### 1.3 Coverage — measured, not estimated

Computed by rasterising every tile footprint onto a 240 × 360 m canonical grid and taking
the union (so multi-epoch overlap is de-duplicated). `VERIFIED`:

| Selection | Unique km² |
|---|---:|
| All modern RGB aerial, any GSD, all epochs | 300,835 |
| **GSD 0.25–1.0 m, all epochs** | **299,705** |
| GSD 0.25–1.0 m, survey year ≥ 2010 | 281,026 |
| GSD 0.25–1.0 m, survey year ≥ 2015 | 270,486 |
| Urban Aerial Photos programme (0.04–0.2 m) | 27,933 |

NZ land area is 268,021 km²; the figures exceed it because tiles are rectangular and
overhang the coastline. Read it as **effectively complete national coverage**.

Per-region, rural programme, 0.25–1.0 m, ≥2015 (`VERIFIED`): canterbury 57,594 · otago
37,662 · waikato 33,178 · manawatu-whanganui 25,229 · southland 23,190 · west-coast 21,280
· hawkes-bay 18,982 · northland 16,451 · bay-of-plenty 15,522 · marlborough 13,252 ·
tasman 11,932 · gisborne 9,746 · wellington 9,590 · taranaki 8,876 · auckland 1,961 ·
nelson 691.

**The 0.25–1.0 m band is essentially exactly the "Rural Aerial Photos" programme**
(rural-only union = 299,705 km², identical to the whole-band union). The "Urban Aerial
Photos" programme sits at 0.04–0.2 m — finer than our band, and downsamplable if we want
dense-built-up material.

Dataset composition of the 823 collections: 293 historic Crown Aerial Film Library scans
(`SN####`), 185 Urban, 126 near-infrared (`rgbnir`), 115 Rural, 13 satellite, 91 other.
Filter to modern RGB by excluding `Satellite`, `Near-Infrared`/`rgbnir`, and titles matching
`SN\d+` — leaves 309 collections / 551,388 tiles.

### 1.4 Seasonality — the reversed-season case is confirmed

`VERIFIED` from collection temporal extents, 87 rural 0.25–1.0 m datasets. Start-month
histogram: Jan 20, Feb 14, Mar 8, Apr 2, Jun 1, Aug 3, Sep 3, Oct 9, Nov 11, Dec 16.

The NZ flying season is **October–April = austral spring/summer/autumn**. Collection
descriptions state it explicitly, e.g. *"Orthophotography within the Taranaki region
captured in the 2016-2018 flying season."*

This is precisely the inversion we want: a NZ survey acquired in **December–March** is
peak leaf-on, high sun, full canopy, whereas a Slovenian DOF frame in the same calendar
months is leaf-off, low sun, often snow. Any date-conditioned or season-conditioned model
trained on Slovenia alone has calendar month and phenology fully confounded; the NZ block
breaks that confound. Directly addresses the leaf-off registration failure noted in the v4
temporal work.

### 1.5 Volume

`VERIFIED` by anonymous `aws s3 ls --summarize --recursive` on whole datasets:

| Dataset | Bytes | km² | MB/km² |
|---|---:|---:|---:|
| waikato_2021-2023_0.3m | 471,197,011,147 | 32,253 | 14.6 |
| manawatu-whanganui_2021-2022_0.3m | 345,474,828,152 | 25,194 | 13.7 |
| otago_2019-2021_0.3m | 345,512,064,251 | 23,060 | 15.0 |
| waikato_2016-2019_0.3m | 336,636,889,304 | 31,692 | 10.6 |
| southland-central-otago_2013-2014_0.4m | 167,298,358,995 | 21,738 | 7.7 |
| manawatu-whanganui_2010-2011_0.4m | 212,106,115,953 | 25,272 | 8.4 |
| waikato_2012-2013_0.5m | 153,127,983,422 | 30,629 | 5.0 |
| southland_2005-2011_0.75m | 108,717,973,652 | 37,878 | 2.9 |
| otago_2005-2011_0.75m | 97,604,296,724 | 34,793 | 2.8 |

Scales as ~1/GSD² as expected. Rates: **0.25 m ≈ 19 MB/km², 0.3 m ≈ 13.5, 0.4 m ≈ 8.0,
0.5 m ≈ 4.9, 0.75 m ≈ 2.8.**

For 39,322 km²: **≈ 745 GB at 0.25 m, ≈ 520 GB at 0.3 m, ≈ 310 GB at 0.4 m.**

**Whole-bucket total, `VERIFIED` by a complete anonymous recursive listing**
(`aws s3 ls --no-sign-request --summarize --recursive s3://nz-imagery/`, ran to completion):

```
Total Objects: 1,409,008
Total Size:    90,213,511,461,050 bytes  =  82.0 TiB  (90.2 TB)
```

Of which 703,677 are `.tiff` (the rest are the paired STAC item JSONs). Breakdown:
RGB 35.2 TiB · RGBNIR 46.8 TiB · **modern RGB (our 309 collections) 32.4 TiB**.
By GSD: 0.3 m 17.6 TiB · 0.2 m 16.2 TiB · 0.1 m 13.0 TiB · 0.075 m 11.5 TiB ·
**0.25 m 6.4 TiB** · 0.05 m 5.6 TiB · 0.125 m 5.0 TiB · 0.4 m 3.4 TiB.

The bucket size is not a constraint for us — COG range-reads mean we only pull the crops we
keep, and even a naïve full-tile pull of the proposed basket is ~745 GB out of 82 TiB.

**Bonus: `s3://nz-elevation` exists on the same terms.** `VERIFIED` anonymous listing
HTTP 200, `catalog.json` HTTP 200, and its root `LICENSE` object has the **identical ETag**
`da8db4a998b6b86c32ccb2ef3ac0ca11` as the imagery bucket's — byte-identical CC-BY-4.0. This
is LiDAR-derived DSM/DEM COGs on the same region/survey layout, i.e. co-registered terrain
for the same ground. Directly relevant to the coregistration and temporal-stack work if we
ever want a height prior.

### 1.6 Access routes B and C — both need keys, both inferior

| Route | Test | Result |
|---|---|---|
| LINZ Data Service WMTS | `https://data.linz.govt.nz/services/wmts/1.0.0/layer/121056/WMTSCapabilities.xml` | `VERIFIED` **HTTP 401** `{"errors":{"detail":"Authentication credentials were not provided."}}` |
| LINZ Basemaps WMTS | `https://basemaps.linz.govt.nz/v1/tiles/aerial/WMTSCapabilities.xml` | `VERIFIED` **HTTP 400** `{"message":"API Key Invalid: missing"}` |
| LINZ Basemaps XYZ tile | `https://basemaps.linz.govt.nz/v1/tiles/aerial/WebMercatorQuad/12/4008/2555.webp` | `VERIFIED` **HTTP 400**, same error |
| LDS catalogue API (metadata only) | `https://data.linz.govt.nz/services/api/v1/layers/?q=rural+aerial` | `VERIFIED` **HTTP 200**, anonymous — useful for licence/metadata lookups, serves no pixels |

Credential, if ever needed: **"LINZ Data Service API key"** (LDS) / **"LINZ Basemaps API
key"** (Basemaps). Basemaps keys are self-service at `basemaps.linz.govt.nz` — free.
`DOCUMENTED` limits: Standard access **1,000 tiles/minute and 1,000,000 tiles/month**, key
expires after **90 days**; Developer access (email `basemaps@linz.govt.nz`) is unlimited
"reasonable use" with a non-expiring key. Basemaps Terms of Use permit revocation for
overuse.

**Both key routes serve a rendered Web-Mercator (EPSG:3857) tile cache** — resampled,
reprojected off the native EPSG:2193 grid, WebP/JPEG-encoded. Strictly lower fidelity than
the S3 COGs. **We should not use them.** They are only worth noting as a fallback for quick
visual QA.

### 1.7 Proposed 39,322 km² selection

Greedy, de-duplicated, diversity-first: finest recent rural survey per region, capped at
6,500 km² per region so no single landscape dominates. `VERIFIED` areas.

| GSD | km² | Window | Region — morphology |
|---:|---:|---|---|
| 0.25 | 6,500 | 2023-01…2024-04 | southland — fiords, tussock, braided outwash |
| 0.25 | 6,500 | 2025-02…2025-04 | canterbury — braided rivers, Southern Alps, dryland plains |
| 0.25 | 6,500 | 2023-02…2025-02 | hawkes-bay — uplifted marine terraces, orchard mosaic |
| 0.25 | 6,500 | 2021-11…2022-01 | taranaki — radial ring-plain volcano, lahar fans |
| 0.25 | 6,500 | 2021-11…2022-01 | marlborough — drowned-valley sounds, vineyard terraces |
| 0.25 | 5,797 | 2024-04…2025-03 | wellington — faulted ridges, harbour |
| 0.25 | 1,025 | 2024-12…2025-03 | tasman — karst, granite ranges, estuaries |
| | **39,322** | | **≈ 745 GB, 7 regions, all 0.25 m, all 2021-2025** |

Every one of these landforms is absent from the Slovenian corpus. If 745 GB is too much,
the same 39,322 km² at 0.3 m costs ~520 GB, or drop to a 0.4 m basket at ~310 GB.

---

## 2. Australia

Summary: **no bulk-file route exists anywhere in Australia.** Every viable source is
OGC/ArcGIS request-per-crop. 20 candidate S3 bucket names were probed anonymously; all
returned 404 NoSuchBucket or 403 AccessDenied, except DEA satellite/elevation buckets
(`dea-public-data`, `ga-sentinel`) which are not sub-metre aerial. There is no Australian
equivalent of `nz-imagery` and no federal NAIP analogue — sub-metre ortho is a state
responsibility.

### 2.1 Queensland — USABLE, the only clean Australian source

**The 3-year claim in our notes is REFUTED as written, CONFIRMED as reworded.** It is not
a licence carve-out; it is the *ingest rule for what enters the public service*.
`VERIFIED` from the service's own `serviceDescription`:

> Aerial imagery that is three years or older captured under SISP is made available for
> public use openly by the Department of Natural Resources, Mines and Energy, Queensland.

Everything already inside `LatestStateProgram_AllUsers` is ≥3 years old and is CC-BY.
Embargoed <3-year imagery lives in a separate restricted service. Practical effect: content
is ~2014–2023, i.e. a recency lag, **not** a licensing restriction on what is published.

Licence `VERIFIED`, with a version conflict: `data.qld.gov.au` `package_show` gives
`license_id: cc-by-4` / "Creative Commons Attribution 4.0"; the QSpatial catalogue XML says
"Creative Commons - Attribution 3.0 Australia". Both are attribution-only, commercial-OK,
redistribution-OK, no NC/SA. Cite CC-BY-4.0.

Bulk endpoint `VERIFIED`, HTTP 200, **no credential**:
```
https://spatial-img.information.qld.gov.au/arcgis/rest/services/Basemaps/LatestStateProgram_AllUsers/ImageServer?f=json
```
`serviceDataType=esriImageServiceDataTypeRGB`, `bandCount=3`, `pixelType=U8`,
`serviceSourceType=...MosaicDataset`, `allowCopy=True`, `maxImageWidth=7680`.

**Native, not merely cached.** It does carry `singleFusedMapCache: true` with a z20 floor,
but `exportImage` bypasses the cache and reads the mosaic dataset. `VERIFIED` by requesting
0.0625 m/px — 2.4× finer than the cache floor — and receiving genuinely sharp native
imagery (solar panels, individual cars, rooftop plant resolved; no upsampling mush). The
metadata confirms the mechanism: *"The tile cache can be turned off in client software …
and can be used in dynamic mode."* **`format=tiff` returns lossless RGB** (HTTP 200,
12,585,930 B = exactly 2048×2048×3), so we are not forced through JPEG.

Per-scene metadata is queryable — footprint + `capturestart` + `res_value` in one call, a
much cleaner date join than the Slovenian TTN5 decode:
```
.../ImageServer/query?where=category%3D1&outFields=name,year,res_value,res_unit,lowps,capturestart&returnGeometry=true&f=json
```
483 primary scenes; **482/483 sub-metre**. GSD histogram: 6 cm ×9, 10 cm ×395, 15 cm ×42,
20 cm ×11, 25 cm ×2, 30 cm ×18, 40 cm ×1, plus a 240 cm outlier.

Coverage `VERIFIED` from footprint geometries: **~48,646 km² at 10 cm across 395 urban/town
projects** (the trustworthy figure), ~800,000 km² sub-metre in total (regional figures
inflated by overlapping bounding footprints).

**Two must-dos:** (1) the mosaic gap-fills with **Planet Labs 2.4 m satellite, `all rights
reserved`** — must be filtered out, easily done on `res_value <= 100` or name containing
`SISP`; (2) accept the ~3-year recency lag.

### 2.2 NSW — USABLE-WITH-CAVEAT, licence needs a paper trail

Endpoints `VERIFIED` HTTP 200, no credential:
`https://maps.six.nsw.gov.au/arcgis/rest/services/public/NSW_Imagery/MapServer?f=json`;
WMS `.../WMSServer?request=GetCapabilities&service=WMS&version=1.3.0` → layer `<Name>0`,
CRS `CRS:84, EPSG:4326, EPSG:3857, EPSG:102100`; WMTS `.../WMTS/1.0.0/WMTSCapabilities.xml`
→ layer `public_NSW_Imagery`, tilematrixset `default028mm`.

**Rendered cache only.** `singleFusedMapCache: true`, `exportTilesAllowed: False`, and
there is **no ImageServer** — `.../public/NSW_Imagery/ImageServer?f=json` returns
`{"error":{"code":500,"message":"Service ... not found"}}`. The native-res side is
token-gated: `portal.spatial.nsw.gov.au/server/rest/services/...` → `{"code":499,"message":
"Token Required"}`. Output is JPEG-only, i.e. a re-encode of an already-JPEG cache (double
compression). Quality is nonetheless real — 0.125 m/px over Sydney CBD returned crisp
imagery (`VERIFIED`, HTTP 200, 744,159 B).

Licence is the problem. `VERIFIED` by me directly —
`https://data.nsw.gov.au/data/api/3/action/package_show?id=nsw-imagery` → HTTP 200:

```
title         = NSW Imagery
license_id    = cc-at-3
license_title = Creative Commons Attribution 3.0
license_url   = https://creativecommons.org/licenses/by/3.0/au/
isopen        = False
```

CC-BY-3.0-AU *is* substantively an open, attribution-only licence permitting commercial use
and derivatives. The `isopen: False` flag is most likely CKAN failing to recognise the
non-standard `cc-at-3` id rather than a genuine restriction — but it is exactly the kind of
ambiguity we cannot rely on for a redistributed corpus, and it should be resolved in writing.
Compounding it: the exact service tested is `cc-at-3`,
FSDF products are `cc-by`, and the basemap service records are `notspecified`. Third-party
imagery is mixed in (`© AAM 2011,2012; © Jacobs Group Ausimage 2002…2014; © LANDSAT 2014`).
The authoritative `www.spatial.nsw.gov.au/copyright` page is CloudFront-403 from this
environment, so this could not be closed out. Coverage `DOCUMENTED`: statewide at 50 cm
(~800,000 km²) plus 10 cm town imagery. **Get written licence confirmation before
commercial use.**

### 2.3 Victoria — USABLE-WITH-CAVEAT, licence blocker

Technically the cleanest OGC route of any state. `VERIFIED` HTTP 200, no credential:
`https://base.maps.vic.gov.au/service?service=WMTS&request=GetCapabilities&version=1.0.0`
→ layers `AERIAL_VG2020`, `AERIAL_WM_256` (+ carto layers), TileMatrixSets `EPSG:3857:256`
and **`EPSG:7899` (VicGrid2020, a projected native-ish grid)**, format `image/png`. Tiles
fetch keyless to z20 (0.1493 m/px floor); z21 → HTTP 400.

But the service's own GetCapabilities declares, verbatim:

> `<ows:Fees>Vicmap Basemaps is a licensed service and an access fee is required. Contact
> vicmap@transport.vic.gov.au for more information.</ows:Fees>`

Adjacent Vicmap products are CC-BY-4.0 on DataVic, but **no DataVic record was found
covering Vicmap *Imagery* itself**. Native GSD is `DOCUMENTED` as ≥20 cm. Rendered cache
only — no ImageServer, no lossless path. **This is a licence blocker for commercial
training, not a technical one.** Email `vicmap@transport.vic.gov.au` before use.

### 2.4 Tasmania — NOT USABLE

`VERIFIED` from the services' own `copyrightText`:
`Basemaps/Orthophoto` → `Creative Commons BY-NC-ND 3.0 AU © State of Tasmania`;
`Basemaps/AerialPhoto2025` embeds `href="https://creativecommons.org/licenses/by-nc-nd/3.0/au/"`.

**CC BY-NC-ND triple-fails us: NC blocks commercial training, ND blocks derived crops, and
it is 3.0 AU.** Painful, because `services.thelist.tas.gov.au` exposes a ready-made
per-year statewide stack `Basemaps/AerialPhoto2020 … AerialPhoto2026` that would have been
excellent for the v4 temporal work. Only reachable via a bespoke licence request to NRE Tas.

### 2.5 South Australia — NOT USABLE

`VERIFIED` from the WMS capabilities at
`https://imagemap.geohub.sa.gov.au/mapproxy/service?service=WMS&request=GetCapabilities&version=1.3.0`
(HTTP 200): `<Fees>Contact Location SA</Fees>` and
`<AccessConstraints>This service is intended for use by Location SA subscribers only.</AccessConstraints>`.
Layers `PublicMosaic`, `SAGovMosaic`, `GrayScaleMosaic`; CRS EPSG:3107/28352-4/3857/4326.
MapProxy front end — rendered cache, no native route. Explicit subscriber gate, no open licence.

### 2.6 Western Australia — NOT USABLE

`VERIFIED` machine-readable from `catalogue.data.wa.gov.au/api/3/action/package_search?q=aerial+imagery`
(86 hits): imagery records carry `"isopen": false`, `"license_id": "custom_oth…"`, pointing
to a custom Landgate licence, not a CC instrument. `services.slip.wa.gov.au/public/rest/services?f=json`
is HTTP 200 but the `Landgate_Public_Imagery` folder contains exactly **one** service —
`Wooroloo_Bushfire_05_02_2021`. No public statewide imagery service exists.

### 2.7 Geoscience Australia / Digital Atlas — NOT USABLE

`VERIFIED`: `services.ga.gov.au/gis/rest/services?f=json` → **HTTP 404** with GA's own
branded "decommissioned" page; `/gis/*` sub-paths → HTTP 403.
`digital.atlas.gov.au/server/rest/services?f=json` → HTTP 200 but returns the SPA HTML
shell, not ArcGIS JSON (it is a Hub portal, not a service root). `data.gov.au` filtered to
GA + imagery → 7 results, all CC-BY-4.0 but all marine/geological. ArcGIS Online
`owner:digitalatlas_gov imagery` → `total: 0`. **No national sub-metre ortho exists at
GA/DAA.**

---

### 2.8 Host-name gotcha (resolved by direct test)

Queensland runs two ArcGIS hosts with the *same* service path. `VERIFIED` by me directly:

| Host | Result |
|---|---|
| `spatial-img.information.qld.gov.au/arcgis/rest/services/Basemaps/LatestStateProgram_AllUsers/ImageServer?f=json` | **HTTP 200**, 15,873 B, `serviceDataType=esriImageServiceDataTypeRGB`, `bandCount=3`, `pixelType=U8`, `capabilities=Catalog,Mensuration,Image,Metadata`, `allowCopy=true`, `exportTilesAllowed=true` |
| `spatial-gis.information.qld.gov.au/...` (same path) | **HTTP 200** body `{"error":{"code":499,"message":"Token Required"}}` |

**Use `spatial-img`.** The `-gis` host is token-gated and will look like a dead end.

---

## 3. AWS Open Data Registry sweep

Method `VERIFIED`: pulled the machine-readable source of truth —
`https://github.com/awslabs/open-data-registry/archive/refs/heads/main.tar.gz` (2,341,064 B),
extracted **1,176 `datasets/*.yaml`**, grepped locally. Cross-checks: filename patterns;
free-text `aerial|orthophoto|orthoimage`; tag `- aerial imagery`; every ARN in
`ap-southeast-2|sa-east-1|af-south-1`; every bucket named `au-|nz-|za-|br-|cl-|ar-|sa-`.

**Headline: `nz-imagery` is the only sub-metre aerial ortho bucket in the entire registry
for the southern hemisphere.** There is no `au-*` bucket, no Digital Earth Australia imagery
bucket, no Geoscience Australia / ELVIS bucket, and no African or South American aerial
ortho bucket in ODR at all. The exhaustive `aerial|ortho` × southern-country cross-check
returns only `nz-imagery` plus five NASA historic-campaign datasets (`nasa-safari-2000`,
`nasa-lba-eco`, `nasa-cms`, `nasa-nacp`, `nasa-vegetation` — scanned film and field photos,
not usable).

| Dataset | Bucket | Region | Licence | Req-pays | Anon list | Sub-m RGB? |
|---|---|---|---|---|---|---|
| **NZ Imagery (LINZ)** | `nz-imagery` | ap-southeast-2 | **CC-BY-4.0** | no | **200** `VERIFIED` | **YES — the target** |
| NZ Elevation (LINZ) | `nz-elevation` | ap-southeast-2 | CC-BY-4.0 | no | **200** `VERIFIED` | no (1 m DEM/DSM) |
| NZ Coastal Elevation | `nz-coastal` | ap-southeast-2 | CC-BY-4.0 | no | **200** `VERIFIED` | no (1 m DEM) |
| SpaceEye-T VVHR Open Data | `st-vvhr-opendata` | us-west-2 | CC-BY-4.0 | no | **200** `VERIFIED` | 25 cm but **satellite** |
| PMSP São Paulo LiDAR | `ept-m3dc-pmsp`, `laz-m3dc-pmsp` | sa-east-1 | GPL-3.0 | no | **200** `VERIFIED` | no (point cloud) |
| Amazonia-1 / INPE | `brazil-eosats` | us-west-2 | CC-BY-**SA**-3.0 | false | **200** `VERIFIED` | no (WFI ~64 m) |
| Brazil Data Cubes (INPE) | `bdc-sentinel-2` | us-west-2 | mixed CC-BY-SA | false | **403** `VERIFIED` | no, deprecated |
| OpenAerialMap (HOT) | `oin-hotosm` | us-east-1 | CC-BY-4.0 | n/a | **403** `VERIFIED` | see below |

Anonymous ranged-GET confirmations:
- `nz-elevation/.../dem_1m/2193/AY30_10000_0405.tiff` → **HTTP 206**,
  `image/tiff; application=geotiff; profile=cloud-optimized`, `bytes 0-1023/553736`.
  Same LINZ STAC layout as `nz-imagery`. **A clean DSM/DEM twin for our NZ tiles.**
- `st-vvhr-opendata/.../ST1_20250917_002511_ORT_SSI1_001.zip` → **HTTP 206**,
  `application/zip`, 676,256,453 B. **Not COG** — per-scene ZIPs, so no windowed range
  reads. Southern hits are real but ad-hoc and scattered (Brisbane, Broome, Cairns, Hobart,
  Garden Island; Chubut, Corrientes; Cuiabá). 25 cm, CC-BY-4.0 with a derivative-works
  citation clause. Legitimate supplementary VHR satellite; not a national ortho substitute.
- **OpenAerialMap**: S3 listing is 403, but the API is open. `api.openaerialmap.org/meta`
  → 200; South Africa bbox query → 200, `"license":"CC-BY 4.0"`, `"found":58`. Ranged GET on
  an object → **206**, `image/tiff`, 16,880,107 B. Caveat: the southern hits are erf-level
  **drone** mosaics (2–10 cm, local CRS), not nadir national ortho — heterogeneous
  acquisition geometry, so a poor fit for a consistent SR corpus, though CC-BY-4.0 and
  programmatically enumerable if we ever want oddball morphology.

**Net effect: there is no bulk-file route to southern-hemisphere sub-metre aerial ortho
other than `s3://nz-imagery`.**

---

## 4. South Africa / Chile / Brazil / Argentina

Short answer: **no.** All four fail. Two have technically working anonymous sub-metre
routes that are blocked purely on licence — worth a permission request only if the corpus
later needs African or South American representation.

**South Africa — NOT USABLE nationally.** NGI's 0.25 m national ortho exists and is even
served anonymously via the OSM-hosted tile layer
`https://aerial.openstreetmap.org.za/layer/ngi-aerial/{z}/{x}/{y}.png` (`VERIFIED` HTTP 200,
`image/png`, 120,614 B at z18). **The licence kills it**: the OSM chef recipe carries
`State Copyright © 2026 Chief Directorate: National Geo-spatial Information` — an
all-rights-reserved Crown assertion with a *bilateral OSM-tracing permission*, not an open
licence. NGI's portal (`ngigeoportal.dlrrd.gov.za`, HTTP 200) is an ERDAS APOLLO
"Clip-Zip-Ship" app behind a login — click-through, not bulk. `www.ngi.gov.za` → 503.
The one genuine find is **City of Cape Town**:
`https://cityimg.capetown.gov.za/erdas-iws/ogc/wms/GeoSpatial%20Datasets?service=WMS&request=GetCapabilities`
→ HTTP 200, 321,921 B, declaring `<Fees>None</Fees>` and `<AccessConstraints>None</AccessConstraints>`,
with a multi-temporal stack (`2021Mar`, `2022Jan`, `2023Jan`, `2024`, `2025Jan`, plus
`Aerial Imagery 2014_NGI`). A live GetMap over the CBD returned HTTP 200, PNG 1024×1024 RGB,
2,002,482 B at ~0.33 m/px. Caveat: `AccessConstraints: None` is a server field, **not a
licence grant**, and the NGI-sourced layers inherit the Crown assertion.

**Chile — NOT USABLE.** `geoportal.cl` → HTTP 200 but only a 1,098 B JS shell; scraping it
for any `wms|wmts|geoserver|arcgis/rest` URL yields **zero** matches. `www.ide.cl`,
`sit.bienesnacionales.cl`, `geonodo.bienesnacionales.cl`, `geoportal.bienesnacionales.cl/geoserver/ows`
all → **HTTP 000** (unreachable). IDE Chile's own page states the Bienes Nacionales
platforms are down and being restored. SAF is the Air Force's commercial photogrammetry arm
— paid orders. No reachable programmatic route and no named open licence instrument.

**Brazil — NOT USABLE** (~30 endpoints probed). The one technically-ready target is
**Salvador**: `https://mapeamento.salvador.ba.gov.br/wms?service=WMS&request=GetCapabilities`
→ HTTP 200, `<Fees>Servico Gratuito</Fees>`, `<AccessConstraints>Acesso Publico</AccessConstraints>`,
`MaxWidth/MaxHeight 4096`, `image/tiff` output; a native GetMap returned HTTP 200,
`image/tiff`, 12,599,774 B = exactly 2048×2048 RGB uncompressed at **0.10 m/px**, no auth,
no rate gate — a textbook scriptable route over 415 km². **The licence blocks it**: the
official metadata PDF states verbatim *"Fica impedido o usuário de comercializar os dados
adquiridos ou pesquisados"* — an explicit non-commercial clause. Everything else fails on
the route side: São Paulo GeoSampa serves only ortho **tile-index vectors** (no rasters),
its GWC WMTS is 403, and pixel download is behind a PRODAM WAF + CAPTCHA; DataGeo SP has no
orthoimagery layers and EMPLASA is dissolved; Santa Catarina's 0.39 m survey has no live
host (`sigsc.sc.gov.br` → 503) and the INDE-cascaded layer returns a constant 4,406 B blank
PNG at every bbox; Paraná is entirely down; IBGE serves only Mapa Índice Digital footprint
vectors. Brazil also has no national CC-BY equivalent — Decreto 8.777/LAI guarantees
*access*, and producers routinely bolt non-commercial clauses on top.

**Argentina — NOT USABLE.** The licence is genuinely excellent and the data simply is not
there. `https://wms.ign.gob.ar/geoserver/ows?service=WMS&request=GetCapabilities&version=1.3.0`
→ HTTP 200, 324,202 B, `<Fees>none</Fees>` and an `<AccessConstraints>` that explicitly
grants the right to *"copiar, analizar, reprocesar, reutilizar y redistribuir libremente"*
under Ley 27.275. But grepping every `<Name>`/`<Title>` for `orto|aerofoto|imagen|satelit`
returns only four vector layers about **air transport** infrastructure. IGN publishes a
cartographic basemap, not sub-metre aerial ortho.

---

## 5. Native COG vs rendered tile cache — explicit call-out

| Source | Delivery | Fidelity |
|---|---|---|
| **NZ `s3://nz-imagery`** | **Native COG, EPSG:2193, lossless WebP full-res, 512px tiles, 6 overview levels** | **Full. No resampling, no reprojection, no lossy re-encode.** |
| QLD ImageServer | Mosaic dataset; `exportImage` bypasses the z20 cache; `format=tiff` lossless | Near-native. Resampled to the requested grid, but pixels are read from source and can be lossless. |
| NSW MapServer | Rendered Web-Mercator JPEG cache; no ImageServer; native side token-gated | Degraded. Reprojected to EPSG:3857 + double JPEG compression. |
| VIC WMTS | Rendered Web-Mercator/VicGrid PNG cache, z20 floor | Degraded (PNG container, but the cache itself is resampled). |
| TAS / SA | Rendered caches | Degraded — moot, licences fail. |
| LINZ Basemaps / LDS WMTS | Rendered Web-Mercator WebP/JPEG cache | Degraded — moot, S3 COGs are strictly better and need no key. |

**Only New Zealand gives us native-grid, losslessly-compressed source pixels.** Everything
else is at best a resampled export and at worst a double-compressed Web-Mercator cache.
For an SR/upscaling corpus where the HR reference defines the target, this distinction is
not cosmetic — it is the whole point.

---

## 6. Ranked routes

| # | Source | Route | Licence | Credential | Cost | Native vs rendered | Status |
|---|---|---|---|---|---|---|---|
| 1 | **NZ — LINZ** | `s3://nz-imagery` (HTTPS, STAC + COG) | **CC-BY-4.0 Intl** | **none** | **$0** | **Native COG, EPSG:2193, lossless WebP** | `VERIFIED` |
| 2 | QLD — DNRM | `spatial-img…/LatestStateProgram_AllUsers/ImageServer/exportImage` | CC-BY-4.0 (3.0-AU in one record) | none | $0 | Near-native; `format=tiff` lossless | `VERIFIED` |
| 3 | NZ — LINZ elev. | `s3://nz-elevation` (DSM/DEM sidecar) | CC-BY-4.0 Intl | none | $0 | Native COG | `VERIFIED` |
| 4 | NSW — Spatial Services | `maps.six.nsw.gov.au/…/NSW_Imagery/MapServer` | CC-BY-3.0-AU, `isopen:False` | none | $0 | **Rendered WebMerc JPEG cache** (double-compressed) | `VERIFIED` |
| 5 | SpaceEye-T | `s3://st-vvhr-opendata` | CC-BY-4.0 | none | $0 | Ortho GeoTIFF **inside per-scene ZIPs** — no range reads | `VERIFIED` |
| 6 | OpenAerialMap | `api.openaerialmap.org/meta` | CC-BY-4.0 | none | $0 | Native TIFF, but **drone** mosaics, non-nadir, local CRS | `VERIFIED` |
| 7 | VIC — Vicmap | `base.maps.vic.gov.au` WMTS | **"an access fee is required"** | none (but fee asserted) | ? | Rendered cache, z20 floor | `VERIFIED` |
| 8 | Cape Town | `cityimg.capetown.gov.za` WMS | unclear; NGI Crown © on some layers | none | $0 | Rendered, ~0.33 m/px | `VERIFIED` |
| 9 | Salvador BR | `mapeamento.salvador.ba.gov.br/wms` | **explicit non-commercial** | none | $0 | Native-res TIFF at 0.10 m/px | `VERIFIED` |
| — | TAS | LISTmap | **CC-BY-NC-ND 3.0 AU** | — | — | — | `VERIFIED` REJECT |
| — | SA | Location SA | **subscribers only** | — | — | — | `VERIFIED` REJECT |
| — | WA | Landgate | **`isopen:false`**, custom | — | — | — | `VERIFIED` REJECT |
| — | GA / Digital Atlas | — | — | — | — | — | `VERIFIED` no sub-metre ortho exists |
| — | ZA national / CL / BR / AR | — | Crown © / no route / NC / no data | — | — | — | `VERIFIED` REJECT |

### Total km² reachable with **no credentials at all**

| Source | Unique km², 0.25–1.0 m, redistributable | Confidence |
|---|---:|---|
| NZ `s3://nz-imagery` | **299,705** (270,486 from surveys ≥2015) | `VERIFIED`, measured by footprint union |
| QLD ImageServer (10 cm urban bucket) | ~48,646 | `VERIFIED` by agent, from footprint geometries |
| NSW (licence caveat) | ~800,000 statewide @ 50 cm | `DOCUMENTED` only |
| **Clean total (NZ + QLD, no licence caveats)** | **≈ 348,000 km²** | |

Against a requirement of 39,322 km², New Zealand alone over-delivers by **7.6×** without a
single credential, and by **6.9×** if we restrict to surveys from 2015 onward.

---

## 7. Recommendation

**Take the whole 39,322 km² southern block from `s3://nz-imagery`. Do not use anything else.**

Rationale:

1. **It is the only bulk-file route in the southern hemisphere.** Everything else — QLD,
   NSW, VIC, Cape Town, Salvador — is request-per-crop OGC/ArcGIS. For 39,322 km² that is
   millions of HTTP round-trips against someone's rendering tier. S3 + COG range reads are
   the same access pattern our Slovenian GURS static-index pipeline already uses.
2. **It is the only source giving native-grid, losslessly-compressed pixels.** EPSG:2193
   projected native CRS, lossless WebP at full resolution, 512 px tiles, 6 overview levels.
   For an SR corpus where HR *is* the target, a double-compressed Web-Mercator cache would
   contaminate the reference.
3. **The licence is unambiguous and machine-checkable** — CC-BY-4.0 International on all
   309 modern collections, with the per-survey licensor available programmatically from
   `providers[]`. No NC, no SA, no fee assertion, no `isopen:False` ambiguity, no
   token-gated sibling host. Compare QLD (two licence versions), NSW (three), VIC (fee).
4. **Zero credentials and zero cost**, with no key expiry, no 1M-tiles/month ceiling, and
   no revocation clause hanging over the pipeline.
5. **The seasonality inversion is exactly what the block is for** — an Oct–Apr austral
   flying season means peak leaf-on in the calendar months where Slovenia is leaf-off or
   snow-covered, breaking the month/phenology confound in the v4 temporal work.
6. **Morphological outliers are abundant and absent from Slovenia** — fiords, braided
   rivers, active volcanic ring plains, schist tors, temperate rainforest, karst,
   drowned-valley sounds.

**Concrete selection** (§1.7): seven regional surveys, all at **0.25 m**, all flown
**2021–2025**, capped at 6,500 km² per region for diversity — **39,322 km² for ≈ 745 GB**.

S3 prefixes to pull:
```
s3://nz-imagery/southland/southland_2023_0.25m/rgb/2193/
s3://nz-imagery/canterbury/…_0.25m/rgb/2193/
s3://nz-imagery/hawkes-bay/…_0.25m/rgb/2193/
s3://nz-imagery/taranaki/…_0.25m/rgb/2193/
s3://nz-imagery/marlborough/…_0.25m/rgb/2193/
s3://nz-imagery/wellington/…_0.25m/rgb/2193/
s3://nz-imagery/tasman/…_0.25m/rgb/2193/
```
(exact prefixes regenerate from `catalog.json`; the selection script is in the scratchpad)

**Implementation notes**
- Port the tile-ID decoder (§1.2) into the repo — it gives per-tile EPSG:2193 geometry with
  zero network calls, the NZ analogue of our TTN5 formula. Validated 45/45 and 551,388/551,388.
- Per-tile capture dates come free from `start_datetime`/`end_datetime` in the item JSON and
  the collection temporal interval — no CAS-year-style inference needed.
- Emit a `licensor` field per crop from `providers[roles=licensor]` and ship a NOTICE file.
  This is the only compliance obligation and it is fully automatable.
- Tiles are 4-band RGB**A**; the alpha channel marks nodata at survey edges. Reject crops
  with any alpha < 255 rather than treating it as a colour band.
- Source is 0.25 m; our band target may want 0.5 m — downsample from native rather than
  requesting a coarser survey, to keep the MTF consistent.
- Optional: pull matching `s3://nz-elevation` DSM tiles as a height prior for coregistration.

**Do not** add NSW, VIC, Cape Town or Salvador without written licence clearance. **Do**
consider QLD as a second, independent block later — it is genuinely usable, adds subtropical
and mining/rangeland morphology, and its mosaic catalog gives clean per-scene dates — but it
is a separate ingest path (OGC request-per-crop) and should not be mixed into this milestone.
