# Open-licence sub-metre aerial orthophoto sources — Europe (excl. SI/AT/CH/IT)

Research date: **2026-07-30**. Target: ~78,643 km² of unique ground from "rest of Europe".

**Marker legend**
- **VERIFIED** — endpoint hit with curl from this environment during this research; status code and payload observed.
- **DOCUMENTED** — read on a provider/licence page, not executed.
- **UNVERIFIED** — inferred or not established.

**Hard requirements**: native GSD 0.25–1.0 m (finer is acceptable — downsample); RGB, orthorectified, nadir; open licence permitting research training + commercial training + redistribution of derived crops; programmatic bulk route (WMS/WMTS/WCS/STAC+COG/static index).

---

## 1. Spain — PNOA (IGN / CNIG)

- **Licence**: CC BY 4.0. Declared in-band in the WMS GetCapabilities `<AccessConstraints>` as literally `CC BY 4.0 scne.es`, with `<Fees>No se aplican condiciones`. Licence text PDF: `https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf` (HTTP 200, `application/pdf`, 145,381 bytes). — **VERIFIED**
  - Permits research training **yes**, commercial training **yes**, redistribution of derived crops **yes** (attribution required; derived works must be labelled `Obra derivada de <producto> <fecha> CC-BY 4.0 <atribución>`). — **DOCUMENTED**
- **Access route — WMS (primary, recommended)**: `https://www.ign.es/wms-inspire/pnoa-ma`
  - GetCapabilities 1.3.0 → **HTTP 200**, 27,902 bytes. — **VERIFIED**
  - Layer names: `OI.OrthoimageCoverage` (Ortoimagen), `OI.MosaicElement` (Mosaico), `fondo`. — **VERIFIED**
  - CRS advertised: `EPSG:25828/25829/25830/25831` (ETRS89 UTM — **native**), `EPSG:23029-23031`, `EPSG:32628-32631`, `EPSG:4258`, `EPSG:4326`, `EPSG:3857`, `CRS:84`. — **VERIFIED**
  - `MaxWidth`/`MaxHeight` = **4096** → up to 1024 m per request at 0.25 m/px. — **VERIFIED**
  - Live GetMap, EPSG:25830, 2048×2048 over Madrid at 0.25 m/px → **HTTP 200**, `image/png`, 11,132,315 bytes, real imagery (std 52.1). — **VERIFIED**
  - **Not a Web-Mercator-only trap**: serves natively in ETRS89/UTM at full resolution.
- **Access route — COG bulk (secondary)**: PNOA Máxima Actualidad published as **Cloud-Optimized GeoTIFF** cut to 1:25,000 sheets, 13,803 files, via CNIG Centro de Descargas. — **DOCUMENTED**
  - `https://centrodedescargas.cnig.es/CentroDescargas/ortofoto-pnoa-maxima-actualidad` → HTTP 200. — **VERIFIED**
  - **Trap**: no direct static file-URL pattern or ATOM feed found. `descargaDir?secuencialDescDirect=1` → **HTTP 403** (session/basket required). The guessed INSPIRE ATOM `https://www.ign.es/INSPIRE/ATOM/IGN/OI/atom-OI.IGN.xml` returns HTTP 200 but is a **soft-404 serving the IGN homepage** (0 `<entry>` elements) — not a download feed. — **VERIFIED**
  - Scripting the COG route is likely possible but was **not** established here. — **UNVERIFIED**
- **Native GSD**: 0.15 m (Máxima Actualidad COG); PNOA definitive/annual products 0.25 m and 0.50 m. — **DOCUMENTED**
- **CRS**: ETRS89 (peninsula/Balearics/Ceuta/Melilla), REGCAN95 (Canaries), UTM per zone.
- **Area**: ~505,000 km² (national coverage, 2–3 year refresh cycle).
- **Credential**: **none** for WMS. — **VERIFIED**
- **Verdict**: **strongest single source.** Use the WMS in EPSG:25830 etc.

---

## 2. France — IGN BD ORTHO (Géoplateforme)

Our note that `geoservices.ign.fr` closed 2026-03-26 is consistent with what answers today: **`data.geopf.fr` is live and is the correct host**.

- **Licence**: Open Licence / Licence Ouverte (Etalab 2.0). WMS `<Fees>` = `none`; `<AccessConstraints>` points to `https://cartes.gouv.fr/cgu` (HTTP 301 — redirects, reachable). — **VERIFIED** (that the service declares it)
  - Etalab 2.0 permits research + commercial + redistribution of derived works with attribution. — **DOCUMENTED**
- **Access route — WMS (raster)**: `https://data.geopf.fr/wms-r/wms`
  - GetCapabilities 1.3.0 → **HTTP 200**, 913,423 bytes. — **VERIFIED**
  - Relevant layers: `ORTHOIMAGERY.ORTHOPHOTOS` (Photographies aériennes), `HR.ORTHOIMAGERY.ORTHOPHOTOS` (Ortho 20 cm, INSPIRE-harmonised), `ORTHOIMAGERY.ORTHOPHOTOS.BDORTHO`, `BDORTHOHISTORIQUE`, plus per-year `ORTHOIMAGERY.ORTHOPHOTOS.IRC.*` and Pléiades satellite layers. — **VERIFIED**
  - **TRAP — Web Mercator only**: both `ORTHOIMAGERY.ORTHOPHOTOS` and `HR.ORTHOIMAGERY.ORTHOPHOTOS` advertise **`EPSG:3857` and nothing else**. `EPSG:2154` (Lambert-93) appears exactly **once** in the entire 913 KB capabilities document and not on the ortho layers. The WMS is a rendered Mercator mosaic → **lower fidelity, flag it**. — **VERIFIED**
- **Access route — static archive index (PREFERRED, native CRS)**: INSPIRE ATOM download service.
  - Root: `https://data.geopf.fr/telechargement/capabilities` → **HTTP 200**, 12 pages, 112 datasets. — **VERIFIED**
  - BD ORTHO resource: `https://data.geopf.fr/telechargement/resource/BDORTHO` → **HTTP 200**, `pagecount=145`, **`totalentries=1450`**. — **VERIFIED**
  - Of those, **539 are RVB (RGB)** department archives: **415 at 0.20 m**, **116 at 0.50 m**, 8 at 0.15 m. (Remainder are IRC/infrared: 277 at 0.20 m, 192 at 0.50 m, 8 at 0.15 m.) — **VERIFIED**
  - Naming: `BDORTHO_1-0_RVB-0M20_JP2-E080_LAMB93_D001_2015-01-01` → **JPEG2000, Lambert-93 (EPSG:2154), per-department, native CRS**. — **VERIFIED**
  - Actual file links resolve to multi-part 7z, e.g. `https://data.geopf.fr/telechargement/download/BDORTHO/BDORTHO_1-0_RVB-0M20_JP2-E080_LAMB93_D001_2015-01-01/BDORTHO_1-0_RVB-0M20_JP2-E080_LAMB93_D001_2015-01-01.7z.001`
    - HEAD → **HTTP 200**; ranged GET (bytes 0-511) → **HTTP 206**, 512 bytes. **Downloads anonymously, supports HTTP range.** — **VERIFIED**
  - **Rate limit**: response headers carry `x-ratelimit-limit-second: 1`, `ratelimit-limit: 10`. A `www-authenticate: Key realm="kong"` header is present but access succeeded **without any key**. Throttle bulk pulls to ~1 req/s. — **VERIFIED**
- **Native GSD**: 0.20 m (most departments), 0.50 m (116), 0.15 m (8).
- **Area**: ~552,000 km² metropolitan France (+ DOM).
- **Credential**: **none** required; rate-limited anonymous access. — **VERIFIED**
- **Verdict**: **use the ATOM/7z archive route, not the WMS.** The archive is native Lambert-93 JP2; the WMS is Mercator-rendered.

---

## 3. Netherlands — PDOK Luchtfoto

- **Licence**: Public domain / CC0-equivalent. WMTS GetCapabilities declares `<ows:Fees>none` and `<ows:AccessConstraints>none`. — **VERIFIED**
  - PDOK Luchtfoto (Beeldmateriaal.nl open layers) is published as open data permitting commercial use and redistribution. — **DOCUMENTED**
- **Access route — WMTS**: `https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0`
  - GetCapabilities → **HTTP 200**, 91,360 bytes. — **VERIFIED**
  - Layers: `Actueel_orthoHR`, `Actueel_ortho25`, `2026_orthoHR`, `2026_quickorthoHR`, `2025_orthoHR`, `2025_ortho25`, `2024_orthoHR`, `2024_ortho25`, `2023_orthoHR`, `2023_ortho25` (multi-year archive). — **VERIFIED**
  - TileMatrixSets: **`EPSG:28992` (Amersfoort/RD — native)**, `EPSG:25831`, `EPSG:25832`, `EPSG:3857`, `EPSG:4258`, `EPSG:4326`, `OGC:1.0:GoogleMapsCompatible`. — **VERIFIED**
  - Live GetTile `Actueel_ortho25`, tilematrixset `EPSG:28992`, TileMatrix 12 → **HTTP 200**, `image/jpeg`, 16,535 bytes, 256×256, real imagery (std 33.4). — **VERIFIED**
  - **Not a Mercator-only trap** — native RD (EPSG:28992) tile matrix is available.
- **Access route — WMS**: `https://service.pdok.nl/hwh/luchtfotorgb/wms/v1_0` → GetCapabilities **HTTP 200**. — **VERIFIED**
- **Native GSD**: `ortho25` = 0.25 m; `orthoHR` = 0.08 m high-resolution. — **DOCUMENTED**
- **Area**: ~41,500 km².
- **Credential**: **none**. — **VERIFIED**
- **Verdict**: excellent, keyless, multi-year, native CRS. Use `Actueel_ortho25` (0.25 m) — exactly in band.

---

## 4. Germany

Federal BKG DOP20 is **not** open (ZSGT/AdV fee framework); individual states are. Confirmed state-level below.

### 4a. Nordrhein-Westfalen (NRW) — best-in-class

- **Licence**: **Datenlizenz Deutschland – Zero – Version 2.0** (`dl-de/zero-2.0`). Quoted verbatim in the WMS `<AccessConstraints>`: *"Es gelten die … einheitlichen Lizenzbedingungen „Datenlizenz Deutschland – Zero" (https://www.govdata.de/dl-de/zero-2-0). **Jede Nutzung ist ohne Einschränkungen oder Bedingungen zulässig.**"* — **VERIFIED**
  - Licence page `https://www.govdata.de/dl-de/zero-2-0` → HTTP 200. — **VERIFIED**
  - Zero = **no attribution requirement, no restriction whatsoever**. All three uses permitted. Strongest licence found in this study.
- **Access route A — static tile index (IDEAL)**: `https://www.opengeodata.nrw.de/produkte/geobasis/lusat/akt/dop/dop_jp2_f10/`
  - Returns an XML directory listing, **HTTP 200**, 3,808,559 bytes, containing **36,616 `<file>` entries**. — **VERIFIED**
  - Tiles are 1 km × 1 km JPEG2000, e.g. `dop10rgbi_32_280_5652_1_nw_2025.jp2` (~33 MB). Naming encodes UTM32 easting/northing → **EPSG:25832**.
  - HEAD on a real tile → **HTTP 200**, with **`Accept-Ranges: bytes`** (supports partial/COG-style reads). — **VERIFIED**
  - Sidecars: `dop_meta.zip` (HTTP 200) and `dop_j2w.zip` (world files).
  - Directory API is JSON at parent levels (`/produkte/geobasis/`, `/lusat/`, `/lusat/akt/`) and XML at the leaf. Path is `lusat` (Luft- und Satellitenbild), **not** `lubi`.
- **Access route B — WMS**: `https://www.wms.nrw.de/geobasis/wms_nw_dop` → GetCapabilities **HTTP 200**, 20,581 bytes. Layers `nw_dop_rgb`, `nw_dop_cir`, `nw_dop_utm_info`. CRS incl. `EPSG:25832` (native), `25831`, `25833`, `28992`, `3034`, `3035`. Live GetMap 1024×1024 at 0.1 m → **HTTP 200**, real imagery (std 45.0). — **VERIFIED**
- **Access route C — WCS**: `https://www.wcs.nrw.de/geobasis/wcs_nw_dop` → GetCapabilities **HTTP 200**, coverage id **`nw_dop`**. Live GetCoverage 100 m × 100 m subset in EPSG:25832 → **HTTP 200**, `image/tiff`, 4,003,780 bytes, **1000×1000 px RGB** = exactly 0.10 m/px. — **VERIFIED**
- **Native GSD**: **0.10 m**, 4-channel RGBI, true-orthophoto since 2018, 2-year refresh. Finer than our 0.25 m floor — downsample. — **DOCUMENTED**
- **Area**: ~34,100 km² (36,616 one-km tiles incl. overlap/edges).
- **Credential**: **none**. — **VERIFIED**
- **Verdict**: **build this first.** dl-de/zero-2.0 + static index + range reads + WCS is the cleanest pipeline in Europe.

### 4b. Bayern (Bavaria)

- **Licence**: **CC BY 4.0**. WMS `<Fees>kostenfrei`, `<AccessConstraints>` = `CC BY 4.0 vgl. https://creativecommons.org/licenses/by/4.0/deed.de`. — **VERIFIED**
  - All three uses permitted with attribution. Open data since 2023-01-01 via `https://geodaten.bayern.de/opengeodata/`. — **DOCUMENTED**
- **Access route — WMS**: `https://geoservices.bayern.de/od/wms/dop/v1/dop40`
  - GetCapabilities 1.3.0 → **HTTP 200**. Layers: `by_dop40c` (colour), `by_dop40g` (greyscale), `by_dop40_info`. — **VERIFIED**
  - CRS: `EPSG:25832` (native UTM32), `25833`, `31468`, `5678`, `4258`, `4326`, `3857`. — **VERIFIED**
  - `MaxWidth`/`MaxHeight` = **6000** (largest allowance found). — **VERIFIED**
  - Live GetMap `by_dop40c`, EPSG:25832, 256×256 at 0.4 m over Munich → **HTTP 200**, `image/png`, 190,704 bytes, real imagery (std 52.7). — **VERIFIED**
- **Bulk file index**: `https://geodaten.bayern.de/opengeodata/OpenDataDetail.html?pn=dop40` → HTTP 200, but it is a JS-driven page; guessed metalink paths (`/odd/a/dop40/meta/metalink/09.meta4`) → **HTTP 404**. A bulk index likely exists behind the portal's JS but was **not** established. — **UNVERIFIED**
- **Native GSD**: **0.40 m** (DOP40) — squarely in band. DOP20 (0.20 m) also published as open data. — **DOCUMENTED**
- **Area**: ~70,550 km² (largest German state).
- **Credential**: **none** for WMS. — **VERIFIED**
- **Verdict**: strong. WMS at 6000 px in native UTM32 is a perfectly good bulk route even without a file index.

### 4c. Other German states

See the delegated survey results appended below (Hessen, Sachsen, Thüringen, Berlin, Brandenburg, Niedersachsen, Baden-Württemberg, and the smaller states).

---

## 5. Poland — GUGiK Geoportal

- **Licence**: Free of charge. WMS `<Fees>` = `Brak opłat` ("no fees"). Polish PZGiK ortho was made free by the 2020 amendment to the Geodetic and Cartographic Law; data is public with no reuse restriction. — **VERIFIED** (fees field) / **DOCUMENTED** (statute)
  - Commercial + redistribution believed permitted, but no single archivable CC-style licence text was located in-band. — **UNVERIFIED** (needs a licence text URL before production use)
- **Access route — WMS**: `https://mapy.geoportal.gov.pl/wss/service/PZGIK/ORTO/WMS/StandardResolution`
  - GetCapabilities 1.3.0 → **HTTP 200**, 14,553 bytes. **Note: this endpoint is flaky** — it returned 404 and 0-byte bodies on some attempts, then 200 consistently on retry. Build in retries. — **VERIFIED**
  - Service title: *"Usługa przeglądania (WMS) ortofotomap dla obszaru Polski"*. Layer name: **`Raster`** (title `ORTOFOTOMAPA`). — **VERIFIED**
  - CRS: **`EPSG:2180` (PL-1992, native)**, `EPSG:2176-2179` (PL-2000 zones), `EPSG:4326`, `EPSG:3857`, `CRS:84`. — **VERIFIED**
  - `MaxWidth`/`MaxHeight` = **4096**. — **VERIFIED**
  - Live GetMap, EPSG:2180, 256×256 over Warsaw → **HTTP 200**, `image/png`, 109,545 bytes, real imagery (std 50.6). — **VERIFIED**
  - A `HighResolution` variant also answers **HTTP 200**. WMTS variant → **HTTP 500**. — **VERIFIED**
- **Native GSD**: 0.25 m standard, 0.05–0.10 m in urban areas. — **DOCUMENTED**
- **Area**: ~312,700 km².
- **Credential**: **none**. — **VERIFIED**
- **Verdict**: large, keyless, native CRS. **Blocker is licence documentation, not access** — resolve the licence text before building.

---

## 6. Czechia — ČÚZK

- **Licence**: `copyrightText` = `© ČÚZK`. No open licence declared in-band; WMS `<Fees>`/`<AccessConstraints>` empty. ČÚZK Ortofoto ČR is provided as a free public viewing service. — **VERIFIED** (that no open licence is declared)
  - Whether commercial use and redistribution of derived crops are permitted is **not established**. — **UNVERIFIED**
- **Access route — WMS**: `https://ags.cuzk.gov.cz/arcgis1/services/ORTOFOTO/MapServer/WMSServer` (also `ags.cuzk.cz`, both **HTTP 200**)
  - Layer name: **`0`** (title `ORTOFOTO`) — ArcGIS-style numbering. — **VERIFIED**
  - CRS incl. `EPSG:5514` / `102067` (S-JTSK Krovák — **native**), `EPSG:3034/3035/3045/3046`, `EPSG:28403/28404`, `CRS:84`. — **VERIFIED**
  - Live GetMap, EPSG:5514, 256×256 over Prague → **HTTP 200**, `image/png`, 105,690 bytes, real imagery (std 46.8). — **VERIFIED**
- **Access route — ArcGIS REST**: `https://ags.cuzk.gov.cz/arcgis1/rest/services/ORTOFOTO/MapServer?f=json` → **HTTP 200**. Single layer id 0 `ORTOFOTO`; `maxImageHeight: 4096`; **`exportTilesAllowed: true`**; native `wkid 102067 / latestWkid 5514`. — **VERIFIED**
- **Native GSD**: 0.20 m nationally (0.125 m in places). — **DOCUMENTED**
- **Area**: ~78,900 km².
- **Credential**: **none**. — **VERIFIED**
- **Verdict**: access is excellent and keyless; **licence is the blocker** — must confirm reuse terms before use.

---

## 7. Nordics & Baltics

### Denmark — SDFI / Dataforsyningen / Datafordeler
- **Licence**: **CC BY 4.0** (GeoDanmark Ortofoto). Terms PDF: `https://dataforsyningen.dk/asset/PDF/rettigheder_vilkaar/Vilkår for frie geografiske data og CC BY 4_0 licens.pdf`; dataset conditions at `https://datafordeler.dk/vejledning/brugervilkaar/kds-geografiske-data/`. Attribution-only, no NC/ND → all three uses permitted. — **DOCUMENTED**
- **Access**: `https://api.dataforsyningen.dk/` is a dead stub (**HTTP 404** — VERIFIED); services moved to Datafordeler.
  - WMS `https://wms.datafordeler.dk/GeoDanmarkOrto/orto_foraar/1.0.0/WMS` → **HTTP 401, Bearer required**. — **VERIFIED**
  - WMTS `https://wmts.datafordeler.dk/GeoDanmarkOrto/orto_foraar_wmts/1.0.0/WMTS` → **HTTP 401, Bearer required**. — **VERIFIED**
  - Layers `orto_foraar` / `orto_foraar_wmts`, CRS **EPSG:25832** (native, not Mercator-forced). — **DOCUMENTED** (capabilities XML not retrievable without a key)
- **Native GSD**: 0.10–0.125 m (RGB + NIR). — **DOCUMENTED**
- **Area**: ~43,000 km².
- **Credential**: **required** — Datafordeler account, `apikey` param or OAuth. Signup `https://datafordeler.dk/konto/login-oversigt/` (HTTP 200 — VERIFIED reachable), email/MitID. Free for public data. — **DOCUMENTED**

### Finland — NLS / Maanmittauslaitos
- **Licence**: **CC BY 4.0** — `https://www.maanmittauslaitos.fi/en/opendata-licence-cc40`. Attribution-only → all three uses permitted. — **DOCUMENTED**
- **Access**: WMTS `https://avoin-karttakuva.maanmittauslaitos.fi/avoin/wmts/1.0.0/WMTSCapabilities.xml`
  - **HTTP 401** without key; **HTTP 403** with dummy key param; **HTTP 401** with dummy Basic auth — auth mechanism confirmed live. — **VERIFIED**
  - Layer `ortokuva`; tile matrix in **ETRS-TM35FIN (EPSG:3067, native)** plus Web Mercator — not Mercator-only. — **DOCUMENTED**
- **Native GSD**: **0.50 m** — squarely in band. — **DOCUMENTED**
- **Area**: ~338,000 km² (national, continuous refresh).
- **Credential**: **required** — free API key ("API-avain"), email-only signup at `https://omatili.maanmittauslaitos.fi/user/new/avoimet-rajapintapalvelut?lang=en`. Soft rate-limit clause for high-volume use (not a licence restriction). — **DOCUMENTED**

### Estonia — Maa-amet
- **Licence**: Estonian Land and Spatial Development Board open data licence (01.01.2025). PDF fetched: `https://geoportaal.maaruum.ee/docs/Avaandmed/ETAK_open_data_licence.pdf` → **HTTP 200**. Explicitly permits **commercial use and redistribution of derivatives**, attribution-only. — **VERIFIED**
- **Access — WMS**: `https://kaart.maaamet.ee/wms/fotokaart?service=WMS&request=GetCapabilities` → **HTTP 200**. Layer **`EESTIFOTO`**, `SRS EPSG:3301` (Estonian National Grid, native), **`<Fees>none`**, **`<AccessConstraints>none`**. Live GetMap → **HTTP 200**, ~240 KB real PNG. — **VERIFIED**
- **Access — WMTS**: `https://tiles.maaamet.ee/tm/wmts?service=WMTS&request=GetCapabilities` → **HTTP 200**. Layer `foto`; CRS incl. EPSG:3301 and EPSG:3857. — **VERIFIED**
- **Native GSD**: 0.20–0.40 m generally, 0.10–0.16 m in settlements. — **DOCUMENTED**
- **Area**: ~45,000 km².
- **Credential**: **none** — fully keyless, no auth challenge observed. — **VERIFIED**
- **Verdict**: cleanest small source; fully verified end-to-end with an explicit commercial+derivative licence.

### Sweden — Lantmäteriet
- **Licence**: **CC-BY-4.0** declared in the live STAC catalog (`"license":"CC-BY-4.0"` on inspected collections/items). — **VERIFIED**
  - **But** access additionally requires legal/GDPR screening and acceptance of *"särskilda användningsvillkor"* before pixel access. Open licence, **gated access**. — **DOCUMENTED**
- **Access — STAC**: `https://api.lantmateriet.se/stac-bild/v1/` → **HTTP 200**, 731 collections. — **VERIFIED**
  - COG assets are authenticated: e.g. `https://dl1.lantmateriet.se/bild/data/orto/tatort_m/2024/Arvidsjaur/o72750_6900_25_mr24.tif` → **HTTP 401** (Basic auth). — **VERIFIED**
  - WMS `https://maps.lantmateriet.se/ortofoto/wms/v1.3` → **HTTP 401**. — **VERIFIED**
  - Public viewer proxy `https://minkarta.lantmateriet.se/map/ortofoto/?service=wms&request=GetCapabilities` → **HTTP 200** with real pixels, but **carries no licence statement** — likely the fee-based viewing product. **Do not treat as proof of redistribution rights.** — **VERIFIED** (status) / **UNVERIFIED** (rights)
- **Native GSD**: 0.16 m (2019+); 0.25 / 0.40 / 0.50 m older; +0.5 m IR.
- **Area**: ~450,000 km² nominal.
- **Credential**: **required** — OAuth2 Consumer Key/Secret via Geotorget / NGP API portal; free account but **per-product authorization required** and terms text not fully located.
- **Verdict**: metadata licence is open, but bulk pixel access is gated behind legal review. **Not frictionless — deprioritise.**

### Norway — Kartverket / Norge i bilder / Geonorge — **EXCLUDE**
- **Licence**: **"Norge digitalt-lisens"**, *not* NLOD or CC-BY. Geonorge kartkatalog API record reports **`AccessIsOpendata: false`, `AccessIsRestricted: true`**. It is a party-only mutual-rights licence; Geovekst has documented-ly refused it to OpenStreetMap specifically over commercial/redistribution use. Research **no**, commercial **no**, redistribution **no**. — **DOCUMENTED**
- **Access**: `https://wms.geonorge.no/skwms1/wms.nib?service=WMS&request=GetCapabilities` → **HTTP 200 but body is an IP-allowlist auth-failure exception**, no layers. `https://services.norgeibilder.no/wms/ortofoto` → **HTTP 499**. Token endpoint `services.norgeibilder.no/token` requires Norge digitalt party membership. **No anonymous route exists.** — **VERIFIED**
- **Verdict**: **fails the hard licence requirement — exclude.**

---

## 6b. Czechia — ČÚZK (UPGRADED: licence + bulk route now both verified)

The Section 6 caveat is **resolved**. ČÚZK Ortofoto ČR has been open data under **CC BY 4.0 since 2023-07-01**, delivered via INSPIRE ATOM download services.

- **Licence**: **CC BY 4.0**. The ATOM services portal `https://atom.cuzk.gov.cz/` (HTTP 200) links directly to `https://creativecommons.org/licenses/by/4.0/legalcode.cs`. Every feed entry carries `<rights>žádné podmínky neplatí</rights>` ("no conditions apply"). — **VERIFIED**
  - Czech open-data rules forbid providers attaching NC restrictions to open data. All three uses permitted with attribution. — **DOCUMENTED**
- **Access route — INSPIRE ATOM + deterministic static zips (IDEAL)**:
  - `https://atom.cuzk.gov.cz/OI/OI.xml` → **HTTP 200**, `text/xml`, **28,166,597 bytes**, **20,308 `<entry>`** — INSPIRE Orthoimagery, tiled `<E>_<N>` on a 2 km grid. — **VERIFIED**
  - `https://atom.cuzk.gov.cz/ORTOFOTO/ORTOFOTO.xml` → **HTTP 200**, 23,707,340 bytes, **16,301 entries** — Ortofoto ČR JPEG, cut to named map sheets (e.g. "Benešov 0-9"). — **VERIFIED**
  - Per-tile dataset feed, e.g. `https://atom.cuzk.gov.cz/OI/datasetFeeds/CZ-00025712-CUZK_OI_302_5550.xml` → **HTTP 200**, resolving to a direct file link. — **VERIFIED**
  - **Deterministic download pattern**: `https://openzu.cuzk.gov.cz/opendata/OI/<E>_<N>.zip`
    - HEAD `302_5550.zip` → **HTTP 200**, `application/x-zip-compressed`, **6,607,370 bytes**, **`Accept-Ranges: bytes`**. Ranged GET (0-1023) → **HTTP 206**, valid Zip header. — **VERIFIED**
    - Pattern confirmed on `302_5552`, `302_5554`, `302_5556`, `460_5430` → all **HTTP 200**. **No feed traversal needed — tile IDs can be generated.** — **VERIFIED**
- **Access route — WMS (secondary)**: `https://ags.cuzk.gov.cz/arcgis1/services/ORTOFOTO/MapServer/WMSServer` (also `ags.cuzk.cz`), layer `0`, native `EPSG:5514` (S-JTSK Krovák), live GetMap over Prague → **HTTP 200**, real imagery (std 46.8). ArcGIS REST `?f=json` → `maxImageHeight: 4096`, `exportTilesAllowed: true`. — **VERIFIED**
- **Native GSD**: 0.20 m nationally (0.125 m in places). — **DOCUMENTED**
- **Area**: ~78,900 km².
- **Credential**: **none**. — **VERIFIED**
- **Verdict**: **top-tier.** Deterministic static zips + range support + CC BY 4.0 = pipeline as clean as NRW. Czechia alone (~78,900 km²) covers essentially the entire 78,643 km² target.

---

## 7b. Germany — remaining states (delegated survey, live-tested 2026-07-30)

### Niedersachsen (~47,600 km²) — STAC+COG, best German bulk route
- **Licence**: **CC BY 4.0** — in WMS `AccessConstraints` and STAC `"license":"CC-BY-4.0"`. All three uses OK (attribute "LGLN" + year). — **VERIFIED**
- **STAC+COG**: `https://dop.stac.lgln.niedersachsen.de/collections/DOP/items?limit=1` → **HTTP 200**. Item assets are direct COGs on IBM COS (`dop20-rgb.s3.eu-de.cloud-object-storage.appdomain.cloud/...tif`), HEAD → **200**, **`Accept-Ranges: bytes`**. — **VERIFIED**
- **WMS**: `https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms` → **HTTP 200**, layer `ni_dop20`, CRS incl. EPSG:25832/25833. — **VERIFIED**
- GSD 0.20 m (RGB + RGBI). No API key. **No traps found — cleanest STAC route in Europe.**

### Brandenburg (~29,650 km²) — flat static ZIP index
- **Licence**: **dl-de/by-2.0** — on static-index page + WMS AccessConstraints. — **VERIFIED**
- **Static index**: `https://data.geobasis-bb.de/geobasis/daten/dop/` → **HTTP 200**, Apache listing, `rgbi_tif/` and `rgb_jpg/` subfolders, flat zips `dop_<E5>-<N4>.zip`; HEAD → **200**, `application/zip`, ~83 MB, CORS-open. — **VERIFIED**
- **WMS**: `https://isk.geobasis-bb.de/mapproxy/dop20c/service/wms` → **HTTP 200**, layer `bebb_dop20c`. — **VERIFIED**
- GSD 0.20 m. No API key (Geobroker shop bypassable via static mirror). Trap: distinguish `dop20c` (RGB) / `dop20g` (grey) / `dop20cir` (CIR).

### Hessen (~21,100 km²)
- **Licence**: HVGG §18/24 state law, ≈ dl-de/zero-2.0 equivalent — verbatim in WMS AccessConstraints, **explicitly permits commercial use, modification, third-party transmission, no mandatory attribution**. — **VERIFIED**
- **WMS**: `https://www.gds-srv.hessen.de/cgi-bin/lika-services/ogc-free-images.ows` → **HTTP 200**, layers `he_dop20_rgb`, `he_dop20_cir`. — **VERIFIED**
- **INSPIRE ATOM**: `geoportal.hessen.de/mapbender/php/mod_inspireDownloadFeed.php?...` → **HTTP 200**, 40.5 MB, **65,170 per-tile entries**; one tile fetched as `image/tiff` 3000×3000, real 36 MB TIFF. — **VERIFIED**
- GSD 0.20 m, True-Ortho since 2020. No API key. Traps: stream the feed rather than parsing whole; raw TIFF has no embedded world file.

### Baden-Württemberg (~35,750 km²)
- **Licence**: **dl-de/by-2.0** (`govdata.de/dl-de/by-2-0`) — in WMS AccessConstraints. — **VERIFIED**
- **WMS**: `https://owsproxy.lgl-bw.de/owsproxy/ows/WMS_LGL-BW_ATKIS_DOP_20_C` → **HTTP 200**, layer `IMAGES_DOP_20_RGB`, **MaxWidth/Height = 15,000** (largest in Europe), GetMap 3000×3000 EPSG:25832 → **HTTP 200**. — **VERIFIED**
- GSD 0.20 m. No API key. Trap: bulk portal `opengeodata.lgl-bw.de` is an Angular SPA, no scriptable endpoint found — **UNVERIFIED**. WMS serves PNG/JPEG only, not native GeoTIFF.

### Sachsen (~18,400 km²)
- **Licence**: dl-de/by-2.0 — **DOCUMENTED** (landesvermessung.sachsen.de). WMS `Fees` = `kostenfrei`.
- **WMS**: `https://geodienste.sachsen.de/wms_geosn_dop-rgb/guest` → **HTTP 200**, layer `sn_dop_020`, native EPSG:25833/25832, MaxWidth/Height 4096. — **VERIFIED**
- GSD 0.20 m. No API key. Trap: batch-download portal is a JS map-picker, no static index — **UNVERIFIED**.

### Thüringen (~16,200 km²)
- **Licence**: dl-de/by-2.0 — embedded JSON in WMS `Fees`. — **VERIFIED**
- **WMS**: `https://www.geoproxy.geoportal-th.de/geoproxy/services/DOP` → **HTTP 200**, layers `th_dop20pan`, `th_dop200*`, `dop20rgbi_utm_metadaten`; MaxWidth/Height 5000. — **VERIFIED**
- GSD 0.20 m (avoid `DOP200` = 2 m). No API key. Traps: exact plain-RGB 20 cm layer name needs one confirmation pass; composite `th_dop` layer may silently mix GSDs — **pin an explicit layer**. Download portal capped at 12 tiles/session, GUI-driven.

### Berlin (~890 km²) — cleanest German licence
- **Licence**: **dl-de/zero-2.0** (no attribution required) — verbatim in WMS `Fees`. — **VERIFIED**
- **WMS**: `https://gdi.berlin.de/services/wms/dop_2025_fruehjahr` → **HTTP 200**, layers `dop_2025`, `dop20_2025`, native EPSG:25832/25833. — **VERIFIED**
- GSD 0.20 m, vintages 2016–2025. No API key. Traps: legacy `fbinter.stadt-berlin.de` URLs are **404 (dead)**; no bulk static index found; no advertised MaxWidth/Height.

### Schleswig-Holstein (~15,800 km²)
- **Licence**: **CC BY 4.0** — verbatim in WMS `Fees`: `"id":"cc-by/4.0" … "© GeoBasis-DE/LVermGeo SH/CC BY 4.0"`. — **VERIFIED**
- **WMS**: `https://service.gdi-sh.de/WMS_SH_MD_DOP` → **HTTP 200**, layer `DOP20`, CRS EPSG:25832/25833/4647, `AccessConstraints` = "keine Zugriffsbeschränkungen". — **VERIFIED**
- GSD 0.20 m. No API key. Trap: download portal is a Gaialight GUI shell, likely session-based — **DOCUMENTED** only.

### Rheinland-Pfalz (~19,850 km²)
- **Licence**: **dl-de/by-2.0** — verbatim in WMS `Fees` with full attribution string. — **VERIFIED**
- **WMS**: `https://www.geoportal.rlp.de/mapbender/php/wms.php?inspire=1&layer_id=61676&withChilds=1&REQUEST=GetCapabilities&SERVICE=WMS` → **HTTP 200**, layer `rp_dop20`. — **VERIFIED**
- GSD 0.20 m. No API key. **Trap**: direct `geo4.service24.rlp.de/wms/dop20.fcgi` → **HTTP 403** (dead path) — must use the mapbender proxy URL.

### Bremen (~420 km²)
- **Licence**: **CC BY 4.0** ("Landesamt GeoInformation Bremen") — verbatim in WMS `Fees`. — **VERIFIED**
- **WMS**: `https://geodienste.bremen.de/wms_dop20_2023` → **HTTP 200**, layers `DOP20_2023_HB`, `DOP20_2023_BHV`. Historical `wms_dop_lb` (10 cm, 2002–2012) also **HTTP 200**. — **VERIFIED**
- GSD 0.20 m current. No API key. No traps.

### Saarland (~2,570 km²)
- **Licence**: dl-de/by-2.0 — **DOCUMENTED** (geoportal.saarland.de); WMS itself only says `<Fees>None</Fees>`, `<AccessConstraints>noLimitations</AccessConstraints>`.
- **WMS**: `https://geoportal.saarland.de/freewms/dop` → **HTTP 200**, layers `WMS_SL_DOP`, `sl_dop`, `sl_dop_info`. — **VERIFIED**
- GSD 0.20 m. No API key. No traps.

### Sachsen-Anhalt (~20,450 km²) — LICENCE CONFLICT
- **WMS**: `https://www.geodatenportal.sachsen-anhalt.de/wss/service/ST_LVermGeo_GDI_DOP20/guest` → **HTTP 200**, layer `lsa_lvermgeo_dop20`. — **VERIFIED**
- **Trap**: `<Fees>Kostenverordnung für das amtliche Vermessungswesen Sachsen-Anhalt</Fees>` cites a **paid fee ordinance**, contradicting the dl-de/by-2.0 claim found in search. AccessConstraints link returned HTTP 302, unresolved. **Licence UNVERIFIED — do not use until the Nutzungsbedingungen page is read in full.**

### Mecklenburg-Vorpommern (~23,200 km²) — LICENCE CONFLICT
- **WMS**: `https://www.geodaten-mv.de/dienste/adv_dop20` → **HTTP 200**, layers `WMS_MV_DOP20` / `mv_dop`. — **VERIFIED**
- **Trap**: `<Fees>…Für die Nutzung können Kosten anfallen.</Fees>` ("costs may apply") and AccessConstraints points to a fee schedule PDF, contradicting the "free since 9 June 2024" narrative. **Licence UNVERIFIED.**
- GSD 0.10/0.20/0.40 m, True-Ortho since 2018.

### Hamburg (~755 km²) — NO WORKING ENDPOINT
- **Licence**: dl-de/by-2.0 — **DOCUMENTED** (transparenz.hamburg.de).
- **All tested endpoints dead**: `https://geodienste.hamburg.de/HH_WMS_DOP20` → **HTTP 404**; also `HH_WMS_DOP`, `HH_WMS_DOP_belaubt`, `HH_WMS_Cache_DOP20` → all **404**. Static zip `daten-hamburg.de/.../DOP20_HH_fruehjahrsbefliegung_2017.zip` → 301 then **404**. Catalog API returns 200 but every listed resource URL (2013–2018) is stale. — **VERIFIED BROKEN**
- **Verdict**: valid licence, **no working access route**. Needs manual follow-up with LGV Hamburg.

---

## 8. Benelux

### Luxembourg — ACT / data.public.lu
- **Licence**: **CC0** (public domain) — `"license":"cc-zero"` via data.public.lu dataset API. All three uses **yes**, no attribution required. — **VERIFIED**
- **Access A (best)**: static JP2 downloads on data.public.lu (S3-hosted), **native EPSG:2169**, whole-country + per-commune tiles, no auth → **HTTP 200**. — **VERIFIED**
- **Access B**: WMS `https://wms.geoportail.lu/opendata/service` → **HTTP 200**, native EPSG:2169, `Fees=none`, `AccessConstraints=none`, GetMap returns real imagery. — **VERIFIED**
- GSD ≤0.10 m. Area ~2,586 km². No credential.
- **TRAP**: WMTS `wmts1.geoportail.lu` (HTTP 200) **reprojects every ortho layer to EPSG:3857 Web Mercator only** — no native tile matrix, despite a layer misleadingly named `ortho_2019_luref`. **Use WMS or static JP2.** — **VERIFIED**

### Belgium — Flanders (AGIV / geopunt)
- **Licence**: "Modellicentie voor gratis hergebruik v1.0" — `https://data.vlaanderen.be/doc/licentie/modellicentie-gratis-hergebruik/v1.0` — explicitly permits reproduce / redistribute / adapt / **commercially exploit**, attribution only. All three uses **yes**. — **DOCUMENTED**
- **WMS**: `https://geo.api.vlaanderen.be/OMWRGBMRVL/wms` → **HTTP 200**, layer `Ortho`, native **EPSG:31370**, MaxWidth/Height 2048, GetMap → valid PNG. — **VERIFIED**
- **WMTS**: `https://geo.api.vlaanderen.be/OMW/wmts` → **HTTP 200**, layers `omwrgb25vl`…`omwrgb08_11vl`, TileMatrixSet `BPL72VL` (native Lambert 72). — **VERIFIED**
- GSD 0.15 m (2025.04 mosaic). Area ~13,500 km² (incl. Brussels). No credential.
- **Traps**: WMTS deepest zoom (0.031 m/px) is **resampled beyond native GSD**, not real resolution. Separate `OGW` 10 cm endpoints respond 200 but only cover 2013–2015 — **stale, do not use as current**.

### Belgium — Wallonia (SPW)
- **Licence**: **CC-BY 4.0** per per-dataset catalogue entry (geoportail.wallonie.be/catalogue/dfc9f3a2-…). — **UNVERIFIED at primary-source-text level** (obtained via page summary).
- **WMS**: `https://geoservices.wallonie.be/arcgis/services/IMAGERIE/ORTHO_LAST/MapServer/WMSServer` → **HTTP 200**, layer `ORTHO` (RGB+NIR 4-band), CRS incl. native EPSG:31370 and EPSG:3812; GetMap in EPSG:31370 → **HTTP 200**, valid 512×512 PNG. — **VERIFIED**
- GSD 0.25 m. Area ~16,844 km². No credential.
- **TRAP — licence conflict**: legacy T&C documents (`mentions-legales.html`, `LicServicesSPW.pdf` 2016, `LicData.pdf` 2013 served from a path literally named `/files/Poubelle/`) **forbid commercial reproduction "sans autorisation préalable."** These look superseded by the per-dataset CC-BY, but **get legal sign-off before commercial reuse.**

---

## 9. Catalonia — ICGC (regional, inside Spain — not additive to the Spain total)

- **Licence**: **CC BY 4.0** — referenced from ICGC "Reutilització de la informació". All three uses **yes** (attribution). Exceptions for American-flight orthophotos and some 1:1,000 maps **do not** cover the current territorial colour ortho series. — **VERIFIED**
- **WMS**: `https://geoserveis.icgc.cat/servei/catalunya/orto-territorial/wms` → **HTTP 200** (126 KB XML), layers `ortofoto_25cm_color_{2013..2025}`, CRS incl. native **EPSG:25831**; GetMap at native 0.25 m/px, 2000×2000 → **HTTP 200**. MaxWidth/Height 4096. — **VERIFIED**
- **Bulk (best fidelity)**: static directory index `https://datacloud.icgc.cat/datacloud/orto-territorial/gpkg_unzip/` → **HTTP 200**, no login. Whole-Catalonia seamless **GeoPackage** mosaics per year 2009–2025 (2025 file = 210 GB), **`Accept-Ranges: bytes`** confirmed → streamable via GDAL `/vsicurl/`. IRC/NIR 25 cm also 2009–2025. — **VERIFIED**
- GSD 0.25 m. Area ~32,000 km². No credential.
- **Trap**: the separate WMTS basemap endpoint serves a rendered pyramid, not the raw territorial layer — use WMS or the bulk GPKG. ECW is proprietary; **GPKG is the open bulk format.**
- **Note**: Catalonia overlaps Spain/PNOA. Value = a **higher-fidelity, multi-year, directly-downloadable** alternative for that 32,000 km², not extra ground.

---

## 10. Portugal — DGT

- **Licence**: **CC BY 4.0**. WMS `<Fees>` = **`no conditions apply`**. DGT states data from the Data Center is under CC-BY 4.0, free and unrestricted use, obligation only to credit DGT as owner. All three uses **yes**. — **VERIFIED** (fees field) / **DOCUMENTED** (DGT terms)
- **Access — WMS**: `https://ortos.dgterritorio.gov.pt/wms/ortosat2023`
  - GetCapabilities 1.3.0 → **HTTP 200**, 10,541 bytes. — **VERIFIED**
  - Layers: **`OrtoSat2023`**, `ortoSat2023-CorVerdadeira` (true colour), `ortoSat2023-FalsaCor` (false colour). — **VERIFIED**
  - CRS: **`EPSG:3763`** (PT-TM06/ETRS89 — native), `EPSG:4258`, `EPSG:4326`, `EPSG:3857`. — **VERIFIED**
  - Live GetMap, EPSG:3763, 256×256 → **HTTP 200**, `image/png`, 48,092 bytes, real imagery (std 53.0). — **VERIFIED**
  - Note: `ortos.dgterritorio.gov.pt/wms/ortos2018` → **HTTP 404**; per-year endpoints vary, enumerate before use.
- **Access — Data Center**: `https://cdd.dgterritorio.gov.pt/` → HTTP 307 (redirects, reachable). DGT documents WMS, WMTS, WFS and **OGC API** routes on `https://www.dgterritorio.gov.pt/dados-abertos`. Bulk file route **not** live-verified. — **DOCUMENTED**
- **Native GSD**: 0.30 m (OrtoSat 2023, satellite-derived); 0.25 m (2018 + 2021 north-zone aerial, RGB+NIR); 0.50 m (2010, RGB+IV). — **DOCUMENTED**
- **Area**: ~89,000 km² continental Portugal.
- **Credential**: **none**. — **VERIFIED**
- **Caveat**: OrtoSat2023 is **satellite**-derived at 0.30 m, not classic aerial. For a strictly-aerial corpus prefer the 0.25 m 2018/2021 aerial series.

---

## 11. Excluded sources

| Source | Reason | Marker |
|---|---|---|
| **Norway** (Kartverket / Norge i bilder) | Licence is **"Norge digitalt-lisens"**, a restricted party-agreement, not open. Geonorge API reports `AccessIsOpendata: false`, `AccessIsRestricted: true`. Geovekst documented-ly refused it to OSM over commercial/redistribution. WMS returns an IP-allowlist auth failure; token needs party membership. **No anonymous route.** | VERIFIED / DOCUMENTED |
| **Ireland** (OSi / Tailte Éireann) | Open CC-BY-4.0 covers **vector only**. Zero imagery services among 182 ArcGIS REST services checked. Orthophoto is a paid product behind sales contact / National Mapping Agreement. Classic vector-open / raster-closed split. | VERIFIED |
| **UK** (Ordnance Survey) | **Refuted.** OS OpenData has no RGB aerial layer. OS MasterMap Imagery Layer (25 cm) is Premium/paid; non-transferable; redistribution of derived crops needs separate permission. | DOCUMENTED |
| **Sweden** (Lantmäteriet) | Licence is CC-BY-4.0 (verified in STAC), **but** pixel access requires OAuth2 + per-product authorization + legal/GDPR screening. COG assets → 401. Not frictionless. **Deprioritise, not disqualified.** | VERIFIED |
| **Hamburg** (DE) | Valid dl-de/by-2.0 licence but **every** discoverable endpoint returns 404. No working access route. | VERIFIED BROKEN |
| **Sachsen-Anhalt, Mecklenburg-Vorpommern** (DE) | WMS live, but capabilities cite **fee ordinances** contradicting open-licence claims. Resolve before use. | UNVERIFIED |

---

## 12. Summary — reachable area

**Tier A — open licence confirmed + bulk route verified + NO credential**

| Country / region | km² | Route | Licence |
|---|---:|---|---|
| France | 552,000 | ATOM → per-dept JP2 7z (Lambert-93) | Etalab 2.0 |
| Spain | 505,000 | WMS native UTM, 4096 px | CC BY 4.0 |
| Germany (13 states) | 312,880 | STAC+COG, static indexes, WMS | dl-de/zero, dl-de/by, CC BY |
| Portugal | 89,000 | WMS native EPSG:3763 | CC BY 4.0 |
| Czechia | 78,900 | Deterministic static zips + ATOM | CC BY 4.0 |
| Estonia | 45,000 | WMS/WMTS native EPSG:3301 | Estonian open data licence |
| Netherlands | 41,500 | WMTS native EPSG:28992 | public domain / none |
| Flanders (BE) | 13,500 | WMS/WMTS native EPSG:31370 | Modellicentie gratis hergebruik |
| Luxembourg | 2,586 | static JP2 + WMS native EPSG:2169 | CC0 |
| **Total (no credential)** | **≈1,640,000 km²** | | |

*(Catalonia's 32,000 km² is inside Spain — a higher-fidelity alternative route, not additional ground.)*

**Tier B — free credential required**: Finland 338,000 km² (CC BY 4.0, free API key) + Denmark 43,000 km² (CC BY 4.0, free Datafordeler account) = **+381,000 km²** → **≈2,021,000 km² with credentials**.

**Tier C — access works, licence unresolved**: Poland 312,700 · Wallonia 16,844 · Sachsen-Anhalt 20,450 · Mecklenburg-Vorpommern 23,200 = ~373,000 km² pending licence sign-off.

**Against the 78,643 km² target**: Tier A alone is **~21× oversupply** with zero credentials. Czechia by itself (~78,900 km²) covers the whole target.

**Build order (top 5)**
1. **NRW (DE)** — dl-de/zero-2.0 (no conditions at all), 36,616 static JP2 tiles with range reads, plus WMS *and* WCS. Lowest legal + technical risk.
2. **Czechia** — CC BY 4.0, deterministic `openzu.cuzk.gov.cz/opendata/OI/<E>_<N>.zip`, no feed traversal needed. Covers the full target alone.
3. **Niedersachsen (DE)** — CC BY 4.0 STAC+COG on S3 with range reads; the most modern API in this study.
4. **Spain PNOA** — CC BY 4.0, keyless WMS at native UTM up to 4096 px; by far the largest single-country pool.
5. **Netherlands PDOK** — CC0-grade, keyless, native EPSG:28992, 10 archived years for temporal diversity at exactly 0.25 m.

Rounding out: **France** is the biggest area and the archive route is genuinely native-CRS, but budget for 7z multi-part unpacking and a 1 req/s rate limit; **Portugal**, **Estonia**, **Flanders**, **Luxembourg**, **Bayern**, **Brandenburg**, **Hessen** are all clean adds.

**Cross-cutting traps observed**
- **Web-Mercator-only rendered mosaics** (lower fidelity): France `data.geopf.fr` WMS ortho layers (EPSG:3857 *only* — use the ATOM archive instead); Luxembourg `wmts1.geoportail.lu`; Catalonia's WMTS basemap.
- **Resampled-beyond-native zoom**: Flanders WMTS bottom level (0.031 m/px) is interpolation, not resolution.
- **Soft-404s returning HTTP 200**: Spain's guessed INSPIRE ATOM URL serves the IGN homepage. Always check payload, not just status.
- **Flaky endpoints**: Poland's GUGiK WMS alternated 404 / 0-byte / 200 across attempts — needs retries.
- **Dead legacy URLs still in docs/tutorials**: Berlin `fbinter.stadt-berlin.de`, Rheinland-Pfalz `geo4.service24.rlp.de`, Denmark `api.dataforsyningen.dk`, all Hamburg DOP endpoints, Ireland `osi.ie`.
- **Licence conflicts**: Wallonia (per-dataset CC-BY vs legacy T&C forbidding commercial reproduction); Sachsen-Anhalt and MV (fee ordinances cited in live capabilities).

---

## CORRECTION 2026-07-30 (post-verification, Wave A planning)

**Netherlands / PDOK is CC BY 4.0, not public domain / CC0.** This file recorded it as
"public domain"; that is wrong. Verified in the ISO 19115 record the WMTS capabilities
link to: `Naamsvermelding verplicht, Beeldmateriaal.nl`, anchored to the CC BY 4.0 deed.
The service's `Fees=none` / `AccessConstraints=none` describe transport, not rights, and
must never be cited under a rights decision.

Consequence: attribution is REQUIRED for every PDOK-derived crop. Also verified: PDOK does
publish a genuine native `EPSG:28992` TileMatrixSet (20 levels), so the route is not
Web-Mercator-only — but there is no 0.25 m RD level, so the route takes level 13 (0.42 m)
rather than upsampling at level 14.
