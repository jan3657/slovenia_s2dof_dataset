# Alpine block: open-licence sub-metre orthophoto source registry

Research date: **2026-07-30**. All HTTP results below were produced by `curl` from the
project host on that date unless tagged DOCUMENTED/UNVERIFIED.

Tags:
- **VERIFIED** — I ran the request now and pasted the observed status/bytes.
- **DOCUMENTED** — I read the publisher's page today but did not exercise the route.
- **UNVERIFIED** — inferred, not confirmed.

Environment note: outbound traffic goes through an HTTPS proxy. A few hosts return
`curl: (56) Received HTTP code 503 from proxy after CONNECT` — that is the proxy refusing
the host, **not** evidence the host is down. Affected here: `egp.gu.gov.si`,
`geoservices.regione.fvg.it`, `geoservices.provincia.bz.it`, `gis2.provinz.bz.it`.

---

## 0. Headline: the GSD admission rule is the binding constraint, not licensing

| Source | Native GSD |
|---|---|
| SI DOF050 | 0.50 m |
| CH SWISSIMAGE 10cm | 0.10 m |
| AT Tirol / Styria / Salzburg | 0.20 m |
| IT FVG / Südtirol / Veneto | 0.20 m |

Under a strict `native_gsd ∈ [0.25, 1.0]` admission rule **only Slovenia's DOF050 passes**
(~20,271 km²). Every other route in this block is 0.10–0.20 m and would be rejected on the
*fine* side. That is almost certainly not the intent of the rule — the rule exists to keep
out imagery too coarse to be a super-resolution target, and 0.1–0.2 m is strictly better
information than 0.5 m.

**Recommendation:** restate the rule as `native_gsd ≤ 1.0 m`, plus a mandatory
`resample_to_working_gsd = 0.5 m` step recorded per tile (`native_gsd`, `working_gsd`,
`resample_kernel`). Otherwise the block collapses to Slovenia alone and 52,429 km² is
unreachable.

---

## 1. Slovenia — GURS

### 1.1 NEW: native per-sheet GeoTIFF download, anonymous — **VERIFIED**

The `Javni vpogled` (JV) viewer has an undocumented but **unauthenticated** JSON API that
returns a full DOF050 sheet as a native GeoTIFF. Discovered by reading
`https://ipi.eprostor.gov.si/jv/assets/config/env.local.json` (HTTP 200), key `api.getWcsUrl`.

**Step 1 — sheet index (WFS, anonymous):**

```
GET https://ipi.eprostor.gov.si/wfs-si-gurs/wfs
    ?service=WFS&version=2.0.0&request=GetFeature
    &typeNames=SI.GURS.DTS:PS_LIST5
    &outputFormat=application/json&srsName=EPSG:3794&REFERER_APP_CODE=JV
```
→ **HTTP 200**, `application/json`. `numberMatched: 3264`, `crs EPSG::3794`,
collection bbox `[374000, 31000, 623750, 196000]`.
Feature properties: `NOMENKLA` (e.g. `"D0642"`), `SEKCIJA`, `LETO_SNEMANJA` (e.g. `"2024"`),
plus a 2250 × 3000 m polygon. **This gives per-sheet survey year for free.**

**Step 2 — download the sheet:**

```
POST https://ipi.eprostor.gov.si/jv-api/v1/download-dof
Content-Type: application/json
{"bbox":[434750,100000,437000,103000],"nomenkla":"D0642"}
```
→ **HTTP 200**, `Content-Type: image/tiff`,
`Content-Disposition: attachment; filename=DOF-20260730-D0642`,
**113,247,476 bytes in 9.77 s**. No cookie, no token, no Referer needed.

`rasterio` on the result:
```
crs        EPSG:3794
count      4      dtypes ('uint8','uint8','uint8','uint8')
shape      (6000, 4500)
transform  0.50, 0, 434750 / 0, -0.50, 103000
bounds     (434750, 100000, 437000, 103000)
colorinterp (red, green, blue, alpha)
```
6.75 km² per request at 0.5 m native. 3264 sheets ≈ 22,032 km² of sheet coverage.

Rejecting a bad `nomenkla` gives `HTTP 400 {"message":"nepravilen parameter: nomenkla"}` —
so the server validates the sheet name against its own index.

**Route type: NATIVE (GeoTIFF, EPSG:3794, 0.5 m, uncompressed).**

### 1.2 4th band is ALPHA, not NIR — **VERIFIED and refined**

`numpy.unique(band4)` on the downloaded sheet returns **`[0, 255]`**, not a constant 255.
It is a genuine data-footprint mask (0 = outside the flown/valid area, 255 = valid), not an
opaque filler and definitely not NIR. Bands 1–3 span the full 0–255 range.

**Consequence for the pipeline:** band 4 must be read as a validity mask and crops with any
`band4 == 0` pixel should be rejected, not silently treated as black imagery. This is a
*stronger* statement than "constant opaque alpha".

### 1.3 The JGP bulk portal — **VERIFIED negative**

`https://ipi.eprostor.gov.si/jgp/` is an Angular app over
`https://ipi.eprostor.gov.si/jgp-service-api` (anonymous).
`GET /display-views/groups` → HTTP 200, 192,835 bytes.

- Group **78 "Orthophoto / Ortofoto"**: `composite-products` → `[]`, `files` → `[]`.
  Its `mapJson` says: `{"link":"Orthophoto sheet DOF050","date":"October 2025",
  "format":"GeoTiff","url":"https://ipi.eprostor.gov.si/jv/?map=jgp"}` — i.e. **JGP has no
  bulk ortho archive; it deliberately redirects to the per-sheet JV route in §1.1.**
- Group **281 "Geolocation files for orthophoto"** *does* have a file. Anonymous flow:
  `GET /display-views/groups/281/files/281` → HTTP 200 JSON containing a signed
  `?token=...` URL (short TTL — a replay ~3 min later returned
  `HTTP 500 {"message":"Token expired!"}`). Fetching the fresh token URL immediately →
  **HTTP 200, 805,437 bytes, valid ZIP, 3396 entries, 3304 `.tfw` files**
  (e.g. `DOF050_TFW/A02/A024062E.tfw`, content `0.5 / 0 / 0 / -0.5 / 385250.25 / 45999.75`).

So a full sheet-corner registry is downloadable in one 800 KB request.

### 1.4 Other Slovenian routes

- `https://egp.gu.gov.si/egp/` — **BLOCKED BY PROXY** (503 after CONNECT, 3/3 attempts).
  Cannot confirm or deny; superseded anyway by §1.1.
- `https://ipi.eprostor.gov.si/` redirects to `/auth/` (Keycloak realm `gu-do`), and the JV
  UI config sets `keycloak.onLoad: "login-required"`. **But every API call used above
  succeeded with no token.** The login gate is UI-level only.
- `https://ipi.eprostor.gov.si/javne-datoteke/...` — **HTTP 403** (nginx), directory listing
  disabled. No open file tree.
- INSPIRE view service (from podatki.gov.si): `SI.GURS.ZPDZ:OI.OrthoimageCoverage` at
  `https://ipi.eprostor.gov.si/wms-si-gurs-ins/ows` → GetCapabilities **HTTP 200, 102,734 B**.
  WMS view only.
- **DOF025 (0.25 m) exists but only as a rendered layer.** DTS WMS GetCapabilities
  (`https://ipi.eprostor.gov.si/wms-si-gurs-dts/wms`, HTTP 200, 34,728 B) exposes
  `SI.GURS.ZPDZ:DOF025` ("Ortofoto merila 5000 – DOF025 – raster"),
  `SI.GURS.ZPDZ:DOF025_3857`, `SI.GURS.ZPDZ:DOF050`, `SI.GURS.ZPDZ:DOF050_Z` (historical),
  `PREGLEDNI_OF_008`, `PREGLEDNI_OF_010`. The JV app's `LAYER_CONFIG.DOF_LAYER` is
  `SI.GURS.ZPDZ:DOF025` — **display only**; `download-dof` returns DOF050. No bulk DOF025.

### 1.5 Licence — **VERIFIED**

`https://podatki.gov.si/api/3/action/package_search?q=ortofoto` → HTTP 200.
Dataset `ortofoto`, publisher *Geodetska uprava RS*, field
`"licence": "Priznanje avtorstva (CC BY 4.0)"`,
`"dostopnost_zbirke": "Podatki so javno dostopni in na voljo za dostop in ponovno uporabo"`.
**CC BY 4.0 → research + commercial + redistribution of derivatives OK with attribution.**

---

## 2. Switzerland — swisstopo

### 2.1 STAC + ranged COG — **VERIFIED**

```
GET https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swissimage-dop10
```
→ **HTTP 200**. `summaries.proj:epsg = [2056]`, `summaries.eo:gsd = [2.0, 0.1]`,
temporal `2017-01-01 … 2025-01-01`, spatial bbox `[5.95, 45.82, 10.50, 47.81]`.

```
GET .../ch.swisstopo.swissimage-dop10/items?bbox=8.5,47.36,8.56,47.40&limit=2
```
→ **HTTP 200, 5081 bytes**, 2 features. Each item carries exactly **two** assets:
```
swissimage-dop10_2019_2680-1246_0.1_2056.tif   eo:gsd 0.1
swissimage-dop10_2019_2680-1246_2_2056.tif     eo:gsd 2.0
type: image/tiff; application=geotiff; profile=cloud-optimized
```

**Ranged GET (anonymous):**
```
curl -r 0-1048575 https://data.geo.admin.ch/ch.swisstopo.swissimage-dop10/
      swissimage-dop10_2019_2680-1246/swissimage-dop10_2019_2680-1246_0.1_2056.tif
```
→ **HTTP 206**, `content-range: bytes 0-1048575/63207147`,
**1,048,576 bytes received in 0.30 s**. Plain `HEAD` → HTTP 200, `content-length: 63207147`.

`rasterio` over `/vsicurl/`:
```
crs EPSG:2056  count 3  res (0.1, 0.1)  shape (10000, 10000)
bounds (2680000, 1246000, 2681000, 1247000)   # exactly 1 × 1 km
compress jpeg  block 256×256  overviews [2, 4, 8, 16, 32]
```
**Route type: NATIVE COG, EPSG:2056 (LV95), 1 km² tiles, internal JPEG + pyramids.**
Overview level 2 = 0.2 m, level 4 = 0.4 m — a 0.4 m read is one cheap range request.

### 2.2 The 0.25 m question — **VERIFIED, and it is a real problem**

I paged the **entire** STAC collection list (`?limit=100` followed to exhaustion,
**502 collections**). Only two match imagery:

| Collection | licence field | eo:gsd | proj:epsg |
|---|---|---|---|
| `ch.swisstopo.swissimage-dop10` | `proprietary` | `[2.0, 0.1]` | 2056 |
| `ch.swisstopo.swissimage` | `proprietary` | `[0.5]` | **3857** |

- There is **no 0.25 m asset anywhere in the STAC API.** I also checked an alpine item
  (`bbox=7.7,45.95,7.8,46.05`, Zermatt): `swissimage-dop10_2017_2620-1088` still exposes
  only 0.1 and 2.0. The "25 cm over the Alps" in the collection description refers to the
  *capture* GSD; the delivered raster grid is 0.1 m everywhere.
- `ch.swisstopo.swissimage` is **NOT** a native alternative. Its own description:
  *"Once a year, a copy of the WMTS tile pyramid is made available for download in JPEG
  format and in the Web Mercator coordinate system (EPSG:3857) up to zoom level/tile matrix
  18 (0.5 m resolution)."* Its single item has one asset:
  `ch.swisstopo.swissimage_3857_0.5.tar` (`application/x-tar`). That is a **RENDERED
  Web-Mercator JPEG cache in a tarball** — exactly what we are trying to avoid, even though
  its 0.5 m GSD would satisfy the admission rule. Do not use it.

**So: Switzerland is admissible only if the rule permits GSD < 0.25 m.** Under the literal
`[0.25, 1.0]` rule, 41,291 km² of the best-quality data in the block is excluded on a
technicality while a rendered 3857 JPEG pyramid of the same imagery would be admitted.

**Flag this to the spec owner.**

### 2.3 Licence — **DOCUMENTED** (swisstopo terms of use, read 2026-07-30)

STAC reports `"license": "proprietary"`, which is a STAC-metadata artefact (no SPDX id),
**not** a restriction. The governing instrument is swisstopo's *Terms of use for free
geodata and geoservices* (Geoinformation Act / Geoinformation Ordinance, free open data
since 1 March 2021), whose operative sentence is:

> "The free geodata and geoservices of swisstopo may be used, distributed and made
> accessible. Furthermore, they may be enriched and processed and also used commercially."

Attribution required: `©swisstopo` / "Federal Office of Topography swisstopo" /
"Bundesamt für Landestopografie swisstopo".

This is **not** a Creative Commons instrument — it is a Swiss statutory open-data licence.
It explicitly grants distribution, processing (derivatives) and commercial use, so it
satisfies all three of our requirements, but our licence table must record it under its own
name (`swisstopo-free-geodata`), not as CC-BY.

---

## 3. Austria

### 3.1 Tirol — **VERIFIED, best Austrian route**

ArcGIS discovery: `https://gis.tirol.gv.at/arcgis/rest/services?f=json` → HTTP 200, folders
`["Basis","HIK","INSPIRE","Service_Extern","Service_Public","Utilities"]`.
`Service_Public/orthofoto` (MapServer) reports `supportedExtensions: "WCSServer, WMSServer"`,
`spatialReference wkid 31254`, layers `Aktuell_RGB`, `Aktuell_CIR`, `2022`, `2019_2021`, …
down to `1940`.

**WCS GetCapabilities:**
```
https://gis.tirol.gv.at/arcgis/services/Service_Public/orthofoto/MapServer/WCSServer
  ?service=WCS&version=1.0.0&request=GetCapabilities
```
→ **HTTP 200, 9072 bytes**. Coverages: `orthofoto, Aktuell_RGB, Aktuell_CIR, 2022,
2019_2021, 2016_2018, 2013_2015, 2009_2012, 2004_2009, 1999_2004, 1970_1982, 1949_1954, 1940`.
`<fees>none</fees>`, and verbatim:

> `<accessConstraints>Es gelten die Nutzungsbedingungen für OGD Daten des Landes Tirol:
> https://www.tirol.gv.at/data/nutzungsbedingungen/ (Creative Commons Namensnennung 4.0) /
> Conditions for the use of OGD data apply: ... (Creative Commons Attribution 4.0)
> </accessConstraints>`

**DescribeCoverage(Aktuell_RGB)** → HTTP 200:
`nativeCRSs EPSG:31254`; `offsetVector 0.2`; grid `1136913 × 640373`;
envelope `(-21250, 164232) … (206132.8, 292306.8)`; `supportedFormats nativeFormat="GeoTIFF"`;
3 bands.

**GetCoverage live test:**
```
...?service=WCS&version=1.0.0&request=GetCoverage&coverage=Aktuell_RGB
   &crs=EPSG:31254&bbox=78000,236000,78200,236200&width=1000&height=1000&format=GeoTIFF
```
→ **HTTP 200, 3,147,591 bytes, image/tiff, 0.71 s**.
`rasterio`: `crs EPSG:31254 (MGI / Austria GK West), count 3, uint8, res (0.2, 0.2),
bounds (78000, 236000, 78200, 236200)`, band means `[128.1, 136.5, 123.7]` (real imagery).

**Route type: NATIVE (WCS GeoTIFF in EPSG:31254 at native 0.2 m). Licence CC BY 4.0.
No credential.** ~12,648 km².

### 3.2 Styria — **VERIFIED**

Image service catalogue: `https://gis.stmk.gv.at/image/rest/services/OGD_DOP?f=json`
→ HTTP 200, 32 ImageServers including `Orthofotos_akt`, `Flug_2022_2024_RGB`,
`Flug_2019_2021_RGB`, `Falschfarben_*` (CIR), `SW_1994_2001`.

`OGD_DOP/Orthofotos_akt/ImageServer?f=json` → HTTP 200:
```
description   "Orthofotos, aktueller Stand - gesamte Steiermark, RGB 3-bändig,
               20 cm Auflösung, Stand: 26.04.2024"
pixelSizeX    0.2      bandCount 3     pixelType U8
spatialReference {'wkid': 32633}       capabilities Catalog,Mensuration,Download,Image,Metadata
copyrightText "© Land Steiermark // GIS-Steiermark"
maxImageWidth 15000    maxImageHeight 4100   (on Flug_2019_2021_RGB)
```

**exportImage live test:**
```
https://gis.stmk.gv.at/image/rest/services/OGD_DOP/Orthofotos_akt/ImageServer/exportImage
  ?bbox=534000,5210000,534400,5210400&bboxSR=32633&imageSR=32633
  &size=2000,2000&format=tiff&pixelType=U8&interpolation=RSP_NearestNeighbor&f=image
```
→ **HTTP 200, 12,585,903 bytes, image/tiff, 1.36 s**.
`rasterio`: `crs EPSG:32633, count 3, res (0.2, 0.2), bounds (534000, 5210000, 534400, 5210400)`,
band means `[111.5, 122.4, 120.4]`.

WCS mirrors also exist per flight period, e.g.
`https://gis.stmk.gv.at/image/services/OGD_DOP/Flug_2019_2021_RGB/ImageServer/WCSServer?request=GetCapabilities&service=WCS`
(**DOCUMENTED**, from the Land Steiermark service page).
Tile download UI: `https://gis.stmk.gv.at/atlas2/ogd_download.html?thema=dop` (**DOCUMENTED**);
per that page the original GeoTIFFs are in MGI/GK M31/M34 (EPSG:31255/31256) from 2023 on,
and served in EPSG:32633.

Licence — **DOCUMENTED** (`https://data.steiermark.at/cms/ziel/95633648/DE/`, read today):
**CC BY 4.0**, required attribution string
`"Datenquelle: CC-BY-4.0: Land Steiermark - data.steiermark.gv.at"`.

**Route type: NATIVE (ArcGIS ImageServer exportImage → GeoTIFF, EPSG:32633, 0.2 m).
No credential.** ~16,401 km².

### 3.3 Salzburg — **VERIFIED (partial)**

`https://service.salzburg.gv.at/arcgis/rest/services?f=json` → HTTP 200. Relevant:
`Orthofoto_Land_Salzburg`, `Orthofoto_CIR_Land_Salzburg`, `HistOrthofotos_Land_Salzburg`,
`OrthofotoHintergrund_Land_Salzburg`.

`Orthofoto_Land_Salzburg/MapServer?f=json` → HTTP 200:
`spatialReference wkid 31258 (MGI / Austria GK M31)`, `capabilities Map,Query,Data`,
`maxImageWidth/Height 4096`, layers `Orthofotos 2025`, `Orthofotos 2024`, … each with
`Boundary / Footprint / Image` sublayers. `fullExtent (352500, 199000) … (501250, 325000)`.

**export live test:**
```
.../MapServer/export?bbox=428000,298000,428200,298200&bboxSR=31258&imageSR=31258
   &size=1000,1000&format=tiff&f=image
```
→ **HTTP 200, 1,911,155 bytes**, real imagery (band means `[116.7, 114.0, 112.8]`, 4th band
alpha = 255).

**Caveat (VERIFIED):** ArcGIS `MapServer/export?format=tiff` returns a TIFF **without an
embedded geotransform** — `rasterio` reports `crs None`. The georeference must be
reconstructed from the requested `bbox`/`imageSR`. Usable, but the writer must stamp the
CRS itself. It is a `MapServer` (rendered map draw), not an `ImageServer` — treat as
**RENDERED-but-in-native-CRS at requested resolution**, one notch below Tirol/Styria.
No WCS extension advertised.

Licence: **UNVERIFIED** — no `copyrightText`, and I did not reach a Salzburg OGD terms page.
Do not build this route until the licence is confirmed. ~7,154 km² at stake.

### 3.4 Other provinces

- **Vorarlberg** — `https://vogis.cnv.at/geoserver/ows?service=WMS&request=GetCapabilities`
  → **HTTP 200, 3,213,164 bytes**, `<Fees>NONE</Fees> <AccessConstraints>NONE</AccessConstraints>`.
  But the only ortho-ish layer names are **metadata/index vectors**
  (`orthofoto_metadaten_grp`, `ef2005_luftbildmittelpunkte` … `ef2025_luftbildmittelpunkte`,
  `siedlung_orthofoto_2001`) — I found **no raster ortho coverage layer** in this GeoServer.
  **VERIFIED negative** for this endpoint; the raster is presumably elsewhere. ~2,601 km².
- **Carinthia (KAGIS)** — `https://gis.ktn.gv.at/arcgis/rest/services?f=json` → HTTP 200 but
  only `{"folders":["INSPIRE","tilecache","Utilities"], "services":[{"geoland2014"}]}`.
  `/OGD/` → HTTP 500; `/arcgis/rest/services/OGD` → `{"error":{"code":404}}`.
  **VERIFIED negative** — no public ortho REST/WCS on this host. ~9,536 km².
- **Lower Austria, Upper Austria, Burgenland, Vienna** — scanned
  `gis.noe.gv.at`, `geodaten.noe.gv.at`, `e-gov.ooe.gv.at`, `doris.ooe.gv.at`,
  `geodaten.bgld.gv.at` for `/arcgis/rest/services?f=json` and `/geoserver/ows`;
  **none returned HTTP 200**. `data.wien.gv.at/katalog/luftbild.html` → HTTP 404.
  `data.noe.gv.at` and `data.ooe.gv.at` resolve to HTML landing pages only.
  **UNVERIFIED** — these provinces likely have routes, but not at the conventional paths.
  ~35,548 km² unexplored.
- **National catalogue data.gv.at** — the portal is now an SPA. `/api/3/action/package_search`
  → HTTP 404 (CKAN API is gone). `https://www.data.gv.at/api/hub/repo/datasets` → **HTTP 200
  JSON**, but it returns an unfiltered list of dataset URLs and **ignores `?q=` and `?query=`**
  (identical output for both). `/api/hub/search/datasets?q=` → HTTP 400,
  `/api/hub/repo/datasets/search` → HTTP 404, `/api/hub/repo/facets` → HTTP 404.
  **I did not find a working full-text search API.** Province-by-province probing was more
  productive and is what §3.1–3.4 rest on.
- **basemap.at `bmaporthofoto30cm`** — unchanged from our prior probe: RENDERED EPSG:3857
  cache, watermark at z17–z18, clean z19–z20. Keep as fallback only.

---

## 4. NE Italy

### 4.1 Friuli-Venezia Giulia — **VERIFIED**

```
https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows
   ?request=GetCapabilities&service=wms&version=1.3.0
```
→ **HTTP 200, 26,737 bytes**. `<Fees>NONE</Fees> <AccessConstraints>NONE</AccessConstraints>`.

Layer names: `trueorto_FVG_1720` (Title *"TrueOrtofoto FVG 2020"*, keywords `WCS`, `ECW`),
`ortofoto2012`, plus `CTRN5000`, `CRN25000`, `DBT_*_Raster`, `Hillshade*`.
Advertised CRS: `EPSG:25833, EPSG:32633, EPSG:3045, EPSG:3004, EPSG:6708, EPSG:900913,
EPSG:4326, CRS:84`.
Formats include `image/geotiff`, `image/geotiff8`, `image/tiff`.

**GetMap live test (native UTM33N):**
```
...&request=GetMap&layers=trueorto_FVG_1720&crs=EPSG:32633
   &bbox=372000,5104000,372200,5104200&width=1000&height=1000&format=image/geotiff
```
→ **HTTP 200, 3,001,380 bytes, image/geotiff, 3.80 s**.
`rasterio`: `crs EPSG:32633, count 3 (no alpha), res (0.2, 0.2),
bounds (372000, 5104000, 372200, 5104200)`, band means `[199.6, 192.0, 172.1]`.

Note the layer is a **true ortho** (buildings rectified to nadir, not just terrain) — this is
a *better* nadir guarantee than a standard DTM ortho.

**Route type: RENDERED WMS GetMap, but it honours the native CRS at native 0.2 m and
returns a properly georeferenced 3-band GeoTIFF — functionally equivalent to WCS.**
Source raster is ECW (per the layer keywords), served through GeoServer.
`Service WCS is disabled` was not tested on this host; the keyword `WCS` on the layer
suggests it may be enabled — worth one more probe before building.

Licence — **DOCUMENTED**: **Italian Open Data Licence 2.0 (IODL 2.0)**, adopted by RAFVG
under art. 4 c.4 of Regional Law 7/2014. IODL 2.0 is an attribution-only, share-alike-free
licence permitting reproduction, distribution, modification, extraction and **commercial
use**. → satisfies all three requirements. ~7,932 km².

### 4.2 Alto Adige / Südtirol — **VERIFIED**

The ortho is **not** in `geoservices1/2/3.civis.bz.it/geoserver` (I pulled all three
GetCapabilities: 1,072,621 / 200,419 / 506,631 bytes — no ortho layers; those workspaces are
civil protection, cadastre, base map). `geoservices9.civis.bz.it/geoserver/wcs` (HTTP 200,
30,606 B) exposes only elevation + 1995/2007 topo maps.

It lives on the **MapProxy WMTS**:
```
https://geoservices.buergernetz.bz.it/mapproxy/service?SERVICE=WMTS&REQUEST=GetCapabilities
```
→ **HTTP 200, 88,277 bytes, application/xml**.

38 orthophoto layers, e.g.
`p_bz-Orthoimagery:Aerial-2023-RGB`, `-2023-CIR`, `-2020-RGB`, `-2020-CIR`, `-2017-RGB`,
`-2014-RGB/CIR`, `-2024-EtschAdige-RGB`, `-2023-Glaciers-RGB`, plus a municipal series
`gvcc-Orthoimagery:Aerial-2000-RGB` … `Aerial-2024-RGB`.

**Crucially the TileMatrixSets are `EPSG_25832` and `EPSG_3857` — a native-CRS UTM32N cache
is offered, not just Web Mercator.** `EPSG_25832` matrix set:
`SupportedCRS urn:ogc:def:crs:EPSG:25832`, `TopLeftCorner 449092.4 5424522.8`,
256 × 256 tiles, `MatrixWidth/Height 8192`, and:

| TileMatrix | ScaleDenominator | m/px |
|---|---|---|
| 11 | 2857.14 | 0.8 |
| 12 | 1428.57 | 0.4 |
| **13** | **714.29** | **0.2** |
| 14 | 357.14 | 0.1 |

**GetTile live test** (Bolzano, matrix 13, col 4509 row 5322):
```
.../mapproxy/service?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0
   &LAYER=p_bz-Orthoimagery:Aerial-2023-RGB&STYLE=default
   &TILEMATRIXSET=EPSG_25832&TILEMATRIX=13&TILEROW=5322&TILECOL=4509&FORMAT=image/png
```
→ **HTTP 200, 10,930 bytes**, `Content-Type: image/jpeg` (server ignores the requested PNG),
256 × 256 RGB, mean `[125.4, 130.0, 127.6]` — real imagery.

**Route type: RENDERED tile cache, but in the NATIVE CRS (EPSG:25832) on an exact
0.2 m grid aligned to UTM32N.** Materially better than a Web-Mercator cache: no reprojection
resampling, tile corners land on round metre coordinates. JPEG-compressed, so expect
block artefacts — measure fidelity before admitting.

Licence — **DOCUMENTED** (`natura-territorio.provincia.bz.it/it/utilizzo-dei-servizi-web-geografici`,
read today): *"Unless otherwise specified, data are released under the Creative Commons Zero
(CC0)"*, with some datasets under CC-BY. CC0 is maximally permissive. **Action: confirm the
per-dataset licence for `Aerial-2023-RGB` on data.civis.bz.it before shipping** —
`data.civis.bz.it` 302-redirects to an IAM error page for anonymous deep links, so I could
not read the dataset record directly. ~7,398 km².

### 4.3 Veneto — **VERIFIED technically, but LICENCE FAIL**

```
https://idt2-geoserver.regione.veneto.it/geoserver/ows
   ?service=WMS&request=GetCapabilities&version=1.3.0
```
→ **HTTP 200, 1,727,170 bytes**. `<Fees>NONE</Fees> <AccessConstraints>NONE</AccessConstraints>`.
Ortho layers: `rv:ortofoto_agea_2024`, `rv:ortofoto_agea_full_2024`,
`rv:ortofoto_agea_overview_2024`, `rv:Ortofoto2018_Veneto`, `rv:ortofoto_2021`,
`rv:triplesat_ortomosaico_veneto_2021/2022/2023`.

WCS: `service=WCS&version=2.0.1&request=GetCapabilities` → **HTTP 200 but an
ExceptionReport: `"Service WCS is disabled"`.**

WMS GetMap works and is native-CRS-correct:
```
...&layers=rv:Ortofoto2018_Veneto&crs=EPSG:32632
   &bbox=723000,5031000,723200,5031200&width=1000&height=1000&format=image/geotiff
```
→ **HTTP 200, 4,001,392 bytes**, `rasterio`: `crs EPSG:32632, count 4, res (0.2, 0.2),
bounds (723000, 5031000, 723200, 5031200)`, band means `[81.4, 92.5, 76.3, 255.0]`.
(WMS 1.3.0 axis order matters here — the first attempt with N,E order returned an
un-georeferenced all-white 4-band TIFF. Use E,N for EPSG:32632.)

**But the geoportal's terms of use (`idt2.regione.veneto.it/condizioni_utilizzo_geoportale/`,
read today) state verbatim:**

> "I servizi WMS riguardanti le ortofoto digitali Terraitaly™ 'it2000', 'it2000NR' volo 2003
> e 'it2000NR' volo 2006-2007 e le ortofoto digitali a colori AGEA 2012-2015-2018-2021-2024
> possono essere utilizzati **solo per la visualizzazione tramite il Geoportale; è pertanto
> vietata ogni riproduzione, anche parziale, in qualsiasi forma o supporto.**"

That covers **AGEA 2012, 2015, 2018, 2021 and 2024** — i.e. every current Veneto ortho layer
including the `Ortofoto2018_Veneto` I successfully fetched. Reproduction in any form is
prohibited. The general "IODL 2.0 / CC-BY" statement for the geoportal is explicitly
overridden for these datasets.

**→ Veneto is REJECTED on licence.** ~18,345 km² unavailable. Do not build this route.
(The `triplesat_*` satellite mosaics are not aerial and are out of scope anyway.)

### 4.4 Trentino — **VERIFIED negative (so far)**

`https://dati.trentino.it/api/3/action/package_search?q=ortofoto&rows=10` → **HTTP 200**,
`count: 2`, and neither is an orthophoto raster: `GeoCatalogo PAT` (CC BY, links to
`https://siat.provincia.tn.it/geonetwork/srv/ita/csw?request=GetCapabilities&service=CSW`)
and `Carta uso del suolo` (CC0).

`https://siat.provincia.tn.it/geoserver/ows?service=WMS&request=GetCapabilities&version=1.3.0`
→ **HTTP 200, 371,547 bytes**, `<Fees>NONE</Fees> <AccessConstraints>NONE</AccessConstraints>`,
but the only ortho-named layers are **index grids**: `stem:qu_ortofoto_1973`,
`stem:qu_ortofoto_1994`, `stem:qu_ortofoto_2015` (`qu` = *quadro d'unione*). No raster.
`https://siat.provincia.tn.it/` root → HTTP 404.

The real ortho service is presumably behind the CSW catalogue or `webgis.provincia.tn.it`.
**Not found in this pass.** ~6,207 km².

### 4.5 Lombardy — **VERIFIED negative (so far)**

`https://www.cartografia.servizirl.it/arcgis/rest/services?f=json` → **HTTP 200**, folders
`catasto, CESTEC, cultura, CustomPrint, E015, geocensimenti, Intergeo, interventi, opendata,
PRIM, sanita, sipiui, sirbec, sistemiverdi, sport, statistica, trasporti, trasversali,
Utilities, wms, wsGazetteer`. I enumerated `opendata`, `wms`, `catasto`, `E015`, `Intergeo`,
`trasversali`, `sirbec`, `statistica` — the only imagery-adjacent hit is
`Intergeo/DataChItMappaBase` (a base map). **No ortofoto service found on this host.**
`www.cartografia.regione.lombardia.it/arcgis/rest/services` → HTTP 404. ~23,864 km².

---

## 5. Route-type summary

| Route | Native pixels? | Detail |
|---|---|---|
| SI `jv-api/v1/download-dof` | **NATIVE** | GeoTIFF, EPSG:3794, 0.5 m, whole 2250×3000 m sheet |
| SI WMS `SI.GURS.ZPDZ/ows` | RENDERED | GetMap; honours EPSG:3794 |
| CH `swissimage-dop10` COG | **NATIVE** | COG, EPSG:2056, 0.1 m, 1 km², HTTP range |
| CH `ch.swisstopo.swissimage` tar | RENDERED | EPSG:3857 JPEG WMTS pyramid — avoid |
| AT Tirol WCS | **NATIVE** | GeoTIFF, EPSG:31254, 0.2 m |
| AT Styria ImageServer | **NATIVE** | GeoTIFF, EPSG:32633, 0.2 m |
| AT Salzburg MapServer export | RENDERED (native CRS) | TIFF, EPSG:31258, **no embedded geotransform** |
| AT basemap.at WMTS | RENDERED | EPSG:3857, watermark ≤ z18 |
| IT FVG GeoServer GetMap | RENDERED (native CRS, native res) | GeoTIFF, EPSG:32633, 0.2 m, true-ortho |
| IT Südtirol MapProxy WMTS | RENDERED (native CRS grid) | JPEG 256², EPSG:25832, 0.2 m at matrix 13 |
| IT Veneto GeoServer | RENDERED | **licence-rejected** |

---

## 6. Reachability of 52,429 km²

Credential-free, licence-clean, live-verified ground:

| Territory | km² | Status |
|---|---|---|
| Slovenia | 20,271 | NATIVE 0.5 m, CC BY 4.0 |
| Switzerland | 41,291 | NATIVE 0.1 m, swisstopo free-geodata terms |
| AT Tirol | 12,648 | NATIVE 0.2 m, CC BY 4.0 |
| AT Styria | 16,401 | NATIVE 0.2 m, CC BY 4.0 |
| IT FVG | 7,932 | native-CRS GeoTIFF 0.2 m, IODL 2.0 |
| IT Südtirol | 7,398 | native-CRS WMTS 0.2 m, CC0 (confirm per-dataset) |
| **Total (licence-clean)** | **105,941** | |
| — excluding Switzerland | **64,650** | still > 52,429 |
| AT Salzburg | 7,154 | licence UNVERIFIED — hold |
| IT Veneto | 18,345 | **REJECTED, view-only** |
| IT Trentino / Lombardy, AT NÖ/OÖ/Bgld/Wien/Vbg/Ktn | ~77,700 | not found this pass |

**Yes — 52,429 km² is reachable from this block with no credentials at all**, with ~2× headroom,
and still reachable (64,650 km²) even if Switzerland is excluded for being finer than 0.25 m.

**Conditional on:** relaxing the admission rule from `native_gsd ∈ [0.25, 1.0]` to
`native_gsd ≤ 1.0 m` + explicit resample-to-working-GSD. Under the literal rule only
Slovenia (20,271 km²) qualifies and the target is **not** reachable.

## 7. Build order

1. **SI `download-dof`** — native 0.5 m, exactly matches the existing EPSG:3794 / TTN5
   tooling, gives `LETO_SNEMANJA` per sheet for free from the same WFS, and replaces the
   rendered WMS route we are on today. 6.75 km² per 10 s request. Lowest integration risk.
2. **CH swisstopo STAC + ranged COG** — largest single block (41,291 km²), a real COG with
   internal 256² tiling and pyramids, so crop extraction is a range read rather than a full
   sheet download. Resolves the biggest area per unit of engineering.

Then AT Tirol WCS + AT Styria ImageServer (29,049 km², both CC BY 4.0, both trivially
scriptable) as the third increment.

## 8. Open items

- Confirm Salzburg's OGD licence before touching 7,154 km².
- Confirm the per-dataset licence of `p_bz-Orthoimagery:Aerial-2023-RGB` on data.civis.bz.it
  (portal blocks anonymous deep links).
- Probe whether FVG's GeoServer has WCS enabled (layer keyword says `WCS`).
- Find Trentino's and Lombardy's actual ortho raster services (30,071 km² unclaimed).
- Find Lower/Upper Austria, Burgenland, Vienna, Vorarlberg, Carinthia routes (~35,548 km²).
- Measure JPEG-artefact fidelity on the Südtirol WMTS before admitting it.
