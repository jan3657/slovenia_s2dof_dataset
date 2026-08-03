# Filling the `southern` block — source shortlist and honest verdict

Date: 2026-08-03. Read-only research. Nothing in this repo was modified.

Sources of evidence:
- `data/aerial/sources/registry.yaml` (the schema a new source must fit, and the eight release-ready products)
- `Sd35l_aerial_dataset_v1.4.md` §3, §4; `BLOCKERS.md`
- `docs/superpowers/specs/2026-08-01-national-discovery-design.md` §2 and D4 (the measurement that produced 0.76×)
- `/ceph/grid/home/jd3099/projects/aerial_imagery_survey/registry/{AU,NZ,UY,AR,BR,CL,ZA,PE,EC,CO,ID,GLOBAL}/sources.yaml` — read as full nested records, not from the summary tables
- Live read-only requests made 2026-08-03 (listed inline; no imagery downloaded)
- A supply census I ran myself against this repo's own `data/aerial/corpus/strata/built_s_1km.tif`

---

## 0. Executive summary

| Question | Answer |
|---|---|
| Do new sources clear the bar? | **Two.** Queensland SISP (AU) and IDEuy (UY). Everything else in the southern hemisphere fails on licence, credential, GSD, or scale. |
| Can `southern` reach 15%? | **At the 50,000-crop pilot, yes** (2.2× with both promoted). **At the 250,000-crop Tier 1, no** — 0.44×, and there is no open, licence-clean imagery that closes it. |
| Is LINZ salvageable? | **Yes, decisively.** The spatial index exists and is keyless. The 2,105-item walk is replaceable by **one 247 KB GET**. This is worth more than either new source. |

---

## 1. The measurement, restated so the numbers are comparable

The block quota is not raw land area. Per `national-discovery-design` §2 and `corpus/strata.py`, the binding
unit is **built ground at ≥10% built-up surface fraction**, from GHS-BUILT-S E2020 R2023A on the 1 km
Mollweide equal-area grid (a cell count *is* a km² count).

```
crop footprint      = 1.024² = 1.048576 km²
built quota share   = 0.36 (the merged built family, design D1)
southern share      = 0.15

pilot   50,000 crops → 7,500 southern crops  → 2,831 km² of built ground needed
Tier 1 250,000 crops → 37,500 southern crops → 14,156 km² of built ground needed
```

I re-ran the census against this repo's own rasters and boundary layers. **It reproduces the design's
New Zealand figure exactly (2,153 km² at ≥10%, 1,271 km² at ≥20%)**, so the new figures below are on the
same footing.

| Unit | ≥10% built km² | ≥20% built km² | Licence status for imagery |
|---|---:|---:|---|
| **New Zealand** (current sole source) | **2,153** | 1,271 | release_ready, CC-BY-4.0 |
| **AU Queensland** | **3,145** | 1,626 | **CC-BY-4.0, clears the bar** (§2.1) |
| **Uruguay** | **959** | 523 | **open-data licence, clears the bar** (§2.2) |
| AU New South Wales | 3,554 | 1,768 | CC-BY-3.0-AU but *no raster endpoint published* (§3) |
| AU Victoria | 3,151 | 1,952 | CC-BY-4.0 but native 1.5 m — fails §4 |
| AU South Australia | 1,068 | 655 | only a 1949 archive is open — fails recency |
| AU Western Australia | 1,669 | 968 | "Personal Use Licence" — fails |
| AU ACT | 272 | 149 | CC-BY-4.0, rendered tile cache only, too small |
| AU Tasmania | 299 | 119 | CC-BY-NC-ND-3.0-AU — fails |
| *AU national total* | *13,294* | *7,303* | |
| South Africa | 17,661 | 7,953 | **licence unstated / unresolved** — out |
| Brazil | 38,368 | 20,210 | **licence unstated / unresolved** — out |
| Argentina | 10,446 | 6,109 | **licence unstated / unresolved** — out |
| Chile | 2,788 | 1,464 | unstated + paid order forms — out |
| Colombia | 3,422 | 1,784 | CC BY-NC-SA / CC BY-SA — out |
| Ecuador | 2,154 | 1,071 | CC BY-NC-SA — out |
| Peru | 2,791 | 1,522 | unstated — out |
| Indonesia | 22,100 | 7,463 | unstated / registration — out |

The point this table makes: **the ground exists in abundance. The binding constraint is licence and
access, not physical supply.** Brazil and South Africa alone hold 26× New Zealand's built ground and
neither is usable.

---

## 2. Sources that clear the bar

Ranked by usable built ground added to `southern`.

### 2.1 — Queensland SISP · **rank 1** · +3,145 km² built (+146% over NZ)

| Field | Value |
|---|---|
| Provider | Department of Natural Resources and Mines, Manufacturing and Regional and Rural Development, Queensland (Spatial Imagery Services Program, SISP) |
| Product | Queensland Imagery Latest State Program Public Basemap Service |
| Native GSD | 0.10 m over the flown LGAs (measured live: `lowps` = 0.1, `res_value` = 10 cm). **Mixed** — the same mosaic carries 2.40 m Planet satellite; see trap (1) |
| Licence | **`license_id: CC-BY-4.0`, `license_title: "Creative Commons Attribution 4.0"`, `license_url: https://creativecommons.org/licenses/by/4.0/`, `isopen: true`** — read live 2026-08-03 from `https://www.data.qld.gov.au/api/3/action/package_show?id=queensland-imagery-latest-state-program-public-basemap-service` |
| Openness condition, quoted verbatim from the service's own `serviceDescription` | *"Aerial imagery that is three years or older captured under SISP is made available for public use openly by the Department of Natural Resources, Mines and Energy, Queensland."* |
| Credential | **None.** Every request below returned 200 anonymously. |
| Access route | ArcGIS **ImageServer** — `exportImage` (analytic raster export, `capabilities: Catalog,Mensuration,Image,Metadata`, `bandCount 3`, `pixelType U8`, `maxImageWidth 7680`, `maxImageHeight 4100`). This is a re-rendered mosaic in the same class as the accepted `es_pnoa` WMS route, **not** a rendered basemap tile cache. |
| Example URL | `https://spatial-img.information.qld.gov.au/arcgis/rest/services/Basemaps/LatestStateProgram_AllUsers/ImageServer?f=json` |
| Coverage | Extent (EPSG:3857) `15333392, -3440731 → 17116420, -1006190` ≈ the whole of Queensland, 1.73 M km² gross; **3,145 km² of it is ≥10% built** |
| Registry `block` | `southern` |

**Two measured traps. Both are real, and both are solved by the same query clause.**

*(1) Mixed rights inside one mosaic.* The service's own `copyrightText`, read live:

> `Includes material © State of Queensland (Department of Natural Resources and Mines, Manufacturing and Regional and Rural Development); © Planet Labs Netherlands B.V. reproduced under licence from Planet and Geoplex, all rights reserved, 2026.`

An unfiltered `exportImage` over rural Queensland will return **Planet Labs pixels that are
all-rights-reserved**. This is the same class of trap as PNOA's Melilla/Pleiades zone (registry
`es_pnoa` note 3) and it must be handled the same way — by exclusion, not by hope.

*(2) Mixed native GSD, up to 2.40 m.* The CKAN abstract states a 2 cm–240 cm range. 2.40 m fails §4's
1.0 m native-GSD admission bar outright.

**The fix, verified live.** The `Catalog` capability exposes the mosaic's per-scene footprint table, and
it is queryable by bbox anonymously. Over a Brisbane envelope it returned 8 scenes with these attributes:

| name | year | res_value | acq_platform | product_type | lowps |
|---|---:|---:|---:|---:|---:|
| `QSat_2017_240cm_Planet_Q3_v2` | 2017 | 240 cm | **2** | 1 | 2.389 |
| `Brisbane_LGA_2022_10cm_SISP` | 2022 | 10 cm | **1** | 3 | 0.1 |
| `Gold_Coast_LGA_2022_10cm_SISP` | 2022 | 10 cm | **1** | 3 | 0.1 |
| `Moreton_Bay_LGA_2022_10cm_SISP` | 2022 | 10 cm | 1 | 3 | 0.1 |
| … 4 more, all `acq_platform: 1`, 10 cm, 2022 | | | | | |

`acq_platform` is **1 = aerial, 2 = satellite**. So the single clause

```
where=acq_platform=1 AND lowps<=1.0
```

excludes the all-rights-reserved Planet material **and** the >1.0 m material in one predicate. Both
traps close together. Queensland's open aerial is 2022 at 0.10 m — recent, and inside the three-year
open window.

Query used (returns `objectid, name, minps, maxps, lowps, highps, category, tag, groupname, productname,
centerx, centery, zorder, year, title, capturestart, captureend, metalink, acq_driver, acq_driver_name,
acq_platform, product_type, info_sec_clas, res_class, res_type, res_value, res_unit, shape`):

```
https://spatial-img.information.qld.gov.au/arcgis/rest/services/Basemaps/
  LatestStateProgram_AllUsers/ImageServer/query
  ?where=1%3D1&geometry=152.8,-27.7,153.3,-27.3&geometryType=esriGeometryEnvelope
  &inSR=4326&spatialRel=esriSpatialRelIntersects&outFields=*&returnGeometry=false&f=json
```

**Residual work before promotion.** The survey holds this record at `human_review` on a GSD QA flag
(`qa-full-01-item4-001`: canonical GSD 0.005 m below the 0.03 m plausibility floor). That flag is
*correct and now explained* — `pixelSizeX = 0.00503165` is the mosaic's finest cell, not a product GSD.
The record should be re-derived from `lowps` per scene, not from the service-level `pixelSizeX`. Also
note the survey's licence snapshot `sha256:231a5dac…` is the generic CC-BY-4.0 deed shared across many
records; the *binding* to Queensland is the CKAN `license_id` field read above, and that is what an
evidence record must cite.

### 2.2 — IDEuy Uruguay · **rank 2** · +959 km² built (+45% over NZ)

| Field | Value |
|---|---|
| Provider | IDEuy — Infraestructura de Datos Espaciales del Uruguay (Presidencia de la República / AGESIC) |
| Products | *Ortofotografía de cobertura nacional* (0.32 m, national) and *Ortofotografía de cobertura urbana* (0.10 m, urban) |
| Native GSD | **0.32 m** national, **0.10 m** urban. Both well inside §4. |
| Bands / depth | R, G, B, NIR — 16-bit GeoTIFF (`01_RGBI_16bits/`), plus 8-bit RGB and JP2 variants |
| Credential | **None.** Everything below returned 200 anonymously. |
| Licence | **"Licencia de Datos Abiertos – Uruguay", Versión 0.1.** CKAN declares `license_id: odc-uy`. I fetched the instrument itself today: `https://www.gub.uy/agencia-gobierno-electronico-sociedad-informacion-conocimiento/sites/agencia-gobierno-electronico-sociedad-informacion-conocimiento/files/documentos/publicaciones/licencia_de_datos_abiertos_0.pdf`, 155,676 B, `sha256 ee78c585910e1222af58f2c1ccb0a21a1492e01b84cecfaf09b03c4059e54497` |
| Access route | **GeoJSON tile manifest** + direct HTTPS file download; also WMS 1.3.0, WMTS, WCS 2.0.1, CSW 2.0.2 |
| Example URL | `https://visualizador.ide.uy/descargas/datos/CN_Remesa_02/02_Ortoimagenes/01_RGBI_16bits/L21C6_RGBI_16_Remesa_02.tif` (2.56 GB, HTTP 200, `Accept-Ranges: bytes`) |
| Coverage | National, WCS extent `-58.539, -35.074 → -53.083, -29.986`; Uruguay 176,215 km² gross, **959 km² ≥10% built** |

**The licence, quoted verbatim from the archived PDF** (translation in brackets, original is authoritative):

> **Autorización.** Los datos abiertos y los metadatos abiertos proporcionados, **para uso comercial y no
> comercial** podrán ser: enajenados, reproducidos, distribuidos, publicados, traducidos, **adaptados,
> transformados**, comunicados o puestos a disposición del público mediante cualquier forma o
> procedimiento; fusionados con datos propios y de terceros, pudiendo combinarse para formar conjuntos de
> datos nuevos e independientes; integrados en los procesos de negocio, productos y aplicaciones internas
> y externas en las redes electrónicas públicas y privadas.
>
> **Nota de Origen.** … se deberá en todos los casos citar la siguiente información: el nombre del
> proveedor, la referencia a la "Licencia de Datos Abiertos – Uruguay", la referencia al conjunto de datos
> que está siendo utilizado. **Los cambios, las ediciones, los nuevos diseños o modificaciones deben ser
> mencionados en la nota de origen.**

[*Authorisation.* The open data and open metadata provided, **for commercial and non-commercial use**, may
be: sold, reproduced, distributed, published, translated, **adapted, transformed**, communicated or made
available to the public by any form or procedure; merged with own and third-party data to form new and
independent datasets; integrated into business processes, products and applications. *Note of Origin.*
The provider's name, a reference to the "Licencia de Datos Abiertos – Uruguay", and a reference to the
dataset used must be cited in all cases. **Changes, edits, redesigns or modifications must be mentioned in
the note of origin.**]

That is an attribution-plus-change-note grant covering commercial use, redistribution and derivative
works — functionally equivalent to CC-BY-4.0 and structurally identical to `de_bkg_dlde_by20` and
`eu_jrc_ghsl_ccby40`, both of which are already release-ready in this registry with a mandatory change
note. It clears "an equivalent open government licence".

**Recorded honestly:** the survey holds every `rights.*` field for both IDEuy records at
`value: unknown, confidence: low, evidence: []` with `licence_snapshots: []`. I resolved it today by
fetching the instrument; that is *new* evidence, not a survey finding, and a `licences:` entry would need
`instrument: "Licencia de Datos Abiertos – Uruguay, Versión 0.1"`, `spdx: null`,
`cc_compatible_claim: null` (nothing here has established CC equivalence — do not upgrade it, per
design §6.5). Binding is catalogue-level via CKAN `license_id: odc-uy`, which is the same weaker chain
recorded for `it_fvg`, and should be recorded as such.

**Two other honest caveats.** The flight is **2017–2018** — nine years old at ingest. It is not a
historical archive, but it is the oldest thing on this shortlist and should carry that in
`training_suitability.reasons`. And 959 km² is a *quality* win (native uncompressed 4-band pixels, a
perfect index, a southern-hemisphere morphology absent from both NZ and AU: the Pampa grasslands and the
Río de la Plata littoral) far more than a *volume* win.

---

## 3. Discovery and fetch, per source — what the pipeline gets

The pipeline needs either **(a)** an item index it can query by bbox, or **(b)** an advertised extent it
can lattice into windows. LINZ today has neither at item level, and that is exactly the cost the brief
describes.

| Source | Item index? | Advertised extent? | Verdict |
|---|---|---|---|
| **UY IDEuy** | **Yes — the best of any source here.** A GeoJSON manifest, one GET, **6,597 features national + 2,753 urban**, each feature carrying the direct `RGBI_16bit` / `RGBI_8bits` / `RGB_JPG` / `RGB_JGW` file URLs and a GeoNetwork link. A bbox query is a local point-in-polygon over a file already on disk. | Yes (WMS/WCS/WMTS all publish it) | **Cheapest fetch on the shortlist.** `discovery: {driver: static_manifest}` |
| **AU QLD** | **Yes.** ImageServer `Catalog` capability → `/query` by `esriGeometryEnvelope`, returning per-scene footprints with `year`, `capturestart`, `captureend`, `lowps`, `acq_platform`, `res_value`. Verified live. Note `exceededTransferLimit` is present, so the driver must page. | Yes (`extent` in the service JSON) | **Cheap.** `discovery: {driver: arcgis_image_catalog}` — a driver this repo does not yet have; it is the one piece of new transport code either source needs. |
| **NZ LINZ, as registered today** | **No.** Static STAC, no `/search`, no spatial index → the walk *is* the query. | Collection-level only, and only after fetching each collection | **Expensive — and fixable, see §4.** |

Per-crop acquisition dates:
- QLD gives `capturestart`/`captureend` per scene as epoch-ms — **day precision**, so
  `acquisition: {level: asset, precision: day, provenance: arcgis_catalog}`. This source *can* fill §8
  season-quota cells, which neither LINZ nor swisstopo can.
- UY is a 2017–2018 flight campaign with per-sheet CSW records; without checking each sheet's ISO 19139
  record the honest declaration is `precision: range`.

**Flagged as expensive, per the brief's instruction:** nothing on this shortlist has *neither* an index
nor an extent. Every source rejected in §5 for lacking a fetch route was rejected on licence first
anyway, so the question does not arise for them.

---

## 4. LINZ — yes, salvageable, and this is the highest-value finding here

The brief's framing is right about the symptom and wrong about the cure: LINZ's imagery *does* have a
spatial index. It is just not inside the S3 bucket. Four keyless routes, all verified live 2026-08-03.

### 4.1 The bucket root is itself a manifest — **one GET replaces the whole walk**

`https://nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json` → **HTTP 200, 246,971 bytes, 825 links,
823 of them `rel: child`.** Each child carries:

```json
{ "rel": "child",
  "href": "./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json",
  "title": "Auckland Central 0.06m Urban Aerial Photos (2023)",
  "file:checksum": "12207cea…",
  "file:size": 27203 }
```

The `href` path encodes **region / survey-name / year / GSD**. So region, vintage and GSD for all 823
collections are available from **a single 247 KB request with zero further network**. `file:size` lets
the crawl be budgeted before it is made (observed: 27 KB for Auckland Central, 911 KB for
Auckland Coast) — the collections are not uniform and a naive fan-out would be badly mis-sized.

### 4.2 Each `collection.json` carries the bbox, the dates, the GSD **and the licensor**

Measured on `auckland/auckland-central_2023_0.06m/rgb/2193/collection.json` (27,203 B):

```json
"extent": { "spatial":  { "bbox": [[174.69658, -37.0338173, 174.8390448, -36.8132459]] },
            "temporal": { "interval": [["2023-08-21T12:00:00Z", "2023-08-23T12:00:00Z"]] } },
"license": "CC-BY-4.0",
"gsd": 0.06,
"providers": [ {"name":"Recon","roles":["producer"]},
               {"name":"Auckland Council","roles":["licensor"]},
               {"name":"Toitū Te Whenua Land Information New Zealand","roles":["host","processor"]} ]
```

Three consequences:

1. **A bbox query needs collection-level bboxes only.** 823 bounded GETs, once, cached — not 2,105 item
   GETs against one of 823 collections. That is a one-time index build, not a per-query cost.
2. **The registry's per-survey `[licensor]` requirement resolves here**, at collection level, with no item
   fetch. `nz_linz_ccby40.attribution.condition` currently says the licensor "MUST be taken from that
   survey's own collection.json, providers[] entry whose roles contain 'licensor'" — this confirms the
   condition is satisfiable from the same 823 objects the bbox index is built from. One crawl, both jobs.
3. **`acquisition.precision: range` is pessimistic for at least some surveys.** The registry note says
   `start_datetime`/`end_datetime` "repeat the COLLECTION's whole flying-season interval". For this
   collection the interval is **2023-08-21 → 2023-08-23 — a two-day window**, which would resolve to a
   single season, arguably a single day. The declaration is safe as-is, but a per-collection interval
   width check would let some LINZ ground into §8's season quota cells, which today it cannot enter at
   all. Worth measuring; it is free once the 823-collection crawl exists.

### 4.3 A published tile grid — item bboxes may need **zero** GETs

Item hrefs inside the collection are `./BA31_2000_1625.json`, and the registry's own measured examples
are `CB08_5000_0107` and `BS24_5000_0703`. That is the LINZ standard naming: **map sheet + scale
denominator + tile index**. LINZ publishes the matching national grids as open CC-BY-4.0 vector layers:

| LDS layer | Grid |
|---|---|
| 106965 | NZ 1:500 Tile Index |
| 104692 | NZ 1:1k Tile Index |
| 106966 | NZ 1:2k Tile Index |
| 104691 | NZ 1:5k Tile Index |
| 104690 | NZ 1:10k Tile Index |
| 104687 | NZ 1:50k Tile Index |

This is structurally **the same problem this project already solved for Slovenia** — the TTN5
sheet-name → EPSG:3794 decode, 3,305/3,305 round-trip verified, which removed the need for any sheet-index
file. Deriving and round-trip-verifying an NZTM sheet decode would collapse LINZ item discovery to string
parsing: **zero item GETs, zero collection GETs beyond the one-time index.** I have not derived it — I am
identifying it as the same shape of win, with the published grids to verify against.

### 4.4 A survey-level index, keyless, one GET

`https://basemaps.linz.govt.nz/v1/attribution/aerial/EPSG:3857/summary.json` → **HTTP 200, 766,834 bytes**,
a STAC-flavoured `FeatureCollection` of **137 survey footprints**, each with `bbox`, a `MultiPolygon`
geometry, `properties.title`, `properties.category`, `start_datetime` and `end_datetime`. Also served
byte-identically at `/v1/tiles/aerial/EPSG:3857/attribution.json`. Covers the Basemaps `aerial` tileset
rather than all 823 S3 collections, so it is a fast pre-filter, not a replacement for §4.1.

### 4.5 The ideal index exists but is key-gated — record it so it is not re-discovered

LDS layer **95677, "NZ Imagery Survey Index"**, licence *Creative Commons Attribution 4.0 International*,
**557 polygon features**, EPSG:2193, fields:

```
imagery_survey_id, name, imagery_id, index_id, set_order, ground_sample_distance,
accuracy, supplier, licensor, flown_from, flown_to, shape, s3, basemaps
```

It carries the **s3 pointer, the licensor and the flight dates** in one table — exactly what this pipeline
wants. Per-survey tile-level indexes exist too (e.g. 112048 *Waikato 0.3m Rural Aerial Photos Index Tiles
(2021-2024)*, 121070 *Canterbury 0.2m Rural Aerial Photos Index Tiles (2024)*).

**But the vector data is behind the Koordinates API key.** Verified: the *metadata* endpoint
`https://data.linz.govt.nz/services/api/v1.x/layers/95677/` answers **200 anonymously**, and
`.../layers/?category=aerial-photos&kind=raster` answers 200 with `x-resource-range: 0-100/312`; but
`https://data.linz.govt.nz/services/wfs?service=WFS&request=GetCapabilities` returns **401**, and the
layer's own `services` list gives `auth_method: ["apikey"]`. Per `BLOCKERS.md` this route is out. It is
recorded here as a *verification reference* — the keyless routes in §4.1–§4.4 can be checked against it —
not as a fetch route.

### 4.6 What this is worth

Nothing about the registered `nz_linz` product, licence or transport needs to change. The change is
entirely in `discovery`: `stac_static` walking blind becomes a one-time index build from `catalog.json`
plus 823 bounded, checksummed, size-known collection reads. **This is cheaper than promoting either new
source and it should be done first**, because both new sources are additive to a LINZ that still supplies
the block's largest single share.

---

## 5. What was examined and rejected, with the reason

Rejections are on the strict reading the brief asked for: `human_review` and `unstated` are treated as
**unresolved**, not as a pass.

**Rejected on licence — no instrument, or an instrument that fails:**

| Source | Built km² forgone | Reason |
|---|---:|---|
| ZA NGI — *Colour Digital Aerial Imagery 0.25 m (2017–current)*, national | 17,661 | `licence_instrument: null`, `licence_snapshots: []`, every right `unknown`/`low`. Access is an ASP.NET ordering portal (`ngigeoportal.dlrrd.gov.za`) with no programmatic route. The Cape Town WMS redistribution of the same 2022 ortho is likewise licence-null. **The single largest prize in the southern hemisphere, and entirely unresolved.** |
| BR IGC-SP — *Ortofotos do Estado de São Paulo 2023/2024*, 0.25 m | 8,720 (SP state) | `licence_name: "NONE"`. Same for FEHIDRO RMSP, EMPLASA, and GEOBASES Espírito Santo. |
| BR IBGE — *Ortofotomosaico 1:25.000* SP/RJ/SC/SPMGGO, 1.0 m | — | licence unstated; also 2000s-era |
| BR GeoSampa — CC0, `redistribution: yes/high` | ~1,000 | Licence is *excellent* (CC0, the cleanest on this list) but it is **one city**; fails "enough ground to matter" |
| AR IGN — *Mosaicos aerofotogramétricos*, 0.2 m | 10,446 (national) | Cited instrument is *Ley 27.275 de acceso a la información pública* — an access-to-information statute, **not a reuse grant**. Rights `unknown`/`low`. Native download is `http_order_form/paid`. |
| CL — IDE Chile urban photos 0.2 m; SAF Gran Santiago 0.08 m | 2,788 | unstated; SAF is `http_order_form/paid` |
| EC SIGTIERRAS — national ortho 0.3 m | 2,154 | **CC BY-NC-SA** — NonCommercial fails |
| CO IDECA Bogotá 0.08 m | — | **CC BY-NC-SA** — fails |
| CO IGAC national ortoimágenes | 3,422 | **CC BY-SA 4.0** — ShareAlike is *more* restrictive than CC-BY-4.0, so it fails "CC-BY-4.0 or more permissive". Also `redistribution: unknown/low`. |
| AU Tasmania (LIST) | 299 | **CC BY-NC-ND 3.0 AU** — NonCommercial *and* NoDerivatives |
| AU WA Landgate Locate Mosaic | 1,669 | "SLIP Transaction – **Personal Use** Licence" |
| ID BIG / Jakarta / BRIN | 22,100 | unstated, or registration-gated |
| Maxar Open Data (BR, KE, ID events) | — | **CC-BY-NC-4.0** |
| Planet NICFI basemaps | — | non-commercial, restricted |

**Rejected on credential (`BLOCKERS.md`):**

- LINZ Data Service Export API and per-layer WMTS/XYZ — `http_download/api_key`, anonymous GET returns
  **401**. (The S3 route already registered is the correct one.)
- Planet SkySat Public Ortho — only reachable via Google Earth Engine; GEE account required.
- Peru CONIDA PerúSAT-1, Indonesia BRIN SPACeMAP, Jakarta Citra DKI — registration.
- Nearmap, Vexcel, Aerometrex MetroMap — paid subscription. MetroMap's terms carry an **explicit
  prohibition on using the imagery to train or run AI/ML models**; recorded so it is never reconsidered.

**Rejected on GSD (§4, native ≤ 1.0 m):**

- **Vic StateView 2023/24 — 1.5 m.** CC-BY-4.0 with `redistribution: conditional/high`, a clean GeoServer
  WMS at `opendata.maps.vic.gov.au`, and 3,151 km² of built ground. It is the most frustrating rejection
  on this list: licence-clean, fetchable, and just over the line. The survey already marks it `rejected`
  with `gsd_out_of_scope`, and that is correct — §4 admits 1.0 m *or finer*, and 1.5 m would have to be
  upsampled, which the never-upsample guard forbids.
- Digital Earth Australia (`s3://dea-public-data`, STAC, anonymous) — 10 m. Out of scope as imagery.

**Rejected on scale — a single city is not a state programme:**
City of Melbourne (0.05–0.10 m, CC-BY-4.0, genuinely clean), Townsville, Cape Town (also
"non-commercial" in the service abstract), Rio de Janeiro IPP, Curitiba, Fortaleza, Quito, Buenos Aires.

**Rejected on recency:** SA *Aerial Imagery – Greater Adelaide 1949*; QLD *Earliest Aerial Ortho*
(panchromatic, earliest-available by design); LINZ Crown Aerial Film Library 1936–2008; NGI ZA film
archive 1926–2008.

**Rejected on having no fetchable raster at all — worth recording, because the licence looks fine:**
**NSW FSDF Imagery** (Town 0.1 m / Standard 0.5 m, CC BY 3.0 AU, 3,554 km² built — the second-largest
Australian prize). All three survey records resolve to CKAN packages whose **sole distribution is a
product-description PDF**. There is no raster endpoint published. The SIX Maps `NSW_Imagery` cached
MapServer exists but declares only `© Department of Customer Service 2020` — not a licence — and is a
rendered cache. NSW is not rejected on principle; it is rejected because nothing serves the pixels.

---

## 6. Verdict — can `southern` reach 15%?

**At the 50,000-crop pilot: yes.**

| Composition | ≥10% built km² | vs 2,831 needed |
|---|---:|---|
| NZ only (today) | 2,153 | **0.76×** ✗ |
| NZ + QLD | 5,298 | **1.87×** ✓ |
| NZ + QLD + UY | 6,257 | **2.21×** ✓ |

Promoting Queensland alone flips the block from unfillable to fillable at the pilot, with the ~1.7×
over-build the ingest plan asks for. Uruguay adds margin, a second country, and the block's only
non-anglophone morphology.

**At the 250,000-crop Tier 1: no. Plainly no.**

| Composition | ≥10% built km² | vs 14,156 needed |
|---|---:|---|
| NZ only | 2,153 | **0.15×** |
| NZ + QLD + UY | 6,257 | **0.44×** |
| NZ + **all of Australia** + UY (hypothetical: VIC's 1.5 m admitted, NSW publishes rasters, WA relicensed) | 16,406 | **1.16×** |

Read the last row carefully. Even if *every* Australian state were licence-clean and fetchable — which
requires Victoria to fly a sub-metre product, New South Wales to publish an endpoint, Western Australia to
abandon "Personal Use", and Tasmania to drop NC-ND — the southern block would hold **1.16×** its Tier 1
built quota. That means sampling **86% of every ≥10%-built square kilometre in Australia, New Zealand and
Uruguay**, before QC rejection, dedup attrition, the ≤4-crops-per-source-tile cap and the ≤12-per-cell cap
take their share. It is not achievable, and the ≥20% column (7,303 + 1,271 + 523 = 9,097 km² against
14,156) says the same thing more sharply: **0.64× on the stricter measure**.

**So the honest recommendation is to rebalance, not to pretend.** The design's own D4 already names this
as an owner decision and refuses to hide it; this analysis puts the number on it:

- The southern share that the *currently licence-clean* open imagery supports at Tier 1, at the same
  1.7× over-build the other blocks get, is **about 4%**, not 15%.
- The 15% figure is reachable at **50,000 crops** and nowhere near it at 250,000.
- The 11 percentage points would have to go to `eu_rest` (7.9× headroom) or `naip` (25.4× headroom),
  both of which can absorb it without strain.
- The alternative — and it is a genuine one — is to **resolve South Africa's licence**. NGI alone holds
  17,661 km² of ≥10%-built ground at 0.25 m, which would single-handedly take the block to 1.7× at
  Tier 1. It is unresolved, not refused: the survey found no instrument at all rather than a bad one, and
  the fetch route is an ordering portal. That is one focused licence enquiry, and it is the only path I
  can see that keeps 15% honest at 250,000 crops.

Brazil (38,368 km²) would do it twice over, but it is fragmented across a dozen state programmes each with
its own unstated licence, and that is a survey campaign rather than an enquiry.

**Not padded:** two sources cleared the bar. There is no third. Everything with the volume to matter —
South Africa, Brazil, Argentina, Indonesia — fails on a licence that has not been written down, and I have
not treated an absent instrument as a permissive one.

---

## 7. If these are promoted, the registry work in outline

Not code, just the shape, so it is expressible in `registry.yaml` as it stands.

**New `licences:` entries**
- `au_qld_ccby40` — `instrument: Creative Commons Attribution 4.0`, `spdx: CC-BY-4.0`,
  `source_url: https://creativecommons.org/licenses/by/4.0/`, binding evidence = the data.qld.gov.au CKAN
  `license_id` field (a *new* evidence record; the generic deed snapshot alone does not bind it to
  Queensland). Attribution string from the service's own `copyrightText`, with the Planet clause dropped
  **only because the route excludes Planet scenes** — that exclusion is a route property and must be
  recorded as one.
- `uy_ideuy_lda` — `instrument: "Licencia de Datos Abiertos – Uruguay, Versión 0.1"`, `spdx: null`,
  `cc_compatible_claim: null`, `text_sha256: ee78c585910e1222af58f2c1ccb0a21a1492e01b84cecfaf09b03c4059e54497`.
  `attribution.required: true`, string naming IDEuy + the licence + the dataset, with a **mandatory change
  note** per the Nota de Origen (same pattern as `de_bkg_dlde_by20`).

**New `sources:` entries**, both `block: southern`
- `au_qld` / product `qld_sisp` — `geometry: rendered_mosaic`, `native_gsd_m: {min: 0.02, max: 1.0}` *after*
  the `lowps<=1.0` filter, `acquisition: {level: asset, precision: day, provenance: arcgis_catalog}`,
  route `qld_imageserver` with `discovery: {driver: arcgis_image_catalog}`,
  `transport: {driver: https, auth: none, host_pin: "spatial-img.information.qld.gov.au"}`,
  `raster: {driver: arcgis_export_image, max_request_px: 4100}` (the per-axis cap is asymmetric —
  `maxImageWidth 7680`, `maxImageHeight 4100` — so pin the smaller).
- `uy_ideuy` / products `ideuy_cn_032` and `ideuy_cu_010` — `geometry: ortho`,
  `compression: {codec: none, lossy: false}` *to be measured, not assumed*, route `ideuy_https_tile`,
  `discovery: {driver: static_manifest, endpoint: <grilla_ortoimagen_nacional.geojson>}`,
  `transport: {driver: https, auth: none, host_pin: "visualizador.ide.uy"}`,
  `raster: {driver: geotiff}`.

**Both need a live probe before `release_ready`**, on the existing gate machinery, and both need
`overview_fidelity` measured rather than declared. Three things specifically to assert in those probes:
the QLD route must assert **zero Planet-platform scenes** in the returned footprints; the QLD export must
assert non-blank pixels (an ImageServer answers 200 with an empty raster outside the mosaic, the same
failure mode as the PNOA axis-order trap); and the IDEuy 16-bit RGBI GeoTIFF must be checked for an alpha
or coverage band before band 4 is read as NIR (Slovenia's DOF has exactly that trap).

**One structural note.** Design §7.2 caps any administrative region at 20% of the block target. Queensland
is a *single* admin-1 unit, so it can supply at most 20% of `southern` no matter how much ground it holds.
NZ's 23 regions plus QLD plus Uruguay's 19 departments give the block 43 admin units, which is enough for
the cap to constrain spread rather than supply — but it does mean **Queensland alone cannot rescue the
block**, and that is another reason the Tier 1 verdict does not soften.

---

## 8. Live requests made (all read-only, no imagery downloaded)

| Endpoint | Result |
|---|---|
| `data.linz.govt.nz/services/api/v1.x/layers/?category=aerial-photos&kind=raster` | 200, `x-resource-range: 0-100/312` |
| `data.linz.govt.nz/services/api/v1.x/layers/95677/` | 200, 557 features, CC-BY-4.0, field list incl. `licensor`, `flown_from`, `s3` |
| `data.linz.govt.nz/services/api/v1.x/layers/95677/services/` | 200, `auth_method: ["apikey"]` |
| `data.linz.govt.nz/services/wfs?…GetCapabilities` | **401** |
| `basemaps.linz.govt.nz/v1/attribution/aerial/EPSG:3857/summary.json` | 200, 766,834 B, 137 survey features |
| `nz-imagery.s3.ap-southeast-2.amazonaws.com/catalog.json` | 200, 246,971 B, 823 children |
| `nz-imagery…/auckland/auckland-central_2023_0.06m/rgb/2193/collection.json` | 200, 27,203 B, bbox + 2-day temporal + licensor |
| `spatial-img.information.qld.gov.au/…/LatestStateProgram_AllUsers/ImageServer?f=json` | 200, capabilities/extent/copyrightText |
| same `…/ImageServer/query` (Brisbane bbox, unfiltered) | 200, 8 scenes, 1 Planet + 7 SISP aerial |
| `www.data.qld.gov.au/api/3/action/package_show?id=queensland-imagery-latest-state-program-public-basemap-service` | 200, `license_id: CC-BY-4.0`, `isopen: true` |
| `catalogodatos.gub.uy/api/3/action/package_show?id=ide-ortoimagen-mdt-de-cobertura-nacional` | 200, `license_id: odc-uy` + licence URL |
| `gub.uy/…/licencia_de_datos_abiertos_0.pdf` | 200, 155,676 B, `sha256 ee78c585…4497` |

Census: `data/aerial/corpus/strata/built_s_1km.tif` + `boundaries/_ne_src/ne_10m_admin_1_states_provinces.shp`,
method copied from `scripts/smod_census.py` with the `built_s >= 0.10 × 1e6 m²` rule from
`data/aerial/corpus/strata.py`, `NODATA_BUILT = 4294967295` masked. Reproduces the design's NZ figure to
the cell (2,153 / 1,271). Run from the scratchpad; nothing was written into this repo.
