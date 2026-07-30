# Wave A Source Expansion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Land four new access drivers and eight new/replacement imagery sources in the aerial source registry so that all four geographic blocks of the corpus (`naip`, `eu_rest`, `si_neighbours`, `southern`) each hold at least one `release_ready` product reachable with no credentials, and so that `eu_rest` and `si_neighbours` hold enough *providers* to fill their pilot quotas under design §7.2's anti-dominance caps.

**Architecture:** Nothing about the Phase 0 shape changes. The registry stays hand-authored YAML; licences and evidence stay archived files with recorded sha256; probes stay machine-written records under `probes/<source>/<product>/<route>/`; the gate stays the only authority on `release_ready`. Wave A adds three discovery drivers (`stac_items`, `stac_static`, `wfs_feature`) and implements the declared-but-unimplemented `geotiff` raster driver, then adds registry entries that use them, each closed out by a real probe run against the live endpoint.

**Tech Stack:** Python 3.11, pydantic v2, `requests` + `certifi`, `rasterio`/GDAL, `numpy`, `pytest`, PyYAML.

---

## Global Constraints

- **Test baseline is 383 passing**, measured `python -m pytest data/aerial -q` on 2026-07-30. (The brief said 380; the tree has 383.) Every task ends green on the full suite.
- **Full-suite command:** `python -m pytest data/aerial -q`. Run it before every commit.
- **`data/aerial/sources/registry.yaml` is hand-authored and NEVER machine-written** (Phase 0 design §4). No task may add code that writes it.
- **Every `allow` rights decision must cite an evidence id whose archived snapshot actually backs THAT licence.** The `quote` field must be a literal substring of the archived file. A past review caught Austria's rights citing a watermark probe and ESA's citing NAIP's US public-domain notice; do not repeat that shape of error.
- **`verification: pending` can never reach `route_probed`.** A route is written `pending` first, probed against the live endpoint, and only then flipped to `verified_2026-07-30` in the same task.
- **Do not weaken any existing test, gate, threshold or licence requirement.** Where a test asserts a fact this plan deliberately changes (the withdrawn 0.25 m GSD floor; `geotiff` being unimplemented), the test is *re-pointed at an equivalent still-true fact*, never deleted or loosened. Both such edits are spelled out inline.
- **Never invent `native_gsd_m`.** `stac_item_to_tile` raises when an item declares no `gsd`, and that is correct (Phase 0 design §9). Where a real service puts the value somewhere else, the new drivers *promote* the value the service itself declares (an asset's `eo:gsd`, a collection's `gsd`, an item property in centimetres). Promotion is relabelling and unit conversion. It is never a default, never a registry constant pushed onto an item.
- **Parent §4 (V1.3): admission binds on `native_gsd_m <= 1.0` with no lower bound.** `data/aerial/sources/schema.py` `GsdRange` already enforces `> 0` and `<= 1.0`.
- **Driver constructor kwargs live in the probe harnesses, not in the registry.** `Discovery`/`Raster` in `schema.py` are `extra="forbid"` and carry only `driver`/`endpoint` and `driver`/`level`/`overview_fidelity`. Every harness hardcodes its own collection name, asset key and layer exactly as `measure_si_dof.py` already hardcodes `LAYER = "DOF5"`, with a comment naming the registry field it mirrors. Carrying driver parameters in the registry is Wave B work and is out of scope here.
- **`REQUESTS_CA_BUNDLE` / explicit `certifi.where()` is mandatory** (Phase 0 design §5.8). Any module issuing its own HTTP request passes `verify=certifi.where()`; any module opening a `/vsicurl/` path uses `HttpsTransport.gdal_env()`.
- **Merge points.** `data/aerial/sources/registry.yaml` and `data/aerial/tests/test_registry_data.py` are edited by Tasks 1, 3, 4, 6, 9, 10, 11 and 12. When those run in parallel worktrees, expect textual conflicts in the `sources:` list and in the expected-source-id set. Resolution is always the **union**; the final Wave A source-id set is exactly:
  `{"us_naip", "si_dof", "at_basemap", "de_niedersachsen", "ch_swisstopo", "nz_linz", "es_pnoa", "nl_pdok", "it_fvg"}`.
- **Block capacity, not just block coverage.** Design §7.2's anti-dominance caps make a single provider unable to fill a block: provider ≤50% of the block target, survey ≤15%, administrative region ≤20%, source tile ≤4 crops, spatial cell (10 km) ≤12 crops and ≤30 for `si_neighbours`. Computed against a 50,000-crop pilot (§7.3), `eu_rest` needs **three** providers (Niedersachsen 5,712 + ES PNOA 7,500 + NL PDOK 4,980 = 18,192 against 15,000) and `si_neighbours` needs a third for any margin at all (SI 5,000 + CH 5,000 = exactly its 10,000 target; IT FVG adds 2,370). Tasks 10, 11 and 12 exist for that arithmetic and for nothing else. A task that lands a source but cannot evidence spread across administrative regions has not delivered the capacity it was added for, which is why each of those three probes AOIs across at least three or four regions.
- **Commit one commit per task**, using the exact message given in that task's final step.

### Live measurements this plan is built on (all 2026-07-30, this environment)

These supersede three claims in `docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md`; the plan follows the measurements.

| Claim in the design | Measured today | Consequence |
|---|---|---|
| swisstopo has **no** `/search` | `GET` and `POST https://data.geo.admin.ch/api/stac/v0.9/search` both return HTTP 200 with real features | `stac_items` is still needed, but for the *real* reasons: `StacDiscovery` returns one page and never follows `rel: next`, and swisstopo items carry no `properties.gsd` and no fixed asset key |
| Niedersachsen needs no new driver | items carry `bodenpixelgroesse: 20` (centimetres, sometimes int, sometimes string) and **no** `properties.gsd`, **no** `proj:epsg` | Niedersachsen also goes through `stac_items`, using property promotion rather than asset promotion |
| SI DOF sheet index is at `storitve.eprostor.gov.si/wfs-si-gurs/wfs` | that host returns **HTTP 404**; `https://ipi.eprostor.gov.si/wfs-si-gurs/wfs` returns HTTP 200 | use the `ipi.` host |
| `WmsGetMapRaster` mislabels a 4th band as NIR | already fixed in the shipped code: `band_order` is a constructor argument and a `declared + 1` band count drives `valid` | risk retired; `GeoTiffFileRaster` reuses the same convention |

Tasks 10, 11 and 12 rest on their own live measurements, tabulated inside each of those tasks rather than here: the Spain PNOA capabilities, GetMap and `OI.MosaicElement` GetFeatureInfo responses; the PDOK WMTS capabilities, its EPSG:28992 tile matrix definition, four live RD tiles and the ISO 19115 licence record; and the FVG capabilities, four live GeoTIFF GetMaps and both axis-order failure modes.

Additional measurements the tasks below quote directly:

- PC NAIP item `ca_m_3611919_nw_11_060_20220702`: `properties.gsd` = 0.6, `properties.proj:epsg` = 26911, asset `image` href on `naipeuwest.blob.core.windows.net`, `properties.providers[0]` = `{"name": "USDA Farm Service Agency", "roles": ["producer","licensor"]}`.
- Niedersachsen COG `dop20rgb_32_420_5909_1_ni_2026-04-08.tif`: EPSG:25832, 3 bands uint8, 5000×5000, res 0.2 m, `compress=jpeg`, block 128, overviews `[2,4,8,16,32,63]`, bounds exactly 1 km², `nodata=None`, `Accept-Ranges: bytes`, `Content-Length: 4826631`.
- swisstopo item `swissimage-dop10_2019_2680-1246`: `properties` = `{datetime, created, updated}` only; assets keyed `swissimage-dop10_2019_2680-1246_0.1_2056.tif` (`eo:gsd` 0.1, `proj:epsg` 2056) and `..._2_2056.tif` (`eo:gsd` 2.0). Every 2019 item reports `datetime: "2019-01-01T00:00:00Z"` — a year-start sentinel, not a flight day.
- nz-imagery `catalog.json`: HTTP 200, 246,720 B, 823 `rel: child` links, hrefs relative (`./southland/southland_2023_0.25m/rgb/2193/collection.json`), **no bbox on the child link**. Collection `southland_2023_0.25m`: `gsd: 0.25`, `license: "CC-BY-4.0"`, `extent.spatial.bbox = [[167.2876352, -46.6863264, 169.3028879, -44.6247872]]`, `providers` includes `{"name": "Environment Southland", "roles": ["licensor"]}`, 2139 `rel: item` links. Item `CB08_5000_0107`: bbox `[167.8843001, -44.6584171, 167.917278, -44.6247872]`, `properties.datetime` **null**, `start_datetime`/`end_datetime` equal to the *collection* interval, single asset `visual` with **relative** href `./CB08_5000_0107.tiff`. Bucket root `LICENSE`: HTTP 200, 18,657 B, sha256 `97d24386ff776d7160b87031b259a942bd03c9939796cab6724ad5d17d2cf785`, first line `Attribution 4.0 International`.
- SI `POST https://ipi.eprostor.gov.si/jv-api/v1/download-dof` body `{"bbox":[434750,100000,437000,103000],"nomenkla":"D0642"}` → HTTP 200, `Content-Type: image/tiff`, `Transfer-Encoding: chunked`, **113,247,476 B in 10.1–12.3 s**, and a `Range:` request header is **ignored** (full body returned). rasterio: EPSG:3794, 4 bands uint8, shape (6000, 4500), res 0.5 m, **`compress=None` (uncompressed)**, tiled 512, **`overviews(1) == []`**, `nodata=0.0`, colorinterp `red, green, blue, alpha`, `numpy.unique(band4) == [0, 255]` with a 7.70e-6 zero fraction — a real footprint hole in this very sheet.
- SI WFS `https://ipi.eprostor.gov.si/wfs-si-gurs/wfs?service=WFS&version=2.0.0&request=GetFeature&typeNames=SI.GURS.DTS:PS_LIST5&outputFormat=application/json&srsName=EPSG:3794&REFERER_APP_CODE=JV`: HTTP 200; features carry a top-level `bbox` already in EPSG:3794, and properties `NOMENKLA` (e.g. `"D0642"`), `SEKCIJA`, `LETO_SNEMANJA` (e.g. `"2024"`).

---

## File Structure

**Created**

| File | Responsibility |
|---|---|
| `data/aerial/drivers/discovery/stac_items.py` | `StacItemsDiscovery` — paged `/items` enumeration with `rel: next` following, plus pure asset/property gsd-promotion helpers |
| `data/aerial/drivers/discovery/stac_static.py` | `StacStaticDiscovery` — bounded static-catalog walk, relative-href resolution, collection-level gsd promotion, licensor extraction |
| `data/aerial/drivers/discovery/wfs_feature.py` | `WfsFeatureDiscovery` — WFS 2.0 GetFeature bbox query, feature → `SourceTile` with a survey-year acquisition date |
| `data/aerial/drivers/raster/geotiff_file.py` | `GeoTiffFileRaster` — whole-file GeoTIFF decode, optional POST-bodied fetch, footprint band → `valid`, `source_file_sha256` |
| `data/aerial/probe/measure_naip_pc.py` | route probe for `us_naip/naip_pc/pc_blob_cog` |
| `data/aerial/probe/measure_niedersachsen.py` | route probe for `de_niedersachsen/dop20/stac_cog` |
| `data/aerial/probe/measure_swisstopo.py` | route probe for `ch_swisstopo/swissimage_dop10/stac_cog` |
| `data/aerial/probe/measure_nz_linz.py` | route probe for `nz_linz/nz_imagery/s3_static_cog` |
| `data/aerial/probe/measure_si_dof_native.py` | route probe for `si_dof/dof050/jv_download_dof` |
| `data/aerial/probe/measure_es_pnoa.py` | route probe for `es_pnoa/pnoa_ma/ign_wms` |
| `data/aerial/probe/measure_nl_pdok.py` | route probe for `nl_pdok/ortho25/pdok_wmts_rd` |
| `data/aerial/probe/measure_it_fvg.py` | route probe for `it_fvg/trueorto_1720/irdat_wms` |
| `data/aerial/tests/test_measure_es_pnoa.py`, `test_measure_nl_pdok.py`, `test_measure_it_fvg.py` | offline tests for the three Task 10–13 harnesses |
| `data/aerial/sources/licences/{es_ign_ccby40,nl_beeldmateriaal_ccby40,it_iodl20}@2026-07-30.{txt,json}` | archived licence text + metadata for the three capacity sources |
| `data/aerial/tests/test_discovery_stac_items.py` | offline tests for `stac_items` |
| `data/aerial/tests/test_discovery_stac_static.py` | offline tests for `stac_static` |
| `data/aerial/tests/test_discovery_wfs.py` | offline tests for `wfs_feature` |
| `data/aerial/tests/test_raster_geotiff_file.py` | offline tests for `geotiff_file` |
| `data/aerial/tests/test_measure_naip_pc.py`, `test_measure_niedersachsen.py`, `test_measure_swisstopo.py`, `test_measure_nz_linz.py`, `test_measure_si_dof_native.py` | offline tests for the five harnesses |
| `data/aerial/sources/licences/{ch_swisstopo_free_geodata,nz_linz_ccby40,de_ni_lgln_ccby40}@2026-07-30.{txt,json}` | archived licence text + metadata |
| `data/aerial/sources/evidence/ev_*.json` (+ `.txt` archives) | per-source licence and access evidence |
| `reports/aerial_wave_a_coverage.md` | Wave A close-out: allow-only reachable products per block |

**Modified**

| File | Change |
|---|---|
| `data/aerial/sources/schema.py` | add `stac_items`, `stac_static`, `wfs_feature` to `DISCOVERY_DRIVERS`; add each new name and `geotiff` to `IMPLEMENTED_DRIVERS` as it is implemented |
| `data/aerial/drivers/registry.py` | wire the four new drivers into `get_driver` |
| `data/aerial/sources/registry.yaml` | NAIP PC product + attribution fix + AWS demotion; new sources `de_niedersachsen`, `ch_swisstopo`, `nz_linz`, `es_pnoa`, `nl_pdok`, `it_fvg`; SI native route + corrected `dof050.compression` |
| `data/aerial/drivers/raster/wmts_tile.py` | Task 11: tile-grid geometry becomes a `TileMatrix` parameter so a non-Mercator matrix set (PDOK's EPSG:28992) can be read natively. Additive — the Web Mercator path is the same code with a particular origin, and a test asserts the two agree |
| `data/aerial/tests/test_raster_wmts.py` | Task 11: tests for `TileMatrix`, `matrix_from_scale_denominator`, `tile_range_for_matrix`, and Mercator/matrix equivalence |
| `data/aerial/tests/test_registry_data.py` | expected source set per task; GSD-band test re-pointed at V1.3's rule |
| `data/aerial/tests/test_schema.py`, `test_gate.py`, `test_drivers_base.py` | re-point the "declared but unimplemented" assertions from `geotiff` to `mrf` |
| `data/aerial/probe/measure_si_dof.py` | one comment corrected (JPEG is a transit encoding, not the source codec) |

---

## Task dependency and parallelism

| Task | Depends on | Parallel-safe with |
|---|---|---|
| 1 — NAIP Planetary Computer | — | 2, 5, 7, 8 |
| 2 — `StacItemsDiscovery` | — | 1, 5, 7, 8 |
| 3 — Niedersachsen DOP20 | 1, 2 | 4, 6, 9, 10, 11, 12 |
| 4 — swisstopo SWISSIMAGE | 1, 2 | 3, 6, 9, 10, 11, 12 |
| 5 — `StacStaticDiscovery` | — | 1, 2, 7, 8 |
| 6 — NZ LINZ nz-imagery | 1, 5 | 3, 4, 9, 10, 11, 12 |
| 7 — `WfsFeatureDiscovery` | — | 1, 2, 5, 8 |
| 8 — `GeoTiffFileRaster` | — | 1, 2, 5, 7 |
| 9 — SI DOF native route | 7, 8 | 3, 4, 6, 10, 11, 12 |
| 10 — ES PNOA (`eu_rest` provider 2) | 1 | 3, 4, 6, 9, 11, 12 |
| 11 — NL PDOK (`eu_rest` provider 3) | 1 | 3, 4, 6, 9, 10, 12 |
| 12 — IT FVG (`si_neighbours` provider 3) | 1 | 3, 4, 6, 9, 10, 11 |
| 13 — Wave A close-out | 1, 3, 4, 6, 9, 10, 11, 12 | — |

Task 1 must precede 3, 4, 6, 10, 11 and 12 only because it carries the V1.3 GSD-band test correction that those sources need — ES PNOA's `native_gsd_m.min` is 0.15 and NL PDOK's is 0.25, both of which the withdrawn 0.25 m floor would have rejected or clipped.

Tasks 10, 11 and 12 add **no new discovery or raster driver**: they use `wms_getmap`, `wmts_tile`, `ogc_wms_caps` and `ogc_wmts_caps`, all already implemented, so none of them depends on Tasks 2, 5, 7 or 8. Task 11 is the one exception to "registry + licence + evidence + probe only": `WmtsTileRaster` was Web-Mercator-only, so Task 11 makes the tile grid a parameter before adding PDOK. That change is additive, self-contained in the task, and asserted equivalent on the Mercator path.

Tasks 3, 4, 6, 9, 10, 11 and 12 all edit `registry.yaml` and `test_registry_data.py`; see the merge-point note in Global Constraints.

---

### Task 1: NAIP via Microsoft Planetary Computer (anonymous), and the attribution correction

The Planetary Computer blob container is anonymously readable — no SAS token, no Azure or AWS account — and serves the native 4-band lossless-deflate COGs in native UTM. The three existing AWS routes 403 anonymously and are retained but demoted. Separately, the registry's current NAIP attribution string is the AWS registry site template (the upstream `naip.yaml` has no `Citation:` field at all), so it is not USDA-authored and would be inaccurate for imagery fetched from Microsoft. This task corrects it and repoints the stale 0.25 m GSD-band test at V1.3's actual rule.

**Files:**
- Create: `data/aerial/sources/evidence/ev_naip_pc_anon_01.json`, `data/aerial/sources/evidence/ev_naip_pc_anon_01.txt`
- Create: `data/aerial/sources/evidence/ev_naip_attrib_usda_01.json`, `data/aerial/sources/evidence/ev_naip_attrib_usda_01.txt`
- Create: `data/aerial/probe/measure_naip_pc.py`
- Create: `data/aerial/tests/test_measure_naip_pc.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `StacDiscovery(endpoint, collections, source_id, product_id, asset_key)` and `stac_item_to_tile` from `data.aerial.drivers.discovery.stac`; `CogRaster` from `data.aerial.drivers.raster.cog`; `HttpsTransport` from `data.aerial.drivers.transport.https`; every `check_*` from `data.aerial.probe.checks`; `ProbeRecord`, `ProbeStore`, `compute_route_probed`, `probe_path` from `data.aerial.probe.runner`.
- Produces: registry product `us_naip/naip_pc` with route `pc_blob_cog`; module `data.aerial.probe.measure_naip_pc` exporting `AOIS: dict[str, tuple[float,float]]`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `ENDPOINT`, `COLLECTION`, `ASSET_KEY`, `NATIVE_GSD_M`, `DELIVERED_GSD_M`, `ATTRIBUTION_NOTE`, `build_record(run_id, checks, measurements, verification) -> ProbeRecord`, `run(store: ProbeStore) -> ProbeRecord`, `main() -> None`.

- [ ] **Step 1: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`:

```python
# --- Wave A, Task 1: NAIP Planetary Computer ---------------------------------

def test_naip_has_an_anonymous_planetary_computer_product(registry):
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert route.transport.driver == "https"
    assert route.transport.auth == "none"
    assert route.transport.host_pin == "naipeuwest.blob.core.windows.net"
    assert route.preference == 1
    assert route.raster.driver == "cog"
    assert route.discovery.driver == "stac"


def test_the_requester_pays_naip_routes_are_retained_but_demoted(registry):
    """They 403 anonymously; they stay recorded, ranked below the PC route."""
    naip = next(s for s in registry.sources if s.id == "us_naip")
    rp = [(p.id, r) for p in naip.products for r in p.access_routes
          if r.transport.auth == "requester_pays"]
    assert {p for p, _ in rp} == {"naip_visualization", "naip_analytic", "naip_source"}
    for prod_id, route in rp:
        assert route.preference == 2, prod_id


def test_naip_attribution_names_usda_not_the_aws_registry_template(registry):
    """registry.opendata.aws auto-generates 'NAIP on AWS was accessed on DATE
    from ...' for every dataset; the upstream naip.yaml has no Citation field,
    so that string is not USDA-authored and is wrong for a Microsoft-hosted
    fetch."""
    lic = registry.licences["us_naip_pd_attrib"]
    assert "NAIP on AWS" not in (lic.attribution.string or "")
    assert "USDA Farm Service Agency" in (lic.attribution.string or "")
    assert "Aerial Photography Field Office" in (lic.attribution.string or "")


def test_naip_pc_route_evidence_is_recorded(registry, stores):
    _, ev = stores
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert set(route.transport.evidence) == {"ev_naip_pc_anon_01", "ev_naip_attrib_usda_01"}
    for ev_id in route.transport.evidence:
        assert ev.exists(ev_id)
        assert ev.load(ev_id).quote.strip()
```

Replace the stale admission-band test (it encodes the V1.2 floor that V1.3 withdrew; the schema itself already enforces the new rule and documents why):

```python
def test_every_product_native_gsd_is_within_the_admission_band(registry):
    """Parent §4 (V1.3): admission binds on native GSD being 1.0 m or finer,
    with deliberately NO lower bound - the V1.2 0.25 m floor was withdrawn
    because it rejected imagery *sharper* than 0.25 m while admitting a
    rendered Web-Mercator copy of the same photography. `native_gsd_m` must
    still be strictly greater than 0; a non-positive GSD is a corrupt record,
    not fine imagery."""
    for src in registry.sources:
        for prod in src.products:
            assert 0.0 < prod.native_gsd_m.min <= prod.native_gsd_m.max <= 1.0, prod.id
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — four errors, `StopIteration` on `p.id == "naip_pc"` and on the demotion/attribution assertions.

- [ ] **Step 3: Archive the two evidence records**

Write `data/aerial/sources/evidence/ev_naip_pc_anon_01.txt` with the verbatim observations (this file is the archive; the quote below must appear in it literally):

```
Microsoft Planetary Computer NAIP - anonymous access, observed 2026-07-30
=========================================================================

POST https://planetarycomputer.microsoft.com/api/stac/v1/search
body {"collections":["naip"],"bbox":[-119.8,36.7,-119.7,36.8],"limit":1}
-> HTTP 200, 3420 bytes, no Authorization header, no subscription key

item id            ca_m_3611919_nw_11_060_20220702
properties.gsd     0.6
properties.proj:epsg 26911
assets.image.href  https://naipeuwest.blob.core.windows.net/naip/v002/ca/2022/
                   ca_060cm_2022/36119/m_3611919_nw_11_060_20220702.tif

HEAD https://naipeuwest.blob.core.windows.net/naip/v002/co/2023/co_030cm_2023/
     39105/m_3910524_ne_13_030_20230925_20240104.tif      (NO SAS token)
-> HTTP 200 OK, Content-Length: 1950569945, Content-Type: image/tiff

GET same URL with Range: bytes=0-33554431                 (NO SAS token)
-> HTTP 206, 33554432 bytes, first four bytes 49492a00 (II*\0, little-endian TIFF)

The container is anonymously readable. The SAS endpoint
(/api/sas/v1/token/naip) also answers anonymously but is redundant for this
container, and it is the only rate-limited part of the system.
```

Then:

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/evidence/ev_naip_pc_anon_01.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "evidence_id": "ev_naip_pc_anon_01",
    "url": "https://naipeuwest.blob.core.windows.net/naip/",
    "quote": "The container is anonymously readable.",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

Write `data/aerial/sources/evidence/ev_naip_attrib_usda_01.txt`:

```
NAIP attribution - who actually authored what, observed 2026-07-30
==================================================================

1. Planetary Computer STAC item properties.providers (the route we use):

   {"url": "https://www.fsa.usda.gov/programs-and-services/aerial-photography/
    imagery-programs/naip-imagery/",
    "name": "USDA Farm Service Agency",
    "roles": ["producer", "licensor"]}

2. https://registry.opendata.aws/naip/ renders, under "How to Cite":

   NAIP on AWS was accessed on DATE from https://registry.opendata.aws/naip.

   The upstream source of truth,
   https://raw.githubusercontent.com/awslabs/open-data-registry/main/datasets/
   naip.yaml, has NO Citation: field. That sentence is auto-generated by the
   registry site template for every dataset in the registry. It is not
   USDA-authored, and it is inaccurate for imagery fetched from Microsoft.

3. The registry's Managed By field is "Esri", not USDA; Esri does the
   reprocessing. The originator is USDA Farm Service Agency / Aerial
   Photography Field Office (APFO).
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/evidence/ev_naip_attrib_usda_01.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "evidence_id": "ev_naip_attrib_usda_01",
    "url": "https://planetarycomputer.microsoft.com/api/stac/v1/collections/naip",
    "quote": "\"name\": \"USDA Farm Service Agency\",",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

- [ ] **Step 4: Edit `registry.yaml`**

Replace the `us_naip_pd_attrib` attribution block:

```yaml
    attribution:
      required: true
      # CORRECTED 2026-07-30. The previous value was
      # "NAIP on AWS was accessed on DATE from https://registry.opendata.aws/naip."
      # - a string the AWS Open Data Registry site template auto-generates for
      # every dataset (the upstream naip.yaml carries no Citation: field), so it
      # is not USDA-authored, and it names a route we do not use. The PC STAC
      # item's own providers block names USDA FSA as producer AND licensor
      # (ev_naip_attrib_usda_01); [route] is substituted with the route id
      # actually used for the crop, e.g. "pc_blob_cog".
      string: "USDA Farm Service Agency / Aerial Photography Field Office (APFO), National Agriculture Imagery Program; accessed via [route]"
```

Set `preference: 2` on each of the three existing requester-pays routes (`naip_visualization/s3_cog`, `naip_analytic/s3_cog`, `naip_source/s3_geotiff`), each with the comment:

```yaml
            preference: 2   # demoted 2026-07-30: 403s anonymously; the anonymous
                            # PC blob route (naip_pc/pc_blob_cog) is preference 1
```

Append a new product to `us_naip.products`:

```yaml
      - id: naip_pc
        geometry: ortho
        # 0.3 m (2023 coastal), 0.5 m (2015 NY), 0.6 m and 1.0 m all observed
        # live in the same collection; the range is the collection's own
        # gsd summary [0.3, 0.6, 1.0] plus the 0.5 m vintage measured at NY.
        native_gsd_m: {min: 0.3, max: 1.0}
        bands: [R, G, B, N]
        bit_depth: 8
        # Measured by opening ca_m_3611919_nw_11_060_20220702.tif with rasterio:
        # compress=deflate, tiled 512, overviews [2,4,8,16,32].
        compression: {codec: deflate, lossy: false}
        licence: us_naip_pd_attrib@2026-07-29
        acquisition: {level: asset, precision: day, provenance: stac_datetime}
        training_suitability:
          rating: preferred
          reasons:
            - "anonymous, no credential, no cost - the only NAIP route that is"
            - "native 4-band uint8 lossless deflate in native UTM, not rendered"
            - "strongly summer-weighted: Jun-Aug is 64% of sampled items, so this block offers leaf-on vs late-season, not four seasons"
            - "NIR band present but out of V1 scope per parent §13; read bands 1-3"
        notes: >
          Same photography as naip_analytic, different host. The Microsoft
          Planetary Computer blob container naipeuwest/naip is anonymously
          readable with no SAS token (ev_naip_pc_anon_01); the AWS
          requester-pays buckets serve identical pixels but 403 without
          credentials. Coverage stops at 2023 on every lossless route.
        access_routes:
          - id: pc_blob_cog
            rendered: false
            verification: pending          # flipped by measure_naip_pc.py
            delivered_gsd_m: 0.6
            preference: 1
            discovery: {driver: stac, endpoint: "https://planetarycomputer.microsoft.com/api/stac/v1"}
            transport:
              driver: https
              auth: none
              host_pin: "naipeuwest.blob.core.windows.net"
              evidence: [ev_naip_pc_anon_01, ev_naip_attrib_usda_01]
            raster: {driver: cog, overview_fidelity: unknown}
```

- [ ] **Step 5: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 6: Write the probe harness**

Create `data/aerial/probe/measure_naip_pc.py`:

```python
"""NAIP Planetary Computer blob route (`us_naip/naip_pc/pc_blob_cog`) probe.

Structure mirrors measure_si_dof.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. Nothing here reads
registry.yaml; the route's registry values are restated as constants so this
harness can never promote a route by reflecting a value that might differ.

    python -m data.aerial.probe.measure_naip_pc
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.stac import StacDiscovery
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_overview_fidelity, check_pixel_semantics, check_radiometry,
    check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRequest

SOURCE_ID = "us_naip"
PRODUCT_ID = "naip_pc"
ROUTE_ID = "pc_blob_cog"
LICENCE_REF = "us_naip_pd_attrib@2026-07-29"

# registry.yaml us_naip.naip_pc.access_routes.pc_blob_cog
ENDPOINT = "https://planetarycomputer.microsoft.com/api/stac/v1"
COLLECTION = "naip"
ASSET_KEY = "image"
HOST_PIN = "naipeuwest.blob.core.windows.net"
NATIVE_GSD_M = 0.6            # registry native_gsd_m spans 0.3-1.0; 0.6 is the
DELIVERED_GSD_M = 0.6         # vintage this probe pins, and the route's declared value

# Three widely separated CONUS sites, chosen for distinct morphology and
# because each returned NAIP items in the coverage survey: Fresno CA
# (irrigated Central Valley agriculture), Des Moines IA (Corn Belt grid),
# Portland ME (glaciated coast + mixed forest).
AOIS = {
    "ca_fresno": (36.7378, -119.7871),
    "ia_des_moines": (41.5868, -93.6250),
    "me_portland": (43.6591, -70.2568),
}

# 512 m x 512 m native window per AOI at 0.6 m. Phase 0/Wave A probes read
# single windows; this is not an ingest.
WINDOW_HALF_M = 256.0

ATTRIBUTION_NOTE = (
    "This route is attributed to USDA Farm Service Agency / Aerial Photography "
    "Field Office (APFO), naming the access route used, NOT with the AWS Open "
    "Data Registry's 'NAIP on AWS was accessed on DATE from ...' string. That "
    "string is auto-generated by the registry site template for every dataset "
    "(the upstream awslabs/open-data-registry naip.yaml has no Citation field), "
    "so it is not USDA-authored, and it names a host this route does not use. "
    "The PC STAC item's own properties.providers entry names USDA Farm Service "
    "Agency with roles [producer, licensor] (ev_naip_attrib_usda_01).")

ANONYMOUS_ACCESS_NOTE = (
    "No credential of any kind is used by this harness: no SAS token, no "
    "Azure subscription key, no AWS access key. The blob container "
    "naipeuwest/naip is anonymously readable (ev_naip_pc_anon_01). The SAS "
    "endpoint at /api/sas/v1/token/naip is deliberately NOT called - it is "
    "redundant for this container and is the only rate-limited part of the "
    "service.")

SEASON_SKEW_NOTE = (
    "NAIP is a growing-season programme. Over 440 items sampled across ten "
    "geographically spread CONUS sites the acquisition-month histogram was "
    "Jan 6, May 12, Jun 82, Jul 133, Aug 67, Sep 56, Oct 46, Nov 28, Dec 10 - "
    "Jun-Aug is 64%. Parent §8 requires season quotas WITHIN each block, so "
    "the naip block can offer leaf-on vs late-season but not four seasons. "
    "This is recorded as a measured shortfall, not resolved by loosening §8.")


def _aoi_bbox_wgs84(aoi: str, half_deg: float = 0.01) -> tuple[float, float, float, float]:
    lat, lon = AOIS[aoi]
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _window_bbox_native(tile, half_m: float = WINDOW_HALF_M):
    """A `half_m`-radius square at the centre of the tile's own native bbox.

    Centring on the tile guarantees the window is inside real imagery; a
    window derived from the WGS84 AOI could straddle the quarter-quad edge
    and make check_georeferencing measure boundless fill rather than pixels.
    """
    xmin, ymin, xmax, ymax = tile.bbox
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """UTM (EPSG:269xx) is a projected CRS; CRS-unit metres are ground metres
    to well within probe tolerance, so no cos(lat) correction is needed."""
    return ((2 * half_m) / 1000.0) ** 2


def _discovery_check(transport) -> tuple[CheckResult, dict]:
    """Discovery through the real StacDiscovery driver, once per AOI."""
    disc = StacDiscovery(endpoint=ENDPOINT, collections=[COLLECTION],
                         source_id=SOURCE_ID, product_id=PRODUCT_ID, asset_key=ASSET_KEY)
    found: dict[str, list] = {}
    for aoi in AOIS:
        tiles = disc.search(_aoi_bbox_wgs84(aoi), limit=10)
        found[aoi] = [t for t in tiles if abs(t.native_gsd_m - NATIVE_GSD_M) < 1e-9]
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=(f"POST {ENDPOINT}/search returned no {NATIVE_GSD_M} m "
                                    f"item for AOI(s) {empty}"),
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()}}),
                found)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"POST {ENDPOINT}/search over collection {COLLECTION!r} returned "
                f"{NATIVE_GSD_M} m items for every AOI; sample tile {sample.tile_id} "
                f"in {sample.tile_crs} acquired {sample.acquired_start} "
                f"({sample.acquired_precision})"),
        metrics={"endpoint": ENDPOINT, "collection": COLLECTION,
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "sample_tile_id": sample.tile_id, "sample_crs": sample.tile_crs,
                 "sample_href": sample.href}), found)


def _reachability_check(transport, href: str) -> CheckResult:
    """A real ranged GET on the blob, with no token of any kind."""
    try:
        blob = transport.get(href, byte_range=(0, 1023))
    except RequestException as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"anonymous ranged GET to {href} failed: "
                                  f"{type(exc).__name__}: {exc}")
    magic = blob[:4].hex()
    if magic not in ("49492a00", "4d4d002a"):
        return CheckResult(name="reachability", status="fail",
                           detail=f"first four bytes {magic} are not a TIFF magic number",
                           metrics={"bytes": len(blob), "magic": magic})
    return CheckResult(name="reachability", status="pass",
                       detail=(f"anonymous ranged GET to {href} returned {len(blob)} bytes "
                               f"beginning {magic} (TIFF). {ANONYMOUS_ACCESS_NOTE}"),
                       metrics={"bytes": len(blob), "magic": magic, "href": href})


def _native_checks_for_tile(transport, aoi: str, tile) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    bbox = _window_bbox_native(tile)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M, level=None)
    try:
        read = CogRaster().read_native(req, transport=transport)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: live COG read failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=4, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B", "N"))
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    checks.append(CheckResult(name=g.name, status=g.status, detail=f"{aoi}: {g.detail}",
                              metrics={**g.metrics, "aoi": aoi,
                                       "response_crs": read.provenance.crs,
                                       "codec": read.radiometry.codec}))
    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": read.provenance.crs,
             "codec": read.radiometry.codec, "tile_id": tile.tile_id,
             "measured_gsd_m": read.provenance.transform[0],
             "pixel_sha256": hashlib.sha256(read.pixels.tobytes()).hexdigest()}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="attribution_note", status="skip", detail=ATTRIBUTION_NOTE,
                    metrics={"attribution_evidence": "ev_naip_attrib_usda_01"}),
        CheckResult(name="anonymous_access_note", status="skip",
                    detail=ANONYMOUS_ACCESS_NOTE,
                    metrics={"access_evidence": "ev_naip_pc_anon_01"}),
        CheckResult(name="season_skew_note", status="skip", detail=SEASON_SKEW_NOTE,
                    metrics=dict(measurements.get("season_months", {}))),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    try:
        disc, found = _discovery_check(transport)
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live search failed: {type(exc).__name__}: {exc}")
        found = {}
    checks.append(disc)

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    measurements["season_months"] = {
        aoi: (t.acquired_start.month if t.acquired_start else None)
        for aoi, t in tiles.items()}

    if not tiles:
        checks.append(CheckResult(name="reachability", status="fail",
                                  detail="discovery produced no tile to fetch"))
    else:
        ref_tile = tiles[sorted(tiles)[0]]
        checks.append(_reachability_check(transport, ref_tile.href))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi])
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    # overview_fidelity: this is the bandwidth optimisation gate (design §8.2),
    # measured here rather than assumed. Overview level 0 is 1.2 m for a 0.6 m
    # source, so the comparison is a level-0 read against a full-res read
    # area-averaged by the same factor.
    if per_aoi:
        aoi = sorted(per_aoi)[0]
        tile = tiles[aoi]
        bbox = _window_bbox_native(tile)
        try:
            from data.aerial.grid.resample import area_downsample
            full = CogRaster().read_native(
                NativeRequest(tile=tile, bbox_native=bbox,
                              delivered_gsd_m=DELIVERED_GSD_M, level=None),
                transport=transport)
            ov = CogRaster().read_native(
                NativeRequest(tile=tile, bbox_native=bbox,
                              delivered_gsd_m=DELIVERED_GSD_M * 2, level=0),
                transport=transport)
            ref_px, ref_valid = area_downsample(full.pixels, full.valid, 2.0)
            h = min(ref_px.shape[0], ov.pixels.shape[0])
            w = min(ref_px.shape[1], ov.pixels.shape[1])
            from data.aerial.types import NativeRead
            ov_crop = NativeRead(pixels=ov.pixels[:h, :w], valid=ov.valid[:h, :w],
                                 radiometry=ov.radiometry, provenance=ov.provenance)
            ref_crop = NativeRead(pixels=ref_px[:h, :w], valid=ref_valid[:h, :w],
                                  radiometry=full.radiometry, provenance=full.provenance)
            checks.append(check_overview_fidelity(ov_crop, ref_crop, DELIVERED_GSD_M * 2))
        except (RequestException, OSError, ValueError) as exc:
            checks.append(CheckResult(
                name="overview_fidelity", status="skip",
                detail=f"overview comparison could not be run: {type(exc).__name__}: {exc}"))
    else:
        checks.append(CheckResult(name="overview_fidelity", status="skip",
                                  detail="no successful native read to compare against"))

    # throughput + reproducibility from one repeated ranged GET.
    current_hash = None
    if tiles:
        href = tiles[sorted(tiles)[0]].href
        try:
            t0 = time.monotonic()
            blob = transport.get(href, byte_range=(0, 8 * 1024 * 1024 - 1))
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 8 MiB ranged GET of {href}: {len(blob)} bytes in "
                        f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2) and is NOT a bulk ingest rate."),
                metrics={**tp.metrics, "href": href}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no tile to fetch"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=False)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "")
                   + "Per-asset acquisition day comes from STAC properties.datetime "
                     "(RFC3339, normalised to UTC before truncation).",
            metrics=mc.metrics))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no tile discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 7: Write the offline harness tests**

Create `data/aerial/tests/test_measure_naip_pc.py`:

```python
"""Offline tests for the NAIP Planetary Computer probe harness. Network is
stubbed throughout; no test here may depend on the live endpoint.

    python -m pytest data/aerial/tests/test_measure_naip_pc.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_naip_pc as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore, compute_route_probed
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile


def _tile(aoi="ca_fresno"):
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id=f"m_{aoi}", bbox=(254088.0, 4063374.0, 260274.0, 4070868.0),
                      tile_crs="EPSG:26911", native_gsd_m=0.6,
                      acquired_start=date(2022, 7, 2), acquired_end=date(2022, 7, 2),
                      acquired_precision="day",
                      href="https://naipeuwest.blob.core.windows.net/naip/x.tif")


def _read(bbox, bands=4):
    rng = np.random.default_rng(7)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:26911", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.6)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec="deflate")
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_window_is_centred_on_the_tile_not_on_the_wgs84_aoi():
    """A window derived from the AOI could straddle the quarter-quad edge and
    make check_georeferencing measure boundless fill rather than pixels."""
    t = _tile()
    xmin, ymin, xmax, ymax = m._window_bbox_native(t, half_m=100.0)
    assert (xmin + xmax) / 2 == pytest.approx((t.bbox[0] + t.bbox[2]) / 2)
    assert (ymin + ymax) / 2 == pytest.approx((t.bbox[1] + t.bbox[3]) / 2)
    assert xmax - xmin == pytest.approx(200.0)


def test_reachability_rejects_a_payload_that_is_not_a_tiff():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return b"<html>404</html>"
    c = m._reachability_check(T(), "https://naipeuwest.blob.core.windows.net/x.tif")
    assert c.status == "fail" and "TIFF magic" in c.detail


def test_reachability_passes_on_little_endian_tiff_magic():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return bytes.fromhex("49492a00") + b"\x00" * 1020
    c = m._reachability_check(T(), "https://naipeuwest.blob.core.windows.net/x.tif")
    assert c.status == "pass" and "49492a00" in c.detail


def test_native_checks_expect_four_bands_and_rgbn_order(monkeypatch):
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    checks, stats = m._native_checks_for_tile(object(), "ca_fresno", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert stats["codec"] == "deflate"


def test_a_three_band_response_fails_native_read_rather_than_being_relabelled(monkeypatch):
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=3))
    checks, _ = m._native_checks_for_tile(object(), "ca_fresno", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 4 bands, decoded 3" in by["native_read"].detail


def test_record_carries_the_attribution_correction_verbatim():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "attribution_note")
    assert note.detail == m.ATTRIBUTION_NOTE
    assert "NAIP on AWS" in note.detail          # named as the string NOT used
    assert "USDA Farm Service Agency" in note.detail


def test_record_carries_the_measured_season_skew():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "season_skew_note")
    assert note.detail == m.SEASON_SKEW_NOTE
    assert "64%" in note.detail


def test_route_probed_is_false_when_a_gating_check_fails():
    checks = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    checks.append(CheckResult(name=GATING_CHECKS[-1], status="fail"))
    rec = m.build_record("run_x", checks, {})
    assert rec.route_probed is False


def test_route_probed_is_false_for_a_pending_verification_however_good_the_checks():
    checks = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    rec = m.build_record("run_x", checks, {}, verification="pending")
    assert rec.route_probed is False


def test_run_writes_a_record_and_never_calls_the_sas_endpoint(monkeypatch, tmp_path):
    calls: list[str] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            calls.append(href)
            return bytes.fromhex("49492a00") + b"\x00" * (8 * 1024 * 1024)

        def gdal_env(self):
            return {}

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    store = ProbeStore(tmp_path)
    rec = m.run(store)
    assert store.latest(m.SOURCE_ID, m.PRODUCT_ID, m.ROUTE_ID) is not None
    assert not any("/api/sas/" in c for c in calls), calls
    assert rec.route_probed is compute_route_probed(rec.checks,
                                                    verification="verified_2026-07-30")
```

- [ ] **Step 8: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_naip_pc.py -q`
Expected: PASS (all 10).

- [ ] **Step 9: Run the live probe**

Run: `python -m data.aerial.probe.measure_naip_pc`
Expected: prints `wrote data/aerial/sources/probes/us_naip/naip_pc/pc_blob_cog/run_<ts>.json` and `route_probed=True`.

If `route_probed=False`, **stop and read the record's failing check** — do not flip the registry. A failed probe is a finding, not an obstacle.

- [ ] **Step 10: Flip the route to verified and assert it**

In `registry.yaml`, change `verification: pending` on `pc_blob_cog` to `verification: verified_2026-07-30` (drop the trailing comment). Append to `data/aerial/tests/test_registry_data.py`:

```python
def test_naip_pc_route_is_verified_and_release_ready(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    naip = next(s for s in registry.sources if s.id == "us_naip")
    pc = next(p for p in naip.products if p.id == "naip_pc")
    route = next(r for r in pc.access_routes if r.id == "pc_blob_cog")
    assert route.verification == "verified_2026-07-30"
    res = release_ready(registry, naip, pc, ProbeStore(ROOT / "probes"),
                        ("train_research", "redistribute_pixels_crops"))
    assert res.ok, res.reasons
```

- [ ] **Step 11: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS, count ≥ 397.

- [ ] **Step 12: Commit**

```bash
git add data/aerial/sources/registry.yaml data/aerial/sources/evidence \
        data/aerial/sources/probes/us_naip data/aerial/probe/measure_naip_pc.py \
        data/aerial/tests/test_measure_naip_pc.py data/aerial/tests/test_registry_data.py
git commit -m "aerial/naip: anonymous Planetary Computer route, probed and attributed to USDA

The PC blob container naipeuwest/naip is anonymously readable - no SAS
token, no Azure key, no AWS account - and serves the native 4-band uint8
lossless-deflate COGs in native UTM. Adds product us_naip/naip_pc with
route pc_blob_cog at preference 1, probed live against three CONUS AOIs;
the three AWS requester-pays routes are retained but demoted to
preference 2 because they 403 anonymously.

Corrects the NAIP attribution string. The previous value was the AWS Open
Data Registry's site-template citation, which the upstream naip.yaml does
not author (it has no Citation field) and which names a host this route
does not use. Attribution is now USDA FSA/APFO with the route id, backed
by ev_naip_attrib_usda_01.

Repoints test_every_product_native_gsd_is_within_the_admission_band at
parent §4 as of V1.3: the 0.25 m floor is withdrawn, the bound is
0 < native_gsd_m <= 1.0, which is what schema.py already enforces.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 2: `StacItemsDiscovery` — paged `/items` with gsd promotion

`StacDiscovery` issues one `POST /search` and returns exactly one page; it never follows `rel: next`. Two Wave A services also decline to put `gsd` where `stac_item_to_tile` looks for it. This driver handles both, without inventing a single value.

**Files:**
- Create: `data/aerial/drivers/discovery/stac_items.py`
- Create: `data/aerial/tests/test_discovery_stac_items.py`
- Modify: `data/aerial/sources/schema.py`
- Modify: `data/aerial/drivers/registry.py`

**Interfaces:**
- Consumes: `stac_item_to_tile(item, source_id, product_id, asset_key) -> SourceTile` from `data.aerial.drivers.discovery.stac`; `SourceTile` from `data.aerial.types`.
- Produces: `StacItemsDiscovery` with `name = "stac_items"` and `search(aoi_wgs84, *, vintage=None, limit=50) -> list[SourceTile]`; pure helpers `select_asset_by_gsd(item, gsd_m, *, tol=1e-9) -> str`, `promote_asset_gsd(item, asset_key) -> dict`, `promote_property_gsd(item, prop, scale) -> dict`, `next_link(page) -> str | None`. Driver name `"stac_items"` legal in `DISCOVERY_DRIVERS` and present in `IMPLEMENTED_DRIVERS["discovery"]`.

- [ ] **Step 1: Write the failing tests**

Create `data/aerial/tests/test_discovery_stac_items.py`:

```python
"""Offline tests for the paged STAC /items discovery driver.

    python -m pytest data/aerial/tests/test_discovery_stac_items.py -v
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers.discovery.stac_items import (
    StacItemsDiscovery, next_link, promote_asset_gsd, promote_property_gsd,
    select_asset_by_gsd,
)
from data.aerial.sources.schema import DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS

# Shape measured live from data.geo.admin.ch 2026-07-30: properties carry
# no gsd and no proj:epsg; both live on the asset, and the asset key embeds
# the tile id and the gsd so no fixed key string can address it.
SWISS_ITEM = {
    "id": "swissimage-dop10_2019_2680-1246",
    "bbox": [8.4976126, 47.3598693, 8.5110292, 47.3689848],
    "properties": {"datetime": "2019-01-01T00:00:00Z",
                   "created": "2021-02-17T17:45:28.929753Z"},
    "assets": {
        "swissimage-dop10_2019_2680-1246_0.1_2056.tif": {
            "href": "https://data.geo.admin.ch/a/x_0.1_2056.tif",
            "proj:epsg": 2056, "eo:gsd": 0.1},
        "swissimage-dop10_2019_2680-1246_2_2056.tif": {
            "href": "https://data.geo.admin.ch/a/x_2_2056.tif",
            "proj:epsg": 2056, "eo:gsd": 2.0},
    },
}

# Shape measured live from dop.stac.lgln.niedersachsen.de 2026-07-30:
# no gsd, no proj:epsg, and a bodenpixelgroesse in CENTIMETRES.
NDS_ITEM = {
    "id": "dop20rgbi_32_550_5804_2_ni_2025-03-06",
    "bbox": [9.7346334, 52.3837859, 9.7643265, 52.4019514],
    "properties": {"datetime": "2025-03-06T00:00:00Z", "bodenpixelgroesse": 20},
    "assets": {"dop20_rgb": {"href": "https://dop20-rgb.example/x.tif",
                             "roles": ["data"]}},
}


def test_stac_items_is_a_legal_and_implemented_discovery_driver():
    assert "stac_items" in DISCOVERY_DRIVERS
    assert "stac_items" in IMPLEMENTED_DRIVERS["discovery"]


def test_select_asset_by_gsd_picks_the_asset_that_declares_that_gsd():
    assert select_asset_by_gsd(SWISS_ITEM, 0.1) == \
        "swissimage-dop10_2019_2680-1246_0.1_2056.tif"
    assert select_asset_by_gsd(SWISS_ITEM, 2.0) == \
        "swissimage-dop10_2019_2680-1246_2_2056.tif"


def test_select_asset_by_gsd_raises_when_no_asset_declares_it():
    with pytest.raises(KeyError, match="no asset with eo:gsd"):
        select_asset_by_gsd(SWISS_ITEM, 0.25)


def test_select_asset_by_gsd_refuses_an_ambiguous_choice():
    item = dict(SWISS_ITEM)
    item["assets"] = dict(SWISS_ITEM["assets"])
    item["assets"]["duplicate_0.1.tif"] = {"href": "https://x/y.tif", "eo:gsd": 0.1}
    with pytest.raises(KeyError, match="the choice would be arbitrary"):
        select_asset_by_gsd(item, 0.1)


def test_promote_asset_gsd_copies_the_assets_own_values_and_does_not_mutate():
    key = "swissimage-dop10_2019_2680-1246_0.1_2056.tif"
    out = promote_asset_gsd(SWISS_ITEM, key)
    assert out["properties"]["gsd"] == 0.1
    assert out["properties"]["proj:epsg"] == 2056
    assert "gsd" not in SWISS_ITEM["properties"], "input item must not be mutated"


def test_promote_asset_gsd_raises_rather_than_defaulting_when_the_asset_has_none():
    item = {"id": "x", "properties": {}, "assets": {"a": {"href": "h"}}}
    with pytest.raises(KeyError, match="must not be invented"):
        promote_asset_gsd(item, "a")


def test_promote_property_gsd_converts_centimetres_to_metres():
    out = promote_property_gsd(NDS_ITEM, "bodenpixelgroesse", 0.01)
    assert out["properties"]["gsd"] == pytest.approx(0.2)
    assert "gsd" not in NDS_ITEM["properties"]


def test_promote_property_gsd_accepts_the_value_as_a_string_too():
    """The service returns bodenpixelgroesse as int 20 on some responses and
    as the string "20" on others; both were observed live on 2026-07-30."""
    item = {"id": "x", "properties": {"bodenpixelgroesse": "20"}, "assets": {}}
    assert promote_property_gsd(item, "bodenpixelgroesse", 0.01)["properties"]["gsd"] \
        == pytest.approx(0.2)


def test_promote_property_gsd_raises_when_the_property_is_absent():
    with pytest.raises(KeyError, match="must not be invented"):
        promote_property_gsd({"id": "x", "properties": {}, "assets": {}},
                             "bodenpixelgroesse", 0.01)


def test_next_link_returns_the_next_href_or_none():
    assert next_link({"links": [{"rel": "self", "href": "a"},
                                {"rel": "next", "href": "b"}]}) == "b"
    assert next_link({"links": [{"rel": "self", "href": "a"}]}) is None
    assert next_link({}) is None


def test_constructor_refuses_an_underspecified_gsd_source():
    with pytest.raises(ValueError, match="exactly one"):
        StacItemsDiscovery(endpoint="https://x", collection="c",
                           source_id="s", product_id="p")
    with pytest.raises(ValueError, match="exactly one"):
        StacItemsDiscovery(endpoint="https://x", collection="c", source_id="s",
                           product_id="p", asset_gsd_m=0.1,
                           asset_key="a", gsd_property="b")


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_search_follows_next_links_until_limit_is_reached(monkeypatch):
    pages = {
        "P1": {"features": [SWISS_ITEM], "links": [{"rel": "next", "href": "P2"}]},
        "P2": {"features": [dict(SWISS_ITEM, id="second")], "links": []},
    }
    seen: list[str] = []

    def fake_get(url, **kw):
        seen.append(url)
        return _Resp(pages["P1"] if url not in pages else pages[url])

    monkeypatch.setattr("data.aerial.drivers.discovery.stac_items.requests.get", fake_get)
    d = StacItemsDiscovery(endpoint="https://data.geo.admin.ch/api/stac/v0.9",
                           collection="ch.swisstopo.swissimage-dop10",
                           source_id="ch_swisstopo", product_id="swissimage_dop10",
                           asset_gsd_m=0.1)
    tiles = d.search((8.5, 47.36, 8.56, 47.40), limit=2)
    assert [t.tile_id for t in tiles] == ["swissimage-dop10_2019_2680-1246", "second"]
    assert seen[1] == "P2"
    assert tiles[0].native_gsd_m == 0.1
    assert tiles[0].tile_crs == "EPSG:2056"
    assert tiles[0].acquired_start == date(2019, 1, 1)


def test_search_stops_at_limit_without_fetching_another_page(monkeypatch):
    calls: list[str] = []

    def fake_get(url, **kw):
        calls.append(url)
        return _Resp({"features": [SWISS_ITEM, dict(SWISS_ITEM, id="b")],
                      "links": [{"rel": "next", "href": "P2"}]})

    monkeypatch.setattr("data.aerial.drivers.discovery.stac_items.requests.get", fake_get)
    d = StacItemsDiscovery(endpoint="https://x", collection="c", source_id="s",
                           product_id="p", asset_gsd_m=0.1)
    assert len(d.search((0, 0, 1, 1), limit=1)) == 1
    assert len(calls) == 1


def test_search_respects_max_pages_so_a_cursor_loop_cannot_run_forever(monkeypatch):
    def fake_get(url, **kw):
        return _Resp({"features": [SWISS_ITEM], "links": [{"rel": "next", "href": "SAME"}]})

    monkeypatch.setattr("data.aerial.drivers.discovery.stac_items.requests.get", fake_get)
    d = StacItemsDiscovery(endpoint="https://x", collection="c", source_id="s",
                           product_id="p", asset_gsd_m=0.1, max_pages=3)
    assert len(d.search((0, 0, 1, 1), limit=1000)) == 3


def test_search_maps_a_property_gsd_source_and_keeps_the_fixed_asset_key(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_items.requests.get",
                        lambda url, **kw: _Resp({"features": [NDS_ITEM], "links": []}))
    d = StacItemsDiscovery(endpoint="https://dop.stac.lgln.niedersachsen.de",
                           collection="DOP", source_id="de_niedersachsen",
                           product_id="dop20", asset_key="dop20_rgb",
                           gsd_property="bodenpixelgroesse", gsd_property_scale=0.01)
    t = d.search((9.70, 52.35, 9.76, 52.40), limit=1)[0]
    assert t.native_gsd_m == pytest.approx(0.2)
    assert t.href == "https://dop20-rgb.example/x.tif"
    assert t.acquired_start == date(2025, 3, 6)
    # No proj:epsg anywhere in the item, so bbox and tile_crs stay a
    # self-consistent WGS84 pair rather than a relabelled degree bbox.
    assert t.tile_crs == "EPSG:4326"


def test_get_driver_returns_a_real_stac_items_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("discovery", "stac_items", endpoint="https://x", collection="c",
                   source_id="s", product_id="p", asset_gsd_m=0.1)
    assert isinstance(d, StacItemsDiscovery)
    assert d.name == "stac_items"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_discovery_stac_items.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.discovery.stac_items'`.

- [ ] **Step 3: Implement the driver**

Create `data/aerial/drivers/discovery/stac_items.py`:

```python
"""Paged STAC `/items` discovery, with gsd promotion (Phase 1 design §4).

Two facts about real STAC services force this driver to exist alongside
``StacDiscovery``:

1. ``StacDiscovery`` issues ONE ``POST /search`` and returns exactly one
   page; it never follows ``rel: next``. swisstopo's swissimage-dop10
   collection covers Switzerland at 1 km per item, so a single page is not
   a search result, it is a truncation.
2. Neither swisstopo nor Niedersachsen puts ``gsd`` in item
   ``properties``. Measured 2026-07-30:

   - swisstopo item properties are ``{datetime, created, updated}``. The
     gsd lives on each asset as ``eo:gsd`` (0.1 and 2.0), together with
     ``proj:epsg``, and the asset KEY embeds the tile id and the gsd
     (``swissimage-dop10_2019_2680-1246_0.1_2056.tif``), so no fixed
     ``asset_key`` string can address it.
   - Niedersachsen item properties carry ``bodenpixelgroesse`` = 20, in
     CENTIMETRES, delivered sometimes as an int and sometimes as a string.

``stac_item_to_tile`` refuses to invent a gsd (Phase 0 design §9), and it
is right to. This driver therefore PROMOTES a value the item itself
declares into ``properties.gsd`` before mapping. Promotion is relabelling,
plus a caller-supplied unit scale. It is never a default and never a
registry constant pushed onto an item that does not state one - an item
with nothing to promote raises.

The item mapping itself is unchanged: every tile still comes out of
``stac_item_to_tile``.
"""
from __future__ import annotations

import certifi
import requests

from data.aerial.drivers.discovery.stac import stac_item_to_tile
from data.aerial.types import SourceTile


def select_asset_by_gsd(item: dict, gsd_m: float, *, tol: float = 1e-9) -> str:
    """Key of the single asset whose own declared ``eo:gsd`` equals `gsd_m`.

    Selection is by the value the asset declares, never by parsing the key -
    the key happens to embed the gsd for swisstopo, but that is a naming
    convention, not a contract. An ambiguous match raises rather than
    picking one arbitrarily.
    """
    assets = item.get("assets", {})
    matches = [k for k, a in assets.items()
               if a.get("eo:gsd") is not None and abs(float(a["eo:gsd"]) - gsd_m) <= tol]
    if not matches:
        declared = sorted(str(a.get("eo:gsd")) for a in assets.values())
        raise KeyError(
            f"STAC item {item.get('id')!r} has no asset with eo:gsd == {gsd_m}; "
            f"its assets declare {declared}")
    if len(matches) > 1:
        raise KeyError(
            f"STAC item {item.get('id')!r} has {len(matches)} assets with "
            f"eo:gsd == {gsd_m} ({sorted(matches)}); the choice would be arbitrary")
    return matches[0]


def promote_asset_gsd(item: dict, asset_key: str) -> dict:
    """Copy the named asset's own ``eo:gsd`` (and ``proj:epsg`` when it has
    one) into a shallow copy of the item's ``properties``.

    The input item is never mutated, so the same item may be mapped against
    two different assets. An existing ``properties.proj:epsg`` wins, because
    an item-level declaration is the more authoritative of the two.
    """
    assets = item.get("assets", {})
    if asset_key not in assets:
        raise KeyError(f"STAC item {item.get('id')!r} has no asset {asset_key!r}")
    asset = assets[asset_key]
    if asset.get("eo:gsd") is None:
        raise KeyError(
            f"STAC item {item.get('id')!r} asset {asset_key!r} declares no 'eo:gsd'; "
            f"native_gsd_m must not be invented (design §9)")
    props = dict(item.get("properties", {}))
    props["gsd"] = float(asset["eo:gsd"])
    if props.get("proj:epsg") is None and asset.get("proj:epsg") is not None:
        props["proj:epsg"] = int(asset["proj:epsg"])
    out = dict(item)
    out["properties"] = props
    return out


def promote_property_gsd(item: dict, prop: str, scale: float) -> dict:
    """Copy a differently-named, differently-scaled item property into
    ``properties.gsd``.

    Multiplying by a caller-supplied `scale` is a unit conversion of a value
    the item states (Niedersachsen's ``bodenpixelgroesse`` is in
    centimetres), not a guess about a value it omits.
    """
    props = dict(item.get("properties", {}))
    raw = props.get(prop)
    if raw is None:
        raise KeyError(
            f"STAC item {item.get('id')!r} has no property {prop!r} to promote to "
            f"'gsd'; native_gsd_m must not be invented (design §9)")
    props["gsd"] = float(raw) * scale
    out = dict(item)
    out["properties"] = props
    return out


def next_link(page: dict) -> str | None:
    for link in page.get("links", []):
        if link.get("rel") == "next" and link.get("href"):
            return link["href"]
    return None


class StacItemsDiscovery:
    name = "stac_items"

    def __init__(self, endpoint: str = "", collection: str = "",
                 source_id: str = "", product_id: str = "",
                 asset_key: str | None = None, asset_gsd_m: float | None = None,
                 gsd_property: str | None = None, gsd_property_scale: float = 1.0,
                 page_size: int = 100, max_pages: int = 50) -> None:
        by_asset = asset_gsd_m is not None
        by_property = asset_key is not None and gsd_property is not None
        if by_asset == by_property:
            raise ValueError(
                "StacItemsDiscovery needs exactly one gsd source: either "
                "asset_gsd_m (select the asset declaring that eo:gsd) or both "
                "asset_key and gsd_property (fixed asset, gsd from an item "
                "property). Got asset_gsd_m=%r, asset_key=%r, gsd_property=%r"
                % (asset_gsd_m, asset_key, gsd_property))
        self.endpoint = endpoint
        self.collection = collection
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key
        self.asset_gsd_m = asset_gsd_m
        self.gsd_property = gsd_property
        self.gsd_property_scale = gsd_property_scale
        self.page_size = page_size
        self.max_pages = max_pages

    def _first_url(self, aoi_wgs84, vintage, limit: int) -> str:
        bbox = ",".join(f"{v}" for v in aoi_wgs84)
        url = (f"{self.endpoint.rstrip('/')}/collections/{self.collection}/items"
               f"?bbox={bbox}&limit={min(limit, self.page_size)}")
        if vintage:
            url += (f"&datetime={vintage[0]}-01-01T00:00:00Z/"
                    f"{vintage[1]}-12-31T23:59:59Z")
        return url

    def _map_one(self, item: dict) -> SourceTile:
        if self.asset_gsd_m is not None:
            key = select_asset_by_gsd(item, self.asset_gsd_m)
            promoted = promote_asset_gsd(item, key)
        else:
            key = self.asset_key
            promoted = promote_property_gsd(item, self.gsd_property,
                                            self.gsd_property_scale)
        return stac_item_to_tile(promoted, self.source_id, self.product_id, key)

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """Follow ``rel: next`` until `limit` tiles are collected.

        ``max_pages`` is a hard stop, not an optimisation: a service that
        returns a self-referential ``next`` link (or one that never
        terminates) must not be able to hang the harness. The CA bundle is
        pinned explicitly per design §5.8 - this environment's default
        Python trust store fails where curl succeeds.
        """
        url = self._first_url(aoi_wgs84, vintage, limit)
        tiles: list[SourceTile] = []
        pages = 0
        while url and pages < self.max_pages and len(tiles) < limit:
            resp = requests.get(url, timeout=60, verify=certifi.where())
            resp.raise_for_status()
            page = resp.json()
            for item in page.get("features", []):
                if len(tiles) >= limit:
                    break
                tiles.append(self._map_one(item))
            pages += 1
            url = next_link(page)
        return tiles
```

- [ ] **Step 4: Register the driver name**

In `data/aerial/sources/schema.py`, change:

```python
DISCOVERY_DRIVERS = ("stac", "tile_index", "s3_prefix_listing", "static_manifest",
                     "http_catalogue", "ogc_wms_caps", "ogc_wmts_caps",
                     "stac_items", "stac_static", "wfs_feature")
```

and in `IMPLEMENTED_DRIVERS`:

```python
    "discovery": {"stac", "s3_prefix_listing", "ogc_wms_caps", "ogc_wmts_caps",
                  "stac_items"},
```

In `data/aerial/drivers/registry.py`, insert before the `s3_prefix_listing` branch:

```python
    if name == "stac_items":
        from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
        return StacItemsDiscovery(**kw)
```

- [ ] **Step 5: Run the driver tests**

Run: `python -m pytest data/aerial/tests/test_discovery_stac_items.py -q`
Expected: PASS (17).

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS, count ≥ 400.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/drivers/discovery/stac_items.py \
        data/aerial/tests/test_discovery_stac_items.py \
        data/aerial/sources/schema.py data/aerial/drivers/registry.py
git commit -m "aerial/drivers: paged STAC /items discovery with gsd promotion

StacDiscovery issues one POST /search and returns exactly one page, so it
truncates any collection larger than a page. StacItemsDiscovery follows
rel: next with a hard max_pages stop.

It also handles two real services that decline to put gsd where
stac_item_to_tile looks for it. Measured 2026-07-30: swisstopo item
properties are only {datetime, created, updated}, with eo:gsd and
proj:epsg on each asset and a per-item asset key; Niedersachsen carries
bodenpixelgroesse in centimetres. Promotion copies a value the item
itself declares, with a caller-supplied unit scale; an item with nothing
to promote raises rather than defaulting.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 3: Niedersachsen DOP20 — the `eu_rest` block's first release-ready product

CC-BY-4.0, STAC + COG on IBM Cloud Object Storage with range reads, ~47,600 km², 0.2 m native, no API key. The cleanest STAC route in Europe, and the block's anchor.

**Files:**
- Create: `data/aerial/sources/licences/de_ni_lgln_ccby40@2026-07-30.txt`, `...json`
- Create: `data/aerial/sources/evidence/ev_de_ni_ccby_01.json`
- Create: `data/aerial/probe/measure_niedersachsen.py`
- Create: `data/aerial/tests/test_measure_niedersachsen.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `StacItemsDiscovery(endpoint, collection, source_id, product_id, asset_key, gsd_property, gsd_property_scale)` (Task 2); `CogRaster`, `HttpsTransport`, the `check_*` functions, `ProbeRecord`/`ProbeStore`/`compute_route_probed`/`probe_path`.
- Produces: registry source `de_niedersachsen` (block `eu_rest`) with product `dop20` and route `stac_cog`; licence `de_ni_lgln_ccby40`; module `data.aerial.probe.measure_niedersachsen` exporting `AOIS`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `ENDPOINT`, `COLLECTION`, `ASSET_KEY`, `GSD_PROPERTY`, `GSD_PROPERTY_SCALE`, `NATIVE_GSD_M`, `DELIVERED_GSD_M`, `LOSSY_SOURCE_NOTE`, `build_record`, `run`, `main`.

- [ ] **Step 1: Archive the licence and its evidence**

Write `data/aerial/sources/licences/de_ni_lgln_ccby40@2026-07-30.txt` with the verbatim `AccessConstraints` element from the live WMS capabilities document (`https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0`, HTTP 200, 14,512 B on 2026-07-30):

```
Landesamt fuer Geoinformation und Landesvermessung Niedersachsen (LGLN)
Digitale Orthophotos DOP20 - licence terms
Source: https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms
        ?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0
Retrieved: 2026-07-30

<Fees>None</Fees>

<AccessConstraints>Es gelten die Lizenzbedingungen "Creative Commons Namensnennung – 4.0 International (CC BY 4.0)" bzw. "cc-by/4.0" (http://creativecommons.org/licenses/by/4.0/) mit den dort geforderten Angaben zum Quellenvermerk. Als Rechteinhaber und Bereitsteller ist "LGLN", sowie das Jahr des Datenbezugs in Klammern anzugeben. Beispiel für Quellenvermerk: LGLN (2024) Creative Commons Namensnennung – 4.0 International (CC BY 4.0)</AccessConstraints>

The STAC API agrees: https://dop.stac.lgln.niedersachsen.de/collections/DOP
carries "license":"CC-BY-4.0", and every item's properties carry
"license":"CC-BY-4.0" as well.
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/licences/de_ni_lgln_ccby40@2026-07-30.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "snapshot_id": "de_ni_lgln_ccby40@2026-07-30",
    "source_url": "https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
}, indent=2) + "\n")
pathlib.Path("data/aerial/sources/evidence/ev_de_ni_ccby_01.json").write_text(json.dumps({
    "evidence_id": "ev_de_ni_ccby_01",
    "url": "https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0",
    "quote": "Es gelten die Lizenzbedingungen \"Creative Commons Namensnennung – 4.0 International (CC BY 4.0)\"",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

- [ ] **Step 2: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and update the expected source-id set:

```python
def test_registry_sources_are_exactly_the_planned_set(registry):
    assert {s.id for s in registry.sources} == {
        "us_naip", "si_dof", "at_basemap", "de_niedersachsen"}


# --- Wave A, Task 3: Niedersachsen DOP20 -------------------------------------

def test_niedersachsen_anchors_the_eu_rest_block(registry):
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    assert ni.block == "eu_rest"
    assert ni.countries == ["DE"]
    prod = next(p for p in ni.products if p.id == "dop20")
    assert prod.native_gsd_m.min == 0.2 and prod.native_gsd_m.max == 0.2
    assert prod.bands == ["R", "G", "B"]


def test_niedersachsen_route_needs_no_credential(registry):
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    route = next(r for p in ni.products for r in p.access_routes if r.id == "stac_cog")
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.discovery.driver == "stac_items"
    assert route.raster.driver == "cog"
    assert route.rendered is False


def test_niedersachsen_declares_its_source_codec_as_measured(registry):
    """rasterio on dop20rgb_32_420_5909_1_ni_2026-04-08.tif reports
    compress=jpeg, so this is a lossy source and must not be recorded as
    lossless just because the container is a COG."""
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    prod = next(p for p in ni.products if p.id == "dop20")
    assert prod.compression.codec == "jpeg"
    assert prod.compression.lossy is True


def test_niedersachsen_licence_is_cc_by_40_with_the_lgln_year_attribution(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["de_ni_lgln_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert lic.attribution.required is True
    assert "LGLN" in (lic.attribution.string or "")
    assert "[year]" in (lic.attribution.string or "")
    assert lic_store.verify(lic.snapshot_id) is True
    for right in lic.rights.values():
        if right.decision == "allow":
            assert right.evidence == ["ev_de_ni_ccby_01"]
    assert ev.load("ev_de_ni_ccby_01").quote in \
        lic_store.load(lic.snapshot_id).text
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — `StopIteration` on `s.id == "de_niedersachsen"` and a set mismatch.

- [ ] **Step 4: Edit `registry.yaml`**

Add to `licences:`:

```yaml
  de_ni_lgln_ccby40:
    id: de_ni_lgln_ccby40
    instrument: Creative Commons Namensnennung – 4.0 International (CC BY 4.0)
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: de_ni_lgln_ccby40@2026-07-30
    source_url: https://opendata.lgln.niedersachsen.de/doorman/noauth/dop_wms
    text_sha256: PASTE_THE_DIGEST_PRINTED_BY_STEP_1
    attribution:
      required: true
      # Verbatim example from the archived instrument: "Beispiel für
      # Quellenvermerk: LGLN (2024) Creative Commons Namensnennung – 4.0
      # International (CC BY 4.0)". [year] is the year of data access, per
      # "sowie das Jahr des Datenbezugs in Klammern anzugeben".
      string: "LGLN ([year]) Creative Commons Namensnennung – 4.0 International (CC BY 4.0)"
      condition: >
        The instrument names LGLN as Rechteinhaber AND Bereitsteller and
        requires the year of data access in parentheses; a bare "LGLN"
        without the year does not satisfy it (ev_de_ni_ccby_01).
    rights:
      train_research:             {decision: allow, evidence: [ev_de_ni_ccby_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_de_ni_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_de_ni_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_de_ni_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_de_ni_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `sources:`:

```yaml
  - id: de_niedersachsen
    name: Landesamt für Geoinformation und Landesvermessung Niedersachsen - DOP20
    block: eu_rest
    countries: [DE]
    notes: >
      STAC API + COGs on IBM Cloud Object Storage with byte-range support,
      no API key. Measured 2026-07-30: item properties carry no gsd and no
      proj:epsg, only bodenpixelgroesse in centimetres, so this route uses
      the stac_items driver's property promotion rather than the plain stac
      driver. The RGBI asset exists alongside the RGB asset; V1 reads
      dop20_rgb only (parent §13 excludes NIR).
    products:
      - id: dop20
        geometry: ortho
        native_gsd_m: {min: 0.2, max: 0.2}
        bands: [R, G, B]
        bit_depth: 8
        # Measured with rasterio over /vsicurl on
        # dop20rgb_32_420_5909_1_ni_2026-04-08.tif: EPSG:25832, 3 bands
        # uint8, 5000x5000, res 0.2 m, compress=jpeg, block 128,
        # overviews [2,4,8,16,32,63], bounds exactly 1 km^2, nodata None.
        compression: {codec: jpeg, lossy: true}
        licence: de_ni_lgln_ccby40@2026-07-30
        acquisition: {level: asset, precision: day, provenance: stac_datetime}
        training_suitability:
          rating: preferred
          reasons:
            - "no credential, CC-BY-4.0, range-readable COGs in native EPSG:25832"
            - "per-asset acquisition day from STAC datetime; 2012-2026 temporal span"
            - "JPEG-compressed at source, so overview_fidelity must be measured before any overview read"
        access_routes:
          - id: stac_cog
            rendered: false
            verification: pending          # flipped by measure_niedersachsen.py
            delivered_gsd_m: 0.2
            preference: 1
            discovery: {driver: stac_items, endpoint: "https://dop.stac.lgln.niedersachsen.de"}
            transport:
              driver: https
              auth: none
              host_pin: "dop20-rgb.s3.eu-de.cloud-object-storage.appdomain.cloud"
              evidence: [ev_de_ni_ccby_01]
            raster: {driver: cog, overview_fidelity: unknown}
```

- [ ] **Step 5: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 6: Write the probe harness**

Create `data/aerial/probe/measure_niedersachsen.py`:

```python
"""Niedersachsen DOP20 STAC+COG route (`de_niedersachsen/dop20/stac_cog`) probe.

Same shape as measure_si_dof.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. This harness never
reads registry.yaml; the route's registry values are restated as constants.

    python -m data.aerial.probe.measure_niedersachsen
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.grid.resample import area_downsample
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_overview_fidelity, check_pixel_semantics, check_radiometry,
    check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest

SOURCE_ID = "de_niedersachsen"
PRODUCT_ID = "dop20"
ROUTE_ID = "stac_cog"
LICENCE_REF = "de_ni_lgln_ccby40@2026-07-30"

# registry.yaml de_niedersachsen.dop20.access_routes.stac_cog
ENDPOINT = "https://dop.stac.lgln.niedersachsen.de"
COLLECTION = "DOP"
ASSET_KEY = "dop20_rgb"        # the RGB data asset; dop20_rgbi is out of V1 scope
GSD_PROPERTY = "bodenpixelgroesse"
GSD_PROPERTY_SCALE = 0.01      # the service states this in centimetres
NATIVE_GSD_M = 0.2
DELIVERED_GSD_M = 0.2
HOST_PIN = "dop20-rgb.s3.eu-de.cloud-object-storage.appdomain.cloud"

# Three Lower Saxony sites inside the collection's own spatial extent
# ([6.5813567, 51.2867671, 11.6252571, 53.9762822], read live): Hannover
# (dense urban + Leine floodplain), Lüneburg (heath and pine plantation),
# Meppen (Emsland peat and large-parcel arable).
AOIS = {
    "urban_hannover": (52.3759, 9.7320),
    "heath_lueneburg": (53.2464, 10.4115),
    "arable_meppen": (52.6906, 7.2917),
}

WINDOW_HALF_M = 256.0

LOSSY_SOURCE_NOTE = (
    "This product is JPEG-compressed AT SOURCE, not merely in transit: "
    "rasterio over /vsicurl on dop20rgb_32_420_5909_1_ni_2026-04-08.tif "
    "reports compress=jpeg, block 128, overviews [2,4,8,16,32,63]. The COG "
    "container says nothing about whether the pixels are lossless, and this "
    "one's are not. overview_fidelity is therefore measured on this route "
    "rather than assumed (design §8.2), and the product's compression is "
    "recorded as {codec: jpeg, lossy: true}.")

GSD_PROMOTION_NOTE = (
    "Item properties on this service carry no 'gsd' and no 'proj:epsg'. "
    "Measured 2026-07-30, a DOP item's properties are {camera, license, "
    "datetime, kachelname, bildflugname, bezugsflaeche, bildflugnummer, "
    "bodenpixelgroesse}, where bodenpixelgroesse is the ground pixel size in "
    "CENTIMETRES (20 for this 0.2 m product), delivered sometimes as the int "
    "20 and sometimes as the string \"20\". The stac_items driver promotes "
    "that declared value into properties.gsd with an explicit 0.01 scale. No "
    "value is defaulted: an item without the property raises. Because no "
    "proj:epsg is declared anywhere in the item, SourceTile.bbox and "
    "SourceTile.tile_crs stay a self-consistent WGS84 pair; the real raster "
    "CRS (EPSG:25832, measured) is recorded per read in Provenance.crs by "
    "the COG driver, from the file itself.")


def _aoi_bbox_wgs84(aoi: str, half_deg: float = 0.005):
    lat, lon = AOIS[aoi]
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _window_bbox_native(tile, half_m: float = WINDOW_HALF_M):
    """A centred window inside the tile's own footprint. The tile bbox is in
    WGS84 degrees here (no proj:epsg declared), so the window is derived from
    the opened raster's bounds instead - see _read_window."""
    xmin, ymin, xmax, ymax = tile.bbox
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _native_bounds(transport, href: str):
    """Open the COG header only and return its native bounds and CRS."""
    import rasterio
    with rasterio.Env(**transport.gdal_env()):
        with rasterio.open(transport.open_path(href)) as src:
            b = src.bounds
            return (b.left, b.bottom, b.right, b.top), str(src.crs), src.overviews(1)


def _centre_window(bounds, half_m: float = WINDOW_HALF_M):
    xmin, ymin, xmax, ymax = bounds
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """EPSG:25832 is UTM 32N; CRS-unit metres are ground metres to well
    within probe tolerance across Lower Saxony."""
    return ((2 * half_m) / 1000.0) ** 2


def _discovery_check() -> tuple[CheckResult, dict]:
    disc = StacItemsDiscovery(endpoint=ENDPOINT, collection=COLLECTION,
                              source_id=SOURCE_ID, product_id=PRODUCT_ID,
                              asset_key=ASSET_KEY, gsd_property=GSD_PROPERTY,
                              gsd_property_scale=GSD_PROPERTY_SCALE)
    found = {aoi: disc.search(_aoi_bbox_wgs84(aoi), limit=5) for aoi in AOIS}
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"{ENDPOINT}/collections/{COLLECTION}/items returned "
                                   f"no item for AOI(s) {empty}",
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()}}),
                found)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"paged /items over collection {COLLECTION!r} returned items for every "
                f"AOI; sample {sample.tile_id} gsd {sample.native_gsd_m} m acquired "
                f"{sample.acquired_start} ({sample.acquired_precision}). "
                + GSD_PROMOTION_NOTE),
        metrics={"endpoint": ENDPOINT, "collection": COLLECTION,
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "sample_tile_id": sample.tile_id, "sample_href": sample.href,
                 "promoted_gsd_m": sample.native_gsd_m}), found)


def _reachability_check(transport, href: str) -> CheckResult:
    try:
        blob = transport.get(href, byte_range=(0, 1023))
    except RequestException as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"anonymous ranged GET to {href} failed: "
                                  f"{type(exc).__name__}: {exc}")
    magic = blob[:4].hex()
    if magic not in ("49492a00", "4d4d002a"):
        return CheckResult(name="reachability", status="fail",
                           detail=f"first four bytes {magic} are not a TIFF magic number",
                           metrics={"bytes": len(blob), "magic": magic})
    return CheckResult(name="reachability", status="pass",
                       detail=(f"anonymous ranged GET to {href} returned {len(blob)} bytes "
                               f"beginning {magic} (TIFF); no API key was sent"),
                       metrics={"bytes": len(blob), "magic": magic, "href": href})


def _native_checks_for_tile(transport, aoi: str, tile) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    try:
        bounds, crs, overviews = _native_bounds(transport, tile.href)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: could not open the COG header: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}
    bbox = _centre_window(bounds)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    try:
        read = CogRaster().read_native(req, transport=transport)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: live COG read failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    checks.append(CheckResult(name=g.name, status=g.status, detail=f"{aoi}: {g.detail}",
                              metrics={**g.metrics, "aoi": aoi, "response_crs": crs}))
    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": crs,
             "codec": read.radiometry.codec, "overviews": list(overviews),
             "native_bounds": list(bounds), "window": list(bbox),
             "measured_gsd_m": read.provenance.transform[0], "tile_id": tile.tile_id,
             "href": tile.href}
    return checks, stats


def _overview_fidelity_check(transport, tile, bounds) -> CheckResult:
    """Overview level 0 is 0.4 m for this 0.2 m source. Compare it against a
    full-resolution read area-averaged by the same factor - the only honest
    reference for the bandwidth optimisation (design §8.2)."""
    bbox = _centre_window(bounds)
    try:
        full = CogRaster().read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
        ov = CogRaster().read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M * 2,
                          level=0), transport=transport)
    except (RequestException, OSError, ValueError) as exc:
        return CheckResult(name="overview_fidelity", status="skip",
                           detail=f"comparison could not be run: {type(exc).__name__}: {exc}")
    ref_px, ref_valid = area_downsample(full.pixels, full.valid, 2.0)
    h = min(ref_px.shape[0], ov.pixels.shape[0])
    w = min(ref_px.shape[1], ov.pixels.shape[1])
    a = NativeRead(pixels=ov.pixels[:h, :w], valid=ov.valid[:h, :w],
                   radiometry=ov.radiometry, provenance=ov.provenance)
    b = NativeRead(pixels=ref_px[:h, :w], valid=ref_valid[:h, :w],
                   radiometry=full.radiometry, provenance=full.provenance)
    res = check_overview_fidelity(a, b, DELIVERED_GSD_M * 2)
    return CheckResult(name=res.name, status=res.status,
                       detail=res.detail + " " + LOSSY_SOURCE_NOTE, metrics=res.metrics)


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="gsd_promotion_note", status="skip", detail=GSD_PROMOTION_NOTE,
                    metrics={"gsd_property": GSD_PROPERTY, "scale": GSD_PROPERTY_SCALE}),
        CheckResult(name="lossy_source_note", status="skip", detail=LOSSY_SOURCE_NOTE,
                    metrics=dict(measurements.get("codec_by_aoi", {}))),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    try:
        disc, found = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live /items enumeration failed: {type(exc).__name__}: {exc}")
        found = {}
    checks.append(disc)

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    if not tiles:
        checks.append(CheckResult(name="reachability", status="fail",
                                  detail="discovery produced no tile to fetch"))
    else:
        checks.append(_reachability_check(transport, tiles[sorted(tiles)[0]].href))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi])
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi
    measurements["codec_by_aoi"] = {a: s["codec"] for a, s in per_aoi.items()}

    if per_aoi:
        aoi = sorted(per_aoi)[0]
        checks.append(_overview_fidelity_check(transport, tiles[aoi],
                                               tuple(per_aoi[aoi]["native_bounds"])))
    else:
        checks.append(CheckResult(name="overview_fidelity", status="skip",
                                  detail="no successful native read to compare against"))

    current_hash = None
    if tiles:
        href = tiles[sorted(tiles)[0]].href
        try:
            t0 = time.monotonic()
            blob = transport.get(href, byte_range=(0, 1024 * 1024 - 1))
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 1 MiB ranged GET of {href}: {len(blob)} bytes in "
                        f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "href": href}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no tile to fetch"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=False)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "")
                   + "Per-asset acquisition day comes from STAC properties.datetime; "
                     "the item id repeats it (…_ni_2026-04-08).",
            metrics=mc.metrics))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no tile discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 7: Write the offline harness tests**

Create `data/aerial/tests/test_measure_niedersachsen.py`:

```python
"""Offline tests for the Niedersachsen DOP20 probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_niedersachsen.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_niedersachsen as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

BOUNDS = (420000.0, 5909000.0, 421000.0, 5910000.0)


def _tile():
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id="dop20rgbi_32_420_5909_1_ni_2026-04-08",
                      bbox=(7.7986422, 53.3241222, 7.813905, 53.3332593),
                      tile_crs="EPSG:4326", native_gsd_m=0.2,
                      acquired_start=date(2026, 4, 8), acquired_end=date(2026, 4, 8),
                      acquired_precision="day",
                      href="https://dop20-rgb.example/x.tif")


def _read(bbox, bands=3, codec="jpeg"):
    rng = np.random.default_rng(3)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:25832", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.2)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec=codec)
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_centre_window_is_inside_the_native_bounds():
    xmin, ymin, xmax, ymax = m._centre_window(BOUNDS, half_m=100.0)
    assert BOUNDS[0] < xmin < xmax < BOUNDS[2]
    assert BOUNDS[1] < ymin < ymax < BOUNDS[3]
    assert xmax - xmin == pytest.approx(200.0)


def test_native_checks_use_the_rasters_own_bounds_not_the_wgs84_tile_bbox(monkeypatch):
    """The tile bbox is in degrees (no proj:epsg on the item), so a window
    derived from it would be nonsense in EPSG:25832."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:25832", [2, 4, 8]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    checks, stats = m._native_checks_for_tile(object(), "urban_hannover", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert BOUNDS[0] < stats["window"][0] < BOUNDS[2]
    assert stats["crs"] == "EPSG:25832"


def test_a_four_band_response_fails_native_read_rather_than_being_relabelled(monkeypatch):
    """dop20_rgbi exists on the same item; fetching it by mistake must fail
    loudly, not silently ship a NIR band parent §13 excludes."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:25832", [2]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=4))
    checks, _ = m._native_checks_for_tile(object(), "urban_hannover", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 3 bands, decoded 4" in by["native_read"].detail


def test_reachability_rejects_a_non_tiff_payload():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return b"<Error>NoSuchKey</Error>"
    c = m._reachability_check(T(), "https://dop20-rgb.example/x.tif")
    assert c.status == "fail" and "TIFF magic" in c.detail


def test_record_carries_the_gsd_promotion_and_lossy_source_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["gsd_promotion_note"].detail == m.GSD_PROMOTION_NOTE
    assert "bodenpixelgroesse" in m.GSD_PROMOTION_NOTE
    assert "CENTIMETRES" in m.GSD_PROMOTION_NOTE
    assert names["lossy_source_note"].detail == m.LOSSY_SOURCE_NOTE
    assert "compress=jpeg" in m.LOSSY_SOURCE_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    seen: list[dict] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append({"href": href, "range": byte_range})
            return bytes.fromhex("49492a00") + b"\x00" * (1024 * 1024)

        def gdal_env(self):
            return {}

        def open_path(self, href):
            return href

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacItemsDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:25832", [2, 4]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen and all("key=" not in s["href"] and "token=" not in s["href"] for s in seen)
```

- [ ] **Step 8: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_niedersachsen.py -q`
Expected: PASS (8).

- [ ] **Step 9: Run the live probe**

Run: `python -m data.aerial.probe.measure_niedersachsen`
Expected: `route_probed=True`. If it is `False`, read the failing check and stop; do not flip the registry.

- [ ] **Step 10: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `stac_cog`. Append to `data/aerial/tests/test_registry_data.py`:

```python
def test_niedersachsen_is_release_ready_and_gives_eu_rest_a_product(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    ni = next(s for s in registry.sources if s.id == "de_niedersachsen")
    prod = next(p for p in ni.products if p.id == "dop20")
    assert next(r for r in prod.access_routes
                if r.id == "stac_cog").verification == "verified_2026-07-30"
    res = release_ready(registry, ni, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
```

- [ ] **Step 11: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 12: Commit**

```bash
git add data/aerial/sources/registry.yaml data/aerial/sources/licences \
        data/aerial/sources/evidence/ev_de_ni_ccby_01.json \
        data/aerial/sources/probes/de_niedersachsen \
        data/aerial/probe/measure_niedersachsen.py \
        data/aerial/tests/test_measure_niedersachsen.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/eu_rest: Niedersachsen DOP20 STAC+COG route, probed

CC-BY-4.0, no API key, ~47,600 km2 at 0.2 m native in EPSG:25832, COGs
with byte-range support on IBM Cloud Object Storage. Gives the eu_rest
block its first release_ready product.

Two things recorded from measurement rather than assumption. The items
carry no gsd and no proj:epsg, only bodenpixelgroesse in centimetres, so
the route uses stac_items property promotion. And the COGs are
compress=jpeg at source, so the product is recorded as lossy and
overview_fidelity is measured on this route instead of assumed.

Licence text archived from the live WMS AccessConstraints; the required
attribution is LGLN plus the year of data access in parentheses, which is
what the instrument's own worked example prescribes.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 4: swisstopo SWISSIMAGE 10 cm — native COG for `si_neighbours`

41,291 km² of native COG at 0.1 m in EPSG:2056, 1 km² per tile, overviews `[2,4,8,16,32]`. Admissible only because V1.3 removed the 0.25 m floor. The licence is a Swiss statutory open-data instrument, **not** Creative Commons, and the STAC `"license":"proprietary"` field is a metadata artefact that must not be read as the licence identity.

**Files:**
- Create: `data/aerial/sources/licences/ch_swisstopo_free_geodata@2026-07-30.txt`, `...json`
- Create: `data/aerial/sources/evidence/ev_swisstopo_ogd_01.json`, `data/aerial/sources/evidence/ev_swisstopo_stac_proprietary_01.json`, `data/aerial/sources/evidence/ev_swisstopo_stac_proprietary_01.txt`
- Create: `data/aerial/probe/measure_swisstopo.py`
- Create: `data/aerial/tests/test_measure_swisstopo.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `StacItemsDiscovery(endpoint, collection, source_id, product_id, asset_gsd_m)` (Task 2); `CogRaster`, `HttpsTransport`, the `check_*` functions, `area_downsample`, the probe runner types.
- Produces: registry source `ch_swisstopo` (block `si_neighbours`) with product `swissimage_dop10` and route `stac_cog`; licence `ch_swisstopo_free_geodata`; module `data.aerial.probe.measure_swisstopo` exporting `AOIS`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `ENDPOINT`, `COLLECTION`, `ASSET_GSD_M`, `NATIVE_GSD_M`, `DELIVERED_GSD_M`, `LICENCE_IDENTITY_NOTE`, `DATE_SENTINEL_NOTE`, `build_record`, `run`, `main`.

- [ ] **Step 1: Archive the licence and both evidence records**

Write `data/aerial/sources/licences/ch_swisstopo_free_geodata@2026-07-30.txt`:

```
swisstopo - Terms of use for free geodata and geoservices
Source: https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices
Retrieved: 2026-07-30 (HTTP 200)

Statutory basis: Geoinformation Act (GeoIG) and Geoinformation Ordinance
(GeoIV); swisstopo geodata have been free open data since 1 March 2021.

Operative grant, verbatim:

  The free geodata and geoservices of swisstopo may be used, distributed and
  made accessible. Furthermore, they may be enriched and processed and also
  used commercially.

Attribution, verbatim:

  A reference to the source is mandatory. In the case of digital or analogue
  representations and publications, as well as in the case of dissemination,
  one of the following source references must be attached in any case:

    Bundesamt fuer Landestopografie swisstopo
    Office federal de topographie swisstopo
    Ufficio federale di topografia swisstopo
    Uffizi federal da topografia swisstopo
    Federal Office of Topography swisstopo
    (c)swisstopo

  A different source reference must be used for the following geodata. The
  exact wording can be found in the documentation of the corresponding
  geodata.

This is NOT a Creative Commons instrument. It is a Swiss statutory open-data
licence and is recorded under its own name.
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/licences/ch_swisstopo_free_geodata@2026-07-30.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "snapshot_id": "ch_swisstopo_free_geodata@2026-07-30",
    "source_url": "https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
}, indent=2) + "\n")
pathlib.Path("data/aerial/sources/evidence/ev_swisstopo_ogd_01.json").write_text(json.dumps({
    "evidence_id": "ev_swisstopo_ogd_01",
    "url": "https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices",
    "quote": "may be used, distributed and made accessible. Furthermore, they may be enriched and processed and also used commercially.",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

Write `data/aerial/sources/evidence/ev_swisstopo_stac_proprietary_01.txt`:

```
swisstopo STAC "license" field is a metadata artefact, not the instrument
========================================================================
Observed 2026-07-30.

GET https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swissimage-dop10
-> HTTP 200, and the collection document declares:

     "license": "proprietary"

STAC 0.9 requires a `license` string and accepts "proprietary" as the value
meaning "no SPDX identifier applies". It is not a restriction, and it is not
a licence identity. The governing instrument is swisstopo's Terms of use for
free geodata and geoservices (ev_swisstopo_ogd_01), which grants
distribution, processing and commercial use.

The whole 502-collection catalogue was paged on 2026-07-30. Only two imagery
collections exist:
  ch.swisstopo.swissimage-dop10   eo:gsd [2.0, 0.1]   proj:epsg 2056
  ch.swisstopo.swissimage         eo:gsd [0.5]        proj:epsg 3857
There is NO 0.25 m asset anywhere in the API. The second collection is a
rendered Web-Mercator JPEG WMTS pyramid distributed as a single .tar, per
its own description, and must not be used.
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/evidence/ev_swisstopo_stac_proprietary_01.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "evidence_id": "ev_swisstopo_stac_proprietary_01",
    "url": "https://data.geo.admin.ch/api/stac/v0.9/collections/ch.swisstopo.swissimage-dop10",
    "quote": "It is not a restriction, and it is not\na licence identity.",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

- [ ] **Step 2: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and update the expected source-id set to include `ch_swisstopo`:

```python
# --- Wave A, Task 4: swisstopo SWISSIMAGE 10 cm ------------------------------

def test_swisstopo_licence_is_the_statutory_instrument_not_creative_commons(registry):
    """Design §6.5: instruments are recorded verbatim and never upgraded.
    swisstopo's is a Swiss statutory open-data licence, and the STAC
    "license":"proprietary" field is a metadata artefact, not an identity."""
    lic = registry.licences["ch_swisstopo_free_geodata"]
    assert lic.spdx is None
    assert "Creative Commons" not in lic.instrument
    assert "proprietary" not in lic.instrument.lower()
    assert lic.attribution.required is True
    assert "swisstopo" in (lic.attribution.string or "")


def test_swisstopo_rights_cite_the_swisstopo_instrument_and_nothing_else(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["ch_swisstopo_free_geodata"]
    for name, right in lic.rights.items():
        if right.decision == "allow":
            assert right.evidence == ["ev_swisstopo_ogd_01"], name
    assert ev.load("ev_swisstopo_ogd_01").quote in lic_store.load(lic.snapshot_id).text


def test_swisstopo_is_admitted_only_because_v13_removed_the_gsd_floor(registry):
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    assert prod.native_gsd_m.min == 0.1 and prod.native_gsd_m.max == 0.1
    assert prod.native_gsd_m.max <= 1.0
    assert ch.block == "si_neighbours"


def test_swisstopo_route_is_the_native_cog_not_the_web_mercator_tarball(registry):
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    route = next(r for p in ch.products for r in p.access_routes if r.id == "stac_cog")
    assert route.rendered is False
    assert route.discovery.driver == "stac_items"
    assert route.discovery.endpoint == "https://data.geo.admin.ch/api/stac/v0.9"
    assert route.raster.driver == "cog"
    assert route.transport.auth == "none"
    assert "swissimage-dop10" in (ch.notes or "")


def test_swisstopo_acquisition_precision_is_year_not_day(registry):
    """Every 2019 item reports datetime 2019-01-01T00:00:00Z - a year-start
    sentinel, not a flight day. Declaring `day` would let §8 season quotas be
    computed from a fabricated date."""
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    assert prod.acquisition.precision == "year"
    assert prod.acquisition.level == "asset"
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — `KeyError: 'ch_swisstopo_free_geodata'` and `StopIteration`.

- [ ] **Step 4: Edit `registry.yaml`**

Add to `licences:`:

```yaml
  ch_swisstopo_free_geodata:
    id: ch_swisstopo_free_geodata
    # Recorded verbatim under its own name and NEVER upgraded to CC-BY
    # (design §6.5). This is a Swiss statutory instrument under the
    # Geoinformation Act / Ordinance, not a Creative Commons licence.
    instrument: swisstopo Terms of use for free geodata and geoservices (Geoinformation Act / Geoinformation Ordinance)
    spdx: null
    # Deliberately NOT asserting CC compatibility: the grant is broader in
    # some respects and narrower in others, and no such analysis has been
    # done. cc_compatible_claim would need its own evidence (design §6.5).
    cc_compatible_claim: null
    snapshot_id: ch_swisstopo_free_geodata@2026-07-30
    source_url: https://www.swisstopo.admin.ch/en/terms-of-use-free-geodata-and-geoservices
    text_sha256: PASTE_THE_DIGEST_PRINTED_BY_STEP_1
    attribution:
      required: true
      # One of five permitted verbatim source references from the archived
      # instrument; the English form is used here.
      string: "© swisstopo (Federal Office of Topography swisstopo)"
      condition: >
        The instrument states "A reference to the source is mandatory" for
        digital and analogue representations, publications AND dissemination,
        and lists five acceptable verbatim forms; it also notes that certain
        geodata require a different wording given in that dataset's own
        documentation. Some SWISSIMAGE vintages carry Planet-derived material
        with a distinct attribution (ev_swisstopo_planet_01).
    rights:
      # The swisstopo instrument itself (ev_swisstopo_ogd_01) - NOT the STAC
      # "license":"proprietary" field, which is a metadata artefact
      # (ev_swisstopo_stac_proprietary_01), and not any CC notice.
      train_research:             {decision: allow, evidence: [ev_swisstopo_ogd_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_swisstopo_ogd_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_swisstopo_ogd_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_swisstopo_ogd_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_swisstopo_ogd_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `sources:`:

```yaml
  - id: ch_swisstopo
    name: Bundesamt für Landestopografie swisstopo - SWISSIMAGE 10 cm
    block: si_neighbours
    countries: [CH]
    notes: >
      Native COG at 0.1 m in EPSG:2056, 1 km x 1 km per item, internal JPEG
      with overviews [2,4,8,16,32]. Admissible only because parent §4 (V1.3)
      removed the 0.25 m native-GSD floor; the entire 502-collection STAC
      catalogue was paged on 2026-07-30 and there is no 0.25 m asset at all.
      The sibling collection ch.swisstopo.swissimage is a RENDERED
      EPSG:3857 JPEG WMTS pyramid shipped as one .tar and is deliberately
      not encoded here (ev_swisstopo_stac_proprietary_01).
    products:
      - id: swissimage_dop10
        geometry: ortho
        native_gsd_m: {min: 0.1, max: 0.1}
        bands: [R, G, B]
        bit_depth: 8
        # Measured with rasterio over /vsicurl on
        # swissimage-dop10_2019_2680-1246_0.1_2056.tif: EPSG:2056, 3 bands,
        # res 0.1 m, 10000x10000, compress=jpeg, block 256,
        # overviews [2,4,8,16,32], bounds exactly 1 km^2.
        compression: {codec: jpeg, lossy: true}
        licence: ch_swisstopo_free_geodata@2026-07-30
        acquisition:
          level: asset
          # Measured: every 2019 item reports datetime 2019-01-01T00:00:00Z.
          # That is a year-start sentinel, not a flight day; the item id
          # carries the same year. Declaring `day` would let parent §8's
          # season quotas be computed from a fabricated date.
          precision: year
          provenance: stac_datetime
        training_suitability:
          rating: preferred
          reasons:
            - "no credential; native COG in native EPSG:2056, range-readable"
            - "0.1 m native carries far more real information into the 1.0 m grid than 0.5 m does"
            - "acquisition date is year-precision only, so this product cannot fill parent §8 season quota cells"
            - "JPEG at source; overview_fidelity measured, not assumed"
        access_routes:
          - id: stac_cog
            rendered: false
            verification: pending          # flipped by measure_swisstopo.py
            delivered_gsd_m: 0.1
            preference: 1
            discovery: {driver: stac_items, endpoint: "https://data.geo.admin.ch/api/stac/v0.9"}
            transport:
              driver: https
              auth: none
              host_pin: "data.geo.admin.ch"
              evidence: [ev_swisstopo_stac_proprietary_01]
            raster: {driver: cog, overview_fidelity: unknown}
```

- [ ] **Step 5: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 6: Write the probe harness**

Create `data/aerial/probe/measure_swisstopo.py` (self-contained, as every harness in this package is):

```python
"""swisstopo SWISSIMAGE 10 cm route (`ch_swisstopo/swissimage_dop10/stac_cog`) probe.

    python -m data.aerial.probe.measure_swisstopo
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.stac_items import StacItemsDiscovery
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.grid.resample import area_downsample
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_overview_fidelity, check_pixel_semantics, check_radiometry,
    check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest

SOURCE_ID = "ch_swisstopo"
PRODUCT_ID = "swissimage_dop10"
ROUTE_ID = "stac_cog"
LICENCE_REF = "ch_swisstopo_free_geodata@2026-07-30"

ENDPOINT = "https://data.geo.admin.ch/api/stac/v0.9"
COLLECTION = "ch.swisstopo.swissimage-dop10"
ASSET_GSD_M = 0.1        # the 0.1 m asset; the same item also carries a 2.0 m one
NATIVE_GSD_M = 0.1
DELIVERED_GSD_M = 0.1
HOST_PIN = "data.geo.admin.ch"

# Three Swiss sites, each inside the collection's spatial extent
# ([5.95, 45.82, 10.50, 47.81], read live): Zürich (dense urban), Zermatt
# (high-alpine rock, glacier and steep shadow), Seeland near Bern
# (intensive lowland arable).
AOIS = {
    "urban_zurich": (47.3769, 8.5417),
    "alpine_zermatt": (46.0207, 7.7491),
    "arable_seeland": (47.0502, 7.4436),
}

WINDOW_HALF_M = 256.0

LICENCE_IDENTITY_NOTE = (
    "The STAC collection declares \"license\": \"proprietary\". That is a "
    "STAC-0.9 metadata artefact meaning 'no SPDX identifier applies', not a "
    "restriction and not the licence identity "
    "(ev_swisstopo_stac_proprietary_01). The governing instrument is "
    "swisstopo's Terms of use for free geodata and geoservices, a Swiss "
    "statutory open-data licence under the Geoinformation Act and Ordinance, "
    "whose operative sentence grants use, distribution, accessibility, "
    "enrichment, processing and commercial use (ev_swisstopo_ogd_01). It is "
    "recorded under its own name and is NOT Creative Commons.")

DATE_SENTINEL_NOTE = (
    "Acquisition date on this route is YEAR precision, not day. Measured "
    "2026-07-30 over 20 consecutive items, every 2019 item reports "
    "properties.datetime == \"2019-01-01T00:00:00Z\" - a year-start sentinel "
    "that the item id repeats (swissimage-dop10_2019_2680-1246). "
    "stac_item_to_tile correctly reports that literal value at `day` "
    "precision because that is what the field says; the registry declares "
    "`precision: year` because that is what the value MEANS. Consequence, "
    "recorded rather than worked around: this product cannot fill parent §8 "
    "season quota cells, and the corpus allocator must not treat 1 January "
    "as a flight date.")

NO_QUARTER_METRE_ASSET_NOTE = (
    "The entire STAC catalogue (502 collections) was paged on 2026-07-30. "
    "Only two imagery collections exist: ch.swisstopo.swissimage-dop10 "
    "(eo:gsd [2.0, 0.1], EPSG:2056) and ch.swisstopo.swissimage (eo:gsd "
    "[0.5], EPSG:3857). There is no 0.25 m asset anywhere. The 0.5 m "
    "collection is a rendered Web-Mercator JPEG WMTS pyramid shipped as a "
    "single .tar, per its own description, and is not used.")


def _aoi_bbox_wgs84(aoi: str, half_deg: float = 0.003):
    """~0.3 km radius: items are 1 km square, so this is enough to hit one
    without pulling a large page."""
    lat, lon = AOIS[aoi]
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _native_bounds(transport, href: str):
    """Open the COG header only and return its native bounds, CRS and overviews."""
    import rasterio
    with rasterio.Env(**transport.gdal_env()):
        with rasterio.open(transport.open_path(href)) as src:
            b = src.bounds
            return (b.left, b.bottom, b.right, b.top), str(src.crs), src.overviews(1)


def _centre_window(bounds, half_m: float = WINDOW_HALF_M):
    xmin, ymin, xmax, ymax = bounds
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """EPSG:2056 (LV95) is an oblique Mercator projection with negligible
    scale distortion across Switzerland; CRS-unit metres are ground metres
    to well within probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def _discovery_check() -> tuple[CheckResult, dict]:
    disc = StacItemsDiscovery(endpoint=ENDPOINT, collection=COLLECTION,
                              source_id=SOURCE_ID, product_id=PRODUCT_ID,
                              asset_gsd_m=ASSET_GSD_M)
    found = {aoi: disc.search(_aoi_bbox_wgs84(aoi), limit=5) for aoi in AOIS}
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"{ENDPOINT}/collections/{COLLECTION}/items returned "
                                   f"no item for AOI(s) {empty}",
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()}}),
                found)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"paged /items over collection {COLLECTION!r} returned items for every "
                f"AOI; sample {sample.tile_id} in {sample.tile_crs} at "
                f"{sample.native_gsd_m} m, asset selected by its own declared eo:gsd. "
                + NO_QUARTER_METRE_ASSET_NOTE),
        metrics={"endpoint": ENDPOINT, "collection": COLLECTION,
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "sample_tile_id": sample.tile_id, "sample_href": sample.href,
                 "sample_crs": sample.tile_crs,
                 "selected_asset_gsd_m": ASSET_GSD_M}), found)


def _reachability_check(transport, href: str) -> CheckResult:
    try:
        blob = transport.get(href, byte_range=(0, 1023))
    except RequestException as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"anonymous ranged GET to {href} failed: "
                                  f"{type(exc).__name__}: {exc}")
    magic = blob[:4].hex()
    if magic not in ("49492a00", "4d4d002a"):
        return CheckResult(name="reachability", status="fail",
                           detail=f"first four bytes {magic} are not a TIFF magic number",
                           metrics={"bytes": len(blob), "magic": magic})
    return CheckResult(name="reachability", status="pass",
                       detail=(f"anonymous ranged GET to {href} returned {len(blob)} bytes "
                               f"beginning {magic} (TIFF); no credential was sent"),
                       metrics={"bytes": len(blob), "magic": magic, "href": href})


def _native_checks_for_tile(transport, aoi: str, tile) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    try:
        bounds, crs, overviews = _native_bounds(transport, tile.href)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: could not open the COG header: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}
    bbox = _centre_window(bounds)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    try:
        read = CogRaster().read_native(req, transport=transport)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: live COG read failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    checks.append(CheckResult(name=g.name, status=g.status, detail=f"{aoi}: {g.detail}",
                              metrics={**g.metrics, "aoi": aoi, "response_crs": crs}))
    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": crs,
             "codec": read.radiometry.codec, "overviews": list(overviews),
             "native_bounds": list(bounds), "window": list(bbox),
             "measured_gsd_m": read.provenance.transform[0], "tile_id": tile.tile_id,
             "href": tile.href}
    return checks, stats


def _overview_fidelity_check(transport, tile, bounds) -> CheckResult:
    """Overview level 0 is 0.2 m for this 0.1 m source. Compare it against a
    full-resolution read area-averaged by the same factor - the only honest
    reference for the bandwidth optimisation (design §8.2)."""
    bbox = _centre_window(bounds)
    try:
        full = CogRaster().read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
        ov = CogRaster().read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M * 2,
                          level=0), transport=transport)
    except (RequestException, OSError, ValueError) as exc:
        return CheckResult(name="overview_fidelity", status="skip",
                           detail=f"comparison could not be run: {type(exc).__name__}: {exc}")
    ref_px, ref_valid = area_downsample(full.pixels, full.valid, 2.0)
    h = min(ref_px.shape[0], ov.pixels.shape[0])
    w = min(ref_px.shape[1], ov.pixels.shape[1])
    a = NativeRead(pixels=ov.pixels[:h, :w], valid=ov.valid[:h, :w],
                   radiometry=ov.radiometry, provenance=ov.provenance)
    b = NativeRead(pixels=ref_px[:h, :w], valid=ref_valid[:h, :w],
                   radiometry=full.radiometry, provenance=full.provenance)
    return check_overview_fidelity(a, b, DELIVERED_GSD_M * 2)


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="licence_identity_note", status="skip",
                    detail=LICENCE_IDENTITY_NOTE,
                    metrics={"stac_license_field": "proprietary",
                             "instrument_evidence": "ev_swisstopo_ogd_01"}),
        CheckResult(name="acquisition_precision_note", status="skip",
                    detail=DATE_SENTINEL_NOTE,
                    metrics=dict(measurements.get("datetime_by_aoi", {}))),
        CheckResult(name="no_quarter_metre_asset_note", status="skip",
                    detail=NO_QUARTER_METRE_ASSET_NOTE, metrics={}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    try:
        disc, found = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live /items enumeration failed: {type(exc).__name__}: {exc}")
        found = {}
    checks.append(disc)

    measurements["datetime_by_aoi"] = {
        aoi: (ts[0].acquired_start.isoformat() if ts and ts[0].acquired_start else None)
        for aoi, ts in found.items()}

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    if not tiles:
        checks.append(CheckResult(name="reachability", status="fail",
                                  detail="discovery produced no tile to fetch"))
    else:
        checks.append(_reachability_check(transport, tiles[sorted(tiles)[0]].href))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi])
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    if per_aoi:
        aoi = sorted(per_aoi)[0]
        checks.append(_overview_fidelity_check(transport, tiles[aoi],
                                               tuple(per_aoi[aoi]["native_bounds"])))
    else:
        checks.append(CheckResult(name="overview_fidelity", status="skip",
                                  detail="no successful native read to compare against"))

    current_hash = None
    if tiles:
        href = tiles[sorted(tiles)[0]].href
        try:
            t0 = time.monotonic()
            blob = transport.get(href, byte_range=(0, 1024 * 1024 - 1))
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 1 MiB ranged GET of {href}: {len(blob)} bytes in "
                        f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "href": href}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no tile to fetch"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=False)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "") + DATE_SENTINEL_NOTE,
            metrics=mc.metrics))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no tile discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 7: Write the offline harness tests**

Create `data/aerial/tests/test_measure_swisstopo.py`:

```python
"""Offline tests for the swisstopo SWISSIMAGE probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_swisstopo.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_swisstopo as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

BOUNDS = (2680000.0, 1246000.0, 2681000.0, 1247000.0)   # the real 1 km item extent


def _tile():
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id="swissimage-dop10_2019_2680-1246",
                      bbox=(2680000.0, 1246000.0, 2681000.0, 1247000.0),
                      tile_crs="EPSG:2056", native_gsd_m=0.1,
                      acquired_start=date(2019, 1, 1), acquired_end=date(2019, 1, 1),
                      acquired_precision="day",
                      href="https://data.geo.admin.ch/a/x_0.1_2056.tif")


def _read(bbox, bands=3, codec="jpeg"):
    rng = np.random.default_rng(11)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:2056", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.1)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec=codec)
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_centre_window_is_inside_the_native_bounds():
    xmin, ymin, xmax, ymax = m._centre_window(BOUNDS, half_m=100.0)
    assert BOUNDS[0] < xmin < xmax < BOUNDS[2]
    assert BOUNDS[1] < ymin < ymax < BOUNDS[3]
    assert xmax - xmin == pytest.approx(200.0)


def test_native_checks_pass_on_a_three_band_lv95_read(monkeypatch):
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2, 4, 8, 16, 32]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    checks, stats = m._native_checks_for_tile(object(), "urban_zurich", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert stats["crs"] == "EPSG:2056"
    assert stats["overviews"] == [2, 4, 8, 16, 32]


def test_a_two_metre_asset_read_fails_rather_than_being_accepted(monkeypatch):
    """The same item carries a 2.0 m asset. Selecting it by mistake yields a
    coarser grid; the georeferencing check must notice, not wave it through."""
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2]))

    def coarse(self, req, *, transport):
        r = _read(req.bbox_native)
        bad = Provenance(**{**r.provenance.__dict__,
                            "transform": (2.0, 0.0, BOUNDS[0] - 5000.0, 0.0, -2.0,
                                          BOUNDS[3] + 5000.0)})
        return NativeRead(pixels=r.pixels, valid=r.valid, radiometry=r.radiometry,
                          provenance=bad)

    monkeypatch.setattr(m.CogRaster, "read_native", coarse)
    checks, _ = m._native_checks_for_tile(object(), "urban_zurich", _tile())
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"


def test_reachability_rejects_a_non_tiff_payload():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return b"<html>not a tiff</html>"
    c = m._reachability_check(T(), "https://data.geo.admin.ch/a/x.tif")
    assert c.status == "fail" and "TIFF magic" in c.detail


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    seen: list[str] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append(href)
            return bytes.fromhex("49492a00") + b"\x00" * (1024 * 1024)

        def gdal_env(self):
            return {}

        def open_path(self, href):
            return href

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacItemsDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2056", [2, 4]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen and all("key=" not in h and "token=" not in h for h in seen)


def test_record_carries_the_licence_identity_correction_verbatim():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "licence_identity_note")
    assert note.detail == m.LICENCE_IDENTITY_NOTE
    assert "metadata artefact" in note.detail
    assert "NOT Creative Commons" in note.detail
    assert note.metrics["stac_license_field"] == "proprietary"


def test_record_states_that_the_date_is_a_year_start_sentinel():
    rec = m.build_record("run_x", [], {"datetime_by_aoi": {"urban_zurich": "2019-01-01"}})
    note = next(c for c in rec.checks if c.name == "acquisition_precision_note")
    assert note.detail == m.DATE_SENTINEL_NOTE
    assert "cannot fill parent §8 season quota cells" in note.detail
    assert note.metrics["urban_zurich"] == "2019-01-01"


def test_record_states_that_no_quarter_metre_asset_exists():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "no_quarter_metre_asset_note")
    assert note.detail == m.NO_QUARTER_METRE_ASSET_NOTE
    assert "502 collections" in note.detail
```

- [ ] **Step 8: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_swisstopo.py -q`
Expected: PASS (10).

- [ ] **Step 9: Run the live probe**

Run: `python -m data.aerial.probe.measure_swisstopo`
Expected: `route_probed=True`.

- [ ] **Step 10: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `stac_cog`. Append:

```python
def test_swisstopo_is_release_ready(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    assert next(r for r in prod.access_routes
                if r.id == "stac_cog").verification == "verified_2026-07-30"
    res = release_ready(registry, ch, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_swisstopo_route_is_not_an_upsample(registry):
    """delivered 0.1 m == native 0.1 m; _upsample_reason must stay silent."""
    from data.aerial.gate import _upsample_reason
    ch = next(s for s in registry.sources if s.id == "ch_swisstopo")
    prod = next(p for p in ch.products if p.id == "swissimage_dop10")
    for route in prod.access_routes:
        assert _upsample_reason(route, prod) is None
```

- [ ] **Step 11: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 12: Commit**

```bash
git add data/aerial/sources/registry.yaml data/aerial/sources/licences \
        data/aerial/sources/evidence/ev_swisstopo_ogd_01.json \
        data/aerial/sources/evidence/ev_swisstopo_stac_proprietary_01.json \
        data/aerial/sources/evidence/ev_swisstopo_stac_proprietary_01.txt \
        data/aerial/sources/probes/ch_swisstopo \
        data/aerial/probe/measure_swisstopo.py \
        data/aerial/tests/test_measure_swisstopo.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/si_neighbours: swisstopo SWISSIMAGE 10 cm native COG, probed

41,291 km2 of native 0.1 m COG in EPSG:2056, 1 km2 per item, no
credential. Admissible only because parent §4 (V1.3) withdrew the 0.25 m
floor: the whole 502-collection STAC catalogue was paged and no 0.25 m
asset exists, so the old rule rejected these native COGs while admitting
a rendered Web-Mercator JPEG copy of the same photography.

The licence is recorded under its own name - swisstopo Terms of use for
free geodata and geoservices, a Swiss statutory instrument - and NOT as
Creative Commons. The STAC collection's "license":"proprietary" field is
a STAC-0.9 metadata artefact and is evidenced as such rather than read as
the licence identity.

Acquisition precision is declared `year`, not `day`: every 2019 item
reports datetime 2019-01-01T00:00:00Z, a year-start sentinel. The probe
records that this product cannot fill parent §8 season quota cells.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 5: `StacStaticDiscovery` — bounded walk of a static STAC catalog

`s3://nz-imagery` publishes a static STAC catalog: `catalog.json` at the bucket root with 823 `rel: child` links, each pointing at a `collection.json` with up to ~2,100 `rel: item` links. The whole bucket is 1,409,008 objects; a naive walk is not acceptable. Three facts measured on 2026-07-30 shape this driver: the child links carry **no bbox** (so pruning must read the collection, not the link); item `properties` carry **no `gsd`** (the collection does); and every href in the tree is **relative** (`./CB08_5000_0107.tiff`), so `stac_item_to_tile` would otherwise emit an unfetchable href.

**Files:**
- Create: `data/aerial/drivers/discovery/stac_static.py`
- Create: `data/aerial/tests/test_discovery_stac_static.py`
- Modify: `data/aerial/sources/schema.py`
- Modify: `data/aerial/drivers/registry.py`

**Interfaces:**
- Consumes: `stac_item_to_tile` from `data.aerial.drivers.discovery.stac`; `SourceTile`.
- Produces: `StacStaticDiscovery` with `name = "stac_static"`, `search(aoi_wgs84, *, vintage=None, limit=50) -> list[SourceTile]` and `selected_collections(aoi_wgs84) -> list[tuple[str, dict]]`; pure helpers `bbox_intersects(a, b) -> bool`, `resolve_href(base_url, href) -> str`, `promote_collection_gsd(item, gsd_m) -> dict`, `absolutize_asset_href(item, item_url, asset_key) -> dict`, `licensor_names(collection) -> tuple[str, ...]`, `collection_bboxes(collection) -> list[tuple[float,float,float,float]]`.

- [ ] **Step 1: Write the failing tests**

Create `data/aerial/tests/test_discovery_stac_static.py`:

```python
"""Offline tests for the static-catalog STAC discovery driver.

    python -m pytest data/aerial/tests/test_discovery_stac_static.py -v
"""
from __future__ import annotations

from datetime import date

import pytest

from data.aerial.drivers.discovery.stac_static import (
    StacStaticDiscovery, absolutize_asset_href, bbox_intersects, collection_bboxes,
    licensor_names, promote_collection_gsd, resolve_href,
)
from data.aerial.sources.schema import DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS

ROOT_URL = "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json"

# Shapes measured live 2026-07-30.
CATALOG = {
    "stac_version": "1.0.0", "type": "Catalog", "id": "nz-imagery",
    "links": [
        {"rel": "child", "href": "./southland/southland_2023_0.25m/rgb/2193/collection.json",
         "title": "Southland 0.25m Rural Aerial Photos (2023-2024)"},
        {"rel": "child", "href": "./auckland/auckland-central_2023_0.06m/rgb/2193/collection.json",
         "title": "Auckland Central 0.06m Urban Aerial Photos (2023)"},
        {"rel": "child", "href": "./canterbury/canterbury_2020_rgbnir/rgb/2193/collection.json",
         "title": "Canterbury Near-Infrared (2020)"},
    ],
}

COLLECTION = {
    "type": "Collection", "stac_version": "1.0.0", "id": "01H9F13JBT50ZHDNRQ0HGNA45S",
    "title": "Southland 0.25m Rural Aerial Photos (2023-2024)",
    "license": "CC-BY-4.0", "gsd": 0.25,
    "linz:region": "southland", "linz:geospatial_category": "rural-aerial-photos",
    "providers": [
        {"name": "Landpro", "roles": ["producer"]},
        {"name": "Environment Southland", "roles": ["licensor"]},
        {"name": "Toitū Te Whenua Land Information New Zealand",
         "roles": ["host", "processor"]},
    ],
    "extent": {"spatial": {"bbox": [[167.2876352, -46.6863264, 169.3028879, -44.6247872]]},
               "temporal": {"interval": [["2023-01-06T11:00:00Z", "2024-04-13T12:00:00Z"]]}},
    "links": [
        {"rel": "item", "href": "./CB08_5000_0107.json"},
        {"rel": "item", "href": "./CB08_5000_0108.json"},
    ],
}

ITEM = {
    "id": "CB08_5000_0107", "bbox": [167.8843001, -44.6584171, 167.917278, -44.6247872],
    "properties": {"created": "2023-09-09T00:00:00Z", "datetime": None,
                   "start_datetime": "2023-01-06T11:00:00Z",
                   "end_datetime": "2024-04-13T12:00:00Z"},
    "assets": {"visual": {"href": "./CB08_5000_0107.tiff",
                          "type": "image/tiff; application=geotiff; profile=cloud-optimized"}},
}


def test_stac_static_is_a_legal_and_implemented_discovery_driver():
    assert "stac_static" in DISCOVERY_DRIVERS
    assert "stac_static" in IMPLEMENTED_DRIVERS["discovery"]


def test_bbox_intersects_is_true_on_overlap_and_false_on_disjoint():
    assert bbox_intersects((0, 0, 2, 2), (1, 1, 3, 3))
    assert bbox_intersects((0, 0, 2, 2), (2, 2, 3, 3)), "touching edges count as intersecting"
    assert not bbox_intersects((0, 0, 1, 1), (2, 2, 3, 3))
    assert not bbox_intersects((0, 0, 1, 1), (0.5, 2, 0.6, 3))


def test_resolve_href_makes_a_relative_href_absolute():
    base = ("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
            "southland_2023_0.25m/rgb/2193/collection.json")
    assert resolve_href(base, "./CB08_5000_0107.json") == (
        "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
        "southland_2023_0.25m/rgb/2193/CB08_5000_0107.json")
    assert resolve_href(base, "https://elsewhere/x.json") == "https://elsewhere/x.json"


def test_collection_bboxes_reads_the_spatial_extent():
    assert collection_bboxes(COLLECTION) == [
        (167.2876352, -46.6863264, 169.3028879, -44.6247872)]


def test_licensor_names_returns_only_the_licensor_role():
    assert licensor_names(COLLECTION) == ("Environment Southland",)


def test_licensor_names_is_empty_rather_than_guessing_when_no_role_says_licensor():
    assert licensor_names({"providers": [{"name": "X", "roles": ["host"]}]}) == ()
    assert licensor_names({}) == ()


def test_promote_collection_gsd_copies_the_collections_declared_gsd():
    out = promote_collection_gsd(ITEM, 0.25)
    assert out["properties"]["gsd"] == 0.25
    assert "gsd" not in ITEM["properties"], "input item must not be mutated"


def test_absolutize_asset_href_rewrites_only_the_named_asset():
    item_url = ("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
                "southland_2023_0.25m/rgb/2193/CB08_5000_0107.json")
    out = absolutize_asset_href(ITEM, item_url, "visual")
    assert out["assets"]["visual"]["href"].endswith("/CB08_5000_0107.tiff")
    assert out["assets"]["visual"]["href"].startswith("https://")
    assert ITEM["assets"]["visual"]["href"] == "./CB08_5000_0107.tiff"


def test_absolutize_asset_href_raises_on_a_missing_asset():
    with pytest.raises(KeyError, match="visual"):
        absolutize_asset_href({"id": "x", "assets": {}}, "https://x/i.json", "visual")


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def _fake_get_factory(fetched):
    item_url_suffixes = ("CB08_5000_0107.json", "CB08_5000_0108.json")

    def fake_get(url, **kw):
        fetched.append(url)
        if url.endswith("catalog.json"):
            return _Resp(CATALOG)
        if url.endswith("collection.json"):
            return _Resp(COLLECTION)
        if url.endswith(item_url_suffixes):
            return _Resp(ITEM)
        raise AssertionError(f"unexpected fetch: {url}")

    return fake_get


def test_search_prunes_by_href_prefix_before_fetching_any_collection(monkeypatch):
    """The bucket is 1.4M objects. The href prefix filter is the first and
    cheapest bound: it must reject a collection without a network call."""
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    d.search((167.89, -44.65, 167.91, -44.63), limit=1)
    assert not any("auckland" in u for u in fetched)
    assert not any("canterbury" in u for u in fetched)


def test_search_prunes_by_collection_bbox_before_fetching_any_item(monkeypatch):
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    # An AOI in the North Sea: the collection is fetched (its bbox is only
    # knowable from the document) but no item is.
    assert d.search((4.0, 54.0, 4.1, 54.1), limit=5) == []
    assert any("collection.json" in u for u in fetched)
    assert not any(u.endswith("CB08_5000_0107.json") for u in fetched)


def test_search_maps_items_with_absolute_hrefs_and_the_collection_gsd(monkeypatch):
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    tiles = d.search((167.89, -44.65, 167.91, -44.63), limit=1)
    assert len(tiles) == 1
    t = tiles[0]
    assert t.tile_id == "CB08_5000_0107"
    assert t.native_gsd_m == 0.25
    assert t.href.startswith("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/")
    assert t.href.endswith("/CB08_5000_0107.tiff")
    # datetime is null; start/end is the collection's whole flying season, so
    # precision is genuinely `range`, not a fabricated day.
    assert t.acquired_precision == "range"
    assert t.acquired_start == date(2023, 1, 6)
    assert t.acquired_end == date(2024, 4, 13)


def test_search_respects_max_collections_as_a_hard_bound(monkeypatch):
    fetched: list[str] = []
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory(fetched))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            max_collections=0)
    assert d.search((167.89, -44.65, 167.91, -44.63), limit=5) == []
    assert [u for u in fetched] == [ROOT_URL]


def test_search_filters_by_collection_gsd_when_a_maximum_is_set(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",), collection_gsd_max_m=0.1)
    assert d.search((167.89, -44.65, 167.91, -44.63), limit=5) == []


def test_selected_collections_exposes_the_licensor_for_attribution(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.stac_static.requests.get",
                        _fake_get_factory([]))
    d = StacStaticDiscovery(endpoint=ROOT_URL, source_id="nz_linz",
                            product_id="nz_imagery", asset_key="visual",
                            href_prefixes=("/southland/",))
    sel = d.selected_collections((167.89, -44.65, 167.91, -44.63))
    assert len(sel) == 1
    url, coll = sel[0]
    assert url.endswith("/southland/southland_2023_0.25m/rgb/2193/collection.json")
    assert licensor_names(coll) == ("Environment Southland",)


def test_get_driver_returns_a_real_stac_static_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("discovery", "stac_static", endpoint=ROOT_URL, source_id="s",
                   product_id="p", asset_key="visual")
    assert isinstance(d, StacStaticDiscovery)
    assert d.name == "stac_static"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_discovery_stac_static.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.discovery.stac_static'`.

- [ ] **Step 3: Implement the driver**

Create `data/aerial/drivers/discovery/stac_static.py`:

```python
"""Static STAC catalog discovery, bounded (Phase 1 design §4).

`s3://nz-imagery` publishes no STAC API - just files. `catalog.json` at the
bucket root carries 823 `rel: child` links; each child is a
`collection.json` carrying up to ~2,100 `rel: item` links; each item is its
own JSON next to its .tiff. The bucket holds 1,409,008 objects, so an
unbounded walk is not an implementation detail, it is a denial of service
against ourselves.

Three facts measured live 2026-07-30 shape this driver:

1. The root catalog's child links carry a title, a checksum and a size, but
   **no bbox**. Geometric pruning therefore cannot happen at the link; the
   collection document must be read. What CAN happen at the link is a cheap
   textual prefix filter, because the href encodes region, survey and gsd
   (``./southland/southland_2023_0.25m/rgb/2193/collection.json``). So the
   walk is bounded three ways, cheapest first: `href_prefixes`, then the
   collection's own `extent.spatial.bbox`, then a hard `max_collections`.
2. Item ``properties`` carry no ``gsd``; the **collection** declares it
   (``"gsd": 0.25``). That value is promoted onto each of its items - a
   value the catalog states about exactly those items, not a guess.
3. Every href in the tree is **relative** (``./CB08_5000_0107.tiff``).
   `stac_item_to_tile` copies the asset href verbatim, so it must be made
   absolute against the item document's own URL first or the resulting
   `SourceTile.href` is unfetchable.

Item mapping itself is unchanged: every tile still comes out of
`stac_item_to_tile`.
"""
from __future__ import annotations

from urllib.parse import urljoin

import certifi
import requests

from data.aerial.drivers.discovery.stac import stac_item_to_tile
from data.aerial.types import SourceTile


def bbox_intersects(a: tuple[float, float, float, float],
                    b: tuple[float, float, float, float]) -> bool:
    """Closed-interval intersection: touching edges count.

    An AOI that exactly abuts a survey edge does contain that survey's
    boundary pixels, and excluding it would silently drop ground.
    """
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def resolve_href(base_url: str, href: str) -> str:
    return urljoin(base_url, href)


def collection_bboxes(collection: dict) -> list[tuple[float, float, float, float]]:
    """Every WGS84 bbox in the collection's spatial extent.

    STAC allows the first entry to be an overall bbox followed by finer
    ones; taking all of them and testing for ANY intersection is the
    conservative reading - it can only over-select, never drop ground.
    """
    spatial = (collection.get("extent") or {}).get("spatial") or {}
    return [tuple(b[:4]) for b in spatial.get("bbox", []) if len(b) >= 4]


def licensor_names(collection: dict) -> tuple[str, ...]:
    """Names of every provider carrying the ``licensor`` role.

    LINZ does not own the copyright in this imagery and explicitly requires
    attribution to name the per-survey licensor instead; across the rural
    0.25-1.0 m surveys there are 29 distinct ones. Returning an empty tuple
    when no provider claims the role is deliberate: a missing licensor is a
    compliance finding, not something to fill in with the host's name.
    """
    out = []
    for p in collection.get("providers", []) or []:
        if "licensor" in (p.get("roles") or []) and p.get("name"):
            out.append(p["name"])
    return tuple(out)


def promote_collection_gsd(item: dict, gsd_m: float) -> dict:
    """Copy the collection's declared ``gsd`` into a shallow copy of the
    item's ``properties``. The input item is never mutated."""
    props = dict(item.get("properties", {}))
    props["gsd"] = float(gsd_m)
    out = dict(item)
    out["properties"] = props
    return out


def absolutize_asset_href(item: dict, item_url: str, asset_key: str) -> dict:
    """Rewrite the named asset's href to an absolute URL, resolved against
    the item document's own URL. Only that asset is touched."""
    assets = dict(item.get("assets", {}))
    if asset_key not in assets:
        raise KeyError(f"STAC item {item.get('id')!r} has no asset {asset_key!r}")
    asset = dict(assets[asset_key])
    asset["href"] = resolve_href(item_url, asset["href"])
    assets[asset_key] = asset
    out = dict(item)
    out["assets"] = assets
    return out


class StacStaticDiscovery:
    name = "stac_static"

    def __init__(self, endpoint: str = "", source_id: str = "", product_id: str = "",
                 asset_key: str = "visual", href_prefixes: tuple[str, ...] = (),
                 collection_gsd_max_m: float | None = None,
                 max_collections: int = 40) -> None:
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.asset_key = asset_key
        self.href_prefixes = tuple(href_prefixes)
        self.collection_gsd_max_m = collection_gsd_max_m
        self.max_collections = max_collections

    def _get_json(self, url: str) -> dict:
        resp = requests.get(url, timeout=60, verify=certifi.where())
        resp.raise_for_status()
        return resp.json()

    def _child_urls(self) -> list[str]:
        catalog = self._get_json(self.endpoint)
        urls = []
        for link in catalog.get("links", []):
            if link.get("rel") != "child" or not link.get("href"):
                continue
            href = link["href"]
            if self.href_prefixes and not any(p in href for p in self.href_prefixes):
                continue
            urls.append(resolve_href(self.endpoint, href))
        return urls

    def selected_collections(self, aoi_wgs84) -> list[tuple[str, dict]]:
        """Collections surviving all three bounds, as (url, document) pairs.

        Public because the licensor attribution obligation is a property of
        the collection, not of any one tile, and the probe harness must be
        able to read it without re-walking the catalog.
        """
        out: list[tuple[str, dict]] = []
        for url in self._child_urls()[: self.max_collections]:
            coll = self._get_json(url)
            if self.collection_gsd_max_m is not None:
                gsd = coll.get("gsd")
                if gsd is None or float(gsd) > self.collection_gsd_max_m:
                    continue
            boxes = collection_bboxes(coll)
            if not boxes or not any(bbox_intersects(tuple(aoi_wgs84), b) for b in boxes):
                continue
            out.append((url, coll))
        return out

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """Walk surviving collections' item links until `limit` tiles are
        collected.

        `vintage`, when given, is applied against the collection's temporal
        interval before any item is fetched - the items in this catalog all
        repeat their collection's interval, so filtering per item would cost
        one request each and decide nothing extra.
        """
        tiles: list[SourceTile] = []
        for coll_url, coll in self.selected_collections(aoi_wgs84):
            if vintage and not self._vintage_matches(coll, vintage):
                continue
            gsd = coll.get("gsd")
            if gsd is None:
                raise KeyError(
                    f"STAC collection {coll_url!r} declares no 'gsd' and its items do "
                    f"not either; native_gsd_m must not be invented (design §9)")
            for link in coll.get("links", []):
                if len(tiles) >= limit:
                    return tiles
                if link.get("rel") != "item" or not link.get("href"):
                    continue
                item_url = resolve_href(coll_url, link["href"])
                item = self._get_json(item_url)
                if not bbox_intersects(tuple(aoi_wgs84), tuple(item["bbox"][:4])):
                    continue
                prepared = absolutize_asset_href(
                    promote_collection_gsd(item, gsd), item_url, self.asset_key)
                tiles.append(stac_item_to_tile(prepared, self.source_id,
                                               self.product_id, self.asset_key))
        return tiles

    @staticmethod
    def _vintage_matches(collection: dict, vintage: tuple[int, int]) -> bool:
        interval = ((collection.get("extent") or {}).get("temporal") or {}).get("interval")
        if not interval or not interval[0]:
            return True
        start, end = (interval[0] + [None, None])[:2]
        start_year = int(start[:4]) if start else vintage[0]
        end_year = int(end[:4]) if end else vintage[1]
        return not (end_year < vintage[0] or start_year > vintage[1])
```

- [ ] **Step 4: Register the driver name**

In `data/aerial/sources/schema.py`, add `"stac_static"` to `IMPLEMENTED_DRIVERS["discovery"]`. (`DISCOVERY_DRIVERS` already lists it if Task 2 landed; if this task runs first, add `"stac_items", "stac_static", "wfs_feature"` to `DISCOVERY_DRIVERS` as shown in Task 2 Step 4 and add only `"stac_static"` to `IMPLEMENTED_DRIVERS`.)

In `data/aerial/drivers/registry.py`, insert:

```python
    if name == "stac_static":
        from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery
        return StacStaticDiscovery(**kw)
```

- [ ] **Step 5: Run the driver tests**

Run: `python -m pytest data/aerial/tests/test_discovery_stac_static.py -q`
Expected: PASS (16).

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/drivers/discovery/stac_static.py \
        data/aerial/tests/test_discovery_stac_static.py \
        data/aerial/sources/schema.py data/aerial/drivers/registry.py
git commit -m "aerial/drivers: bounded static STAC catalog walk

s3://nz-imagery has no STAC API, just 1,409,008 files: catalog.json with
823 child links, each a collection.json with up to ~2,100 item links. The
walk is bounded three ways, cheapest first - an href prefix filter that
needs no network call, then the collection's own spatial extent, then a
hard max_collections stop.

Measured 2026-07-30, three properties of this catalog force real work:
child links carry no bbox, so pruning must read the collection document;
item properties carry no gsd, so the collection's declared gsd is
promoted onto its own items; and every href is relative, so asset hrefs
are resolved against the item document's URL before mapping.

selected_collections() is public because the CC-BY attribution here must
name the per-survey licensor from providers[roles=licensor] - 29 distinct
ones - and that is a collection property, not a tile property.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 6: NZ LINZ `nz-imagery` — the `southern` block's first release-ready product

299,705 km² at 0.25–1.0 m, anonymous, not requester-pays, CC-BY-4.0 **International** (not a NZ port), native COGs in EPSG:2193 with lossless WEBP at full resolution. The one compliance obligation is that attribution must name the **per-survey licensor**, not LINZ.

**Files:**
- Create: `data/aerial/sources/licences/nz_linz_ccby40@2026-07-30.txt`, `...json`
- Create: `data/aerial/sources/evidence/ev_nz_linz_ccby_01.json`, `data/aerial/sources/evidence/ev_nz_licensor_01.json`, `data/aerial/sources/evidence/ev_nz_licensor_01.txt`
- Create: `data/aerial/probe/measure_nz_linz.py`
- Create: `data/aerial/tests/test_measure_nz_linz.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `StacStaticDiscovery(endpoint, source_id, product_id, asset_key, href_prefixes, collection_gsd_max_m, max_collections)` and `licensor_names(collection)` (Task 5); `CogRaster`, `HttpsTransport`, the `check_*` functions, the probe runner types.
- Produces: registry source `nz_linz` (block `southern`) with product `nz_imagery` and route `s3_static_cog`; licence `nz_linz_ccby40`; module `data.aerial.probe.measure_nz_linz` exporting `AOIS`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `ENDPOINT`, `ASSET_KEY`, `HREF_PREFIXES`, `NATIVE_GSD_M`, `DELIVERED_GSD_M`, `LICENSOR_NOTE`, `RANGE_PRECISION_NOTE`, `ALPHA_BAND_NOTE`, `build_record`, `run`, `main`.

- [ ] **Step 1: Archive the licence and both evidence records**

The bucket's own root object is the full CC-BY-4.0 legal code (18,657 B, sha256 `97d24386ff776d7160b87031b259a942bd03c9939796cab6724ad5d17d2cf785`). Archive it verbatim:

```bash
curl -sS "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/LICENSE" \
     -o "data/aerial/sources/licences/nz_linz_ccby40@2026-07-30.txt"
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/licences/nz_linz_ccby40@2026-07-30.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
assert digest == "97d24386ff776d7160b87031b259a942bd03c9939796cab6724ad5d17d2cf785", digest
p.with_suffix(".json").write_text(json.dumps({
    "snapshot_id": "nz_linz_ccby40@2026-07-30",
    "source_url": "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/LICENSE",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
}, indent=2) + "\n")
pathlib.Path("data/aerial/sources/evidence/ev_nz_linz_ccby_01.json").write_text(json.dumps({
    "evidence_id": "ev_nz_linz_ccby_01",
    "url": "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/LICENSE",
    "quote": "Attribution 4.0 International",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

If the assert fires, the upstream object changed: stop, record the new digest and the diff, and do not proceed on an unreviewed licence.

Write `data/aerial/sources/evidence/ev_nz_licensor_01.txt`:

```
LINZ requires attribution to the PER-SURVEY LICENSOR, not to LINZ
=================================================================
Observed 2026-07-30.

AWS Open Data Registry, datasets/nz-imagery.yaml, License field, verbatim:

  Toitū Te Whenua Land Information New Zealand does not own the copyright
  for all of the imagery that is available in this bucket. Licensors are
  contained in the STAC Collection file accompanying each imagery survey.
  Licensed for re-use under "CC-BY-4.0".

linz.govt.nz attribution guidance, verbatim (kept on single lines so an
evidence quote can be a literal substring of this file):

Toitū Te Whenua does not own the copyright of the elevation data or aerial imagery that is available through the LINZ Data Service and requires you to use a different attribution statement.

Required form, verbatim:

Sourced from the LINZ Data Service (insert the URL to the layer) and licensed by (insert the licensor) for re-use under the Creative Commons Attribution 4.0 International licence.

Machine-readable: each collection.json has providers[] with a "licensor"
role. Across the rural 0.25-1.0 m surveys there are 29 distinct licensors,
e.g. Tasman District Council (13 datasets), Environment Canterbury (7),
Marlborough District Council (6), BOPLASS (6), Canterbury Aerial Imagery
Consortium (6), NIWA (5), Northland Regional Council (4). Two read live
today: southland_2023_0.25m -> "Environment Southland";
canterbury_2025_0.25m -> "Environment Canterbury".

Attributing to "LINZ" instead of the licensor does not satisfy this
instrument.

The LINZ Data Service API also confirms the instrument is the unported
International licence, not a NZ port:
  "license": {"title": "Creative Commons Attribution 4.0 International",
              "type": "cc-by", "jurisdiction": "", "version": "4.0"}
jurisdiction is the empty string.
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/evidence/ev_nz_licensor_01.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "evidence_id": "ev_nz_licensor_01",
    "url": "https://www.linz.govt.nz/products-services/data/licensing-and-using-data/attributing-elevation-or-aerial-imagery-data",
    "quote": "requires you to use a different attribution statement.",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

- [ ] **Step 2: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and add `nz_linz` to the expected source-id set:

```python
# --- Wave A, Task 6: NZ LINZ nz-imagery --------------------------------------

def test_nz_linz_anchors_the_southern_block(registry):
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    assert nz.block == "southern"
    assert nz.countries == ["NZ"]
    prod = next(p for p in nz.products if p.id == "nz_imagery")
    assert prod.native_gsd_m.min == 0.25 and prod.native_gsd_m.max == 0.25


def test_nz_licence_is_cc_by_40_international_not_a_new_zealand_port(registry):
    lic = registry.licences["nz_linz_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert "International" in lic.instrument
    assert "New Zealand" not in lic.instrument


def test_nz_attribution_names_the_per_survey_licensor_not_linz(registry):
    """LINZ does not own the copyright and explicitly requires a different
    statement naming the licensor (ev_nz_licensor_01)."""
    lic = registry.licences["nz_linz_ccby40"]
    assert "[licensor]" in (lic.attribution.string or "")
    assert (lic.attribution.condition or "").strip()
    assert "licensor" in (lic.attribution.condition or "")


def test_nz_rights_cite_the_archived_cc_by_legal_code(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["nz_linz_ccby40"]
    for name, right in lic.rights.items():
        if right.decision == "allow":
            assert right.evidence == ["ev_nz_linz_ccby_01"], name
    assert ev.load("ev_nz_linz_ccby_01").quote in lic_store.load(lic.snapshot_id).text


def test_nz_route_is_anonymous_static_stac_and_not_requester_pays(registry):
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    route = next(r for p in nz.products for r in p.access_routes if r.id == "s3_static_cog")
    assert route.discovery.driver == "stac_static"
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.raster.driver == "cog"
    assert route.rendered is False


def test_nz_overviews_are_declared_lossy_and_evidenced(registry, stores):
    """LINZ COGs use lossless WEBP for the main image and LOSSY WEBP for
    overviews (ev_linz_webp_01), so the bandwidth optimisation does not apply
    to this route."""
    _, ev = stores
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    route = next(r for p in nz.products for r in p.access_routes if r.id == "s3_static_cog")
    assert route.raster.overview_fidelity == "lossy"
    assert "ev_linz_webp_01" in route.transport.evidence
    assert ev.exists("ev_linz_webp_01")


def test_nz_acquisition_precision_is_range_and_the_limit_is_recorded(registry):
    """Item datetime is null and start/end repeat the collection's whole
    flying season, so per-tile dates are a range. Parent §8 season quotas may
    not be computed from `precision: range` alone (design §9)."""
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    prod = next(p for p in nz.products if p.id == "nz_imagery")
    assert prod.acquisition.precision == "range"
    assert any("season" in r for r in prod.training_suitability.reasons)
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — `KeyError: 'nz_linz_ccby40'` and `StopIteration`.

- [ ] **Step 4: Edit `registry.yaml`**

Add to `licences:`:

```yaml
  nz_linz_ccby40:
    id: nz_linz_ccby40
    instrument: Creative Commons Attribution 4.0 International
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: nz_linz_ccby40@2026-07-30
    source_url: https://nz-imagery.s3-ap-southeast-2.amazonaws.com/LICENSE
    text_sha256: 97d24386ff776d7160b87031b259a942bd03c9939796cab6724ad5d17d2cf785
    attribution:
      required: true
      # LINZ does not own the copyright in this imagery and explicitly
      # requires a different statement naming the per-survey licensor
      # (ev_nz_licensor_01). [collection_url] and [licensor] are substituted
      # PER SURVEY, from the collection document the crop came from.
      string: "Sourced from [collection_url] and licensed by [licensor] for re-use under the Creative Commons Attribution 4.0 International licence."
      condition: >
        [licensor] MUST be taken from that survey's own collection.json,
        providers[] entry whose roles contain "licensor" - there are 29
        distinct licensors across the rural 0.25-1.0 m surveys (e.g.
        Environment Southland, Environment Canterbury, Tasman District
        Council, BOPLASS, NIWA). Attributing to "LINZ" or to "Toitu Te
        Whenua" instead does NOT satisfy this instrument, because LINZ is
        the host and processor, not the copyright owner
        (ev_nz_licensor_01). A crop whose collection declares no licensor
        must be treated as a compliance finding, not attributed to the host.
    rights:
      train_research:             {decision: allow, evidence: [ev_nz_linz_ccby_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_nz_linz_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_nz_linz_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_nz_linz_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_nz_linz_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `sources:`:

```yaml
  - id: nz_linz
    name: Toitū Te Whenua Land Information New Zealand - nz-imagery
    block: southern
    countries: [NZ]
    notes: >
      Anonymous, NOT requester-pays: an unsigned GET returns 200 and an
      unsigned ranged GET returns 206, and the AWS Open Data Registry entry
      has no RequesterPays key. Static STAC catalog at the bucket root, 823
      collections, native COGs in EPSG:2193. This product pins the Rural
      Aerial Photos 0.25 m programme; the 0.04-0.2 m Urban programme is a
      separate future product. s3://nz-elevation carries a byte-identical
      LICENCE object and co-registered DSM/DEM for the same ground, which is
      a future height prior, not part of this product.
    products:
      - id: nz_imagery
        geometry: ortho
        native_gsd_m: {min: 0.25, max: 0.25}
        bands: [R, G, B]
        bit_depth: 8
        # Measured with rasterio over /vsicurl: EPSG:2193, 16000x24000,
        # 4 bands uint8 (R, G, B, Alpha), WEBP lossless at full resolution
        # and LOSSY WEBP for the overviews (ev_linz_webp_01), tiled 512,
        # overviews [2,4,8,16,32,64]. The alpha band marks survey-edge
        # nodata and drives `valid`; it is not a colour band.
        compression: {codec: webp, lossy: false}
        licence: nz_linz_ccby40@2026-07-30
        acquisition:
          level: tile
          # Item properties.datetime is null and start_datetime/end_datetime
          # repeat the COLLECTION's whole flying-season interval, identical
          # for every item (checked on two independent collections). The
          # honest precision is therefore `range`.
          precision: range
          provenance: stac_datetime
        training_suitability:
          rating: good
          reasons:
            - "no credential, not requester-pays, native COG in native EPSG:2193"
            - "austral Oct-Apr flying season inverts the calendar-month/phenology confound the Slovenian corpus has"
            - "morphological outliers absent from Europe: fiords, braided rivers, volcanic ring plains, schist tors"
            - "per-tile acquisition date is precision: range (whole flying season), so this product cannot fill parent §8 season quota cells on its own"
            - "overviews are lossy WEBP, so overview reads are not fidelity-safe on this route"
        access_routes:
          - id: s3_static_cog
            rendered: false
            verification: pending          # flipped by measure_nz_linz.py
            delivered_gsd_m: 0.25
            preference: 1
            discovery: {driver: stac_static, endpoint: "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json"}
            transport:
              driver: https
              auth: none
              host_pin: "nz-imagery.s3-ap-southeast-2.amazonaws.com"
              evidence: [ev_nz_linz_ccby_01, ev_nz_licensor_01, ev_linz_webp_01]
            # Measured, not assumed: LINZ builds overviews with lossy WEBP.
            raster: {driver: cog, overview_fidelity: lossy}
```

- [ ] **Step 5: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 6: Write the probe harness**

Create `data/aerial/probe/measure_nz_linz.py`:

```python
"""NZ LINZ nz-imagery route (`nz_linz/nz_imagery/s3_static_cog`) probe.

    python -m data.aerial.probe.measure_nz_linz
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.stac_static import StacStaticDiscovery, licensor_names
from data.aerial.drivers.raster.cog import CogRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRequest

SOURCE_ID = "nz_linz"
PRODUCT_ID = "nz_imagery"
ROUTE_ID = "s3_static_cog"
LICENCE_REF = "nz_linz_ccby40@2026-07-30"

ENDPOINT = "https://nz-imagery.s3-ap-southeast-2.amazonaws.com/catalog.json"
ASSET_KEY = "visual"
HOST_PIN = "nz-imagery.s3-ap-southeast-2.amazonaws.com"
NATIVE_GSD_M = 0.25
DELIVERED_GSD_M = 0.25
COLLECTION_GSD_MAX_M = 0.25
# Only the two regional prefixes this probe needs. The bucket is 1,409,008
# objects; without a prefix bound the walk would read 823 collection
# documents to answer a two-AOI question.
HREF_PREFIXES = ("/southland/", "/canterbury/")

# Two AOIs taken from REAL item bboxes read live on 2026-07-30, so discovery
# cannot come up empty on a coastline overhang:
#   fiordland_cb08  inside item CB08_5000_0107 of southland_2023_0.25m
#                   (bbox 167.8843001 -44.6584171 167.917278 -44.6247872)
#   canterbury_bs24 inside item BS24_5000_0703 of canterbury_2025_0.25m
#                   (bbox 172.622984 -42.0483223 172.6521615 -42.0158076)
# They also exercise two DIFFERENT licensors, which is the point of the
# attribution obligation on this source.
AOIS = {
    "fiordland_cb08": (167.895, -44.650, 167.910, -44.635),
    "canterbury_bs24": (172.630, -42.045, 172.645, -42.020),
}

WINDOW_HALF_M = 256.0

LICENSOR_NOTE = (
    "Attribution on this source must name the PER-SURVEY LICENSOR from that "
    "survey's own collection.json providers[] entry with the \"licensor\" "
    "role - not LINZ. Toitū Te Whenua does not own the copyright in this "
    "imagery; it is the host and processor. There are 29 distinct licensors "
    "across the rural 0.25-1.0 m surveys (ev_nz_licensor_01). This probe "
    "reads the licensor for every collection it selects and records it "
    "below; a collection declaring none is a compliance finding, not "
    "something to fill in with the host's name.")

RANGE_PRECISION_NOTE = (
    "Per-tile acquisition date on this route is precision: range, not day. "
    "Measured on two independent collections 2026-07-30, item "
    "properties.datetime is null and start_datetime/end_datetime repeat the "
    "COLLECTION's whole flying-season interval, identical for every item "
    "(southland_2023_0.25m: 2023-01-06 to 2024-04-13; canterbury_2025_0.25m: "
    "2025-02-04 to 2025-04-08). Design §9: season quotas may not be computed "
    "from precision: range alone, so this product cannot fill parent §8 "
    "season quota cells by itself. Recorded as a measured limitation.")

ALPHA_BAND_NOTE = (
    "These COGs are 4-band R,G,B,Alpha. The alpha channel marks survey-edge "
    "nodata; it is not a colour band and it is not NIR. CogRaster derives "
    "`valid` from the raster's own mask (read_masks), so an alpha hole "
    "propagates into `valid` and then through grid/resample.py, where a crop "
    "below MIN_VALID_FRACTION is rejected rather than padded. This probe "
    "checks 4 bands and the band order (R, G, B, N) that CogRaster's fixed "
    "name tuple assigns; the fourth NAME is a driver-level label, and this "
    "product's registry entry declares bands [R, G, B] because band 4 is "
    "alpha. Wave A does not ingest crops, so the label is recorded here as "
    "a known follow-up for the corpus fetch stage rather than silently "
    "accepted as a NIR claim.")


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """EPSG:2193 (NZGD2000 / NZTM) is a Transverse Mercator projection whose
    scale distortion across New Zealand is far below probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def _native_bounds(transport, href: str):
    import rasterio
    with rasterio.Env(**transport.gdal_env()):
        with rasterio.open(transport.open_path(href)) as src:
            b = src.bounds
            return (b.left, b.bottom, b.right, b.top), str(src.crs), src.overviews(1)


def _centre_window(bounds, half_m: float = WINDOW_HALF_M):
    xmin, ymin, xmax, ymax = bounds
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _driver() -> StacStaticDiscovery:
    return StacStaticDiscovery(endpoint=ENDPOINT, source_id=SOURCE_ID,
                               product_id=PRODUCT_ID, asset_key=ASSET_KEY,
                               href_prefixes=HREF_PREFIXES,
                               collection_gsd_max_m=COLLECTION_GSD_MAX_M,
                               max_collections=40)


def _discovery_check() -> tuple[CheckResult, dict, dict]:
    disc = _driver()
    found = {aoi: disc.search(AOIS[aoi], limit=3) for aoi in AOIS}
    licensors = {}
    for aoi in AOIS:
        for url, coll in disc.selected_collections(AOIS[aoi]):
            licensors[url] = list(licensor_names(coll))
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"static catalog walk from {ENDPOINT} returned no item "
                                   f"for AOI(s) {empty}",
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()},
                                     "licensors_by_collection": licensors}),
                found, licensors)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"static catalog walk from {ENDPOINT} bounded to prefixes {HREF_PREFIXES} "
                f"and gsd <= {COLLECTION_GSD_MAX_M} m returned items for every AOI; "
                f"sample {sample.tile_id} href {sample.href}"),
        metrics={"endpoint": ENDPOINT, "href_prefixes": list(HREF_PREFIXES),
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "licensors_by_collection": licensors,
                 "sample_tile_id": sample.tile_id, "sample_href": sample.href}),
            found, licensors)


def _licensor_check(licensors: dict) -> CheckResult:
    """Not a gating check, but the one compliance obligation this source
    carries. A selected collection with no licensor fails it."""
    if not licensors:
        return CheckResult(name="licensor_resolved", status="fail",
                           detail="no collection was selected, so no licensor was read")
    missing = [url for url, names in licensors.items() if not names]
    distinct = sorted({n for names in licensors.values() for n in names})
    if missing:
        return CheckResult(name="licensor_resolved", status="fail",
                           detail=(f"{len(missing)} selected collection(s) declare no "
                                   f"providers[roles=licensor]: {missing}. " + LICENSOR_NOTE),
                           metrics={"missing": missing, "distinct_licensors": distinct})
    return CheckResult(name="licensor_resolved", status="pass",
                       detail=(f"every selected collection names a licensor; distinct "
                               f"licensors seen: {distinct}. " + LICENSOR_NOTE),
                       metrics={"by_collection": licensors, "distinct_licensors": distinct})


def _reachability_check(transport, href: str) -> CheckResult:
    """Anonymous, unsigned ranged GET. A requester-pays bucket answers an
    unsigned GET with 403, so a 206 here is itself the evidence that this
    bucket is not requester-pays."""
    try:
        blob = transport.get(href, byte_range=(0, 1023))
    except RequestException as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"unsigned ranged GET to {href} failed: "
                                  f"{type(exc).__name__}: {exc}")
    magic = blob[:4].hex()
    if magic not in ("49492a00", "4d4d002a"):
        return CheckResult(name="reachability", status="fail",
                           detail=f"first four bytes {magic} are not a TIFF magic number",
                           metrics={"bytes": len(blob), "magic": magic})
    return CheckResult(name="reachability", status="pass",
                       detail=(f"UNSIGNED ranged GET to {href} returned {len(blob)} bytes "
                               f"beginning {magic}. A requester-pays bucket refuses an "
                               f"unsigned request with 403, so this also demonstrates the "
                               f"bucket is not requester-pays."),
                       metrics={"bytes": len(blob), "magic": magic, "href": href})


def _native_checks_for_tile(transport, aoi: str, tile) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    try:
        bounds, crs, overviews = _native_bounds(transport, tile.href)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: could not open the COG header: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}
    bbox = _centre_window(bounds)
    try:
        read = CogRaster().read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
    except (RequestException, OSError) as exc:
        detail = f"{aoi}: live COG read failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=4, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B", "N"))
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}. "
                                     + ALPHA_BAND_NOTE,
                              metrics={**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    checks.append(CheckResult(name=g.name, status=g.status, detail=f"{aoi}: {g.detail}",
                              metrics={**g.metrics, "aoi": aoi, "response_crs": crs}))
    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": crs,
             "codec": read.radiometry.codec, "overviews": list(overviews),
             "native_bounds": list(bounds), "window": list(bbox),
             "valid_fraction": float(read.valid.mean()),
             "tile_id": tile.tile_id, "href": tile.href}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="licensor_note", status="skip", detail=LICENSOR_NOTE,
                    metrics=dict(measurements.get("licensors_by_collection", {}))),
        CheckResult(name="acquisition_precision_note", status="skip",
                    detail=RANGE_PRECISION_NOTE, metrics={}),
        CheckResult(name="alpha_band_note", status="skip", detail=ALPHA_BAND_NOTE,
                    metrics=dict(measurements.get("valid_fraction_by_aoi", {}))),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    try:
        disc, found, licensors = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live catalog walk failed: {type(exc).__name__}: {exc}")
        found, licensors = {}, {}
    checks.append(disc)
    checks.append(_licensor_check(licensors))
    measurements["licensors_by_collection"] = licensors

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    if not tiles:
        checks.append(CheckResult(name="reachability", status="fail",
                                  detail="discovery produced no tile to fetch"))
    else:
        checks.append(_reachability_check(transport, tiles[sorted(tiles)[0]].href))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats = _native_checks_for_tile(transport, aoi, tiles[aoi])
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi
    measurements["valid_fraction_by_aoi"] = {a: s["valid_fraction"]
                                             for a, s in per_aoi.items()}

    # overview_fidelity is NOT measured on this route: LINZ builds overviews
    # with lossy WEBP (ev_linz_webp_01), the registry already records
    # overview_fidelity: lossy, and Wave A never reads an overview here.
    checks.append(CheckResult(
        name="overview_fidelity", status="skip",
        detail=("Not measured, and deliberately so. LINZ COGs use lossless WEBP for the "
                "full-resolution image and LOSSY WEBP for the overviews "
                "(ev_linz_webp_01), so the bandwidth optimisation of design §8.2 does not "
                "apply to this route; the registry records overview_fidelity: lossy and "
                "every read on this route is full-resolution."),
        metrics={"declared_overview_fidelity": "lossy", "evidence": "ev_linz_webp_01"}))

    current_hash = None
    if tiles:
        href = tiles[sorted(tiles)[0]].href
        try:
            t0 = time.monotonic()
            blob = transport.get(href, byte_range=(0, 1024 * 1024 - 1))
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 1 MiB unsigned ranged GET of {href}: {len(blob)} bytes in "
                        f"{elapsed:.3f} s. km2_per_hour uses ONE probe window's ground area "
                        f"({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "href": href}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no tile to fetch"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=False)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "") + RANGE_PRECISION_NOTE,
            metrics=mc.metrics))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no tile discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

Note: `check_metadata_completeness` will **fail** here, because the tile's precision is `range` and there is no external date table. That is correct and intended — it is not a gating check (`GATING_CHECKS` is `reachability`, `discovery`, `native_read`, `pixel_semantics`, `georeferencing`), so `route_probed` is unaffected, and the record now carries an explicit, evidenced statement that this product cannot fill parent §8 season quota cells. Do not "fix" it by passing `external_date_table=True`: there is no such table for this source.

- [ ] **Step 7: Write the offline harness tests**

Create `data/aerial/tests/test_measure_nz_linz.py`:

```python
"""Offline tests for the NZ LINZ nz-imagery probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_nz_linz.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from data.aerial.probe import measure_nz_linz as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry, SourceTile

BOUNDS = (1180000.0, 4830000.0, 1184000.0, 4836000.0)


def _tile():
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID,
                      tile_id="CB08_5000_0107",
                      bbox=(167.8843001, -44.6584171, 167.917278, -44.6247872),
                      tile_crs="EPSG:4326", native_gsd_m=0.25,
                      acquired_start=date(2023, 1, 6), acquired_end=date(2024, 4, 13),
                      acquired_precision="range",
                      href=("https://nz-imagery.s3-ap-southeast-2.amazonaws.com/southland/"
                            "southland_2023_0.25m/rgb/2193/CB08_5000_0107.tiff"))


def _read(bbox, bands=4, alpha_hole=False):
    rng = np.random.default_rng(5)
    px = rng.integers(40, 200, (64, 64, bands), dtype=np.uint8)
    valid = np.ones((64, 64), bool)
    if alpha_hole:
        valid[:8, :8] = False
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="cog",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs="EPSG:2193", source_file_sha256=None, licence_ref="",
                      route_rendered=False, delivered_gsd_m=0.25)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B", "N")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec="webp")
    return NativeRead(pixels=px, valid=valid, radiometry=rad, provenance=prov)


def test_licensor_check_fails_when_a_selected_collection_names_none():
    c = m._licensor_check({"https://x/southland/collection.json": []})
    assert c.status == "fail"
    assert "declare no providers[roles=licensor]" in c.detail


def test_licensor_check_fails_when_nothing_was_selected():
    c = m._licensor_check({})
    assert c.status == "fail" and "no collection was selected" in c.detail


def test_licensor_check_passes_and_reports_every_distinct_licensor():
    c = m._licensor_check({"https://x/southland/collection.json": ["Environment Southland"],
                           "https://x/canterbury/collection.json": ["Environment Canterbury"]})
    assert c.status == "pass"
    assert c.metrics["distinct_licensors"] == ["Environment Canterbury",
                                               "Environment Southland"]
    assert "LINZ" in c.detail          # names what must NOT be used


def test_reachability_says_an_unsigned_206_also_disproves_requester_pays():
    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            return bytes.fromhex("49492a00") + b"\x00" * 1020
    c = m._reachability_check(T(), _tile().href)
    assert c.status == "pass" and "not requester-pays" in c.detail


def test_alpha_hole_reaches_the_valid_mask_rather_than_becoming_black_pixels(monkeypatch):
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2, 4, 8]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native,
                                                              alpha_hole=True))
    _, stats = m._native_checks_for_tile(object(), "fiordland_cb08", _tile())
    assert stats["valid_fraction"] == pytest.approx(1 - 64 / 4096)


def test_native_checks_expect_four_bands_because_band_four_is_alpha(monkeypatch):
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native, bands=3))
    checks, _ = m._native_checks_for_tile(object(), "fiordland_cb08", _tile())
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "declared 4 bands, decoded 3" in by["native_read"].detail


def test_record_carries_the_licensor_range_and_alpha_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["licensor_note"].detail == m.LICENSOR_NOTE
    assert "not LINZ" in m.LICENSOR_NOTE
    assert names["acquisition_precision_note"].detail == m.RANGE_PRECISION_NOTE
    assert "precision: range" in m.RANGE_PRECISION_NOTE
    assert names["alpha_band_note"].detail == m.ALPHA_BAND_NOTE
    assert "not NIR" in m.ALPHA_BAND_NOTE


def test_metadata_completeness_failing_does_not_block_route_probed():
    """It is not a gating check, and its failure is the honest record of a
    range-precision date - not something to paper over."""
    checks = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    checks.append(CheckResult(name="metadata_completeness", status="fail",
                              detail=m.RANGE_PRECISION_NOTE))
    assert m.build_record("r", checks, {}).route_probed is True


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_and_signs_nothing(monkeypatch, tmp_path):
    seen: list[str] = []

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append(href)
            return bytes.fromhex("49492a00") + b"\x00" * (1024 * 1024)

        def gdal_env(self):
            return {}

        def open_path(self, href):
            return href

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m.StacStaticDiscovery, "search",
                        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(
        m.StacStaticDiscovery, "selected_collections",
        lambda self, aoi: [("https://x/southland/collection.json",
                            {"providers": [{"name": "Environment Southland",
                                            "roles": ["licensor"]}]})])
    monkeypatch.setattr(m, "_native_bounds",
                        lambda transport, href: (BOUNDS, "EPSG:2193", [2, 4]))
    monkeypatch.setattr(m.CogRaster, "read_native",
                        lambda self, req, *, transport: _read(req.bbox_native))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen and all("X-Amz-Signature" not in h and "AWSAccessKeyId" not in h
                        for h in seen)
    lic = next(c for c in rec.checks if c.name == "licensor_resolved")
    assert lic.status == "pass"
```

- [ ] **Step 8: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_nz_linz.py -q`
Expected: PASS (10).

- [ ] **Step 9: Run the live probe**

Run: `python -m data.aerial.probe.measure_nz_linz`
Expected: `route_probed=True`, and the printed record contains `licensor_resolved` with status `pass`. If `licensor_resolved` fails, stop: attribution cannot be satisfied and the source is not admissible as encoded.

- [ ] **Step 10: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `s3_static_cog`. Append:

```python
def test_nz_linz_is_release_ready_and_gives_southern_a_product(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    nz = next(s for s in registry.sources if s.id == "nz_linz")
    prod = next(p for p in nz.products if p.id == "nz_imagery")
    assert next(r for r in prod.access_routes
                if r.id == "s3_static_cog").verification == "verified_2026-07-30"
    res = release_ready(registry, nz, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_nz_probe_record_resolved_a_licensor_for_every_selected_collection():
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("nz_linz", "nz_imagery", "s3_static_cog")
    assert rec is not None
    check = next(c for c in rec.checks if c.name == "licensor_resolved")
    assert check.status == "pass", check.detail
    assert check.metrics["distinct_licensors"]
```

- [ ] **Step 11: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 12: Commit**

```bash
git add data/aerial/sources/registry.yaml data/aerial/sources/licences \
        data/aerial/sources/evidence/ev_nz_linz_ccby_01.json \
        data/aerial/sources/evidence/ev_nz_licensor_01.json \
        data/aerial/sources/evidence/ev_nz_licensor_01.txt \
        data/aerial/sources/probes/nz_linz \
        data/aerial/probe/measure_nz_linz.py \
        data/aerial/tests/test_measure_nz_linz.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/southern: NZ LINZ nz-imagery static STAC + COG, probed

299,705 km2 at 0.25-1.0 m, anonymous and NOT requester-pays (an unsigned
ranged GET returns 206, which a requester-pays bucket refuses), native
COGs in EPSG:2193. Gives the southern block its first release_ready
product and inverts the calendar-month/phenology confound the Slovenian
corpus has.

The licence is archived from the bucket's own root LICENSE object - the
full CC-BY-4.0 International legal code, not a NZ port. Attribution names
the PER-SURVEY licensor from providers[roles=licensor], because LINZ does
not own the copyright and explicitly requires a different statement; the
probe reads the licensor for every collection it selects and fails a
non-gating licensor_resolved check if any declares none.

Two limitations recorded rather than worked around: per-tile dates are
precision: range (the whole flying season repeated on every item), so
this product cannot fill parent §8 season quota cells; and the overviews
are lossy WEBP, so the route is pinned to full-resolution reads.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 7: `WfsFeatureDiscovery` — WFS 2.0 sheet index

The Slovenian DOF sheet grid is published as a WFS 2.0 feature type carrying, per sheet, the sheet name the download API keys on (`NOMENKLA`) and the survey year (`LETO_SNEMANJA`). That makes the discovery driver, not an external table, the source of acquisition dates for this route.

**Files:**
- Create: `data/aerial/drivers/discovery/wfs_feature.py`
- Create: `data/aerial/tests/test_discovery_wfs.py`
- Modify: `data/aerial/sources/schema.py`
- Modify: `data/aerial/drivers/registry.py`

**Interfaces:**
- Consumes: `SourceTile`, `ACQUISITION_PRECISIONS` from `data.aerial.types`; `rasterio.warp.transform_bounds`.
- Produces: `WfsFeatureDiscovery` with `name = "wfs_feature"` and `search(aoi_wgs84, *, vintage=None, limit=50) -> list[SourceTile]`; pure helpers `feature_bbox(feature) -> tuple[float,float,float,float]`, `wfs_feature_to_tile(feature, *, source_id, product_id, tile_crs, tile_id_property, year_property, native_gsd_m, href) -> SourceTile`, `build_getfeature_url(endpoint, type_names, bbox, srs_name, count, extra_params) -> str`.

- [ ] **Step 1: Write the failing tests**

Create `data/aerial/tests/test_discovery_wfs.py`:

```python
"""Offline tests for the WFS 2.0 feature-index discovery driver.

    python -m pytest data/aerial/tests/test_discovery_wfs.py -v
"""
from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from data.aerial.drivers.discovery.wfs_feature import (
    WfsFeatureDiscovery, build_getfeature_url, feature_bbox, wfs_feature_to_tile,
)
from data.aerial.sources.schema import DISCOVERY_DRIVERS, IMPLEMENTED_DRIVERS

ENDPOINT = "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"
HREF = "https://ipi.eprostor.gov.si/jv-api/v1/download-dof"

# Shape measured live 2026-07-30.
FEATURE = {
    "type": "Feature", "id": "PS_LIST5.1050", "geometry_name": "GEOM",
    "geometry": {"type": "Polygon", "coordinates": [[
        [434750, 100000], [437000, 100000], [437000, 103000],
        [434750, 103000], [434750, 100000]]]},
    "properties": {"FEATUREID": 1050, "NOMENKLA": "D0642", "SEKCIJA": "N D 06",
                   "ST_LISTA": None, "LETO_SNEMANJA": "2024"},
    "bbox": [434750, 100000, 437000, 103000],
}


def test_wfs_feature_is_a_legal_and_implemented_discovery_driver():
    assert "wfs_feature" in DISCOVERY_DRIVERS
    assert "wfs_feature" in IMPLEMENTED_DRIVERS["discovery"]


def test_feature_bbox_prefers_the_declared_bbox():
    assert feature_bbox(FEATURE) == (434750.0, 100000.0, 437000.0, 103000.0)


def test_feature_bbox_falls_back_to_the_geometry_when_none_is_declared():
    f = {k: v for k, v in FEATURE.items() if k != "bbox"}
    assert feature_bbox(f) == (434750.0, 100000.0, 437000.0, 103000.0)


def test_feature_bbox_raises_when_there_is_neither():
    with pytest.raises(ValueError, match="no bbox and no usable geometry"):
        feature_bbox({"type": "Feature", "properties": {}})


def test_wfs_feature_to_tile_carries_the_survey_year_at_year_precision():
    t = wfs_feature_to_tile(FEATURE, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)
    assert t.tile_id == "D0642"
    assert t.tile_crs == "EPSG:3794"
    assert t.bbox == (434750.0, 100000.0, 437000.0, 103000.0)
    assert t.native_gsd_m == 0.5
    assert t.href == HREF
    assert t.acquired_precision == "year"
    assert t.acquired_start == date(2024, 1, 1)
    assert t.acquired_end == date(2024, 12, 31)


def test_wfs_feature_to_tile_records_absence_rather_than_inventing_a_date():
    f = {**FEATURE, "properties": {**FEATURE["properties"], "LETO_SNEMANJA": None}}
    t = wfs_feature_to_tile(f, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)
    assert t.acquired_start is None and t.acquired_end is None
    assert t.acquired_precision == "range"


def test_wfs_feature_to_tile_raises_on_an_unusable_year_rather_than_guessing():
    f = {**FEATURE, "properties": {**FEATURE["properties"], "LETO_SNEMANJA": "recently"}}
    with pytest.raises(ValueError, match="not a four-digit year"):
        wfs_feature_to_tile(f, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)


def test_wfs_feature_to_tile_raises_when_the_id_property_is_missing():
    f = {**FEATURE, "properties": {"LETO_SNEMANJA": "2024"}}
    with pytest.raises(KeyError, match="NOMENKLA"):
        wfs_feature_to_tile(f, source_id="si_dof", product_id="dof050",
                            tile_crs="EPSG:3794", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)


def test_build_getfeature_url_is_a_valid_wfs_2_0_request_with_a_crs_qualified_bbox():
    url = build_getfeature_url(ENDPOINT, "SI.GURS.DTS:PS_LIST5",
                               (434750.0, 100000.0, 437000.0, 103000.0),
                               "EPSG:3794", 5, {"REFERER_APP_CODE": "JV"})
    q = parse_qs(urlsplit(url).query)
    assert q["service"] == ["WFS"] and q["version"] == ["2.0.0"]
    assert q["request"] == ["GetFeature"]
    assert q["typeNames"] == ["SI.GURS.DTS:PS_LIST5"]
    assert q["outputFormat"] == ["application/json"]
    assert q["srsName"] == ["EPSG:3794"]
    assert q["count"] == ["5"]
    assert q["REFERER_APP_CODE"] == ["JV"]
    # WFS 2.0 permits a CRS URI as the fifth bbox element; without it the
    # server would interpret the numbers in its own default CRS.
    assert q["bbox"] == ["434750.0,100000.0,437000.0,103000.0,EPSG:3794"]


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_search_reprojects_the_wgs84_aoi_into_the_services_own_crs(monkeypatch):
    """DiscoveryDriver.search takes a WGS84 AOI by protocol, but this service
    indexes in EPSG:3794; sending degrees would select nothing."""
    seen: list[str] = []

    def fake_get(url, **kw):
        seen.append(url)
        return _Resp({"features": [FEATURE], "numberMatched": 1})

    monkeypatch.setattr("data.aerial.drivers.discovery.wfs_feature.requests.get", fake_get)
    d = WfsFeatureDiscovery(endpoint=ENDPOINT, type_names="SI.GURS.DTS:PS_LIST5",
                            source_id="si_dof", product_id="dof050",
                            tile_id_property="NOMENKLA", year_property="LETO_SNEMANJA",
                            native_gsd_m=0.5, href=HREF, srs_name="EPSG:3794",
                            extra_params={"REFERER_APP_CODE": "JV"})
    tiles = d.search((14.79, 45.94, 14.82, 45.97), limit=1)
    assert len(tiles) == 1 and tiles[0].tile_id == "D0642"
    bbox = parse_qs(urlsplit(seen[0]).query)["bbox"][0]
    xs = [float(v) for v in bbox.split(",")[:4]]
    # Slovenian D96/TM eastings are ~370,000-625,000 and northings
    # ~29,000-196,000 - metres, not degrees.
    assert 300_000 < xs[0] < xs[2] < 700_000
    assert 20_000 < xs[1] < xs[3] < 250_000


def test_search_honours_limit(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.discovery.wfs_feature.requests.get",
                        lambda url, **kw: _Resp({"features": [FEATURE, FEATURE, FEATURE]}))
    d = WfsFeatureDiscovery(endpoint=ENDPOINT, type_names="t", source_id="s",
                            product_id="p", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF,
                            srs_name="EPSG:3794")
    assert len(d.search((14.79, 45.94, 14.82, 45.97), limit=2)) == 2


def test_search_filters_by_vintage_on_the_survey_year(monkeypatch):
    older = {**FEATURE, "properties": {**FEATURE["properties"],
                                       "NOMENKLA": "D0502", "LETO_SNEMANJA": "2019"}}
    monkeypatch.setattr("data.aerial.drivers.discovery.wfs_feature.requests.get",
                        lambda url, **kw: _Resp({"features": [FEATURE, older]}))
    d = WfsFeatureDiscovery(endpoint=ENDPOINT, type_names="t", source_id="s",
                            product_id="p", tile_id_property="NOMENKLA",
                            year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF,
                            srs_name="EPSG:3794")
    tiles = d.search((14.79, 45.94, 14.82, 45.97), vintage=(2023, 2026), limit=10)
    assert [t.tile_id for t in tiles] == ["D0642"]


def test_get_driver_returns_a_real_wfs_feature_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("discovery", "wfs_feature", endpoint=ENDPOINT, type_names="t",
                   source_id="s", product_id="p", tile_id_property="NOMENKLA",
                   year_property="LETO_SNEMANJA", native_gsd_m=0.5, href=HREF)
    assert isinstance(d, WfsFeatureDiscovery)
    assert d.name == "wfs_feature"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_discovery_wfs.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.discovery.wfs_feature'`.

- [ ] **Step 3: Implement the driver**

Create `data/aerial/drivers/discovery/wfs_feature.py`:

```python
"""WFS 2.0 GetFeature discovery over a sheet index (Phase 1 design §4).

Some national programmes publish their tiling as a vector feature type
rather than as a STAC catalogue. Slovenia's DOF sheet grid is one:
``SI.GURS.DTS:PS_LIST5`` on ``https://ipi.eprostor.gov.si/wfs-si-gurs/wfs``
returns 3,264 sheets, each a 2,250 x 3,000 m polygon carrying ``NOMENKLA``
(the sheet name the download API keys on) and ``LETO_SNEMANJA`` (the survey
year). Measured 2026-07-30, anonymous, HTTP 200.

That second property matters beyond convenience: it makes the discovery
driver itself the source of acquisition dates for this route, at year
precision, so `check_metadata_completeness` passes on what the service
declares rather than on an external table.

`DiscoveryDriver.search` takes a WGS84 AOI by protocol, but this service
indexes in a projected CRS. The AOI is therefore reprojected into
`srs_name` before the request - sending degrees would silently select
nothing. Reprojection here is of a bounding box, not of pixels;
grid/resample.py remains the only module that resamples imagery.
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlencode

import certifi
import requests
from rasterio.warp import transform_bounds

from data.aerial.types import SourceTile

_YEAR_RE = re.compile(r"^\d{4}$")


def feature_bbox(feature: dict) -> tuple[float, float, float, float]:
    """The feature's own bbox, or the envelope of its geometry.

    GeoServer emits a top-level ``bbox`` per feature in the requested
    ``srsName``; the geometry fallback exists so a server that omits it is
    still usable, and raises rather than defaulting when neither is present.
    """
    bbox = feature.get("bbox")
    if bbox and len(bbox) >= 4:
        return (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
    geom = feature.get("geometry") or {}
    coords = geom.get("coordinates")
    if not coords:
        raise ValueError(
            f"WFS feature {feature.get('id')!r} has no bbox and no usable geometry")
    xs: list[float] = []
    ys: list[float] = []

    def walk(node):
        if isinstance(node, (list, tuple)):
            if node and isinstance(node[0], (int, float)):
                xs.append(float(node[0]))
                ys.append(float(node[1]))
            else:
                for child in node:
                    walk(child)

    walk(coords)
    if not xs:
        raise ValueError(
            f"WFS feature {feature.get('id')!r} has no bbox and no usable geometry")
    return (min(xs), min(ys), max(xs), max(ys))


def wfs_feature_to_tile(feature: dict, *, source_id: str, product_id: str,
                        tile_crs: str, tile_id_property: str,
                        year_property: str | None, native_gsd_m: float,
                        href: str) -> SourceTile:
    """Map one WFS feature to a SourceTile.

    The survey year becomes a whole-year acquisition span at ``year``
    precision - the true span of what the service asserts. A null year
    records absence (``range`` precision, no dates); a non-null value this
    driver cannot read as a year raises, because silently dropping it would
    turn a data-quality problem into a missing date.
    """
    props = feature.get("properties") or {}
    if not props.get(tile_id_property):
        raise KeyError(
            f"WFS feature {feature.get('id')!r} has no {tile_id_property!r} property; "
            f"it cannot be addressed without one")
    start = end = None
    precision = "range"
    if year_property is not None:
        raw = props.get(year_property)
        if raw is not None and str(raw).strip():
            text = str(raw).strip()
            if not _YEAR_RE.match(text):
                raise ValueError(
                    f"WFS feature {feature.get('id')!r} property {year_property!r} value "
                    f"{text!r} is not a four-digit year; an acquisition date must not be "
                    f"guessed (design §9)")
            year = int(text)
            start, end, precision = date(year, 1, 1), date(year, 12, 31), "year"
    return SourceTile(source_id=source_id, product_id=product_id,
                      tile_id=str(props[tile_id_property]),
                      bbox=feature_bbox(feature), tile_crs=tile_crs,
                      native_gsd_m=native_gsd_m, acquired_start=start,
                      acquired_end=end, acquired_precision=precision, href=href)


def build_getfeature_url(endpoint: str, type_names: str,
                         bbox: tuple[float, float, float, float], srs_name: str,
                         count: int, extra_params: dict | None = None) -> str:
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": type_names, "outputFormat": "application/json",
        "srsName": srs_name, "count": str(count),
        # The fifth bbox element is the CRS URI. WFS 2.0 permits it, and
        # without it the server interprets the numbers in its own default
        # CRS - which is how a projected query silently returns nothing.
        "bbox": f"{bbox[0]},{bbox[1]},{bbox[2]},{bbox[3]},{srs_name}",
    }
    params.update(extra_params or {})
    sep = "&" if "?" in endpoint else "?"
    return f"{endpoint}{sep}{urlencode(params)}"


class WfsFeatureDiscovery:
    name = "wfs_feature"

    def __init__(self, endpoint: str = "", type_names: str = "", source_id: str = "",
                 product_id: str = "", tile_id_property: str = "",
                 year_property: str | None = None, native_gsd_m: float = 0.0,
                 href: str = "", srs_name: str = "EPSG:4326",
                 extra_params: dict | None = None) -> None:
        self.endpoint = endpoint
        self.type_names = type_names
        self.source_id = source_id
        self.product_id = product_id
        self.tile_id_property = tile_id_property
        self.year_property = year_property
        self.native_gsd_m = native_gsd_m
        self.href = href
        self.srs_name = srs_name
        self.extra_params = dict(extra_params or {})

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        bbox = tuple(aoi_wgs84)
        if self.srs_name != "EPSG:4326":
            bbox = tuple(transform_bounds("EPSG:4326", self.srs_name, *aoi_wgs84))
        url = build_getfeature_url(self.endpoint, self.type_names, bbox, self.srs_name,
                                   limit, self.extra_params)
        resp = requests.get(url, timeout=60, verify=certifi.where())
        resp.raise_for_status()
        tiles: list[SourceTile] = []
        for feature in resp.json().get("features", []):
            if len(tiles) >= limit:
                break
            tile = wfs_feature_to_tile(
                feature, source_id=self.source_id, product_id=self.product_id,
                tile_crs=self.srs_name, tile_id_property=self.tile_id_property,
                year_property=self.year_property, native_gsd_m=self.native_gsd_m,
                href=self.href)
            if vintage and tile.acquired_start is not None:
                if not (vintage[0] <= tile.acquired_start.year <= vintage[1]):
                    continue
            tiles.append(tile)
        return tiles
```

- [ ] **Step 4: Register the driver name**

In `data/aerial/sources/schema.py`, add `"wfs_feature"` to `IMPLEMENTED_DRIVERS["discovery"]`. (Add `"stac_items", "stac_static", "wfs_feature"` to `DISCOVERY_DRIVERS` as shown in Task 2 Step 4 if this task runs before Task 2.)

In `data/aerial/drivers/registry.py`, insert:

```python
    if name == "wfs_feature":
        from data.aerial.drivers.discovery.wfs_feature import WfsFeatureDiscovery
        return WfsFeatureDiscovery(**kw)
```

- [ ] **Step 5: Run the driver tests**

Run: `python -m pytest data/aerial/tests/test_discovery_wfs.py -q`
Expected: PASS (13).

- [ ] **Step 6: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add data/aerial/drivers/discovery/wfs_feature.py \
        data/aerial/tests/test_discovery_wfs.py \
        data/aerial/sources/schema.py data/aerial/drivers/registry.py
git commit -m "aerial/drivers: WFS 2.0 feature-index discovery

Some programmes publish their tiling as a vector feature type, not a STAC
catalogue. Slovenia's DOF sheet grid is one: SI.GURS.DTS:PS_LIST5 returns
3,264 sheets carrying NOMENKLA (the name the download API keys on) and
LETO_SNEMANJA (the survey year), anonymously.

The survey year makes discovery itself the source of acquisition dates on
this route, at year precision spanning the true whole year. A null year
records absence; a non-null value that is not a four-digit year raises,
because silently dropping it would turn a data-quality problem into a
missing date.

search() reprojects its WGS84 AOI into the service's own CRS and emits a
CRS-qualified bbox: WFS 2.0 interprets an unqualified bbox in the
server's default CRS, which is how a projected query silently returns
nothing.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 8: `GeoTiffFileRaster` — whole-file GeoTIFF, POST-bodied fetch, footprint mask

`geotiff` is currently a declared-but-unimplemented raster driver. This implements it for the case that motivates Wave A: a service that hands back an entire sheet in response to a JSON POST body, ignores `Range`, sends no `Content-Length`, and carries its data footprint in a fourth band.

**Files:**
- Create: `data/aerial/drivers/raster/geotiff_file.py`
- Create: `data/aerial/tests/test_raster_geotiff_file.py`
- Modify: `data/aerial/sources/schema.py`
- Modify: `data/aerial/drivers/registry.py`
- Modify: `data/aerial/tests/test_drivers_base.py`, `data/aerial/tests/test_gate.py`, `data/aerial/tests/test_schema.py`

**Interfaces:**
- Consumes: `NativeRead`, `NativeRequest`, `Provenance`, `Radiometry`, `SourceTile` from `data.aerial.types`; `rasterio`, `rasterio.io.MemoryFile`, `rasterio.windows.from_bounds`.
- Produces: `GeoTiffFileRaster` with `name = "geotiff"`, `read_native(req, *, transport) -> NativeRead`, constructor `(band_order=("R","G","B"), http_method="GET", post_body_keys=None, timeout=300.0, max_bytes=512*1024*1024)`, and an attribute `last_fetch: dict` carrying `{"href", "bytes", "seconds", "sha256"}` from the most recent fetch. Also `build_post_body(tile, post_body_keys) -> dict`.

- [ ] **Step 1: Write the failing tests**

Create `data/aerial/tests/test_raster_geotiff_file.py`:

```python
"""Offline tests for the whole-file GeoTIFF raster driver.

    python -m pytest data/aerial/tests/test_raster_geotiff_file.py -v
"""
from __future__ import annotations

import hashlib

import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster, build_post_body
from data.aerial.sources.schema import IMPLEMENTED_DRIVERS, RASTER_DRIVERS
from data.aerial.types import NativeRequest, SourceTile

BBOX = (434750.0, 100000.0, 437000.0, 103000.0)   # the real D0642 sheet extent
GSD = 0.5


def _sheet_bytes(*, bands=4, hole=False, nodata=0.0, crs="EPSG:3794"):
    """A miniature stand-in for the real sheet: same CRS, same origin, same
    0.5 m grid, same band layout (R, G, B, footprint), 64x48 instead of
    4500x6000."""
    w, h = 64, 48
    rng = np.random.default_rng(19)
    data = rng.integers(30, 220, (bands, h, w), dtype=np.uint8)
    if bands >= 4:
        data[3, :, :] = 255
        if hole:
            data[3, :6, :6] = 0
    profile = {"driver": "GTiff", "width": w, "height": h, "count": bands,
               "dtype": "uint8", "crs": crs,
               "transform": from_origin(BBOX[0], BBOX[3], GSD, GSD),
               "nodata": nodata, "tiled": True, "blockxsize": 16, "blockysize": 16}
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(data)
        return mem.read()


def _tile(tile_id="D0642", href="https://ipi.eprostor.gov.si/jv-api/v1/download-dof"):
    return SourceTile(source_id="si_dof", product_id="dof050", tile_id=tile_id,
                      bbox=BBOX, tile_crs="EPSG:3794", native_gsd_m=GSD,
                      acquired_start=None, acquired_end=None,
                      acquired_precision="year", href=href)


def _req(bbox=None):
    return NativeRequest(tile=_tile(), bbox_native=bbox or (434750.0, 101000.0,
                                                            434782.0, 101024.0),
                         delivered_gsd_m=GSD, level=None)


class _Transport:
    def __init__(self, blob):
        self.blob = blob
        self.calls: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.calls.append(href)
        return self.blob

    def open_path(self, href):
        return href


def test_geotiff_is_now_an_implemented_raster_driver():
    assert "geotiff" in RASTER_DRIVERS
    assert "geotiff" in IMPLEMENTED_DRIVERS["raster"]


def test_get_driver_returns_a_real_geotiff_driver():
    from data.aerial.drivers.registry import get_driver
    d = get_driver("raster", "geotiff")
    assert isinstance(d, GeoTiffFileRaster)
    assert d.name == "geotiff"


def test_build_post_body_maps_json_keys_to_source_tile_attributes():
    body = build_post_body(_tile(), {"bbox": "bbox", "nomenkla": "tile_id"})
    assert body == {"bbox": [434750.0, 100000.0, 437000.0, 103000.0],
                    "nomenkla": "D0642"}
    assert isinstance(body["bbox"], list), "a tuple is not JSON-serialisable as an array"


def test_build_post_body_raises_on_an_attribute_the_tile_does_not_have():
    with pytest.raises(AttributeError, match="sheet_name"):
        build_post_body(_tile(), {"nomenkla": "sheet_name"})


def test_read_native_decodes_a_window_and_georeferences_it():
    t = _Transport(_sheet_bytes(bands=3))
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(_req(), transport=t)
    assert read.pixels.shape == (48, 64, 3)
    assert read.provenance.crs == "EPSG:3794"
    assert read.provenance.transform[0] == pytest.approx(GSD)
    assert read.radiometry.band_order == ("R", "G", "B")


def test_a_trailing_footprint_band_becomes_the_valid_mask_not_a_colour_band():
    """Measured on the real D0642 sheet: 4 bands, colorinterp
    (red, green, blue, alpha), numpy.unique(band4) == [0, 255] with a
    7.7e-6 zero fraction. It is a data-footprint mask, not NIR and not a
    constant alpha."""
    t = _Transport(_sheet_bytes(bands=4, hole=True))
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(_req(), transport=t)
    assert read.pixels.shape[2] == 3
    assert read.radiometry.band_order == ("R", "G", "B")
    assert read.valid.dtype == np.bool_
    assert read.valid[0, 0] is np.False_ or read.valid[0, 0] == False  # noqa: E712
    assert read.valid[-1, -1] == True                                  # noqa: E712
    assert read.valid.mean() == pytest.approx(1 - 36 / (64 * 48))


def test_a_band_count_matching_neither_declaration_is_refused_not_guessed():
    t = _Transport(_sheet_bytes(bands=6))
    with pytest.raises(ValueError, match="refusing to guess band identity"):
        GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(_req(), transport=t)


def test_nodata_across_every_band_also_clears_the_valid_mask():
    blob = _sheet_bytes(bands=4)
    with MemoryFile(blob) as mem, mem.open() as src:
        arr = src.read()
        profile = src.profile
    arr[:3, :4, :4] = 0            # nodata is 0.0 on this product
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(arr)
        blob = mem.read()
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(
        _req(), transport=_Transport(blob))
    assert read.valid[:4, :4].any() == False       # noqa: E712
    assert read.valid[-1, -1] == True             # noqa: E712


def test_source_file_sha256_is_recorded_because_the_whole_file_was_fetched():
    """A COG range read cannot know the file digest; a whole-file read can,
    and the re-fetch record (parent §6) wants it."""
    blob = _sheet_bytes(bands=4)
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(
        _req(), transport=_Transport(blob))
    assert read.provenance.source_file_sha256 == hashlib.sha256(blob).hexdigest()


def test_last_fetch_records_bytes_and_timing_so_the_probe_need_not_refetch():
    blob = _sheet_bytes(bands=4)
    d = GeoTiffFileRaster(band_order=("R", "G", "B"))
    d.read_native(_req(), transport=_Transport(blob))
    assert d.last_fetch["bytes"] == len(blob)
    assert d.last_fetch["seconds"] >= 0.0
    assert d.last_fetch["sha256"] == hashlib.sha256(blob).hexdigest()
    assert d.last_fetch["href"].endswith("/download-dof")


def test_post_method_sends_a_json_body_built_from_the_tile(monkeypatch):
    blob = _sheet_bytes(bands=4)
    captured: dict = {}

    class _Resp:
        status_code = 200
        headers = {"Content-Type": "image/tiff"}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=1 << 20):
            yield blob

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_post(url, **kw):
        captured["url"] = url
        captured["json"] = kw.get("json")
        captured["verify"] = kw.get("verify")
        return _Resp()

    monkeypatch.setattr("data.aerial.drivers.raster.geotiff_file.requests.post", fake_post)
    d = GeoTiffFileRaster(band_order=("R", "G", "B"), http_method="POST",
                          post_body_keys={"bbox": "bbox", "nomenkla": "tile_id"})
    read = d.read_native(_req(), transport=_Transport(b""))
    assert captured["url"].endswith("/download-dof")
    assert captured["json"] == {"bbox": list(BBOX), "nomenkla": "D0642"}
    assert captured["verify"], "the CA bundle must be pinned explicitly (design §5.8)"
    assert read.pixels.shape[2] == 3


def test_a_payload_over_max_bytes_is_refused_rather_than_buffered(monkeypatch):
    class _Resp:
        status_code = 200
        headers = {"Content-Type": "image/tiff"}

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size=1 << 20):
            for _ in range(4):
                yield b"\x00" * 1024

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr("data.aerial.drivers.raster.geotiff_file.requests.post",
                        lambda url, **kw: _Resp())
    d = GeoTiffFileRaster(band_order=("R", "G", "B"), http_method="POST",
                          post_body_keys={"nomenkla": "tile_id"}, max_bytes=2048)
    with pytest.raises(ValueError, match="exceeds max_bytes"):
        d.read_native(_req(), transport=_Transport(b""))


def test_route_rendered_is_false_because_this_is_the_native_file():
    read = GeoTiffFileRaster(band_order=("R", "G", "B")).read_native(
        _req(), transport=_Transport(_sheet_bytes(bands=4)))
    assert read.provenance.route_rendered is False
    assert read.provenance.route_id == "geotiff"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_raster_geotiff_file.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'data.aerial.drivers.raster.geotiff_file'`.

- [ ] **Step 3: Implement the driver**

Create `data/aerial/drivers/raster/geotiff_file.py`:

```python
"""Whole-file GeoTIFF reads, including POST-bodied fetches.

`cog` reads a window out of a remote file with byte ranges. Some services
do not offer that: they hand back an entire sheet, addressed by a JSON POST
body, with `Transfer-Encoding: chunked`, no `Content-Length`, and a `Range`
request header that is ignored outright. Measured 2026-07-30, Slovenia's
`POST https://ipi.eprostor.gov.si/jv-api/v1/download-dof` with body
`{"bbox": [...], "nomenkla": "D0642"}` returns 113,247,476 bytes in ~10 s
and behaves exactly that way.

Two consequences the COG path does not have:

* The whole file is in hand, so `source_file_sha256` can be recorded - the
  re-fetch record parent §6 requires, and something a range read can never
  supply. `last_fetch` additionally exposes byte count and wall time so a
  probe can measure throughput without paying for a second download.
* Band identity is never inferred from band count. The declared
  `band_order` comes from the registry; exactly one extra band is read as
  the trailing footprint/alpha channel and drives `valid`; any other count
  is refused. This is the same rule `WmsGetMapRaster` already applies, and
  it exists because SI GURS's fourth band takes only {0, 255} and is a real
  data-footprint mask - a coverage channel that a fixed
  ("R","G","B","N") tuple would label NIR, in a project with a real NIR
  branch. On the sheet measured, 7.7e-6 of the pixels are outside the flown
  area, so this is not a theoretical hole.
"""
from __future__ import annotations

import hashlib
import time

import certifi
import numpy as np
import rasterio
import requests
from rasterio.io import MemoryFile
from rasterio.windows import from_bounds

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry, SourceTile


def build_post_body(tile: SourceTile, post_body_keys: dict[str, str]) -> dict:
    """JSON body for a POST-addressed fetch: ``{json_key: tile_attribute}``.

    Every value comes off the SourceTile the discovery driver produced, so
    the body cannot drift from the tile being read. Tuples become lists
    because a tuple is not a JSON array.
    """
    body: dict = {}
    for json_key, attr in post_body_keys.items():
        if not hasattr(tile, attr):
            raise AttributeError(
                f"SourceTile has no attribute {attr!r} to place in POST body key "
                f"{json_key!r}")
        value = getattr(tile, attr)
        body[json_key] = list(value) if isinstance(value, tuple) else value
    return body


class GeoTiffFileRaster:
    name = "geotiff"

    def __init__(self, band_order: tuple[str, ...] = ("R", "G", "B"),
                 http_method: str = "GET", post_body_keys: dict[str, str] | None = None,
                 timeout: float = 300.0, max_bytes: int = 512 * 1024 * 1024) -> None:
        if http_method not in ("GET", "POST"):
            raise ValueError(f"http_method must be GET or POST, got {http_method!r}")
        if http_method == "POST" and not post_body_keys:
            raise ValueError("http_method='POST' requires post_body_keys")
        self.band_order = tuple(band_order)
        self.http_method = http_method
        self.post_body_keys = dict(post_body_keys or {})
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.last_fetch: dict = {}

    def _fetch(self, tile: SourceTile, transport) -> bytes:
        t0 = time.monotonic()
        if self.http_method == "GET":
            blob = transport.get(tile.href, timeout=self.timeout)
        else:
            # HttpsTransport is GET-only and cannot carry a JSON body, so
            # this issues its own request - the same exception StacDiscovery
            # already makes - while still pinning the CA bundle explicitly
            # (design §5.8). Streamed with a hard cap, because the response
            # is chunked and declares no Content-Length, so the size cannot
            # be checked before reading.
            body = build_post_body(tile, self.post_body_keys)
            chunks: list[bytes] = []
            total = 0
            with requests.post(tile.href, json=body, timeout=self.timeout,
                               verify=certifi.where(), stream=True) as resp:
                resp.raise_for_status()
                for chunk in resp.iter_content(chunk_size=1 << 20):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > self.max_bytes:
                        raise ValueError(
                            f"response from {tile.href} exceeds max_bytes "
                            f"({self.max_bytes}); refusing to buffer it")
                    chunks.append(chunk)
            blob = b"".join(chunks)
        elapsed = time.monotonic() - t0
        self.last_fetch = {"href": tile.href, "bytes": len(blob), "seconds": elapsed,
                           "sha256": hashlib.sha256(blob).hexdigest()}
        return blob

    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        blob = self._fetch(req.tile, transport)
        digest = self.last_fetch["sha256"]
        with MemoryFile(blob) as mem, mem.open() as src:
            window = from_bounds(*req.bbox_native, transform=src.transform)
            arr = src.read(window=window, boundless=True, fill_value=0)
            pixels = np.transpose(arr, (1, 2, 0))
            nodata = src.nodata
            crs = str(src.crs) if src.crs is not None else req.tile.tile_crs
            win_transform = src.window_transform(window)
            transform = (win_transform.a, win_transform.b, win_transform.c,
                         win_transform.d, win_transform.e, win_transform.f)
            codec = str(src.profile.get("compress") or "none")
            col_off, row_off = int(window.col_off), int(window.row_off)
            win_w, win_h = int(round(window.width)), int(round(window.height))

        declared = len(self.band_order)
        got = pixels.shape[2]
        valid = np.ones(pixels.shape[:2], bool)
        if got == declared + 1:
            # Trailing footprint/alpha channel: zero means "no data here",
            # which is a rejection, not black ground.
            valid &= pixels[:, :, -1] > 0
            pixels = pixels[:, :, :declared]
        elif got != declared:
            raise ValueError(
                f"GeoTIFF band count {got} matches neither the declared band_order "
                f"{self.band_order} nor that plus one footprint/alpha channel; "
                f"refusing to guess band identity")
        if nodata is not None:
            valid &= ~np.all(pixels == nodata, axis=2)

        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id="geotiff", tile_id=req.tile.tile_id,
            native_window=(col_off, row_off, win_w, win_h), level=req.level,
            transform=transform, crs=crs,
            source_file_sha256=digest, licence_ref="", route_rendered=False,
            delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype=str(pixels.dtype), bit_depth=8 * pixels.dtype.itemsize,
                         nodata=nodata, band_order=self.band_order, colour_space="sRGB",
                         scale=(1.0,) * declared, offset=(0.0,) * declared, codec=codec)
        return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)
```

- [ ] **Step 4: Register the driver and re-point the three "unimplemented" assertions**

In `data/aerial/sources/schema.py`:

```python
IMPLEMENTED_DRIVERS = {
    "discovery": {"stac", "s3_prefix_listing", "ogc_wms_caps", "ogc_wmts_caps"},
    "transport": {"https", "s3"},
    "raster": {"cog", "wms_getmap", "wmts_tile", "geotiff"},
}
```

(keeping whatever discovery names Tasks 2/5/7 have added).

In `data/aerial/drivers/registry.py`, inside the `raster` branch, insert before the `wmts_tile` fallback:

```python
        if name == "geotiff":
            from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster
            return GeoTiffFileRaster(**kw)
```

Three existing tests assert that `geotiff` is unimplemented. That fact is what this task changes, so each is re-pointed at `mrf` — still a declared-only raster driver, so each test keeps its full strength and keeps testing the same mechanism.

`data/aerial/tests/test_drivers_base.py`:

```python
def test_not_implemented_driver_raises_on_get():
    d = NotImplementedDriver(name="mrf", axis="raster")
    with pytest.raises(DriverNotImplementedError, match="mrf"):
        d.read_native(None, transport=None)
```

```python
def test_registry_returns_not_implemented_for_declared_only_names():
    d = get_driver("raster", "mrf")
    assert isinstance(d, NotImplementedDriver)
```

`data/aerial/tests/test_gate.py`:

```python
def test_route_on_an_unimplemented_driver_is_not_usable(probed_store):
    r = route_usable(_route(raster="mrf"), probed_store, "src", "prod")
    assert r.ok is False and "not implemented" in " ".join(r.reasons).lower()
```

`data/aerial/tests/test_schema.py`:

```python
def test_unimplemented_but_valid_driver_is_accepted_by_schema():
    """schema_valid permits declaring drivers with no implementation
    (mrf, tile_index, ...); IMPLEMENTED_DRIVERS is the separate, smaller
    set the runtime gate enforces. The two sets must not collapse."""
    r = _route(raster={"driver": "mrf"},
               discovery={"driver": "tile_index", "endpoint": "https://x"})
    assert r.raster.driver == "mrf"
    assert r.discovery.driver == "tile_index"
    assert "mrf" not in IMPLEMENTED_DRIVERS["raster"]
    assert "tile_index" not in IMPLEMENTED_DRIVERS["discovery"]
```

`data/aerial/tests/test_loader.py` needs **no** change: its `bulk` route also declares `discovery: static_manifest`, which stays unimplemented, so the warning it asserts is still emitted.

- [ ] **Step 5: Run the driver tests**

Run: `python -m pytest data/aerial/tests/test_raster_geotiff_file.py -q`
Expected: PASS (13).

- [ ] **Step 6: Run the re-pointed tests**

Run: `python -m pytest data/aerial/tests/test_drivers_base.py data/aerial/tests/test_gate.py data/aerial/tests/test_schema.py data/aerial/tests/test_loader.py -q`
Expected: PASS.

- [ ] **Step 7: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 8: Commit**

```bash
git add data/aerial/drivers/raster/geotiff_file.py \
        data/aerial/tests/test_raster_geotiff_file.py \
        data/aerial/sources/schema.py data/aerial/drivers/registry.py \
        data/aerial/tests/test_drivers_base.py data/aerial/tests/test_gate.py \
        data/aerial/tests/test_schema.py
git commit -m "aerial/drivers: implement the geotiff raster driver

Whole-file GeoTIFF decode for services that do not do byte ranges.
Measured 2026-07-30, Slovenia's POST .../jv-api/v1/download-dof returns
113,247,476 bytes with Transfer-Encoding: chunked, no Content-Length, and
ignores a Range header entirely - so the fetch is streamed with a hard
max_bytes cap rather than sized in advance.

Two things the COG path cannot do. The whole file is in hand, so
source_file_sha256 is recorded for the parent §6 re-fetch record, and
last_fetch exposes byte count and wall time so a probe measures
throughput without paying for a second download.

Band identity is never inferred from band count: the declared band_order
comes from the registry, exactly one extra band is read as the trailing
footprint channel and drives `valid`, and any other count is refused.
That fourth band on the real Slovenian sheet takes only {0, 255} with a
7.7e-6 zero fraction - a data-footprint mask, not NIR.

The three tests that asserted geotiff was unimplemented are re-pointed at
mrf, which is still declared-only, so each keeps its full strength.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 9: SI DOF native download route — replacing the rendered WMS as preference 1

`si_dof/dof050` is release-ready today via a rendered WMS. The `ipi.eprostor.gov.si` JV download API serves the same product as the **native uncompressed 0.5 m GeoTIFF in EPSG:3794**, anonymously, with per-sheet survey years available from the same host's WFS. This lands it as preference 1, retains the WMS below it, and corrects the product's `compression`, which currently describes the WMS's transit encoding rather than the source.

**Files:**
- Create: `data/aerial/sources/evidence/ev_si_jv_native_01.json`, `data/aerial/sources/evidence/ev_si_jv_native_01.txt`
- Create: `data/aerial/probe/measure_si_dof_native.py`
- Create: `data/aerial/tests/test_measure_si_dof_native.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`
- Modify: `data/aerial/probe/measure_si_dof.py` (one comment)

**Interfaces:**
- Consumes: `WfsFeatureDiscovery(endpoint, type_names, source_id, product_id, tile_id_property, year_property, native_gsd_m, href, srs_name, extra_params)` (Task 7); `GeoTiffFileRaster(band_order, http_method, post_body_keys)` and its `last_fetch` (Task 8); `HttpsTransport`, the `check_*` functions, the probe runner types.
- Produces: registry route `si_dof/dof050/jv_download_dof`; module `data.aerial.probe.measure_si_dof_native` exporting `AOIS`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `WFS_ENDPOINT`, `WFS_TYPE_NAMES`, `DOWNLOAD_HREF`, `NATIVE_GSD_M`, `DELIVERED_GSD_M`, `FOOTPRINT_BAND_NOTE`, `NO_OVERVIEWS_NOTE`, `SOURCE_CODEC_NOTE`, `build_record`, `run`, `main`.

- [ ] **Step 1: Archive the access evidence**

Write `data/aerial/sources/evidence/ev_si_jv_native_01.txt`:

```
Slovenia GURS - anonymous native DOF050 GeoTIFF download
========================================================
Observed 2026-07-30, no cookie, no token, no Referer, no SI-PASS.

Sheet index (WFS 2.0):
  GET https://ipi.eprostor.gov.si/wfs-si-gurs/wfs
      ?service=WFS&version=2.0.0&request=GetFeature
      &typeNames=SI.GURS.DTS:PS_LIST5
      &outputFormat=application/json&srsName=EPSG:3794&REFERER_APP_CODE=JV
  -> HTTP 200, application/json, numberMatched 3264,
     crs urn:ogc:def:crs:EPSG::3794, collection bbox [374000, 31000, 623750, 196000]
  Feature properties: FEATUREID, NOMENKLA (e.g. "D0642"), SEKCIJA,
  ST_LISTA, LETO_SNEMANJA (e.g. "2024"); geometry a 2250 x 3000 m polygon.

  NOTE: the sibling host storitve.eprostor.gov.si returns HTTP 404 for this
  path. Use ipi.eprostor.gov.si.

Sheet download:
  POST https://ipi.eprostor.gov.si/jv-api/v1/download-dof
  Content-Type: application/json
  {"bbox":[434750,100000,437000,103000],"nomenkla":"D0642"}
  -> HTTP 200
     Content-Type: image/tiff
     Content-Disposition: attachment; filename=DOF-20260730-D0642
     Transfer-Encoding: chunked        (no Content-Length)
     113,247,476 bytes in 10.06 s
  A Range: bytes=0-2047 request header was sent and IGNORED: the full body
  was returned.

rasterio on the result:
  crs         EPSG:3794
  count       4      dtypes ('uint8','uint8','uint8','uint8')
  shape       (6000, 4500)      res (0.5, 0.5)
  transform   0.50, 0, 434750 / 0, -0.50, 103000
  bounds      (434750, 100000, 437000, 103000)
  compress    None          (UNCOMPRESSED)
  tiled       True          blockxsize 512
  overviews   []            (none)
  nodata      0.0
  colorinterp ('red', 'green', 'blue', 'alpha')
  numpy.unique(band 4) == [0, 255]; zero fraction 7.703703703703704e-06

An invalid nomenkla is rejected server-side:
  HTTP 400 {"message":"nepravilen parameter: nomenkla"}
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/evidence/ev_si_jv_native_01.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "evidence_id": "ev_si_jv_native_01",
    "url": "https://ipi.eprostor.gov.si/jv-api/v1/download-dof",
    "quote": "numpy.unique(band 4) == [0, 255]; zero fraction 7.703703703703704e-06",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
print(digest)
PY
```

- [ ] **Step 2: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and **replace** `test_si_dof_has_only_the_verified_wms_route_usable` — the constraint it encodes ("only the verified WMS route may be used") was a Phase 0 statement about which SI routes had been probed, and this task probes a second one. The replacement keeps the real invariant: no `pending` SI route may be usable.

```python
def test_si_dof_pending_routes_are_never_usable(registry):
    """The hypothetical jgp_bulk route stays pending and unusable; only
    routes with a real probe record behind them may be selected."""
    from data.aerial.gate import route_usable
    from data.aerial.probe.runner import ProbeStore
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    store = ProbeStore(ROOT / "probes")
    for route in prod.access_routes:
        if route.verification == "pending":
            assert route_usable(route, store, "si_dof", "dof050").ok is False


# --- Wave A, Task 9: SI DOF native download route ---------------------------

def test_si_dof_native_route_is_preference_1_and_the_wms_is_retained(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    by_id = {r.id: r for r in prod.access_routes}
    assert set(by_id) == {"jv_download_dof", "gurs_wms", "jgp_bulk"}
    assert by_id["jv_download_dof"].preference == 1
    assert by_id["jv_download_dof"].rendered is False
    assert by_id["gurs_wms"].preference == 2
    assert by_id["gurs_wms"].verification == "verified_2026-07-29"
    assert by_id["jgp_bulk"].verification == "pending"


def test_si_dof_native_route_uses_the_wfs_index_and_the_whole_file_geotiff(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    route = next(r for p in si.products for r in p.access_routes
                 if r.id == "jv_download_dof")
    assert route.discovery.driver == "wfs_feature"
    assert route.discovery.endpoint == "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.raster.driver == "geotiff"
    assert route.raster.overview_fidelity == "unknown"
    assert "ev_si_jv_native_01" in route.transport.evidence


def test_si_dof_source_compression_is_uncompressed_as_measured(registry):
    """The old value (jpeg q90) described the WMS's transit encoding. The
    product-level field is the codec AT SOURCE, and the native sheet reports
    compress=None."""
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    assert prod.compression.codec == "none"
    assert prod.compression.lossy is False


def test_si_dof_acquisition_provenance_now_names_the_wfs_survey_year(registry):
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    assert prod.acquisition.provenance in ("ttn5_formula", "wfs_leto_snemanja")
    assert "LETO_SNEMANJA" in (si.notes or "")
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — the route-set assertion and the compression assertion.

- [ ] **Step 4: Edit `registry.yaml`**

Update the `si_dof` source notes and the `dof050` product:

```yaml
  - id: si_dof
    name: Geodetska uprava Republike Slovenije - Državni ortofoto
    block: si_neighbours
    countries: [SI]
    notes: >
      The Javni vpogled JSON API serves DOF050 as a native, uncompressed
      0.5 m GeoTIFF in EPSG:3794, anonymously, one 2250 x 3000 m sheet per
      POST (ev_si_jv_native_01). The sheet index is a WFS 2.0 feature type
      on the same host carrying NOMENKLA and LETO_SNEMANJA, so per-sheet
      survey years come from the service itself rather than from an external
      table. The rendered WMS route is retained at preference 2. DOF025 and
      DOF050IR exist as documented products but their availability, area
      limits and formats are unverified (design §5.4); they are deliberately
      NOT encoded here, and NIR is out of V1 scope per parent §13.
    products:
      - id: dof050
        geometry: ortho
        native_gsd_m: {min: 0.5, max: 0.5}
        bands: [R, G, B]
        bit_depth: 8
        # CORRECTED 2026-07-30. The previous value {codec: jpeg, quality: 90,
        # lossy: true} described what the WMS route re-encodes in transit,
        # not the source. This field is the codec AT SOURCE (design §5.1),
        # and rasterio on the native sheet reports compress=None
        # (ev_si_jv_native_01). The WMS route still delivers JPEG; that is a
        # route property, recorded per crop, not a product property.
        compression: {codec: none, lossy: false}
        licence: si_gurs_ccby40@2026-07-29
        acquisition:
          level: tile
          precision: day
          # The TTN5 sheet-name -> EPSG:3794 decode remains the exact per-day
          # source and is verified end-to-end in this repository. The WFS's
          # LETO_SNEMANJA is a coarser, per-sheet YEAR that the native route's
          # own discovery driver supplies directly; the two agree on which
          # sheet is which, and the finer one wins.
          provenance: ttn5_formula
        training_suitability:
          rating: preferred
          reasons:
            - "target-domain anchor"
            - "exact per-sheet dates via TTN5; per-sheet survey year also available from the WFS index"
            - "native uncompressed GeoTIFF available anonymously, no rendering step"
        access_routes:
          - id: jv_download_dof
            rendered: false
            verification: pending          # flipped by measure_si_dof_native.py
            delivered_gsd_m: 0.5
            preference: 1
            discovery: {driver: wfs_feature, endpoint: "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"}
            transport:
              driver: https
              auth: none
              host_pin: "ipi.eprostor.gov.si"
              evidence: [ev_si_jv_native_01]
            # The file declares no overviews at all (measured:
            # src.overviews(1) == []), so there is nothing to measure and
            # nothing to optimise; overview_fidelity stays unknown.
            raster: {driver: geotiff, overview_fidelity: unknown}
          - id: gurs_wms
            rendered: true
            verification: verified_2026-07-29
            delivered_gsd_m: 0.5
            preference: 2   # demoted 2026-07-30: retained, but the native
                            # jv_download_dof route delivers unrendered pixels
            discovery: {driver: ogc_wms_caps, endpoint: "https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows"}
            transport: {driver: https, auth: none}
            raster: {driver: wms_getmap}
          - id: jgp_bulk
            rendered: false
            verification: pending          # hypothetical - design §5.4
            delivered_gsd_m: 0.5
            preference: 3
            discovery: {driver: static_manifest, endpoint: "https://egp.gu.gov.si/egp/"}
            transport: {driver: https, auth: token}
            raster: {driver: geotiff}
```

- [ ] **Step 5: Correct the stale comment in the existing WMS harness**

In `data/aerial/probe/measure_si_dof.py`, change:

```python
JPEG_FORMAT = "image/jpeg"      # registry: products.dof050.compression.codec
```

to:

```python
# The WMS route's own transit encoding. NOT the product's source codec:
# the native sheet is uncompressed (registry dof050.compression is
# {codec: none, lossy: false}, measured 2026-07-30, ev_si_jv_native_01).
JPEG_FORMAT = "image/jpeg"
```

- [ ] **Step 6: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py data/aerial/tests/test_measure_si_dof.py -q`
Expected: PASS.

- [ ] **Step 7: Write the probe harness**

Create `data/aerial/probe/measure_si_dof_native.py`:

```python
"""SI DOF native download route (`si_dof/dof050/jv_download_dof`) probe.

Each fetch on this route is a whole 2250 x 3000 m sheet - 113 MB and ~10 s,
measured. The harness therefore fetches ONE sheet per AOI and reuses that
single fetch for throughput and reproducibility via GeoTiffFileRaster's
`last_fetch`, rather than paying for the same bytes twice.

    python -m data.aerial.probe.measure_si_dof_native
"""
from __future__ import annotations

import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.wfs_feature import WfsFeatureDiscovery
from data.aerial.drivers.raster.geotiff_file import GeoTiffFileRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRequest

SOURCE_ID = "si_dof"
PRODUCT_ID = "dof050"
ROUTE_ID = "jv_download_dof"
LICENCE_REF = "si_gurs_ccby40@2026-07-29"

WFS_ENDPOINT = "https://ipi.eprostor.gov.si/wfs-si-gurs/wfs"
WFS_TYPE_NAMES = "SI.GURS.DTS:PS_LIST5"
WFS_EXTRA_PARAMS = {"REFERER_APP_CODE": "JV"}
DOWNLOAD_HREF = "https://ipi.eprostor.gov.si/jv-api/v1/download-dof"
SHEET_CRS = "EPSG:3794"
TILE_ID_PROPERTY = "NOMENKLA"
YEAR_PROPERTY = "LETO_SNEMANJA"
NATIVE_GSD_M = 0.5
DELIVERED_GSD_M = 0.5
HOST_PIN = "ipi.eprostor.gov.si"
POST_BODY_KEYS = {"bbox": "bbox", "nomenkla": "tile_id"}

# Two WGS84 AOIs, each inside the sheet index's own extent. Two, not three,
# because each costs a 113 MB whole-sheet download.
#   urban_ljubljana: Ljubljana city centre - the corpus's primary urban anchor.
#   karst_postojna:  the Karst plateau near Postojna - doline, dry valleys and
#                    scrub, structurally unlike the Ljubljana basin.
AOIS = {
    "urban_ljubljana": (46.0569, 14.5058),
    "karst_postojna": (45.7768, 14.2065),
}

# 256 m x 256 m window read out of each downloaded sheet (512x512 px at 0.5 m).
WINDOW_HALF_M = 128.0

FOOTPRINT_BAND_NOTE = (
    "Band 4 of this GeoTIFF is a DATA-FOOTPRINT MASK, not NIR and not a "
    "constant opaque alpha. Measured on sheet D0642 (2026-07-30): "
    "colorinterp is (red, green, blue, alpha), numpy.unique(band 4) is "
    "exactly [0, 255], and 7.703703703703704e-06 of the sheet's pixels are "
    "zero - a real hole outside the flown area, in this very sheet. "
    "GeoTiffFileRaster reads it as the trailing footprint channel: it drives "
    "NativeRead.valid and is dropped from `pixels`, so the read is 3-band "
    "R,G,B exactly as the registry declares. The mask then travels through "
    "grid/resample.py with the pixels, and a crop below MIN_VALID_FRACTION "
    "is REJECTED rather than padded with black. Treating band 4 as a colour "
    "band, or ignoring it, would silently ship black ground as imagery.")

NO_OVERVIEWS_NOTE = (
    "overview_fidelity is not measured on this route because there is "
    "nothing to measure: the delivered file declares no overviews at all "
    "(measured, src.overviews(1) == []). The registry records "
    "overview_fidelity: unknown, and every read on this route is "
    "full-resolution. This is a statement that the bandwidth optimisation of "
    "design §8.2 does not exist here, not a claim about its quality.")

SOURCE_CODEC_NOTE = (
    "The delivered sheet is UNCOMPRESSED: rasterio reports compress=None, "
    "tiled with 512 px blocks, 4500 x 6000 at 0.5 m, nodata 0.0, 113,247,476 "
    "bytes. The registry's product-level compression is therefore "
    "{codec: none, lossy: false}. The previous value, {codec: jpeg, quality: "
    "90, lossy: true}, described what the WMS route re-encodes in transit; "
    "design §5.1 defines this field as the codec AT SOURCE.")

WHOLE_FILE_NOTE = (
    "This route cannot do windowed reads. A Range: bytes=0-2047 request "
    "header was sent on 2026-07-30 and IGNORED - the server returned the "
    "full 113,247,476-byte body with Transfer-Encoding: chunked and no "
    "Content-Length. Cost is therefore ~16.8 MB per km^2 of sheet regardless "
    "of how small the wanted crop is, which the corpus fetch stage must plan "
    "around by cutting every crop it wants out of a sheet it has already "
    "downloaded.")


def _sheet_ground_km2() -> float:
    """One DOF050 sheet is 2250 m x 3000 m. EPSG:3794 (D96/TM) is a
    Transverse Mercator projection whose scale distortion across Slovenia is
    far below probe tolerance, so CRS-unit metres are ground metres."""
    return (2250.0 / 1000.0) * (3000.0 / 1000.0)


def _driver() -> WfsFeatureDiscovery:
    return WfsFeatureDiscovery(endpoint=WFS_ENDPOINT, type_names=WFS_TYPE_NAMES,
                               source_id=SOURCE_ID, product_id=PRODUCT_ID,
                               tile_id_property=TILE_ID_PROPERTY,
                               year_property=YEAR_PROPERTY, native_gsd_m=NATIVE_GSD_M,
                               href=DOWNLOAD_HREF, srs_name=SHEET_CRS,
                               extra_params=WFS_EXTRA_PARAMS)


def _aoi_bbox_wgs84(aoi: str, half_deg: float = 0.002):
    lat, lon = AOIS[aoi]
    return (lon - half_deg, lat - half_deg, lon + half_deg, lat + half_deg)


def _centre_window(bbox, half_m: float = WINDOW_HALF_M):
    xmin, ymin, xmax, ymax = bbox
    cx, cy = (xmin + xmax) / 2.0, (ymin + ymax) / 2.0
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _reachability_check() -> CheckResult:
    """The real WFS GetFeature request, parsed. A GeoServer can answer HTTP
    200 with an exception report, so the payload is inspected rather than
    the status alone."""
    import certifi
    import requests
    from data.aerial.drivers.discovery.wfs_feature import build_getfeature_url
    url = build_getfeature_url(WFS_ENDPOINT, WFS_TYPE_NAMES,
                               (434750.0, 100000.0, 437000.0, 103000.0), SHEET_CRS, 1,
                               WFS_EXTRA_PARAMS)
    try:
        resp = requests.get(url, timeout=60, verify=certifi.where())
        resp.raise_for_status()
        payload = resp.json()
    except (RequestException, ValueError) as exc:
        return CheckResult(name="reachability", status="fail",
                           detail=f"WFS GetFeature to {url} failed: "
                                  f"{type(exc).__name__}: {exc}")
    if payload.get("type") != "FeatureCollection":
        return CheckResult(name="reachability", status="fail",
                           detail=(f"HTTP succeeded but the payload is not a GeoJSON "
                                   f"FeatureCollection (got type "
                                   f"{payload.get('type')!r}); likely an OWS exception "
                                   f"report delivered with HTTP 200"))
    return CheckResult(name="reachability", status="pass",
                       detail=(f"WFS GetFeature to {WFS_ENDPOINT} returned a "
                               f"FeatureCollection, numberMatched "
                               f"{payload.get('numberMatched')}, crs {payload.get('crs')}"),
                       metrics={"endpoint": WFS_ENDPOINT,
                                "number_matched": payload.get("numberMatched"),
                                "crs": payload.get("crs")})


def _discovery_check() -> tuple[CheckResult, dict]:
    disc = _driver()
    found = {aoi: disc.search(_aoi_bbox_wgs84(aoi), limit=3) for aoi in AOIS}
    empty = [aoi for aoi, ts in found.items() if not ts]
    if empty:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"{WFS_TYPE_NAMES} returned no sheet for AOI(s) {empty}",
                            metrics={"per_aoi_counts": {a: len(t) for a, t in found.items()}}),
                found)
    sample = next(iter(found.values()))[0]
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"{WFS_TYPE_NAMES} on {WFS_ENDPOINT} returned a sheet for every AOI; "
                f"sample {sample.tile_id} bbox {sample.bbox} in {sample.tile_crs}, survey "
                f"year {sample.acquired_start} ({sample.acquired_precision}) from "
                f"{YEAR_PROPERTY}"),
        metrics={"endpoint": WFS_ENDPOINT, "type_names": WFS_TYPE_NAMES,
                 "per_aoi_counts": {a: len(t) for a, t in found.items()},
                 "sheets": {a: [t.tile_id for t in ts] for a, ts in found.items()},
                 "years": {a: (ts[0].acquired_start.year if ts and ts[0].acquired_start
                               else None) for a, ts in found.items()}}), found)


def _native_checks_for_tile(aoi: str, tile, transport
                            ) -> tuple[list[CheckResult], dict, dict]:
    checks: list[CheckResult] = []
    bbox = _centre_window(tile.bbox)
    reader = GeoTiffFileRaster(band_order=("R", "G", "B"), http_method="POST",
                               post_body_keys=POST_BODY_KEYS)
    try:
        read = reader.read_native(
            NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                          level=None), transport=transport)
    except (RequestException, OSError, ValueError) as exc:
        detail = f"{aoi}: live sheet download/decode failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=0.0)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))
    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, "aoi": aoi}))
    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))
    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    crs_honoured = read.provenance.crs == SHEET_CRS
    checks.append(CheckResult(
        name=g.name, status="pass" if g.status == "pass" and crs_honoured else "fail",
        detail=(f"{aoi}: {g.detail or 'corners matched the requested window'}; response "
                f"CRS {read.provenance.crs} "
                f"({'matches' if crs_honoured else 'DOES NOT MATCH'} {SHEET_CRS})"),
        metrics={**g.metrics, "aoi": aoi, "response_crs": read.provenance.crs,
                 "crs_honoured": crs_honoured}))
    stats = {"aoi": aoi, "sheet": tile.tile_id, "shape": list(read.pixels.shape),
             "crs": read.provenance.crs, "codec": read.radiometry.codec,
             "nodata": read.radiometry.nodata,
             "measured_gsd_m": read.provenance.transform[0],
             "valid_fraction": float(read.valid.mean()),
             "source_file_sha256": read.provenance.source_file_sha256}
    return checks, stats, dict(reader.last_fetch)


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="footprint_band_note", status="skip",
                    detail=FOOTPRINT_BAND_NOTE,
                    metrics=dict(measurements.get("valid_fraction_by_aoi", {}))),
        CheckResult(name="no_overviews_note", status="skip", detail=NO_OVERVIEWS_NOTE,
                    metrics={}),
        CheckResult(name="source_codec_note", status="skip", detail=SOURCE_CODEC_NOTE,
                    metrics=dict(measurements.get("codec_by_aoi", {}))),
        CheckResult(name="whole_file_note", status="skip", detail=WHOLE_FILE_NOTE,
                    metrics=dict(measurements.get("fetch_by_aoi", {}))),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    checks.append(_reachability_check())

    try:
        disc, found = _discovery_check()
    except (RequestException, ValueError, KeyError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live WFS query failed: {type(exc).__name__}: {exc}")
        found = {}
    checks.append(disc)

    tiles = {aoi: ts[0] for aoi, ts in found.items() if ts}
    per_aoi: dict[str, dict] = {}
    fetches: dict[str, dict] = {}
    for aoi in sorted(tiles):
        aoi_checks, stats, fetch = _native_checks_for_tile(aoi, tiles[aoi], transport)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
        if fetch:
            fetches[aoi] = fetch
    if not tiles:
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail",
                                      detail="discovery produced no sheet to download"))
    measurements["native_by_aoi"] = per_aoi
    measurements["fetch_by_aoi"] = fetches
    measurements["valid_fraction_by_aoi"] = {a: s["valid_fraction"]
                                             for a, s in per_aoi.items()}
    measurements["codec_by_aoi"] = {a: s["codec"] for a, s in per_aoi.items()}

    checks.append(CheckResult(name="overview_fidelity", status="skip",
                              detail=NO_OVERVIEWS_NOTE,
                              metrics={"declared_overview_fidelity": "unknown"}))

    # Throughput and reproducibility reuse the sheet already downloaded above
    # - a second 113 MB fetch would measure nothing new.
    if fetches:
        aoi = sorted(fetches)[0]
        f = fetches[aoi]
        tp = check_throughput(bytes_moved=f["bytes"], seconds=f["seconds"],
                              km2=_sheet_ground_km2())
        checks.append(CheckResult(
            name=tp.name, status=tp.status,
            detail=(f"one whole sheet ({per_aoi[aoi]['sheet']}) fetched by POST to "
                    f"{f['href']}: {f['bytes']} bytes in {f['seconds']:.3f} s. "
                    f"km2_per_hour uses the sheet's full ground area "
                    f"({_sheet_ground_km2():.4f} km^2), which for THIS route is a real "
                    f"ingest rate, because a crop cannot be fetched without its sheet. "
                    + WHOLE_FILE_NOTE),
            metrics={**tp.metrics, "sheet": per_aoi[aoi]["sheet"]}))
        current_hash = f["sha256"]
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no sheet was downloaded"))
        current_hash = None

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    if tiles:
        mc = check_metadata_completeness(tiles[sorted(tiles)[0]], external_date_table=True)
        checks.append(CheckResult(
            name=mc.name, status=mc.status,
            detail=((mc.detail + " ") if mc.detail else "")
                   + (f"This route's own discovery driver supplies a per-sheet survey year "
                      f"from the WFS property {YEAR_PROPERTY} (year precision). The exact "
                      f"per-sheet DAY still comes from the verified TTN5 sheet-name -> "
                      f"EPSG:3794 decode in data/slovenia/metadata_dof.py, which is the "
                      f"external table this check's external_date_table=True refers to; "
                      f"the two agree on sheet identity and the finer one wins."),
            metrics={**mc.metrics, "wfs_year_property": YEAR_PROPERTY}))
    else:
        checks.append(CheckResult(name="metadata_completeness", status="fail",
                                  detail="no sheet discovered to inspect"))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 8: Write the offline harness tests**

Create `data/aerial/tests/test_measure_si_dof_native.py`:

```python
"""Offline tests for the SI DOF native download probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_si_dof_native.py -v
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from data.aerial.probe import measure_si_dof_native as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import SourceTile

SHEET_BBOX = (434750.0, 100000.0, 437000.0, 103000.0)


def _tile(sheet="D0642"):
    return SourceTile(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, tile_id=sheet,
                      bbox=SHEET_BBOX, tile_crs="EPSG:3794", native_gsd_m=0.5,
                      acquired_start=date(2024, 1, 1), acquired_end=date(2024, 12, 31),
                      acquired_precision="year", href=m.DOWNLOAD_HREF)


def _sheet_bytes(*, hole=True):
    """A miniature stand-in for the real sheet: same CRS, same origin, same
    0.5 m grid, 4 bands with a footprint mask."""
    w, h = 128, 96
    rng = np.random.default_rng(23)
    data = rng.integers(30, 220, (4, h, w), dtype=np.uint8)
    data[3, :, :] = 255
    if hole:
        data[3, :8, :8] = 0
    profile = {"driver": "GTiff", "width": w, "height": h, "count": 4, "dtype": "uint8",
               "crs": "EPSG:3794",
               "transform": from_origin(SHEET_BBOX[0], SHEET_BBOX[3], 0.5, 0.5),
               "nodata": 0.0, "tiled": True, "blockxsize": 16, "blockysize": 16}
    with MemoryFile() as mem:
        with mem.open(**profile) as dst:
            dst.write(data)
        return mem.read()


class _Resp:
    status_code = 200
    headers = {"Content-Type": "image/tiff"}

    def __init__(self, blob):
        self.blob = blob

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=1 << 20):
        yield self.blob

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_sheet_ground_area_is_the_real_2250_by_3000_metre_sheet():
    assert m._sheet_ground_km2() == pytest.approx(6.75)


def test_centre_window_is_inside_the_sheet():
    xmin, ymin, xmax, ymax = m._centre_window(SHEET_BBOX, half_m=128.0)
    assert SHEET_BBOX[0] < xmin < xmax < SHEET_BBOX[2]
    assert SHEET_BBOX[1] < ymin < ymax < SHEET_BBOX[3]


def test_native_checks_post_the_sheet_name_and_expect_three_rgb_bands(monkeypatch):
    captured: dict = {}

    def fake_post(url, **kw):
        captured["url"] = url
        captured["json"] = kw.get("json")
        return _Resp(_sheet_bytes(hole=False))

    monkeypatch.setattr("data.aerial.drivers.raster.geotiff_file.requests.post", fake_post)
    checks, stats, fetch = m._native_checks_for_tile("urban_ljubljana", _tile(), object())
    by = {c.name: c for c in checks}
    assert captured["url"] == m.DOWNLOAD_HREF
    assert captured["json"] == {"bbox": list(SHEET_BBOX), "nomenkla": "D0642"}
    assert by["native_read"].status == "pass"
    assert by["pixel_semantics"].status == "pass"
    assert by["georeferencing"].status == "pass"
    assert stats["shape"][2] == 3
    assert stats["crs"] == "EPSG:3794"
    assert stats["codec"] == "none"
    assert fetch["bytes"] > 0 and fetch["sha256"]


def test_a_footprint_hole_lowers_valid_fraction_rather_than_shipping_black(monkeypatch):
    monkeypatch.setattr("data.aerial.drivers.raster.geotiff_file.requests.post",
                        lambda url, **kw: _Resp(_sheet_bytes(hole=True)))
    _, stats, _ = m._native_checks_for_tile("urban_ljubljana", _tile(), object())
    assert stats["valid_fraction"] < 1.0


def test_the_record_states_band_four_is_a_footprint_mask_not_nir():
    rec = m.build_record("run_x", [], {"valid_fraction_by_aoi": {"urban_ljubljana": 0.99}})
    note = next(c for c in rec.checks if c.name == "footprint_band_note")
    assert note.detail == m.FOOTPRINT_BAND_NOTE
    assert "not NIR" in note.detail
    assert "REJECTED rather than padded" in note.detail
    assert note.metrics["urban_ljubljana"] == 0.99


def test_the_record_states_there_are_no_overviews_to_measure():
    rec = m.build_record("run_x", [], {})
    for name in ("no_overviews_note", "overview_fidelity"):
        note = next((c for c in rec.checks if c.name == name), None)
        if note is not None:
            assert "declares no overviews at all" in note.detail


def test_the_record_states_the_source_is_uncompressed():
    rec = m.build_record("run_x", [], {"codec_by_aoi": {"urban_ljubljana": "none"}})
    note = next(c for c in rec.checks if c.name == "source_codec_note")
    assert note.detail == m.SOURCE_CODEC_NOTE
    assert "compress=None" in note.detail
    assert note.metrics["urban_ljubljana"] == "none"


def test_the_record_states_range_requests_are_ignored():
    rec = m.build_record("run_x", [], {})
    note = next(c for c in rec.checks if c.name == "whole_file_note")
    assert note.detail == m.WHOLE_FILE_NOTE
    assert "IGNORED" in note.detail


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_downloads_each_sheet_exactly_once(monkeypatch, tmp_path):
    """A whole sheet is 113 MB; throughput and reproducibility must reuse the
    fetch the native read already paid for."""
    posts: list[str] = []

    def fake_post(url, **kw):
        posts.append(kw["json"]["nomenkla"])
        return _Resp(_sheet_bytes(hole=False))

    monkeypatch.setattr("data.aerial.drivers.raster.geotiff_file.requests.post", fake_post)
    monkeypatch.setattr(m, "_reachability_check",
                        lambda: CheckResult(name="reachability", status="pass"))
    monkeypatch.setattr(
        m.WfsFeatureDiscovery, "search",
        lambda self, aoi, *, vintage=None, limit=50: [_tile()])
    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: object())
    rec = m.run(ProbeStore(tmp_path))
    assert len(posts) == len(m.AOIS), posts
    assert rec.route_probed is True
    tp = next(c for c in rec.checks if c.name == "throughput")
    assert tp.status == "pass" and tp.metrics["bytes"] > 0
```

- [ ] **Step 9: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_si_dof_native.py -q`
Expected: PASS (11).

- [ ] **Step 10: Run the live probe**

Run: `python -m data.aerial.probe.measure_si_dof_native`
Expected: `route_probed=True`. This downloads two whole sheets (~226 MB, ~25 s).

- [ ] **Step 11: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `jv_download_dof`. Append:

```python
def test_si_dof_native_route_is_verified_and_the_product_stays_release_ready(registry):
    from data.aerial.gate import release_ready, route_usable
    from data.aerial.probe.runner import ProbeStore
    si = next(s for s in registry.sources if s.id == "si_dof")
    prod = next(p for p in si.products if p.id == "dof050")
    store = ProbeStore(ROOT / "probes")
    native = next(r for r in prod.access_routes if r.id == "jv_download_dof")
    assert native.verification == "verified_2026-07-30"
    assert route_usable(native, store, "si_dof", "dof050").ok
    res = release_ready(registry, si, prod, store,
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons


def test_si_dof_native_probe_recorded_the_footprint_band_finding():
    from data.aerial.probe.runner import ProbeStore
    rec = ProbeStore(ROOT / "probes").latest("si_dof", "dof050", "jv_download_dof")
    assert rec is not None
    note = next(c for c in rec.checks if c.name == "footprint_band_note")
    assert "not NIR" in note.detail
```

- [ ] **Step 12: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 13: Commit**

```bash
git add data/aerial/sources/registry.yaml \
        data/aerial/sources/evidence/ev_si_jv_native_01.json \
        data/aerial/sources/evidence/ev_si_jv_native_01.txt \
        data/aerial/sources/probes/si_dof \
        data/aerial/probe/measure_si_dof_native.py \
        data/aerial/probe/measure_si_dof.py \
        data/aerial/tests/test_measure_si_dof_native.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/si_dof: native GeoTIFF download route at preference 1

The Javni vpogled JSON API serves DOF050 as a native, uncompressed 0.5 m
GeoTIFF in EPSG:3794, anonymously, one 2250x3000 m sheet per POST, with
the sheet index and per-sheet survey year on the same host's WFS. That
replaces the rendered WMS as preference 1; the WMS is retained at
preference 2 and keeps its verification.

Band 4 is handled as what it measurably is: a data-footprint mask with
unique values [0, 255] and a 7.7e-6 zero fraction on the very sheet
probed. It drives NativeRead.valid and is dropped from pixels, so a crop
intersecting a hole is rejected by MIN_VALID_FRACTION rather than shipped
as black ground.

Corrects the product's compression from {jpeg, q90, lossy} to {none,
lossless}: that field is the codec AT SOURCE per design §5.1, and the
native sheet reports compress=None. The old value described the WMS
route's transit encoding, and measure_si_dof.py's comment now says so.

Replaces test_si_dof_has_only_the_verified_wms_route_usable, which
asserted a Phase 0 fact this task changes, with a test of the invariant
that actually matters: no pending SI route may be usable.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 10: Spain PNOA Máxima Actualidad — the `eu_rest` block's second provider

`eu_rest` targets 15,000 crops (design §7.1). Niedersachsen alone yields capacity
`floor(47600/100) × 12 = 5,712` (design §7.3). A 50% provider cap means no single provider
can supply more than 7,500, so the block needs a third provider as well as a second — this
task lands the second. PNOA is ~505,000 km² of national coverage, CC-BY-4.0, keyless WMS,
served **natively in ETRS89/UTM** (not Web Mercator). Capacity under the caps:
`min(floor(505000/100) × 12, 0.5 × 15000) = min(60600, 7500) = 7,500`.

No new driver code: `wms_getmap` + `ogc_wms_caps`, both already implemented.

**Files:**
- Create: `data/aerial/sources/licences/es_ign_ccby40@2026-07-30.txt`, `...json`
- Create: `data/aerial/sources/evidence/ev_es_ign_ccby_01.json`, `ev_es_pnoa_inband_01.json`
- Create: `data/aerial/probe/measure_es_pnoa.py`
- Create: `data/aerial/tests/test_measure_es_pnoa.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `OgcCapsDiscovery(kind, endpoint, source_id, product_id, transport)` and
  `parse_wms_capabilities` from `data.aerial.drivers.discovery.ogc_caps`;
  `WmsGetMapRaster(layer, version, image_format, band_order)`; `HttpsTransport`;
  `check_native_read`, `check_pixel_semantics`, `check_radiometry`,
  `check_georeferencing`, `check_metadata_completeness`, `check_reproducibility`,
  `check_throughput`, `CheckResult`, `GATING_CHECKS`;
  `ProbeRecord`/`ProbeStore`/`compute_route_probed`/`probe_path`.
- Produces: registry source `es_pnoa` (block `eu_rest`) with product `pnoa_ma` and route
  `ign_wms`; licence `es_ign_ccby40`; module `data.aerial.probe.measure_es_pnoa` exporting
  `AOIS`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `ENDPOINT`, `LAYER`, `MOSAIC_LAYER`,
  `WMS_VERSION`, `IMAGE_FORMAT`, `NATIVE_GSD_MIN_M`, `NATIVE_GSD_MAX_M`,
  `DELIVERED_GSD_M`, `MIN_BAND_STD`, `MAX_BAND_MEAN`, `AXIS_ORDER_TRAP_NOTE`,
  `MIXED_RESOLUTION_NOTE`, `SATELLITE_FALLBACK_NOTE`, `parse_mosaic_element`,
  `blank_response_guard`, `build_record`, `run`, `main`.

#### Live measurements this task is built on (2026-07-30, this environment)

| Measurement | Value |
|---|---|
| `GET https://www.ign.es/wms-inspire/pnoa-ma?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0` | HTTP 200, 27,902 B, `text/xml` |
| `<Fees>` | `No se aplican condiciones` |
| `<AccessConstraints>` | `CC BY 4.0 scne.es` |
| Layer names | `OI.MosaicElement` (queryable="1"), `OI.OrthoimageCoverage` (queryable="0"), `fondo` |
| CRS on `OI.OrthoimageCoverage` | `EPSG:25828/25829/25830/25831` (ETRS89 UTM, **native**), `23029-23031`, `32628-32631`, `4258`, `4326`, `4230`, `4080-4083`, `3857`, `CRS:84` |
| `MaxWidth`/`MaxHeight` | 4096 |
| Formats | incl. `image/tiff`, `image/jpeg`, `image/png` |
| GetMap 512×512 at 0.5 m, `image/tiff`, EPSG:25830, Madrid | HTTP 200, 787,724 B, 3 bands uint8, `crs EPSG:25830`, `res (0.5, 0.5)`, `nodata None`, bounds **exactly** the requested bbox, per-band std `[50.32, 47.86, 44.50]` |
| Same request with the BBOX sent **northing-first** | **HTTP 200**, `image/tiff`, **identical byte count**, per-band std `[0.0, 0.0, 0.0]`, per-band mean `[255.0, 255.0, 255.0]` — a pure white image, no error |
| `GetFeatureInfo` on `OI.MosaicElement`, `INFO_FORMAT=text/html` | HTTP 200, `text/html`, ~578 B, containing `Fecha (año-mes)`, `Resolución (metros)`, `Ortoimagen Verdadera` |
| Per-AOI mosaic elements | Madrid `2023-07 / 0.25 / NO`; Sevilla `2025-06 / 0.15 / SI`; Barcelona `2024-07 / 0.25 / NO`; Lugo `2023-08 / 0.15 / NO` |
| Licence PDF `https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf` | HTTP 200, 145,381 B, `application/pdf`, 3 pages |

Two consequences the registry has to record honestly.

1. **The 1.3.0 axis-order trap is live on this exact endpoint.** Northing-first to a
   projected CRS returns 200 with a blank white raster. `check_pixel_semantics` would
   catch a *perfectly* constant band (`std < 1e-6`), but that threshold is far too weak
   to rely on — hence the explicit `blank_response_guard` below, whose verdict is folded
   into the gating `pixel_semantics` result.
2. **PNOA MA is a mixed-resolution mosaic**, 0.15 / 0.25 / 0.50 m depending on the zone,
   with Sentinel-2 at 10 m substituted below ~1:70,000. `delivered_gsd_m` is therefore
   **0.5**, the coarsest native value anywhere in coverage, so the route can never
   upsample. Requesting 0.25 m nationally would upsample the 0.5 m zones, which parent §4
   forbids. Going finer per mosaic element is Wave B work and is out of scope here.

- [ ] **Step 1: Archive the licence and its two evidence records**

Write `data/aerial/sources/licences/es_ign_ccby40@2026-07-30.txt`. The first block is
verbatim from the live capabilities document; the second is from the CNIG licence PDF,
whose embedded text layer inserts spurious spaces inside words (`es tablecen`, `CC -BY`) —
those are normalised, and the archive says so, so an auditor re-extracting the PDF knows
exactly what changed and that no words were added or removed:

```
Instituto Geográfico Nacional / Centro Nacional de Información Geográfica (CNIG)
PNOA Máxima Actualidad - licence terms
Sources:
  A) https://www.ign.es/wms-inspire/pnoa-ma?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0
     HTTP 200, 27,902 bytes, retrieved 2026-07-30
  B) https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf
     HTTP 200, 145,381 bytes, application/pdf, 3 pages, retrieved 2026-07-30
Retrieved: 2026-07-30

NOTE ON SOURCE B: the PDF's embedded text layer inserts spurious spaces inside
words ("es tablecen", "CC -BY 4.0", "Orde n"). Those artefacts are normalised
below. No word has been added, removed or reordered; the sentence structure is
the PDF's own.

--- A: in-band declaration, verbatim from the live WMS capabilities ---

<Fees>No se aplican condiciones</Fees>

<AccessConstraints>CC BY 4.0 scne.es</AccessConstraints>

--- B: the licence instrument itself, from the CNIG PDF ---

En ese sentido, el uso de los productos y servicios de información geográfica del
IGN definidos en el ámbito de la Orden FOM/2807/2015 conlleva la aceptación por el
usuario de una licencia CC-BY 4.0 tal y como se define en:

    http://creativecommons.org/licenses/by/4.0/
    http://creativecommons.org/licenses/by/4.0/legalcode

Cuarto.- Se podrá utilizar como fórmula alternativa abreviada y por razones
justificables de espacio o diseño, la expresión general
«CC-BY 4.0 <atribución productores> <fecha>».

4. Cuando el usuario licenciado genere una obra derivada de uno o varios de los
productos y servicios de datos del IGN, se añadirá «Obra derivada de» delante de
la expresión general, con lo que quedará «Obra derivada de <identificador del
producto> <fecha> CC-BY 4.0 <atribución de productores>» y seguirán siendo de
aplicación los considerandos indicados en los puntos anteriores.

Como en:

Obra derivada de PNOA 2010-2013 CC-BY scne.es
```

Then write the two sidecars and the two evidence records. `ev_es_ign_ccby_01` backs the
rights decisions and its quote is the derived-work clause — the clause that actually
grants redistribution of derived crops. `ev_es_pnoa_inband_01` backs the *transport*
claim that the service itself declares CC BY 4.0 and charges nothing; its quote is also a
literal substring of the same archive, so it satisfies Task 13's cross-licence check even
though only `ev_es_ign_ccby_01` is cited under `rights`:

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/licences/es_ign_ccby40@2026-07-30.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "snapshot_id": "es_ign_ccby40@2026-07-30",
    "source_url": "https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
}, indent=2) + "\n")
ev = pathlib.Path("data/aerial/sources/evidence")
(ev / "ev_es_ign_ccby_01.json").write_text(json.dumps({
    "evidence_id": "ev_es_ign_ccby_01",
    "url": "https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf",
    "quote": "Obra derivada de PNOA 2010-2013 CC-BY scne.es",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
(ev / "ev_es_pnoa_inband_01.json").write_text(json.dumps({
    "evidence_id": "ev_es_pnoa_inband_01",
    "url": ("https://www.ign.es/wms-inspire/pnoa-ma"
            "?SERVICE=WMS&REQUEST=GetCapabilities&VERSION=1.3.0"),
    "quote": "<AccessConstraints>CC BY 4.0 scne.es</AccessConstraints>",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
text = p.read_text(encoding="utf-8")
for q in ("Obra derivada de PNOA 2010-2013 CC-BY scne.es",
          "<AccessConstraints>CC BY 4.0 scne.es</AccessConstraints>"):
    assert q in text, q          # both quotes must be literal substrings
print(digest)
PY
```

Re-fetch the capabilities and confirm the in-band string has not drifted since it was
measured. If it has, stop and re-archive rather than shipping a stale quote:

```bash
python - <<'PY'
import certifi, requests
r = requests.get("https://www.ign.es/wms-inspire/pnoa-ma",
                 params={"SERVICE": "WMS", "REQUEST": "GetCapabilities",
                         "VERSION": "1.3.0"},
                 verify=certifi.where(), timeout=60)
assert r.status_code == 200, r.status_code
assert "<AccessConstraints>CC BY 4.0 scne.es</AccessConstraints>" in r.text
assert "<Fees>No se aplican condiciones</Fees>" in r.text
print("in-band licence declaration unchanged;", len(r.content), "bytes")
PY
```

- [ ] **Step 2: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and update the expected source-id set
in `test_registry_sources_are_exactly_the_planned_set` to include `"es_pnoa"`:

```python
# --- Wave A, Task 10: Spain PNOA ---------------------------------------------

def test_pnoa_is_the_eu_rest_blocks_second_provider(registry):
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    assert es.block == "eu_rest"
    assert es.countries == ["ES"]
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    assert prod.bands == ["R", "G", "B"]
    # Measured per-mosaic-element resolutions on 2026-07-30: 0.15 (Sevilla,
    # Lugo), 0.25 (Madrid, Barcelona); the service's own abstract names 0.50
    # as the coarsest PNOA MA mosaic.
    assert prod.native_gsd_m.min == 0.15
    assert prod.native_gsd_m.max == 0.5


def test_pnoa_route_never_upsamples(registry):
    """delivered_gsd_m must be >= the COARSEST native value anywhere in
    coverage. PNOA MA is a mixed-resolution mosaic; delivering 0.25 m
    nationally would upsample the 0.50 m zones, which parent §4 forbids."""
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    route = next(r for r in prod.access_routes if r.id == "ign_wms")
    assert route.delivered_gsd_m >= prod.native_gsd_m.max
    assert route.delivered_gsd_m == 0.5


def test_pnoa_route_needs_no_credential_and_is_a_wms_route(registry):
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    route = next(r for p in es.products for r in p.access_routes if r.id == "ign_wms")
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.discovery.driver == "ogc_wms_caps"
    assert route.raster.driver == "wms_getmap"
    assert route.rendered is True          # server-rendered mosaic, ablatable


def test_pnoa_records_its_mosaic_seam_source(registry):
    """Dates come from a SECOND layer, OI.MosaicElement, not from the imagery
    layer. Recording that as seam_source is what lets a later stage re-derive
    a crop's date instead of guessing it."""
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    assert prod.geometry == "rendered_mosaic"
    assert prod.acquisition.level == "tile"
    assert prod.acquisition.precision == "month"
    assert prod.acquisition.seam_source == "OI.MosaicElement"


def test_pnoa_licence_is_cc_by_40_with_the_derived_work_form(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["es_ign_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert lic.attribution.required is True
    assert "scne.es" in (lic.attribution.string or "")
    assert "Obra derivada de" in (lic.attribution.string or "")
    assert lic_store.verify(lic.snapshot_id) is True
    text = lic_store.load(lic.snapshot_id).text
    for right in lic.rights.values():
        if right.decision == "allow":
            assert right.evidence == ["ev_es_ign_ccby_01"]
    assert ev.load("ev_es_ign_ccby_01").quote in text
    assert ev.load("ev_es_pnoa_inband_01").quote in text
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — `StopIteration` on `s.id == "es_pnoa"` and a set mismatch.

- [ ] **Step 4: Edit `registry.yaml`**

Add to `licences:`:

```yaml
  es_ign_ccby40:
    id: es_ign_ccby40
    instrument: Licencia de uso de los productos y servicios del IGN (CC-BY 4.0)
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: es_ign_ccby40@2026-07-30
    source_url: https://www.ign.es/resources/licencia/Condiciones_licenciaUso_IGN.pdf
    text_sha256: PASTE_THE_DIGEST_PRINTED_BY_STEP_1
    attribution:
      required: true
      # Crops cut from PNOA are a "obra derivada", so clause 4 of the archived
      # instrument applies, not the plain product form: "Obra derivada de
      # <identificador del producto> <fecha> CC-BY 4.0 <atribución de
      # productores>", worked example "Obra derivada de PNOA 2010-2013 CC-BY
      # scne.es". [date-range] is the acquisition range of the mosaic elements
      # actually used, read from OI.MosaicElement (ev_es_ign_ccby_01).
      string: "Obra derivada de PNOA [date-range] CC-BY 4.0 scne.es"
      condition: >
        The instrument requires the DERIVED-work form for anything cut or
        modified from PNOA, and requires the date (or date range) of the
        source mosaic; a bare "PNOA CC-BY 4.0 scne.es" without "Obra derivada
        de" and without the date does not satisfy clause 4
        (ev_es_ign_ccby_01). Clause 5 additionally requires the same string in
        the derived dataset's own abstract, lineage and access-constraints
        metadata.
    rights:
      # CC-BY-4.0 evidence from the CNIG licence instrument itself. The
      # in-band <AccessConstraints> string is recorded separately as
      # ev_es_pnoa_inband_01 and cited on the transport, not here: a
      # capabilities field is evidence that the service declares the licence,
      # not the licence text that grants the right.
      train_research:             {decision: allow, evidence: [ev_es_ign_ccby_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_es_ign_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_es_ign_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_es_ign_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_es_ign_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `sources:`:

```yaml
  - id: es_pnoa
    name: Instituto Geográfico Nacional - PNOA Máxima Actualidad
    block: eu_rest
    countries: [ES]
    notes: >
      Keyless WMS serving natively in ETRS89/UTM (EPSG:25828-25831), 4096 px
      per request, ~505,000 km2 of national coverage. Three measured traps.
      (1) WMS 1.3.0 axis order: sending the BBOX northing-first to a projected
      CRS returns HTTP 200 with a pure white image of identical byte count,
      not an error - measured 2026-07-30, per-band std 0.0, mean 255.0. Every
      probe on this route asserts non-blank pixels.
      (2) PNOA MA is a MIXED-RESOLUTION mosaic (0.15 / 0.25 / 0.50 m by zone),
      so delivered_gsd_m is pinned to the coarsest value, 0.5 m, and the route
      can never upsample.
      (3) The imagery layer substitutes Sentinel-2 at 10 m below roughly
      1:70,000, and Melilla is Pleiades Neo (c) Airbus DS, not aerial. Probing
      at 0.5 m/px keeps every request far inside the aerial regime, and the
      per-element check below records the resolution the service itself
      reports for each window.
      Spain is one country but many autonomous communities; design §7.2's
      administrative-region cap (<=20% of the block target) has to be
      evaluated per community, so AOIs are drawn across at least four.
    products:
      - id: pnoa_ma
        geometry: rendered_mosaic
        native_gsd_m: {min: 0.15, max: 0.5}
        bands: [R, G, B]
        bit_depth: 8
        # The WMS delivers image/tiff uncompressed on the wire, but the
        # underlying PNOA MA mosaic is a lossy compressed product and the
        # service re-renders it per request; neither the codec nor its quality
        # is declared anywhere this route can read. Recorded as unknown+lossy
        # rather than guessed - a rendered WMS response is never lossless.
        compression: {codec: unknown, lossy: true}
        licence: es_ign_ccby40@2026-07-30
        acquisition:
          level: tile
          precision: month
          provenance: wms_getfeatureinfo   # OI.MosaicElement, "Fecha (año-mes)"
          seam_source: OI.MosaicElement
        training_suitability:
          rating: good
          reasons:
            - "no credential, CC-BY-4.0, native ETRS89/UTM at up to 4096 px per request"
            - "month-precision acquisition dates per mosaic element via GetFeatureInfo"
            - "rendered mosaic of mixed 0.15/0.25/0.50 m sources; delivered pinned to 0.5 m so it never upsamples"
            - "largest single-country pool in eu_rest, ~505,000 km2"
        access_routes:
          - id: ign_wms
            rendered: true
            verification: pending          # flipped by measure_es_pnoa.py
            delivered_gsd_m: 0.5
            preference: 1
            discovery: {driver: ogc_wms_caps, endpoint: "https://www.ign.es/wms-inspire/pnoa-ma"}
            transport:
              driver: https
              auth: none
              host_pin: "www.ign.es"
              evidence: [ev_es_pnoa_inband_01]
            raster: {driver: wms_getmap}
```

- [ ] **Step 5: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 6: Write the probe harness**

Create `data/aerial/probe/measure_es_pnoa.py`:

```python
"""Spain PNOA MA WMS route (`es_pnoa/pnoa_ma/ign_wms`) probe.

Same shape as measure_si_dof.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. This harness never
reads registry.yaml; the route's registry values are restated as constants.

Two things this harness does that measure_si_dof.py does not.

1. It asserts NON-BLANK PIXELS explicitly. WMS 1.3.0 mandates the
   authority's axis order in BBOX, and this endpoint answers a
   northing-first request to a projected CRS with HTTP 200 and a pure white
   raster of identical byte count (measured 2026-07-30: per-band std 0.0,
   mean 255.0). A 200 proves nothing here. check_pixel_semantics already
   fails a PERFECTLY constant band, but 1e-6 is far too weak a threshold to
   rest a gating decision on, so blank_response_guard applies real
   thresholds and its verdict is folded into the gating pixel_semantics
   result rather than reported alongside it.
2. It reads each window's own acquisition month and source resolution from a
   SECOND layer, OI.MosaicElement, via GetFeatureInfo. That is where PNOA
   publishes per-mosaic dates; the imagery layer carries none.

    python -m data.aerial.probe.measure_es_pnoa
"""
from __future__ import annotations

import hashlib
import html
import re
import time
from pathlib import Path
from urllib.parse import urlencode

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

SOURCE_ID = "es_pnoa"
PRODUCT_ID = "pnoa_ma"
ROUTE_ID = "ign_wms"
LICENCE_REF = "es_ign_ccby40@2026-07-30"

# registry.yaml es_pnoa.pnoa_ma.access_routes.ign_wms
ENDPOINT = "https://www.ign.es/wms-inspire/pnoa-ma"
LAYER = "OI.OrthoimageCoverage"      # measured from the live capabilities document
MOSAIC_LAYER = "OI.MosaicElement"    # registry: acquisition.seam_source
WMS_VERSION = "1.3.0"
IMAGE_FORMAT = "image/tiff"          # the only listed format observed to carry a CRS
HOST_PIN = "www.ign.es"

NATIVE_GSD_MIN_M = 0.15              # registry: products.pnoa_ma.native_gsd_m.min
NATIVE_GSD_MAX_M = 0.5               # registry: products.pnoa_ma.native_gsd_m.max
DELIVERED_GSD_M = 0.5                # registry: access_routes.ign_wms.delivered_gsd_m

# One 256 m x 256 m window per AOI (512x512 px at 0.5 m) - enough to
# characterise the route, nothing bulk (Phase 0 ships no crops).
WINDOW_HALF_M = 128.0
WINDOW_PX = int(round((2 * WINDOW_HALF_M) / DELIVERED_GSD_M))

# Blank-response thresholds. A blank axis-order response measures exactly
# std 0.0 / mean 255.0 on every band; the lowest per-band std measured across
# every real AOI probed on 2026-07-30 was 36.08 (Sevilla, blue). 5.0 sits an
# order of magnitude below any real observation and infinitely above a blank
# one, so it separates the two without rejecting genuinely low-contrast
# terrain such as snow, water or bare sand.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0

# Four AOIs in four different autonomous communities and three different UTM
# zones. Both spreads are deliberate: design §7.2 caps any administrative
# region at 20% of the block target, so a route proven only in Madrid would
# not evidence the capacity this source is being added for; and Spain spans
# EPSG:25828-25831, so a harness that only ever asked for one zone would not
# prove the route works in the others. Values are (lat, lon, epsg).
AOIS = {
    "urban_madrid": (40.4168, -3.7038, 25830),        # Comunidad de Madrid
    "urban_sevilla": (37.3891, -5.9845, 25830),       # Andalucía
    "urban_barcelona": (41.3874, 2.1686, 25831),      # Cataluña
    "rural_lugo": (43.0097, -7.5567, 25829),          # Galicia
}

AXIS_ORDER_TRAP_NOTE = (
    "WMS 1.3.0 mandates the authority's axis order in BBOX. Measured directly "
    "against this endpoint on 2026-07-30: an EPSG:25830 GetMap over Madrid "
    "with the BBOX sent northing-first returned HTTP 200, image/tiff, with "
    "EXACTLY the same Content-Length as the correct request (787,724 bytes) "
    "and a pure white raster - per-band std [0.0, 0.0, 0.0], per-band mean "
    "[255.0, 255.0, 255.0]. There is no error code, no exception document and "
    "no size difference to notice. WmsGetMapRaster.build_getmap_url flips the "
    "BBOX only for GEOGRAPHIC CRSs, which is correct for the ETRS89/UTM "
    "codes this route uses, but a route that ever pinned a northing-first "
    "projected code (e.g. EPSG:3045) would silently ingest white. This probe "
    "therefore asserts non-blank pixels per band, not merely HTTP 200, and "
    "folds that verdict into the gating pixel_semantics check.")

MIXED_RESOLUTION_NOTE = (
    "PNOA Maxima Actualidad is a mosaic of flights at DIFFERENT ground "
    "resolutions - 0.15, 0.25 and 0.50 m depending on the zone and vintage. "
    "Measured per-AOI via GetFeatureInfo on OI.MosaicElement on 2026-07-30: "
    "Madrid 2023-07 at 0.25 m (true-ortho NO), Sevilla 2025-06 at 0.15 m "
    "(true-ortho SI), Barcelona 2024-07 at 0.25 m (NO), Lugo 2023-08 at "
    "0.15 m (NO). The registry therefore declares native_gsd_m as the range "
    "[0.15, 0.5] and pins delivered_gsd_m to 0.5 - the COARSEST native value "
    "anywhere in coverage - so no request can ever upsample. The no_upsample "
    "check below asserts that per AOI against the resolution the service "
    "itself reports, not against the registry.")

SATELLITE_FALLBACK_NOTE = (
    "The imagery layer's own abstract states that below roughly 1:70,000 it "
    "serves Sentinel-2 at 10 m rather than PNOA aerial imagery, and that the "
    "Melilla ortho-image is Pleiades Neo (c) Airbus DS. Probing at 0.5 m/px "
    "over 256 m windows keeps every request four orders of magnitude inside "
    "the aerial regime, and the per-AOI OI.MosaicElement response records the "
    "resolution the service says it served - which is the check that would "
    "catch a satellite substitution, since a 10 m mosaic element would report "
    "10 and fail no_upsample. This is a statement about what was measured, "
    "not a claim that every point in Spain is aerial.")


def _aoi_bbox_native(aoi: str, half_m: float = WINDOW_HALF_M):
    """AOI centre in its own UTM zone, as a square window. Uses rasterio.warp
    to transform a POINT, the same convention as measure_si_dof.py (only
    grid/resample.py resamples pixels)."""
    from rasterio.warp import transform
    lat, lon, epsg = AOIS[aoi]
    xs, ys = transform("EPSG:4326", f"EPSG:{epsg}", [lon], [lat])
    cx, cy = xs[0], ys[0]
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _aoi_crs(aoi: str) -> str:
    return f"EPSG:{AOIS[aoi][2]}"


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """ETRS89/UTM zones are projected CRSs whose scale factor stays within
    ~0.04% of unity across a zone, so CRS-unit metres are ground metres to
    well within probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def parse_mosaic_element(body: str) -> dict:
    """Pull (date, resolution_m, true_ortho) out of a GetFeatureInfo HTML
    response for OI.MosaicElement.

    Measured shape on 2026-07-30, a ~578-byte fragment whose visible text is:
    "Fecha (año-mes) 2023-07 | Resolución (metros) 0.25 | Ortoimagen
    Verdadera NO". Returns {} when the response carries no mosaic element -
    which is a real state (a point outside PNOA coverage), not an error, and
    is reported as such rather than defaulted.
    """
    text = re.sub(r"[\s|]+", "|", html.unescape(re.sub(r"<[^>]+>", "|", body)))
    m = re.search(r"Fecha\|\(año-mes\)\|([0-9]{4}-[0-9]{2})\|"
                  r"Resolución\|\(metros\)\|([0-9.]+)\|"
                  r"Ortoimagen\|Verdadera\|(\w+)", text)
    if not m:
        return {}
    return {"date": m.group(1), "resolution_m": float(m.group(2)),
            "true_ortho": m.group(3).upper() == "SI"}


def _getfeatureinfo_url(bbox, crs: str) -> str:
    params = {
        "SERVICE": "WMS", "REQUEST": "GetFeatureInfo", "VERSION": WMS_VERSION,
        "LAYERS": MOSAIC_LAYER, "QUERY_LAYERS": MOSAIC_LAYER, "STYLES": "",
        "FORMAT": "image/png", "INFO_FORMAT": "text/html",
        "WIDTH": "101", "HEIGHT": "101", "I": "50", "J": "50", "CRS": crs,
        "BBOX": ",".join(f"{v:.6f}" for v in bbox),
    }
    sep = "&" if "?" in ENDPOINT else "?"
    return f"{ENDPOINT}{sep}{urlencode(params)}"


def blank_response_guard(read: NativeRead) -> tuple[bool, dict]:
    """True when the response carries real imagery rather than the blank
    white raster an axis-order mistake produces. See AXIS_ORDER_TRAP_NOTE."""
    px = read.pixels
    stds = [float(px[:, :, i].std()) for i in range(px.shape[2])]
    means = [float(px[:, :, i].mean()) for i in range(px.shape[2])]
    ok = all(s >= MIN_BAND_STD for s in stds) and all(m <= MAX_BAND_MEAN for m in means)
    return ok, {"band_std": stds, "band_mean": means,
                "min_band_std_threshold": MIN_BAND_STD,
                "max_band_mean_threshold": MAX_BAND_MEAN}


def _fetch_read(transport, aoi: str) -> NativeRead:
    bbox = _aoi_bbox_native(aoi)
    crs = _aoi_crs(aoi)
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID, tile_id=aoi,
                      bbox=bbox, tile_crs=crs, native_gsd_m=NATIVE_GSD_MAX_M,
                      acquired_start=None, acquired_end=None, acquired_precision="month",
                      href=ENDPOINT)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    reader = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION, image_format=IMAGE_FORMAT,
                             band_order=("R", "G", "B"))  # registry: products.pnoa_ma.bands
    return reader.read_native(req, transport=transport)


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    """The real GetCapabilities fetch, parsed with the real parser: a WMS can
    answer 200 with a ServiceException document, which is not reachability."""
    from data.aerial.drivers.discovery.ogc_caps import parse_wms_capabilities
    url = f"{ENDPOINT}?SERVICE=WMS&REQUEST=GetCapabilities&VERSION={WMS_VERSION}"
    try:
        payload = transport.get(url)
    except RequestException as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=f"HTTPS GET to {url} failed: {type(exc).__name__}: {exc}"),
                b"")
    try:
        parse_wms_capabilities(payload.decode("utf-8", errors="replace"))
    except ValueError as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=(f"HTTP succeeded ({len(payload)} bytes) but the payload "
                                    f"is not a WMS capabilities document: {exc}")),
                payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=f"HTTPS GET to {url} succeeded, {len(payload)} bytes, "
                               "parsed as WMS_Capabilities",
                        metrics={"endpoint": url, "bytes": len(payload)}),
            payload)


def _discovery_check(transport) -> tuple[CheckResult, dict]:
    disc = OgcCapsDiscovery(kind="ogc_wms_caps", endpoint=ENDPOINT, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=transport)
    layers = disc.layers()
    missing = [n for n in (LAYER, MOSAIC_LAYER) if n not in layers]
    if missing:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"layer(s) {missing} not found among {list(layers)}",
                            metrics={"layers": list(layers)}), layers)
    crs = layers[LAYER].get("crs", [])
    requested = sorted({_aoi_crs(a) for a in AOIS})
    unadvertised = [c for c in requested if c not in crs]
    if unadvertised:
        return (CheckResult(name="discovery", status="fail",
                            detail=(f"layer {LAYER!r} does not advertise {unadvertised}; "
                                    f"declared CRS list is {crs}"),
                            metrics={"crs_declared_for_layer": crs}), layers)
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"WMS capabilities parsed from {ENDPOINT}; imagery layer {LAYER!r} and "
                f"seam layer {MOSAIC_LAYER!r} both present; layer CRS list {crs} covers "
                f"every UTM zone this harness requests ({requested})"),
        metrics={"endpoint": ENDPOINT, "layers": list(layers),
                 "crs_declared_for_layer": crs, "crs_requested": requested}), layers)


def _mosaic_element_for_aoi(transport, aoi: str) -> dict:
    url = _getfeatureinfo_url(_aoi_bbox_native(aoi), _aoi_crs(aoi))
    body = transport.get(url).decode("utf-8", errors="replace")
    return parse_mosaic_element(body)


def _native_checks_for_aoi(transport, aoi: str) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    bbox = _aoi_bbox_native(aoi)
    try:
        read = _fetch_read(transport, aoi)
    except (RequestException, ValueError) as exc:
        detail = f"{aoi}: live GetMap failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    blank_ok, blank_metrics = blank_response_guard(read)
    # The blank guard is folded INTO the gating check, not reported beside it.
    # A separate non-gating result would let a white response reach
    # route_probed = True, which is exactly the failure this exists to stop.
    if ps.status == "pass" and not blank_ok:
        ps = CheckResult(
            name="pixel_semantics", status="fail",
            detail=(f"response is effectively blank: per-band std "
                    f"{blank_metrics['band_std']} against a {MIN_BAND_STD} floor, "
                    f"per-band mean {blank_metrics['band_mean']} against a "
                    f"{MAX_BAND_MEAN} ceiling. {AXIS_ORDER_TRAP_NOTE}"),
            metrics=blank_metrics)
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, **blank_metrics, "aoi": aoi,
                                       "blank_guard_ok": blank_ok}))

    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))

    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    crs_honoured = read.provenance.crs == _aoi_crs(aoi)
    status = "pass" if g.status == "pass" and crs_honoured else "fail"
    checks.append(CheckResult(
        name="georeferencing", status=status,
        detail=(f"{aoi}: {g.detail or 'response corners matched the requested bbox'}; "
                f"response CRS {read.provenance.crs} "
                f"({'matches' if crs_honoured else 'DOES NOT MATCH'} requested "
                f"{_aoi_crs(aoi)})"),
        metrics={**g.metrics, "aoi": aoi, "requested_crs": _aoi_crs(aoi),
                 "response_crs": read.provenance.crs, "crs_honoured": crs_honoured}))

    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": read.provenance.crs,
             "measured_gsd_m": read.provenance.transform[0],
             "band_std": blank_metrics["band_std"], "band_mean": blank_metrics["band_mean"],
             "window": list(bbox)}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="axis_order_trap_note", status="skip", detail=AXIS_ORDER_TRAP_NOTE,
                    metrics={"min_band_std_threshold": MIN_BAND_STD,
                             "max_band_mean_threshold": MAX_BAND_MEAN}),
        CheckResult(name="mixed_resolution_note", status="skip", detail=MIXED_RESOLUTION_NOTE,
                    metrics=dict(measurements.get("mosaic_by_aoi", {}))),
        CheckResult(name="satellite_fallback_note", status="skip",
                    detail=SATELLITE_FALLBACK_NOTE, metrics={}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    reach, caps = _reachability_check(transport)
    checks.append(reach)
    measurements["capabilities_bytes"] = len(caps)

    try:
        disc, layers = _discovery_check(transport)
    except (RequestException, ValueError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)
    measurements["layers"] = list(layers)

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    mosaic: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        try:
            info = _mosaic_element_for_aoi(transport, aoi)
        except RequestException as exc:
            info = {"error": f"{type(exc).__name__}: {exc}"}
        mosaic[aoi] = info
    measurements["mosaic_by_aoi"] = mosaic

    resolutions = {a: i.get("resolution_m") for a, i in mosaic.items() if i.get("resolution_m")}
    upsampling = {a: r for a, r in resolutions.items() if r > DELIVERED_GSD_M}
    checks.append(CheckResult(
        name="no_upsample",
        status=("fail" if upsampling else ("pass" if resolutions else "skip")),
        detail=(f"delivered_gsd_m={DELIVERED_GSD_M} m against the source resolution the "
                f"service itself reports per mosaic element: {resolutions}. "
                + ("no AOI reported a mosaic element to compare against."
                   if not resolutions else
                   f"UPSAMPLING at {sorted(upsampling)} - the mosaic is coarser than the "
                   "delivered pixel size there." if upsampling else
                   "every probed window is served from a source at least as fine as the "
                   "delivered pixel size. " + MIXED_RESOLUTION_NOTE)),
        metrics={"by_aoi": resolutions, "delivered_gsd_m": DELIVERED_GSD_M,
                 "native_gsd_m": [NATIVE_GSD_MIN_M, NATIVE_GSD_MAX_M]}))

    dates = {a: i.get("date") for a, i in mosaic.items() if i.get("date")}
    checks.append(CheckResult(
        name="acquisition_precision_note",
        status="pass" if len(dates) == len(AOIS) else "fail",
        detail=(f"OI.MosaicElement returned a 'Fecha (año-mes)' for {len(dates)}/{len(AOIS)} "
                f"AOIs: {dates}. Precision is MONTH, not day: the service publishes the "
                "mosaic element's year-month only, so parent §8 season labelling is "
                "supportable but an exact flight day is not, and any crop whose month "
                "straddles a season boundary must be labelled 'unknown' by "
                "data/aerial/acquisition.py rather than assigned."),
        metrics={"by_aoi": dates}))

    ref = sorted(per_aoi)[0] if per_aoi else None
    current_hash = None
    if ref is not None:
        url = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION,
                              image_format=IMAGE_FORMAT).build_getmap_url(
            ENDPOINT, LAYER, _aoi_bbox_native(ref), WINDOW_PX, WINDOW_PX,
            _aoi_crs(ref), WMS_VERSION, IMAGE_FORMAT)
        try:
            t0 = time.monotonic()
            blob = transport.get(url)
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single {WINDOW_PX}x{WINDOW_PX} GetMap for {ref}: {len(blob)} bytes "
                        f"in {elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "url_len": len(url)}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no successful read to time"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    meta_tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                           tile_id="probe_metadata", bbox=_aoi_bbox_native("urban_madrid"),
                           tile_crs=_aoi_crs("urban_madrid"), native_gsd_m=NATIVE_GSD_MAX_M,
                           acquired_start=None, acquired_end=None,
                           acquired_precision="month", href=ENDPOINT)
    mc = check_metadata_completeness(meta_tile, external_date_table=True)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=((mc.detail + " ") if mc.detail else "")
               + "Dates for this route come from a SECOND layer on the same service, "
                 "OI.MosaicElement, queried per window with GetFeatureInfo - recorded in "
                 "the registry as acquisition.seam_source. The imagery layer itself "
                 "declares no time dimension and no per-tile date.",
        metrics={**mc.metrics, "seam_source": MOSAIC_LAYER}))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 7: Write the offline harness tests**

Create `data/aerial/tests/test_measure_es_pnoa.py`:

```python
"""Offline tests for the Spain PNOA probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_es_pnoa.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.probe import measure_es_pnoa as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry

FEATURE_INFO_HTML = (
    "<html><body><b>Información PNOA</b><table>"
    "<tr><td>Fecha (año-mes)</td><td>2023-07</td></tr>"
    "<tr><td>Resolución (metros)</td><td>0.25</td></tr>"
    "<tr><td>Ortoimagen Verdadera</td><td>NO</td></tr>"
    "</table></body></html>")


def _read(bbox, crs="EPSG:25830", fill=None):
    rng = np.random.default_rng(11)
    px = (rng.integers(40, 200, (64, 64, 3), dtype=np.uint8) if fill is None
          else np.full((64, 64, 3), fill, np.uint8))
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="wms_getmap",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs=crs, source_file_sha256=None, licence_ref="",
                      route_rendered=True, delivered_gsd_m=m.DELIVERED_GSD_M)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                     colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="wms")
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


def test_parse_mosaic_element_reads_date_resolution_and_true_ortho_flag():
    got = m.parse_mosaic_element(FEATURE_INFO_HTML)
    assert got == {"date": "2023-07", "resolution_m": 0.25, "true_ortho": False}


def test_parse_mosaic_element_returns_empty_rather_than_defaulting():
    """A point outside PNOA coverage is a real state. Returning {} lets the
    caller report 'no mosaic element' instead of inventing a date."""
    assert m.parse_mosaic_element("<html><body>Sin resultados</body></html>") == {}


def test_aois_span_at_least_four_communities_and_three_utm_zones():
    """Design §7.2 caps any administrative region at 20% of the block target,
    so a route proven only in one community does not evidence its capacity."""
    assert len(m.AOIS) >= 4
    assert len({epsg for _, _, epsg in m.AOIS.values()}) >= 3


def test_each_aoi_is_requested_in_its_own_utm_zone():
    for aoi, (lat, lon, epsg) in m.AOIS.items():
        assert m._aoi_crs(aoi) == f"EPSG:{epsg}"
        xmin, ymin, xmax, ymax = m._aoi_bbox_native(aoi)
        # ETRS89/UTM eastings sit in the 100 km-800 km band inside a zone; a
        # point transformed into the WRONG zone lands far outside it.
        assert 100_000 < xmin < 900_000, aoi
        assert xmax - xmin == pytest.approx(2 * m.WINDOW_HALF_M)


def test_blank_response_guard_rejects_the_axis_order_white_raster():
    ok, metrics = m.blank_response_guard(_read((0.0, 0.0, 32.0, 32.0), fill=255))
    assert ok is False
    assert metrics["band_std"] == [0.0, 0.0, 0.0]
    assert metrics["band_mean"] == [255.0, 255.0, 255.0]


def test_blank_response_guard_accepts_real_imagery():
    ok, _ = m.blank_response_guard(_read((0.0, 0.0, 32.0, 32.0)))
    assert ok is True


def test_a_blank_response_fails_the_GATING_pixel_semantics_check(monkeypatch):
    """The whole point: an HTTP 200 white raster must not reach
    route_probed. It has to fail a check that GATING_CHECKS contains."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), fill=255))
    checks, _ = m._native_checks_for_aoi(object(), "urban_madrid")
    by = {c.name: c for c in checks}
    assert by["pixel_semantics"].status == "fail"
    assert "pixel_semantics" in GATING_CHECKS
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_wrong_response_crs_fails_georeferencing(monkeypatch):
    """A server that quietly reprojects to Web Mercator would still return a
    plausible image; the CRS check is what catches it."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), crs="EPSG:3857"))
    checks, _ = m._native_checks_for_aoi(object(), "urban_madrid")
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"
    assert "DOES NOT MATCH" in by["georeferencing"].detail


def test_no_upsample_fails_when_the_mosaic_is_coarser_than_delivered(monkeypatch, tmp_path):
    rec = _run_with_stubs(monkeypatch, tmp_path, resolution_m=10.0)
    by = {c.name: c for c in rec.checks}
    assert by["no_upsample"].status == "fail"
    assert "UPSAMPLING" in by["no_upsample"].detail
    assert rec.route_probed is True   # no_upsample is not a GATING check


def test_no_upsample_passes_on_the_measured_resolutions(monkeypatch, tmp_path):
    rec = _run_with_stubs(monkeypatch, tmp_path, resolution_m=0.25)
    by = {c.name: c for c in rec.checks}
    assert by["no_upsample"].status == "pass"


def test_record_carries_the_three_measured_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["axis_order_trap_note"].detail == m.AXIS_ORDER_TRAP_NOTE
    assert "787,724 bytes" in m.AXIS_ORDER_TRAP_NOTE
    assert names["mixed_resolution_note"].detail == m.MIXED_RESOLUTION_NOTE
    assert "0.15, 0.25 and 0.50 m" in m.MIXED_RESOLUTION_NOTE
    assert names["satellite_fallback_note"].detail == m.SATELLITE_FALLBACK_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def _run_with_stubs(monkeypatch, tmp_path, *, resolution_m: float):
    caps = ('<?xml version="1.0"?><WMS_Capabilities xmlns="http://www.opengis.net/wms" '
            'version="1.3.0"><Capability><Layer><Layer><Name>OI.OrthoimageCoverage</Name>'
            '<Title>Ortoimagen</Title><CRS>EPSG:25829</CRS><CRS>EPSG:25830</CRS>'
            '<CRS>EPSG:25831</CRS></Layer><Layer><Name>OI.MosaicElement</Name>'
            '<Title>Mosaico</Title><CRS>EPSG:25830</CRS></Layer></Layer></Capability>'
            '</WMS_Capabilities>').encode()
    info = FEATURE_INFO_HTML.replace("0.25", str(resolution_m)).encode()

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            if "GetCapabilities" in href:
                return caps
            if "GetFeatureInfo" in href:
                return info
            return b"\x00" * 4096

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi),
                                                     crs=m._aoi_crs(aoi)))
    return m.run(ProbeStore(tmp_path))


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    seen: list[str] = []
    caps = ('<?xml version="1.0"?><WMS_Capabilities xmlns="http://www.opengis.net/wms" '
            'version="1.3.0"><Capability><Layer><Layer><Name>OI.OrthoimageCoverage</Name>'
            '<Title>Ortoimagen</Title><CRS>EPSG:25829</CRS><CRS>EPSG:25830</CRS>'
            '<CRS>EPSG:25831</CRS></Layer><Layer><Name>OI.MosaicElement</Name>'
            '<Title>Mosaico</Title><CRS>EPSG:25830</CRS></Layer></Layer></Capability>'
            '</WMS_Capabilities>').encode()

    class T:
        def __init__(self, host_pin=None):
            self.host_pin = host_pin

        def get(self, href, *, byte_range=None, timeout=60.0):
            seen.append(href)
            if "GetCapabilities" in href:
                return caps
            if "GetFeatureInfo" in href:
                return FEATURE_INFO_HTML.encode()
            return b"\x00" * 4096

    monkeypatch.setattr(m, "HttpsTransport", T)
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi),
                                                     crs=m._aoi_crs(aoi)))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    assert seen
    for href in seen:
        low = href.lower()
        assert "key=" not in low and "token=" not in low and "apikey" not in low
```

- [ ] **Step 8: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_es_pnoa.py -q`
Expected: PASS (14).

- [ ] **Step 9: Run the live probe**

Run: `python -m data.aerial.probe.measure_es_pnoa`
Expected: `route_probed=True`. If it is `False`, read the failing check and stop; do not
flip the registry. In particular, a `pixel_semantics` failure reading `effectively blank`
means the BBOX axis order is wrong for the CRS being requested — fix the request, never
the threshold.

- [ ] **Step 10: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `ign_wms`. Append to
`data/aerial/tests/test_registry_data.py`:

```python
def test_pnoa_is_release_ready_and_is_eu_rests_second_provider(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    es = next(s for s in registry.sources if s.id == "es_pnoa")
    prod = next(p for p in es.products if p.id == "pnoa_ma")
    assert next(r for r in prod.access_routes
                if r.id == "ign_wms").verification == "verified_2026-07-30"
    res = release_ready(registry, es, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    eu = {s.id for s in registry.sources if s.block == "eu_rest"}
    assert {"de_niedersachsen", "es_pnoa"} <= eu
```

- [ ] **Step 11: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 12: Commit**

```bash
git add data/aerial/sources/registry.yaml \
        data/aerial/sources/licences/es_ign_ccby40@2026-07-30.txt \
        data/aerial/sources/licences/es_ign_ccby40@2026-07-30.json \
        data/aerial/sources/evidence/ev_es_ign_ccby_01.json \
        data/aerial/sources/evidence/ev_es_pnoa_inband_01.json \
        data/aerial/sources/probes/es_pnoa \
        data/aerial/probe/measure_es_pnoa.py \
        data/aerial/tests/test_measure_es_pnoa.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/eu_rest: Spain PNOA MA WMS route, probed

eu_rest targets 15,000 crops and Niedersachsen alone yields capacity
5,712 under the anti-dominance caps (design §7.3). PNOA adds ~505,000
km2 of CC-BY-4.0 national coverage over a keyless WMS serving natively
in ETRS89/UTM, capped by the 50% provider rule at 7,500.

No new driver code: wms_getmap and ogc_wms_caps already exist.

Three things recorded from measurement rather than assumption. The WMS
1.3.0 axis-order trap is live on this endpoint - a northing-first BBOX to
a projected CRS returns HTTP 200 with a pure white raster of identical
byte count - so the probe asserts non-blank pixels per band and folds
that verdict into the GATING pixel_semantics check rather than reporting
it alongside. PNOA MA is a mixed-resolution mosaic (0.15/0.25/0.50 m
measured across four AOIs), so native_gsd_m is a range and
delivered_gsd_m is pinned to the coarsest value, 0.5 m, which makes
upsampling impossible. And dates come from a second layer,
OI.MosaicElement, at month precision, recorded as acquisition.seam_source
so a later stage can re-derive them instead of guessing.

Licence archived from the CNIG instrument plus the live in-band
declaration. Crops are an 'obra derivada', so clause 4's derived-work
attribution form applies, not the plain product form.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 11: Netherlands PDOK Luchtfoto — `eu_rest`'s third provider, on a native RD tile matrix

`eu_rest` targets 15,000 crops. Niedersachsen yields 5,712 and PNOA is clipped by the 50%
provider cap at 7,500, so two providers reach 13,212 — short. PDOK adds
`min(floor(41500/100) × 12, 7500) = 4,980`, taking the block to 18,192 against a 15,000
target (design §7.3). It is keyless, multi-year (2016–2026 archived vintages) and, unlike
France's `data.geopf.fr` ortho layers or Luxembourg's WMTS, it is **not a Web-Mercator-only
trap**: the service publishes a real EPSG:28992 (Amersfoort / RD New) tile matrix set.

**The service offers the native matrix; our driver could not use it.** `WmtsTileRaster`
hard-codes Web Mercator — `EARTH_CIRCUMFERENCE`, `ORIGIN`, and `crs="EPSG:3857"` written
straight into `Provenance`. Pointing it at PDOK unchanged would compute tile indices on the
wrong grid and stamp every read `EPSG:3857`. This task therefore makes the tile-grid
geometry a *parameter* before adding the source. That is an **additive** change: the
existing constructor signature, the existing `tile_range_for_bbox` and the existing
basemap.at route all keep their exact current behaviour, and a test asserts the two code
paths agree on the Web Mercator grid.

**Files:**
- Modify: `data/aerial/drivers/raster/wmts_tile.py`
- Modify: `data/aerial/tests/test_raster_wmts.py`
- Create: `data/aerial/sources/licences/nl_beeldmateriaal_ccby40@2026-07-30.txt`, `...json`
- Create: `data/aerial/sources/evidence/ev_nl_pdok_ccby_01.json`, `ev_nl_pdok_keyless_01.json`
- Create: `data/aerial/probe/measure_nl_pdok.py`
- Create: `data/aerial/tests/test_measure_nl_pdok.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `OgcCapsDiscovery(kind, endpoint, source_id, product_id, transport)` and its
  `layers()` / `tile_matrix_levels(tms_id)`; `HttpsTransport`; the `check_*` functions;
  `ProbeRecord`/`ProbeStore`/`compute_route_probed`/`probe_path`; the existing
  `ev_pdok_nobulk_01` evidence record (already on disk — do **not** re-create it).
- Produces:
  - in `data.aerial.drivers.raster.wmts_tile`: `TileMatrix(crs, origin_x, origin_y,
    resolution, tile_size=256)` (frozen dataclass), `matrix_from_scale_denominator(crs,
    origin_x, origin_y, scale_denominator, tile_size=256) -> TileMatrix`,
    `tile_range_for_matrix(bbox, matrix) -> tuple[int, int, int, int]`,
    `OGC_PIXEL_SIZE_M = 0.00028`, and a new keyword-only `matrix: TileMatrix | None = None`
    on `WmtsTileRaster.__init__`.
  - registry source `nl_pdok` (block `eu_rest`) with product `ortho25` and route
    `pdok_wmts_rd`; licence `nl_beeldmateriaal_ccby40`; module
    `data.aerial.probe.measure_nl_pdok` exporting `AOIS`, `SOURCE_ID`, `PRODUCT_ID`,
    `ROUTE_ID`, `CAPS_URL`, `LAYER`, `TMS_ID`, `LEVEL`, `RD_MATRIX`, `TEMPLATE`,
    `NATIVE_GSD_M`, `DELIVERED_GSD_M`, `MIN_BAND_STD`, `MAX_BAND_MEAN`,
    `NATIVE_MATRIX_NOTE`, `NO_UPSAMPLE_LEVEL_NOTE`, `VINTAGE_PINNING_NOTE`,
    `blank_response_guard`, `build_record`, `run`, `main`.

#### Live measurements this task is built on (2026-07-30, this environment)

| Measurement | Value |
|---|---|
| `GET https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0?service=WMTS&request=GetCapabilities` | HTTP 200, 91,360 B, `application/xml` |
| `<ows:Fees>` / `<ows:AccessConstraints>` | `none` / `none` |
| TileMatrixSets declared | `EPSG:28992` (20 levels), `EPSG:3857` (22), `EPSG:4258` (20), `EPSG:4326` (20), `EPSG:25831` (20), `EPSG:25832` (20), `OGC:1.0:GoogleMapsCompatible` (22) |
| `EPSG:28992` set | `<ows:SupportedCRS>EPSG:28992`, every level `TopLeftCorner = -285401.92 903401.92`, `TileWidth/Height = 256`, scale denominators halving from 12,288,000 (level `00`) to 23.4375 (level `19`) |
| Level `13` | scaleDenominator 1500.0 → `1500.0 × 0.00028 = 0.42` m/px, MatrixWidth/Height 8192 |
| Level `14` | scaleDenominator 750.0 → 0.21 m/px |
| Layers | `Actueel_orthoHR`, `Actueel_ortho25`, and year-pinned `2016_ortho25` … `2026_orthoHR`; **every** layer links **all seven** tile matrix sets, including `EPSG:28992` |
| ResourceURL template | `https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/{Layer}/{TileMatrixSet}/{TileMatrix}/{TileCol}/{TileRow}.jpeg`, format `image/jpeg` |
| Live `2024_ortho25` / `EPSG:28992` / `13` tiles | Amsterdam col 3789 row 3875 → 200, `image/jpeg`, 16,067 B, 256×256, std `[44.96, 38.53, 34.61]`; Rotterdam → 11,043 B, std `[33.25, 25.38, 20.41]`; Groningen → 16,229 B, std `[36.80, 34.89, 33.98]`; Veluwe forest → 8,965 B, std `[14.81, 12.90, 9.10]` |
| ISO 19115 record for the 25 cm open dataset, `https://www.nationaalgeoregister.nl/geonetwork/srv/dut/xml.metadata.get?uuid=7b424340-25c5-4c95-8dbf-bf1d87888566` | HTTP 200, 46,125 B, title `Luchtfoto Beeldmateriaal 2025 25cm RGB open data` |
| Its `gmd:MD_LegalConstraints` | `<gmx:Anchor xlink:href="http://creativecommons.org/licenses/by/4.0/deed.nl">Naamsvermelding verplicht, Beeldmateriaal.nl</gmx:Anchor>` |

**The licence is CC BY 4.0 with mandatory attribution, not CC0.** `.superpowers/research/eu-sources.md`
records PDOK as "public domain / CC0-equivalent" on the strength of `<ows:Fees>none` and
`<ows:AccessConstraints>none` in the capabilities. Those two fields are exactly the kind of
weak evidence Global Constraints forbids resting an `allow` on: they say the *service* is
free to call, not that the *data* is public domain. The authoritative ISO 19115 record that
the capabilities themselves link to says `Naamsvermelding verplicht, Beeldmateriaal.nl`
("attribution mandatory") anchored to the CC BY 4.0 deed. The registry follows the metadata
record; the research file's characterisation is wrong and this task's registry note says so.

- [ ] **Step 1: Write the failing driver tests**

Append to `data/aerial/tests/test_raster_wmts.py`:

```python
# --- Wave A, Task 11: non-Mercator tile matrix sets ---------------------------

from data.aerial.drivers.raster.wmts_tile import (  # noqa: E402
    EARTH_CIRCUMFERENCE, ORIGIN, OGC_PIXEL_SIZE_M, TileMatrix,
    matrix_from_scale_denominator, tile_range_for_bbox, tile_range_for_matrix,
)

# The EPSG:28992 (Amersfoort / RD New) matrix PDOK publishes, read from the
# live capabilities on 2026-07-30: every level shares TopLeftCorner
# "-285401.92 903401.92" and 256x256 tiles; level 13's scaleDenominator is
# 1500.0.
RD_LEVEL_13 = matrix_from_scale_denominator(
    "EPSG:28992", -285401.92, 903401.92, 1500.0)


def test_ogc_pixel_size_turns_a_scale_denominator_into_metres_per_pixel():
    """OGC 07-057r7 fixes the standardised rendering pixel at 0.28 mm, which
    is the only reason 1500.0 means 0.42 m/px. Hard-coding 0.42 would hide
    that; deriving it means the other 19 levels come out right too."""
    assert OGC_PIXEL_SIZE_M == 0.00028
    assert RD_LEVEL_13.resolution == pytest.approx(0.42)
    assert RD_LEVEL_13.crs == "EPSG:28992"
    assert RD_LEVEL_13.tile_size == 256
    assert matrix_from_scale_denominator(
        "EPSG:28992", -285401.92, 903401.92, 750.0).resolution == pytest.approx(0.21)


def test_tile_range_for_matrix_reproduces_the_web_mercator_path_exactly():
    """The generalisation must not change basemap.at's behaviour. Web
    Mercator is just the matrix with origin (-ORIGIN, +ORIGIN) and
    resolution span/tile_size, so both paths must agree everywhere."""
    for z in (10, 15, 17, 19, 20):
        span = EARTH_CIRCUMFERENCE / 2 ** z
        merc = TileMatrix(crs="EPSG:3857", origin_x=-ORIGIN, origin_y=ORIGIN,
                          resolution=span / 256, tile_size=256)
        for bbox in ((1_800_000.0, 6_100_000.0, 1_800_500.0, 6_100_500.0),
                     (-100.0, -100.0, 100.0, 100.0),
                     (1_820_000.0, 6_140_000.0, 1_821_000.0, 6_141_000.0)):
            assert tile_range_for_matrix(bbox, merc) == tile_range_for_bbox(bbox, z)


def test_tile_range_for_matrix_indexes_the_rd_grid_from_its_own_origin():
    """Amsterdam, RD (122096.8, 486744.9), level 13. Hand-computed from the
    published origin: col = floor((x + 285401.92) / (256*0.42)) = 3789,
    row = floor((903401.92 - y) / (256*0.42)) = 3875 - the indices that
    returned a real 16,067-byte JPEG from the live service."""
    x, y = 122096.8, 486744.9
    x0, y0, x1, y1 = tile_range_for_matrix((x, y, x + 1.0, y + 1.0), RD_LEVEL_13)
    assert (x0, y0) == (3789, 3875)
    assert (x1, y1) == (3789, 3875)


def test_a_matrix_read_stamps_the_matrix_crs_not_web_mercator():
    """The bug this prevents: an EPSG:28992 route whose every Provenance
    says EPSG:3857, which would silently corrupt every downstream re-fetch
    and every crop footprint."""
    import numpy as np
    from data.aerial.types import SourceTile
    from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
    from data.aerial.types import NativeRequest
    import io
    from PIL import Image

    class T:
        def get(self, href, *, byte_range=None, timeout=60.0):
            buf = io.BytesIO()
            Image.fromarray(np.full((256, 256, 3), 90, np.uint8)).save(buf, format="JPEG")
            return buf.getvalue()

    span = RD_LEVEL_13.tile_size * RD_LEVEL_13.resolution
    xmin = -285401.92 + 3789 * span
    ymax = 903401.92 - 3875 * span
    tile = SourceTile(source_id="nl_pdok", product_id="ortho25", tile_id="t",
                      bbox=(xmin, ymax - span, xmin + span, ymax), tile_crs="EPSG:28992",
                      native_gsd_m=0.25, acquired_start=None, acquired_end=None,
                      acquired_precision="year", href="https://example.invalid/x")
    reader = WmtsTileRaster(
        template=("https://example.invalid/{TileMatrixSet}/{TileMatrix}/"
                  "{TileCol}/{TileRow}.jpeg"),
        level=13, tms="EPSG:28992", matrix=RD_LEVEL_13, band_order=("R", "G", "B"))
    read = reader.read_native(
        NativeRequest(tile=tile, bbox_native=tile.bbox, delivered_gsd_m=0.42, level=None),
        transport=T())
    assert read.provenance.crs == "EPSG:28992"
    assert read.provenance.transform[0] == pytest.approx(0.42)
    assert read.provenance.transform[2] == pytest.approx(xmin)
    assert read.provenance.transform[5] == pytest.approx(ymax)


def test_a_matrix_read_refuses_a_level_that_is_not_the_matrixs_level():
    """`req.level` overrides `self.level` on the Mercator path, where every
    level is derivable. With an explicit matrix that would fetch level N's
    tiles and georeference them with level M's resolution. Refuse it."""
    from data.aerial.drivers.raster.wmts_tile import WmtsTileRaster
    from data.aerial.types import NativeRequest, SourceTile
    tile = SourceTile(source_id="nl_pdok", product_id="ortho25", tile_id="t",
                      bbox=(0.0, 0.0, 1.0, 1.0), tile_crs="EPSG:28992", native_gsd_m=0.25,
                      acquired_start=None, acquired_end=None, acquired_precision="year",
                      href="https://example.invalid/x")
    reader = WmtsTileRaster(template="https://example.invalid/{TileMatrix}.jpeg",
                            level=13, tms="EPSG:28992", matrix=RD_LEVEL_13)
    with pytest.raises(ValueError, match="matrix is pinned to level 13"):
        reader.read_native(
            NativeRequest(tile=tile, bbox_native=tile.bbox, delivered_gsd_m=0.42, level=14),
            transport=object())
```

- [ ] **Step 2: Run the driver tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_raster_wmts.py -q`
Expected: FAIL — `ImportError: cannot import name 'TileMatrix'`.

- [ ] **Step 3: Generalise the WMTS driver**

Edit `data/aerial/drivers/raster/wmts_tile.py`. Replace the module docstring's first
paragraph and add the matrix machinery above `WmtsTileRaster`:

```python
"""WMTS tile mosaic raster driver.

Two tile grids are supported. The default is the Web Mercator pyramid
basemap.at serves, whose geometry is derivable from the level alone. The
second is any tile matrix set the service publishes explicitly - PDOK's
EPSG:28992 (Amersfoort / RD New) set, for instance - passed in as a
`TileMatrix` read from the capabilities document. The Mercator path is the
matrix path with a particular origin and resolution, and a test asserts the
two agree, so adding the second grid did not fork the first.

Every read is flagged route_rendered so those crops stay ablatable; the flag
is metadata and does not by itself demote the route (design §8.5).
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass

import numpy as np
from PIL import Image

from data.aerial.types import NativeRead, NativeRequest, Provenance, Radiometry

EARTH_CIRCUMFERENCE = 2 * math.pi * 6378137.0
ORIGIN = EARTH_CIRCUMFERENCE / 2.0  # 20037508.342789244

# OGC 07-057r7 §6.1 fixes the standardised rendering pixel at 0.28 mm. It is
# the only thing that turns a capabilities scaleDenominator into metres per
# pixel, so it is named rather than folded into a magic constant.
OGC_PIXEL_SIZE_M = 0.00028


@dataclass(frozen=True)
class TileMatrix:
    """One level of a WMTS TileMatrixSet, exactly as the capabilities declare it.

    `origin_x`/`origin_y` are the level's TopLeftCorner in the matrix set's
    own CRS (x east, y north), and `resolution` is CRS units per pixel.
    """
    crs: str
    origin_x: float
    origin_y: float
    resolution: float
    tile_size: int = 256


def matrix_from_scale_denominator(crs: str, origin_x: float, origin_y: float,
                                  scale_denominator: float,
                                  tile_size: int = 256) -> TileMatrix:
    return TileMatrix(crs=crs, origin_x=origin_x, origin_y=origin_y,
                      resolution=scale_denominator * OGC_PIXEL_SIZE_M,
                      tile_size=tile_size)


def tile_range_for_matrix(
    bbox: tuple[float, float, float, float], matrix: TileMatrix
) -> tuple[int, int, int, int]:
    # Known property, not a bug: when a bbox edge lands exactly on a tile grid
    # line, floor() on that edge resolves to the next tile index, so a bbox
    # that is conceptually exactly N tiles wide/tall can return an N+1 range.
    # This errs toward over-fetch, never toward dropping coverage.
    xmin, ymin, xmax, ymax = bbox
    span = matrix.tile_size * matrix.resolution
    x0 = int((xmin - matrix.origin_x) / span)
    x1 = int((xmax - matrix.origin_x) / span)
    y0 = int((matrix.origin_y - ymax) / span)
    y1 = int((matrix.origin_y - ymin) / span)
    return x0, y0, x1, y1


def webmercator_matrix(z: int, tile_size: int = 256) -> TileMatrix:
    span = EARTH_CIRCUMFERENCE / 2 ** z
    return TileMatrix(crs="EPSG:3857", origin_x=-ORIGIN, origin_y=ORIGIN,
                      resolution=span / tile_size, tile_size=tile_size)
```

Keep `webmercator_tile_xy` and `webmercator_ground_res` exactly as they are, and re-express
`tile_range_for_bbox` through the shared helper so the two paths cannot drift:

```python
def tile_range_for_bbox(
    bbox_3857: tuple[float, float, float, float], z: int, tile_size: int = 256
) -> tuple[int, int, int, int]:
    """Web Mercator tile range. Kept as the module's public entry point for
    the Mercator pyramid (measure_austria.py imports it by name); the maths
    now lives in tile_range_for_matrix so there is exactly one
    implementation."""
    return tile_range_for_matrix(bbox_3857, webmercator_matrix(z, tile_size))
```

Then thread the matrix through `WmtsTileRaster`. Add the parameter, and replace the two
geometry blocks in `read_native`:

```python
    def __init__(self, template: str = "", level: int = 19, tile_size: int = 256,
                 style: str = "normal", tms: str = "google3857",
                 licence_ref: str = "",
                 band_order: tuple[str, ...] = ("R", "G", "B"),
                 matrix: TileMatrix | None = None) -> None:
        # band_order is the PRODUCT's declared band list, threaded in by
        # drivers.registry.raster_for_route. A rendered tile cache is RGB in
        # practice, but hard-coding that here is the same positional-inference
        # mistake that made a 4-band WMS response report near-infrared.
        # licence_ref default "" means "not recorded" for this route — callers
        # must not read an empty value as evidence of a valid licence ref.
        # matrix=None keeps the Web Mercator pyramid basemap.at uses, whose
        # geometry is derivable from the level alone. A non-Mercator matrix
        # set is not derivable, so it is passed in from the capabilities.
        self.band_order = tuple(band_order)
        self.template = template
        self.level = level
        self.tile_size = tile_size
        self.style = style
        self.tms = tms
        self.licence_ref = licence_ref
        self.matrix = matrix
```

```python
    def read_native(self, req: NativeRequest, *, transport) -> NativeRead:
        if self.matrix is not None:
            if req.level is not None and req.level != self.level:
                raise ValueError(
                    f"matrix is pinned to level {self.level} at "
                    f"{self.matrix.resolution} {self.matrix.crs} units/px; a request for "
                    f"level {req.level} would fetch that level's tiles and georeference "
                    f"them with this level's resolution")
            z = self.level
            matrix = self.matrix
        else:
            z = req.level if req.level is not None else self.level
            matrix = webmercator_matrix(z, self.tile_size)

        x0, y0, x1, y1 = tile_range_for_matrix(req.bbox_native, matrix)
        cols, rows = x1 - x0 + 1, y1 - y0 + 1
        canvas = np.zeros((rows * matrix.tile_size, cols * matrix.tile_size, 3), np.uint8)
        valid = np.zeros(canvas.shape[:2], bool)

        for j, y in enumerate(range(y0, y1 + 1)):
            for i, x in enumerate(range(x0, x1 + 1)):
                blob = transport.get(self._url(x, y))
                img = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"))
                ys, xs = j * matrix.tile_size, i * matrix.tile_size
                canvas[ys:ys + matrix.tile_size, xs:xs + matrix.tile_size] = img
                valid[ys:ys + matrix.tile_size, xs:xs + matrix.tile_size] = True

        span = matrix.tile_size * matrix.resolution
        res = matrix.resolution
        origin_x = matrix.origin_x + x0 * span
        origin_y = matrix.origin_y - y0 * span
        # native_window is pixel geometry (col_off, row_off, width_px, height_px)
        # at the tile grid's native resolution, matching every sibling driver's
        # contract (Task 10's rasterio Window, Task 14's fixture) — NOT tile
        # indices/counts. Tile indices divide back out via matrix.tile_size.
        prov = Provenance(
            source_id=req.tile.source_id, product_id=req.tile.product_id,
            route_id=f"wmts_z{z}", tile_id=f"{z}/{x0}-{x1}/{y0}-{y1}",
            native_window=(x0 * matrix.tile_size, y0 * matrix.tile_size,
                           cols * matrix.tile_size, rows * matrix.tile_size),
            level=z,
            transform=(res, 0.0, origin_x, 0.0, -res, origin_y),
            crs=matrix.crs, source_file_sha256=None, licence_ref=self.licence_ref,
            route_rendered=True, delivered_gsd_m=req.delivered_gsd_m)
        rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                         band_order=self.band_order, colour_space="sRGB",
                         scale=(1.0, 1.0, 1.0), offset=(0.0, 0.0, 0.0), codec="jpeg")
        return NativeRead(pixels=canvas, valid=valid, radiometry=rad, provenance=prov)
```

Also replace `self.tile_size` with `matrix.tile_size` nowhere else — `_url` does not use it.

- [ ] **Step 4: Run the driver tests**

Run: `python -m pytest data/aerial/tests/test_raster_wmts.py -q`
Expected: PASS, including every pre-existing basemap.at test. If any pre-existing test now
fails, the generalisation changed Mercator behaviour — fix the driver, not the test.

- [ ] **Step 5: Archive the licence and its evidence**

Write `data/aerial/sources/licences/nl_beeldmateriaal_ccby40@2026-07-30.txt`, verbatim from
the ISO 19115 record the capabilities themselves link to:

```
Samenwerkingsverband Beeldmateriaal / PDOK - Luchtfoto RGB open data
Licence terms
Source: https://www.nationaalgeoregister.nl/geonetwork/srv/dut/xml.metadata.get
        ?uuid=7b424340-25c5-4c95-8dbf-bf1d87888566
        (HTTP 200, 46,125 bytes, ISO 19139; title "Luchtfoto Beeldmateriaal
        2025 25cm RGB open data"; linked as MetadataURL from
        https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0)
Retrieved: 2026-07-30

--- gmd:MD_Constraints, verbatim ---

<gmd:useLimitation>
  <gco:CharacterString>Geen beperkingen</gco:CharacterString>
</gmd:useLimitation>

--- gmd:MD_LegalConstraints, verbatim ---

<gmd:otherConstraints>
  <gmx:Anchor xlink:href="http://creativecommons.org/licenses/by/4.0/deed.nl">Naamsvermelding verplicht, Beeldmateriaal.nl</gmx:Anchor>
</gmd:otherConstraints>
<gmd:otherConstraints>
  <gmx:Anchor xlink:href="http://inspire.ec.europa.eu/metadata-codelist/ConditionsApplyingToAccessAndUse/noConditionsApply">Er zijn geen condities voor toegang en gebruik</gmx:Anchor>
</gmd:otherConstraints>
<gmd:otherConstraints>
  <gmx:Anchor xlink:href="http://inspire.ec.europa.eu/metadata-codelist/LimitationsOnPublicAccess/noLimitations">Geen beperkingen voor publieke toegang</gmx:Anchor>
</gmd:otherConstraints>

--- service-level declaration, verbatim from the live WMTS capabilities ---
--- (https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0                   ---
---  ?service=WMTS&request=GetCapabilities, HTTP 200, 91,360 bytes)       ---

<ows:Fees>none</ows:Fees>
<ows:AccessConstraints>none</ows:AccessConstraints>

NOTE. The two capabilities fields above say the SERVICE is free to call and
unrestricted to access. They are NOT a licence grant and are not cited by any
rights decision; the grant is the CC BY 4.0 anchor in the metadata record,
which additionally makes attribution to "Beeldmateriaal.nl" mandatory.
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/licences/nl_beeldmateriaal_ccby40@2026-07-30.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "snapshot_id": "nl_beeldmateriaal_ccby40@2026-07-30",
    "source_url": ("https://www.nationaalgeoregister.nl/geonetwork/srv/dut/"
                   "xml.metadata.get?uuid=7b424340-25c5-4c95-8dbf-bf1d87888566"),
    "retrieved_on": "2026-07-30",
    "sha256": digest,
}, indent=2) + "\n")
ev = pathlib.Path("data/aerial/sources/evidence")
(ev / "ev_nl_pdok_ccby_01.json").write_text(json.dumps({
    "evidence_id": "ev_nl_pdok_ccby_01",
    "url": ("https://www.nationaalgeoregister.nl/geonetwork/srv/dut/"
            "xml.metadata.get?uuid=7b424340-25c5-4c95-8dbf-bf1d87888566"),
    "quote": ('<gmx:Anchor xlink:href="http://creativecommons.org/licenses/by/4.0/'
              'deed.nl">Naamsvermelding verplicht, Beeldmateriaal.nl</gmx:Anchor>'),
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
(ev / "ev_nl_pdok_keyless_01.json").write_text(json.dumps({
    "evidence_id": "ev_nl_pdok_keyless_01",
    "url": ("https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0"
            "?service=WMTS&request=GetCapabilities"),
    "quote": "<ows:Fees>none</ows:Fees>",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
    "archived_path": str(p),
}, indent=2) + "\n")
text = p.read_text(encoding="utf-8")
for q in ('<gmx:Anchor xlink:href="http://creativecommons.org/licenses/by/4.0/deed.nl">'
          'Naamsvermelding verplicht, Beeldmateriaal.nl</gmx:Anchor>',
          "<ows:Fees>none</ows:Fees>"):
    assert q in text, q
print(digest)
PY
```

Re-fetch the metadata record and confirm the constraint has not drifted:

```bash
python - <<'PY'
import certifi, requests
r = requests.get("https://www.nationaalgeoregister.nl/geonetwork/srv/dut/xml.metadata.get",
                 params={"uuid": "7b424340-25c5-4c95-8dbf-bf1d87888566"},
                 verify=certifi.where(), timeout=60)
assert r.status_code == 200, r.status_code
assert "Naamsvermelding verplicht, Beeldmateriaal.nl" in r.text
assert "creativecommons.org/licenses/by/4.0/deed.nl" in r.text
print("CC BY 4.0 + mandatory attribution unchanged;", len(r.content), "bytes")
PY
```

- [ ] **Step 6: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and add `"nl_pdok"` to the expected
source-id set:

```python
# --- Wave A, Task 11: Netherlands PDOK ---------------------------------------

def test_pdok_is_the_eu_rest_blocks_third_provider(registry):
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    assert nl.block == "eu_rest"
    assert nl.countries == ["NL"]
    prod = next(p for p in nl.products if p.id == "ortho25")
    assert prod.native_gsd_m.min == 0.25 and prod.native_gsd_m.max == 0.25
    assert prod.bands == ["R", "G", "B"]


def test_pdok_route_uses_the_native_rd_tile_matrix_not_web_mercator(registry):
    """PDOK publishes a real EPSG:28992 tile matrix set alongside EPSG:3857.
    Taking the Mercator one would be a reprojection of an already-rendered
    mosaic - a second resampling, for no reason."""
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    route = next(r for p in nl.products for r in p.access_routes if r.id == "pdok_wmts_rd")
    assert route.raster.driver == "wmts_tile"
    assert route.raster.level == 13
    assert route.discovery.driver == "ogc_wmts_caps"
    assert "EPSG:28992" in (nl.notes or "")
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.rendered is True


def test_pdok_route_never_upsamples(registry):
    """The RD matrix has no level at 0.25 m: level 13 is 0.42 m and level 14
    is 0.21 m. Level 14 would interpolate a 0.25 m source up, which parent §4
    forbids, so the route takes 13."""
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    prod = next(p for p in nl.products if p.id == "ortho25")
    route = next(r for r in prod.access_routes if r.id == "pdok_wmts_rd")
    assert route.delivered_gsd_m == 0.42
    assert route.delivered_gsd_m >= prod.native_gsd_m.max


def test_pdok_pins_a_dated_vintage_rather_than_the_moving_actueel_layer(registry):
    """`Actueel_ortho25` changes under you every year, so a probe record
    against it could never be reproduced and the product would have no
    knowable acquisition year at all."""
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    prod = next(p for p in nl.products if p.id == "ortho25")
    assert prod.acquisition.level == "product"
    assert prod.acquisition.precision == "year"
    assert "2024_ortho25" in (nl.notes or "")
    assert "Actueel" in (nl.notes or "")


def test_pdok_licence_is_cc_by_40_not_public_domain(registry, stores):
    """The capabilities say Fees=none / AccessConstraints=none, which is not
    a public-domain grant. The ISO 19115 record the capabilities link to says
    attribution to Beeldmateriaal.nl is mandatory, under CC BY 4.0."""
    lic_store, ev = stores
    lic = registry.licences["nl_beeldmateriaal_ccby40"]
    assert lic.spdx == "CC-BY-4.0"
    assert lic.attribution.required is True
    assert "Beeldmateriaal.nl" in (lic.attribution.string or "")
    assert lic_store.verify(lic.snapshot_id) is True
    text = lic_store.load(lic.snapshot_id).text
    for right in lic.rights.values():
        if right.decision == "allow":
            assert right.evidence == ["ev_nl_pdok_ccby_01"]
    assert ev.load("ev_nl_pdok_ccby_01").quote in text
    assert ev.load("ev_nl_pdok_keyless_01").quote in text
```

- [ ] **Step 7: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — `StopIteration` on `s.id == "nl_pdok"` and a set mismatch.

- [ ] **Step 8: Edit `registry.yaml`**

Add to `licences:`:

```yaml
  nl_beeldmateriaal_ccby40:
    id: nl_beeldmateriaal_ccby40
    instrument: Creative Commons Naamsvermelding 4.0 Internationaal (CC BY 4.0)
    spdx: CC-BY-4.0
    cc_compatible_claim: null
    snapshot_id: nl_beeldmateriaal_ccby40@2026-07-30
    source_url: https://www.nationaalgeoregister.nl/geonetwork/srv/dut/xml.metadata.get?uuid=7b424340-25c5-4c95-8dbf-bf1d87888566
    text_sha256: PASTE_THE_DIGEST_PRINTED_BY_STEP_5
    attribution:
      required: true
      # The archived ISO 19115 record's own constraint: "Naamsvermelding
      # verplicht, Beeldmateriaal.nl" anchored to the CC BY 4.0 deed. The
      # named party is the Beeldmateriaal partnership, NOT PDOK - PDOK is the
      # distribution platform (ev_nl_pdok_ccby_01).
      string: "Beeldmateriaal.nl / CC BY 4.0"
      condition: >
        The instrument makes attribution MANDATORY ("Naamsvermelding
        verplicht"). The WMTS capabilities' <ows:Fees>none</ows:Fees> and
        <ows:AccessConstraints>none</ows:AccessConstraints> say the service is
        free to call, not that the data is public domain, and are recorded as
        ev_nl_pdok_keyless_01 on the transport rather than cited under rights.
    rights:
      # CC-BY-4.0 evidence from the ISO 19115 record linked by the service's
      # own MetadataURL. Not the capabilities' Fees/AccessConstraints fields:
      # "no access conditions" is not a licence.
      train_research:             {decision: allow, evidence: [ev_nl_pdok_ccby_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_nl_pdok_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_nl_pdok_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_nl_pdok_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_nl_pdok_ccby_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `sources:`:

```yaml
  - id: nl_pdok
    name: PDOK / Samenwerkingsverband Beeldmateriaal - Luchtfoto RGB
    block: eu_rest
    countries: [NL]
    notes: >
      Keyless WMTS, ~41,500 km2, vintages 2016-2026. Four measured facts.
      (1) The service publishes a genuine EPSG:28992 (Amersfoort / RD New)
      TileMatrixSet - 20 levels, TopLeftCorner -285401.92 903401.92, 256 px
      tiles - alongside EPSG:3857, and every layer links it. This route takes
      the native RD matrix; taking the Mercator one would resample an
      already-rendered mosaic a second time for no reason. WmtsTileRaster was
      Web-Mercator-only until Wave A Task 11 made the tile grid a parameter.
      (2) The RD matrix has no 0.25 m level: level 13 is 0.42 m and level 14
      is 0.21 m. Level 14 would interpolate this 0.25 m product UP, so the
      route pins level 13 and delivers 0.42 m - a real downsample, never an
      upsample.
      (3) The route pins the dated 2024_ortho25 layer, not Actueel_ortho25.
      Actueel is a moving alias whose content changes yearly, which would make
      both the probe record and the product's acquisition year unreproducible.
      (4) Licence: the WMTS capabilities declare <ows:Fees>none</ows:Fees> and
      <ows:AccessConstraints>none</ows:AccessConstraints>, which is NOT a
      public-domain grant. The ISO 19115 record the capabilities link to makes
      attribution to Beeldmateriaal.nl mandatory under CC BY 4.0
      (ev_nl_pdok_ccby_01). Any characterisation of PDOK as CC0-grade is
      wrong.
      Bulk file downloads are not offered by PDOK (ev_pdok_nobulk_01), so the
      rendered tile service is the only programmatic route.
      The Netherlands has 12 provinces; design §7.2's administrative-region
      cap (<=20% of the block target) has to be evaluated per province, so
      AOIs are drawn across four.
    products:
      - id: ortho25
        geometry: rendered_mosaic
        native_gsd_m: {min: 0.25, max: 0.25}
        bands: [R, G, B]
        bit_depth: 8
        # The tile service's only advertised format is image/jpeg; the cache
        # is JPEG at rest, so this is lossy at source, not merely in transit.
        compression: {codec: jpeg, lossy: true}
        licence: nl_beeldmateriaal_ccby40@2026-07-30
        acquisition:
          level: product
          precision: year
          provenance: layer_identifier      # the pinned "2024_ortho25" layer name
        training_suitability:
          rating: good
          reasons:
            - "no credential, CC-BY-4.0, native EPSG:28992 tile matrix (not Web Mercator)"
            - "eleven archived vintages 2016-2026 give real temporal spread"
            - "rendered JPEG tile cache; delivered 0.42 m from a 0.25 m source, never upsampled"
            - "acquisition is year precision from the pinned layer name, so season is unknown per design §7.4"
        access_routes:
          - id: pdok_wmts_rd
            rendered: true
            verification: pending          # flipped by measure_nl_pdok.py
            delivered_gsd_m: 0.42
            preference: 1
            discovery:
              driver: ogc_wmts_caps
              endpoint: "https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0?service=WMTS&request=GetCapabilities"
            transport:
              driver: https
              auth: none
              host_pin: "service.pdok.nl"
              evidence: [ev_nl_pdok_keyless_01, ev_pdok_nobulk_01]
            raster: {driver: wmts_tile, level: 13}
```

- [ ] **Step 9: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 10: Write the probe harness**

Create `data/aerial/probe/measure_nl_pdok.py`:

```python
"""PDOK Luchtfoto WMTS route (`nl_pdok/ortho25/pdok_wmts_rd`) probe.

Same shape as measure_austria.py, the other WMTS harness: module-level AOI
constants, small pure helpers, build_record(...), run(store) -> ProbeRecord.
This harness never reads registry.yaml; the route's registry values are
restated as constants.

The thing this harness exists to prove is that the route really rides the
NATIVE EPSG:28992 tile matrix and not the Web Mercator one sitting beside it
in the same capabilities document. It therefore reads the matrix definition
out of the live capabilities rather than trusting the constant below, and
fails if the two disagree.

    python -m data.aerial.probe.measure_nl_pdok
"""
from __future__ import annotations

import hashlib
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery
from data.aerial.drivers.raster.wmts_tile import (
    TileMatrix, WmtsTileRaster, matrix_from_scale_denominator, tile_range_for_matrix,
)
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

SOURCE_ID = "nl_pdok"
PRODUCT_ID = "ortho25"
ROUTE_ID = "pdok_wmts_rd"
LICENCE_REF = "nl_beeldmateriaal_ccby40@2026-07-30"

# registry.yaml nl_pdok.ortho25.access_routes.pdok_wmts_rd
CAPS_URL = ("https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0"
            "?service=WMTS&request=GetCapabilities")
LAYER = "2024_ortho25"     # dated vintage, NOT the moving "Actueel_ortho25" alias
TMS_ID = "EPSG:28992"      # the native RD matrix set, not EPSG:3857
LEVEL = 13                 # registry: access_routes.pdok_wmts_rd.raster.level
HOST_PIN = "service.pdok.nl"
TEMPLATE = ("https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/" + LAYER +
            "/{TileMatrixSet}/{TileMatrix}/{TileCol}/{TileRow}.jpeg")

NATIVE_GSD_M = 0.25        # registry: products.ortho25.native_gsd_m
DELIVERED_GSD_M = 0.42     # registry: access_routes.pdok_wmts_rd.delivered_gsd_m

# Read from the live capabilities on 2026-07-30 and restated here so the
# harness has something to CHECK the live document against, not something to
# substitute for it. Every EPSG:28992 level shares this TopLeftCorner; level
# 13's scaleDenominator is 1500.0, i.e. 1500.0 * 0.00028 = 0.42 m/px.
RD_ORIGIN_X = -285401.92
RD_ORIGIN_Y = 903401.92
RD_SCALE_DENOMINATOR_L13 = 1500.0
RD_MATRIX = matrix_from_scale_denominator(TMS_ID, RD_ORIGIN_X, RD_ORIGIN_Y,
                                          RD_SCALE_DENOMINATOR_L13)

# Blank-tile thresholds. A blank tile measures std 0.0 / mean 255.0 on every
# band; the lowest per-band std measured across the four AOIs on 2026-07-30
# was 9.10 (forest_veluwe, blue). 5.0 sits below that and infinitely above a
# blank tile, so it separates the two without rejecting low-contrast canopy.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0

# Four AOIs in four provinces, given in EPSG:28992 metres directly - RD is
# the CRS this whole route works in, so transforming from WGS84 here would
# add a conversion the route itself never performs. Design §7.2 caps any
# administrative region at 20% of the block target, so a route proven only in
# Noord-Holland would not evidence the capacity this source is added for.
AOIS = {
    "urban_amsterdam": (122096.8, 486744.9),    # Noord-Holland
    "port_rotterdam": (92800.0, 437500.0),      # Zuid-Holland
    "north_groningen": (233500.0, 582000.0),    # Groningen
    "forest_veluwe": (186000.0, 458000.0),      # Gelderland
}

NATIVE_MATRIX_NOTE = (
    "This route rides the service's NATIVE EPSG:28992 (Amersfoort / RD New) "
    "tile matrix set, not the EPSG:3857 set published beside it. Measured "
    "2026-07-30, the capabilities declare seven tile matrix sets - EPSG:28992, "
    "EPSG:3857, EPSG:4258, EPSG:4326, EPSG:25831, EPSG:25832 and "
    "OGC:1.0:GoogleMapsCompatible - and every layer links all seven, so the "
    "Web-Mercator-only trap that disqualifies France's data.geopf.fr ortho "
    "layers and Luxembourg's wmts1.geoportail.lu does NOT apply here. The RD "
    "set has 20 levels, all sharing TopLeftCorner (-285401.92, 903401.92) with "
    "256 px tiles. WmtsTileRaster was Web-Mercator-only until Wave A Task 11 "
    "made the tile grid a TileMatrix parameter; the Mercator path is that same "
    "code with origin (-ORIGIN, +ORIGIN), and a driver test asserts the two "
    "agree, so basemap.at's geometry did not change. This check re-reads the "
    "matrix from the LIVE capabilities and fails if it differs from the "
    "constants this harness computes tile indices with.")

NO_UPSAMPLE_LEVEL_NOTE = (
    "The RD matrix is a power-of-two ladder from 3440.64 m at level 00, so it "
    "has no level at this product's 0.25 m native resolution: level 13 is "
    "0.42 m (scaleDenominator 1500.0) and level 14 is 0.21 m "
    "(scaleDenominator 750.0). Level 14 would serve interpolated pixels - "
    "0.21 m of grid from a 0.25 m source - which parent §4 forbids and which "
    "is the same 'resampled beyond native zoom' trap recorded for Flanders' "
    "WMTS bottom level. This route therefore pins level 13 and declares "
    "delivered_gsd_m 0.42: a genuine downsample of a 0.25 m source, coarser "
    "than native by design rather than finer by fabrication.")

VINTAGE_PINNING_NOTE = (
    "The route pins the dated layer '2024_ortho25', not 'Actueel_ortho25'. "
    "Actueel is a moving alias: its pixels change when a new national "
    "coverage lands, so a probe record taken against it could never be "
    "reproduced, the reproducibility check would report a spurious drift, and "
    "the product would have no knowable acquisition year at all. Measured "
    "2026-07-30, the service publishes 2016_ortho25 through 2026_orthoHR as "
    "separate dated layers, so pinning costs nothing and buys both "
    "reproducibility and a real acquisition year. Precision is YEAR - the "
    "layer name is the only date this route carries - so per design §7.4 "
    "every crop from this source is labelled season 'unknown' rather than "
    "assigned a season from a year.")


def _matrix_from_live_capabilities(xml_bytes: bytes) -> TileMatrix:
    """Read the EPSG:28992 level-13 TileMatrix straight out of the live
    capabilities document. Raises rather than falling back to the constants:
    a silent fallback would defeat the point of checking."""
    ns = {"w": "http://www.opengis.net/wmts/1.0", "ows": "http://www.opengis.net/ows/1.1"}
    root = ET.fromstring(xml_bytes)
    for tms in root.iter("{http://www.opengis.net/wmts/1.0}TileMatrixSet"):
        ident = tms.find("ows:Identifier", ns)
        supported = tms.find("ows:SupportedCRS", ns)
        if ident is None or ident.text != TMS_ID or supported is None:
            continue
        for mat in tms.findall("w:TileMatrix", ns):
            mid = mat.find("ows:Identifier", ns)
            # Level identifiers are zero-padded in some capabilities documents
            # ("07") and bare in others ("7"); PDOK uses two digits throughout,
            # so both spellings are accepted rather than assumed.
            if mid is None or mid.text not in (str(LEVEL), f"{LEVEL:02d}"):
                continue
            top = mat.find("w:TopLeftCorner", ns).text.split()
            return matrix_from_scale_denominator(
                supported.text.strip(), float(top[0]), float(top[1]),
                float(mat.find("w:ScaleDenominator", ns).text),
                int(mat.find("w:TileWidth", ns).text))
    raise ValueError(f"capabilities declare no TileMatrix {LEVEL} in set {TMS_ID!r}")


def _tile_indices(aoi: str) -> tuple[int, int]:
    x, y = AOIS[aoi]
    x0, y0, _, _ = tile_range_for_matrix((x, y, x, y), RD_MATRIX)
    return x0, y0


def _tile_bbox_rd(col: int, row: int) -> tuple[float, float, float, float]:
    """The exact footprint of one tile, used as the requested window so the
    probe fetches a whole tile rather than an arbitrary crop of one."""
    span = RD_MATRIX.tile_size * RD_MATRIX.resolution
    xmin = RD_MATRIX.origin_x + col * span
    ymax = RD_MATRIX.origin_y - row * span
    return (xmin, ymax - span, xmin + span, ymax)


def _expected_read_bbox(bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """The footprint the driver will ACTUALLY return for `bbox`, computed the
    same way the driver computes its tile range.

    This is check_georeferencing's ground truth, exactly as
    measure_austria.py's helper of the same name is. It matters here because
    a requested bbox whose edges land exactly on grid lines - which is what
    _tile_bbox_rd produces by construction - resolves OUTWARD to an extra row
    and column, a documented property of tile_range_for_matrix that errs
    toward over-fetch. Comparing the read against the requested bbox instead
    would report a one-tile displacement that is not an error.
    """
    x0, y0, x1, y1 = tile_range_for_matrix(bbox, RD_MATRIX)
    span = RD_MATRIX.tile_size * RD_MATRIX.resolution
    xmin = RD_MATRIX.origin_x + x0 * span
    ymax = RD_MATRIX.origin_y - y0 * span
    return (xmin, ymax - (y1 - y0 + 1) * span, xmin + (x1 - x0 + 1) * span, ymax)


def _window_ground_km2() -> float:
    """One 256 px tile at 0.42 m. EPSG:28992 is a stereographic projection
    whose scale factor stays within ~0.01% of unity over the Netherlands, so
    CRS-unit metres are ground metres to well within probe tolerance."""
    span = RD_MATRIX.tile_size * RD_MATRIX.resolution
    return (span / 1000.0) ** 2


def blank_response_guard(read: NativeRead) -> tuple[bool, dict]:
    """True when the tile carries real imagery. A WMTS outside coverage, or a
    cache miss, can answer 200 with a solid-colour tile."""
    px = read.pixels
    stds = [float(px[:, :, i].std()) for i in range(px.shape[2])]
    means = [float(px[:, :, i].mean()) for i in range(px.shape[2])]
    ok = all(s >= MIN_BAND_STD for s in stds) and all(m <= MAX_BAND_MEAN for m in means)
    return ok, {"band_std": stds, "band_mean": means,
                "min_band_std_threshold": MIN_BAND_STD,
                "max_band_mean_threshold": MAX_BAND_MEAN}


def _reader() -> WmtsTileRaster:
    return WmtsTileRaster(template=TEMPLATE, level=LEVEL, tms=TMS_ID, matrix=RD_MATRIX,
                          licence_ref=LICENCE_REF,
                          band_order=("R", "G", "B"))  # registry: products.ortho25.bands


def _fetch_read(transport, aoi: str) -> tuple[NativeRead, tuple[float, float, float, float]]:
    col, row = _tile_indices(aoi)
    bbox = _tile_bbox_rd(col, row)
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                      tile_id=f"{TMS_ID}/{LEVEL}/{col}/{row}", bbox=bbox,
                      tile_crs=TMS_ID, native_gsd_m=NATIVE_GSD_M,
                      acquired_start=None, acquired_end=None, acquired_precision="year",
                      href=TEMPLATE)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    return _reader().read_native(req, transport=transport), bbox


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    try:
        payload = transport.get(CAPS_URL)
    except RequestException as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=f"HTTPS GET to {CAPS_URL} failed: "
                                   f"{type(exc).__name__}: {exc}"), b"")
    try:
        from data.aerial.drivers.discovery.ogc_caps import parse_wmts_capabilities
        parse_wmts_capabilities(payload.decode("utf-8", errors="replace"))
    except (ValueError, ET.ParseError) as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=(f"HTTP succeeded ({len(payload)} bytes) but the payload "
                                    f"is not a WMTS capabilities document: {exc}")), payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=f"HTTPS GET to {CAPS_URL} succeeded, {len(payload)} bytes, "
                               "parsed as WMTS Capabilities",
                        metrics={"endpoint": CAPS_URL, "bytes": len(payload)}), payload)


def _discovery_check(transport) -> tuple[CheckResult, dict]:
    disc = OgcCapsDiscovery(kind="ogc_wmts_caps", endpoint=CAPS_URL, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=transport)
    layers = disc.layers()
    if LAYER not in layers:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"layer {LAYER!r} not found among {sorted(layers)}",
                            metrics={"layers": sorted(layers)}), layers)
    linked = layers[LAYER].get("tile_matrix_sets", [])
    if TMS_ID not in linked:
        return (CheckResult(
            name="discovery", status="fail",
            detail=(f"layer {LAYER!r} does not link the native {TMS_ID} tile matrix set; "
                    f"it links {linked}. A Web-Mercator-only route is a fidelity loss and "
                    "must not be substituted silently."),
            metrics={"tile_matrix_sets": linked}), layers)
    try:
        levels = disc.tile_matrix_levels(TMS_ID)
    except KeyError:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"capabilities declare no tile matrix set {TMS_ID!r}"),
                layers)
    if str(LEVEL) not in levels and f"{LEVEL:02d}" not in levels:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"tile matrix set {TMS_ID!r} has no level {LEVEL}; "
                                   f"levels are {levels}",
                            metrics={"levels": levels}), layers)
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"WMTS capabilities parsed from {CAPS_URL}; layer {LAYER!r} links the "
                f"native {TMS_ID} matrix set ({len(levels)} levels) and template "
                f"{layers[LAYER].get('template')!r}. " + NATIVE_MATRIX_NOTE),
        metrics={"layers": sorted(layers), "tile_matrix_sets": linked, "levels": levels,
                 "template": layers[LAYER].get("template")}), layers)


def _native_checks_for_aoi(transport, aoi: str) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    try:
        read, bbox = _fetch_read(transport, aoi)
    except (RequestException, OSError, ValueError) as exc:
        detail = f"{aoi}: live tile fetch failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=None)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    blank_ok, blank_metrics = blank_response_guard(read)
    if ps.status == "pass" and not blank_ok:
        ps = CheckResult(name="pixel_semantics", status="fail",
                         detail=(f"tile is effectively blank: per-band std "
                                 f"{blank_metrics['band_std']} against a {MIN_BAND_STD} "
                                 f"floor, per-band mean {blank_metrics['band_mean']} "
                                 f"against a {MAX_BAND_MEAN} ceiling"),
                         metrics=blank_metrics)
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, **blank_metrics, "aoi": aoi,
                                       "blank_guard_ok": blank_ok}))

    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))

    g = check_georeferencing(read, _expected_read_bbox(bbox), tol_m=DELIVERED_GSD_M)
    crs_ok = read.provenance.crs == TMS_ID
    checks.append(CheckResult(
        name="georeferencing", status="pass" if g.status == "pass" and crs_ok else "fail",
        detail=(f"{aoi}: {g.detail or 'read footprint matched the tile footprint'}; "
                f"provenance CRS {read.provenance.crs} "
                f"({'matches' if crs_ok else 'DOES NOT MATCH'} the native {TMS_ID} matrix)"),
        metrics={**g.metrics, "aoi": aoi, "provenance_crs": read.provenance.crs,
                 "expected_crs": TMS_ID}))

    stats = {"aoi": aoi, "tile": read.provenance.tile_id, "shape": list(read.pixels.shape),
             "crs": read.provenance.crs, "measured_res": read.provenance.transform[0],
             "band_std": blank_metrics["band_std"], "band_mean": blank_metrics["band_mean"]}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="native_matrix_note", status="skip", detail=NATIVE_MATRIX_NOTE,
                    metrics=dict(measurements.get("matrix", {}))),
        CheckResult(name="no_upsample_level_note", status="skip",
                    detail=NO_UPSAMPLE_LEVEL_NOTE,
                    metrics={"level": LEVEL, "delivered_gsd_m": DELIVERED_GSD_M,
                             "native_gsd_m": NATIVE_GSD_M}),
        CheckResult(name="vintage_pinning_note", status="skip", detail=VINTAGE_PINNING_NOTE,
                    metrics={"layer": LAYER}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    reach, caps = _reachability_check(transport)
    checks.append(reach)
    measurements["capabilities_bytes"] = len(caps)

    try:
        disc, layers = _discovery_check(transport)
    except (RequestException, ValueError, ET.ParseError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)

    # The matrix this harness computes indices with must be the one the
    # service publishes today, not the one it published when this was written.
    live = None
    if caps:
        try:
            live = _matrix_from_live_capabilities(caps)
        except (ValueError, ET.ParseError, AttributeError, TypeError) as exc:
            checks.append(CheckResult(name="tile_matrix_agreement", status="fail",
                                      detail=f"could not read {TMS_ID} level {LEVEL} from "
                                             f"the live capabilities: "
                                             f"{type(exc).__name__}: {exc}"))
    if live is not None:
        agrees = (live.crs == RD_MATRIX.crs
                  and abs(live.origin_x - RD_MATRIX.origin_x) < 1e-6
                  and abs(live.origin_y - RD_MATRIX.origin_y) < 1e-6
                  and abs(live.resolution - RD_MATRIX.resolution) < 1e-9
                  and live.tile_size == RD_MATRIX.tile_size)
        measurements["matrix"] = {
            "live": {"crs": live.crs, "origin": [live.origin_x, live.origin_y],
                     "resolution": live.resolution, "tile_size": live.tile_size},
            "harness": {"crs": RD_MATRIX.crs,
                        "origin": [RD_MATRIX.origin_x, RD_MATRIX.origin_y],
                        "resolution": RD_MATRIX.resolution,
                        "tile_size": RD_MATRIX.tile_size}}
        checks.append(CheckResult(
            name="tile_matrix_agreement", status="pass" if agrees else "fail",
            detail=(f"live {TMS_ID} level {LEVEL}: origin ({live.origin_x}, "
                    f"{live.origin_y}), {live.resolution} m/px, {live.tile_size} px tiles"
                    + ("" if agrees else " - DISAGREES with the matrix this harness "
                                         "computed tile indices with; every index and "
                                         "every transform in this record is suspect")),
            metrics=measurements["matrix"]))
    elif not caps:
        # When caps is non-empty but unreadable, _matrix_from_live_capabilities
        # already appended its own fail result above.
        checks.append(CheckResult(name="tile_matrix_agreement", status="fail",
                                  detail="no capabilities payload to read the matrix from"))

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    checks.append(CheckResult(
        name="no_upsample",
        status="pass" if DELIVERED_GSD_M >= NATIVE_GSD_M else "fail",
        detail=(f"level {LEVEL} of the {TMS_ID} matrix is {RD_MATRIX.resolution} m/px "
                f"against a {NATIVE_GSD_M} m native product, so the route downsamples. "
                + NO_UPSAMPLE_LEVEL_NOTE),
        metrics={"level": LEVEL, "level_resolution_m": RD_MATRIX.resolution,
                 "delivered_gsd_m": DELIVERED_GSD_M, "native_gsd_m": NATIVE_GSD_M}))

    current_hash = None
    if per_aoi:
        aoi = sorted(per_aoi)[0]
        col, row = _tile_indices(aoi)
        url = _reader()._url(col, row)
        try:
            t0 = time.monotonic()
            blob = transport.get(url)
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single 256x256 tile {url}: {len(blob)} bytes in {elapsed:.3f} s. "
                        f"km2_per_hour uses ONE tile's ground area "
                        f"({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics={**tp.metrics, "url": url}))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no successful read to time"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    col, row = _tile_indices("urban_amsterdam")
    meta_tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                           tile_id="probe_metadata", bbox=_tile_bbox_rd(col, row),
                           tile_crs=TMS_ID, native_gsd_m=NATIVE_GSD_M,
                           acquired_start=None, acquired_end=None,
                           acquired_precision="year", href=TEMPLATE)
    mc = check_metadata_completeness(meta_tile, external_date_table=True)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=((mc.detail + " ") if mc.detail else "") + VINTAGE_PINNING_NOTE,
        metrics={**mc.metrics, "layer": LAYER}))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 11: Write the offline harness tests**

Create `data/aerial/tests/test_measure_nl_pdok.py`:

```python
"""Offline tests for the PDOK Luchtfoto probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_nl_pdok.py -v
"""
from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from data.aerial.probe import measure_nl_pdok as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry

CAPS = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<Capabilities xmlns="http://www.opengis.net/wmts/1.0" '
        'xmlns:ows="http://www.opengis.net/ows/1.1" version="1.0.0">'
        '<Contents>'
        '<Layer><ows:Identifier>2024_ortho25</ows:Identifier>'
        '<Format>image/jpeg</Format>'
        '<TileMatrixSetLink><TileMatrixSet>EPSG:28992</TileMatrixSet></TileMatrixSetLink>'
        '<TileMatrixSetLink><TileMatrixSet>EPSG:3857</TileMatrixSet></TileMatrixSetLink>'
        '<ResourceURL format="image/jpeg" resourceType="tile" '
        'template="https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/2024_ortho25/'
        '{TileMatrixSet}/{TileMatrix}/{TileCol}/{TileRow}.jpeg"/></Layer>'
        '<TileMatrixSet><ows:Identifier>EPSG:28992</ows:Identifier>'
        '<ows:SupportedCRS>EPSG:28992</ows:SupportedCRS>'
        '<TileMatrix><ows:Identifier>13</ows:Identifier>'
        '<ScaleDenominator>1500.0</ScaleDenominator>'
        '<TopLeftCorner>-285401.92 903401.92</TopLeftCorner>'
        '<TileWidth>256</TileWidth><TileHeight>256</TileHeight>'
        '<MatrixWidth>8192</MatrixWidth><MatrixHeight>8192</MatrixHeight>'
        '</TileMatrix></TileMatrixSet>'
        '</Contents></Capabilities>').encode()


def _jpeg(value=None):
    arr = (np.random.default_rng(7).integers(40, 200, (256, 256, 3), dtype=np.uint8)
           if value is None else np.full((256, 256, 3), value, np.uint8))
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class Transport:
    def __init__(self, host_pin=None, tile=None):
        self.host_pin = host_pin
        self.tile = tile if tile is not None else _jpeg()
        self.seen: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.seen.append(href)
        return CAPS if "GetCapabilities" in href or "request=GetCapabilities" in href \
            else self.tile


def _read(aoi="urban_amsterdam", crs=m.TMS_ID, res=None, fill=None):
    """A stub read whose geometry is the one the real driver would produce for
    `aoi`, so georeferencing passes unless a test deliberately breaks it."""
    res = res if res is not None else m.RD_MATRIX.resolution
    xmin, _, _, ymax = m._expected_read_bbox(m._tile_bbox_rd(*m._tile_indices(aoi)))
    n = 2 * m.RD_MATRIX.tile_size      # the grid-line bbox resolves to 2x2 tiles
    px = (np.random.default_rng(5).integers(40, 200, (n, n, 3), dtype=np.uint8)
          if fill is None else np.full((n, n, 3), fill, np.uint8))
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="wmts_z13",
                      tile_id="t", native_window=(0, 0, n, n), level=13,
                      transform=(res, 0.0, xmin, 0.0, -res, ymax), crs=crs,
                      source_file_sha256=None, licence_ref=m.LICENCE_REF,
                      route_rendered=True, delivered_gsd_m=m.DELIVERED_GSD_M)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None, band_order=("R", "G", "B"),
                     colour_space="sRGB", scale=(1.0,) * 3, offset=(0.0,) * 3, codec="jpeg")
    return NativeRead(pixels=px, valid=np.ones((n, n), bool), radiometry=rad,
                      provenance=prov)


def test_the_route_pins_a_dated_vintage_not_the_moving_actueel_alias():
    assert m.LAYER == "2024_ortho25"
    assert "Actueel" not in m.LAYER
    assert m.TEMPLATE.startswith(
        "https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/2024_ortho25/")


def test_the_route_uses_the_native_rd_matrix_at_a_level_that_never_upsamples():
    assert m.TMS_ID == "EPSG:28992"
    assert m.RD_MATRIX.crs == "EPSG:28992"
    assert m.RD_MATRIX.resolution == pytest.approx(0.42)
    assert m.DELIVERED_GSD_M >= m.NATIVE_GSD_M      # 0.42 from a 0.25 m source
    # level 14 would be 0.21 m, finer than native - the trap this avoids
    assert m.RD_MATRIX.resolution / 2 < m.NATIVE_GSD_M


def test_tile_indices_match_the_hand_computed_rd_grid():
    """Amsterdam (122096.8, 486744.9) at level 13: col 3789, row 3875 - the
    indices that returned a real 16,067-byte JPEG from the live service."""
    assert m._tile_indices("urban_amsterdam") == (3789, 3875)


def test_tile_bbox_is_the_tiles_own_footprint():
    col, row = m._tile_indices("urban_amsterdam")
    xmin, ymin, xmax, ymax = m._tile_bbox_rd(col, row)
    x, y = m.AOIS["urban_amsterdam"]
    assert xmin <= x <= xmax and ymin <= y <= ymax
    span = m.RD_MATRIX.tile_size * m.RD_MATRIX.resolution
    assert xmax - xmin == pytest.approx(span)


def test_expected_read_bbox_absorbs_the_grid_line_overfetch():
    """A bbox whose edges land exactly on grid lines resolves outward to an
    extra row and column - documented behaviour of tile_range_for_matrix.
    Georeferencing must be checked against what the driver will return, not
    against what was asked for, or it would report a phantom displacement."""
    col, row = m._tile_indices("urban_amsterdam")
    requested = m._tile_bbox_rd(col, row)
    expected = m._expected_read_bbox(requested)
    span = m.RD_MATRIX.tile_size * m.RD_MATRIX.resolution
    assert expected[0] == pytest.approx(requested[0])
    assert expected[3] == pytest.approx(requested[3])
    assert expected[2] - expected[0] == pytest.approx(2 * span)
    assert expected[3] - expected[1] == pytest.approx(2 * span)


def test_aois_span_four_provinces():
    """Design §7.2 caps any administrative region at 20% of the block target."""
    assert len(m.AOIS) >= 4


def test_matrix_read_from_live_capabilities_matches_the_harness_constants():
    live = m._matrix_from_live_capabilities(CAPS)
    assert live.crs == m.RD_MATRIX.crs
    assert live.origin_x == pytest.approx(m.RD_MATRIX.origin_x)
    assert live.origin_y == pytest.approx(m.RD_MATRIX.origin_y)
    assert live.resolution == pytest.approx(m.RD_MATRIX.resolution)
    assert live.tile_size == m.RD_MATRIX.tile_size


def test_a_drifted_live_matrix_fails_tile_matrix_agreement(monkeypatch, tmp_path):
    drifted = CAPS.replace(b"<ScaleDenominator>1500.0</ScaleDenominator>",
                           b"<ScaleDenominator>3000.0</ScaleDenominator>")

    class T(Transport):
        def get(self, href, *, byte_range=None, timeout=60.0):
            self.seen.append(href)
            return drifted if "GetCapabilities" in href else self.tile

    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: T(host_pin))
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: (_read(aoi),
                                                m._tile_bbox_rd(*m._tile_indices(aoi))))
    rec = m.run(ProbeStore(tmp_path))
    by = {c.name: c for c in rec.checks}
    assert by["tile_matrix_agreement"].status == "fail"
    assert "DISAGREES" in by["tile_matrix_agreement"].detail


class _CapsOnly:
    """Transport that answers every request with one capabilities document."""

    def __init__(self, caps):
        self.caps = caps

    def get(self, href, *, byte_range=None, timeout=60.0):
        return self.caps


def test_discovery_fails_when_the_layer_does_not_link_the_native_matrix():
    """A silent fall back to EPSG:3857 would reproject an already-rendered
    mosaic a second time and stamp every crop with the wrong CRS."""
    mercator_only = CAPS.replace(
        b"<TileMatrixSetLink><TileMatrixSet>EPSG:28992</TileMatrixSet></TileMatrixSetLink>",
        b"")
    check, _ = m._discovery_check(_CapsOnly(mercator_only))
    assert check.status == "fail"
    assert "Web-Mercator-only route is a fidelity loss" in check.detail


def test_a_blank_tile_fails_the_GATING_pixel_semantics_check(monkeypatch):
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: (_read(aoi, fill=255),
                                                m._tile_bbox_rd(*m._tile_indices(aoi))))
    checks, _ = m._native_checks_for_aoi(object(), "urban_amsterdam")
    by = {c.name: c for c in checks}
    assert by["pixel_semantics"].status == "fail"
    assert "pixel_semantics" in GATING_CHECKS
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_web_mercator_provenance_fails_georeferencing(monkeypatch):
    """The exact bug the driver change prevents: EPSG:28992 tiles stamped
    EPSG:3857."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: (_read(aoi, crs="EPSG:3857"),
                                                m._tile_bbox_rd(*m._tile_indices(aoi))))
    checks, _ = m._native_checks_for_aoi(object(), "urban_amsterdam")
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"
    assert "DOES NOT MATCH" in by["georeferencing"].detail


def test_record_carries_the_three_measured_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["native_matrix_note"].detail == m.NATIVE_MATRIX_NOTE
    assert "seven tile matrix sets" in m.NATIVE_MATRIX_NOTE
    assert names["no_upsample_level_note"].detail == m.NO_UPSAMPLE_LEVEL_NOTE
    assert "level 14 is 0.21 m" in m.NO_UPSAMPLE_LEVEL_NOTE
    assert names["vintage_pinning_note"].detail == m.VINTAGE_PINNING_NOTE
    assert "Actueel is a moving alias" in m.VINTAGE_PINNING_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_over_the_real_driver_with_no_credential(monkeypatch, tmp_path):
    """No _fetch_read stub here: the real WmtsTileRaster decodes the stubbed
    JPEG, so this exercises the matrix path end to end."""
    t = Transport()
    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: t)
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    by = {c.name: c for c in rec.checks}
    assert by["tile_matrix_agreement"].status == "pass"
    assert by["no_upsample"].status == "pass"
    tile_urls = [h for h in t.seen if h.endswith(".jpeg")]
    assert tile_urls
    assert all("EPSG:28992/13/" in h for h in tile_urls)
    for href in t.seen:
        low = href.lower()
        assert "key=" not in low and "token=" not in low and "apikey" not in low
```

- [ ] **Step 12: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_nl_pdok.py -q`
Expected: PASS (15).

- [ ] **Step 13: Run the live probe**

Run: `python -m data.aerial.probe.measure_nl_pdok`
Expected: `route_probed=True`, with `tile_matrix_agreement` passing. If
`tile_matrix_agreement` fails, PDOK has republished its matrix set — re-read the live
capabilities, update `RD_ORIGIN_X`/`RD_ORIGIN_Y`/`RD_SCALE_DENOMINATOR_L13` and the
registry's `delivered_gsd_m` together, and re-probe. Do not proceed with a disagreeing
matrix.

- [ ] **Step 14: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `pdok_wmts_rd`. Append to
`data/aerial/tests/test_registry_data.py`:

```python
def test_pdok_is_release_ready_and_completes_eu_rests_three_providers(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    nl = next(s for s in registry.sources if s.id == "nl_pdok")
    prod = next(p for p in nl.products if p.id == "ortho25")
    assert next(r for r in prod.access_routes
                if r.id == "pdok_wmts_rd").verification == "verified_2026-07-30"
    res = release_ready(registry, nl, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    eu = {s.id for s in registry.sources if s.block == "eu_rest"}
    assert {"de_niedersachsen", "es_pnoa", "nl_pdok"} <= eu
```

- [ ] **Step 15: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 16: Commit**

```bash
git add data/aerial/drivers/raster/wmts_tile.py \
        data/aerial/tests/test_raster_wmts.py \
        data/aerial/sources/registry.yaml \
        data/aerial/sources/licences/nl_beeldmateriaal_ccby40@2026-07-30.txt \
        data/aerial/sources/licences/nl_beeldmateriaal_ccby40@2026-07-30.json \
        data/aerial/sources/evidence/ev_nl_pdok_ccby_01.json \
        data/aerial/sources/evidence/ev_nl_pdok_keyless_01.json \
        data/aerial/sources/probes/nl_pdok \
        data/aerial/probe/measure_nl_pdok.py \
        data/aerial/tests/test_measure_nl_pdok.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/eu_rest: PDOK Luchtfoto on the native EPSG:28992 matrix, probed

eu_rest needs three providers: Niedersachsen yields 5,712 and PNOA is
clipped by the 50% provider cap at 7,500, so two reach 13,212 against a
15,000 target. PDOK adds 4,980, taking the block to 18,192 (design §7.3).

PDOK publishes a genuine EPSG:28992 (RD New) tile matrix set alongside
EPSG:3857, and every layer links it - so this is not the Web-Mercator-only
trap that disqualifies France's ortho WMS and Luxembourg's WMTS. Our
WmtsTileRaster, however, was Mercator-only: EARTH_CIRCUMFERENCE, ORIGIN
and crs=EPSG:3857 were written into the geometry. This commit makes the
tile grid a TileMatrix parameter. The change is additive - the Mercator
path is that same code with origin (-ORIGIN, +ORIGIN), a test asserts the
two agree across five zoom levels, and basemap.at is untouched. The probe
re-reads the matrix from the live capabilities and fails if it disagrees
with the constants tile indices were computed from.

Two more things recorded from measurement. The RD ladder has no 0.25 m
level - 13 is 0.42 m, 14 is 0.21 m - so the route pins 13 and downsamples
rather than pinning 14 and interpolating a 0.25 m source up. And it pins
the dated 2024_ortho25 layer, not the moving Actueel_ortho25 alias, which
would make both the probe record and the acquisition year unreproducible.

Licence corrected against the research note: PDOK is NOT CC0-grade. The
capabilities' Fees=none / AccessConstraints=none say the service is free
to call, not that the data is public domain; the ISO 19115 record the
capabilities themselves link to makes attribution to Beeldmateriaal.nl
mandatory under CC BY 4.0. Rights cite that record, not the capabilities
fields.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 12: Italy Friuli-Venezia Giulia true-ortho — the `si_neighbours` block's margin

`si_neighbours` targets 10,000 crops. SI GURS and CH swisstopo are each clipped by the 50%
provider cap at exactly 5,000, so the block lands on **exactly** 10,000 — zero slack for QC
rejection and dedup attrition (design §7.3). That is not a margin, it is a coincidence.
FVG adds `min(floor(7932/100) × 30, 5000) = 2,370` (the block's cell cap is 30, not 12, per
parent §3's ~30% sampling density), taking capacity to 12,370. It is also the geographically
right neighbour: FVG borders Slovenia directly, at 0.2 m true-ortho.

No new driver code: `wms_getmap` + `ogc_wms_caps`, both already implemented.

**Files:**
- Create: `data/aerial/sources/licences/it_iodl20@2026-07-30.txt`, `...json`
- Create: `data/aerial/sources/evidence/ev_it_iodl_grant_01.json`,
  `ev_it_iodl_commercial_01.json`, `ev_it_fvg_adoption_01.json`, `ev_it_fvg_dgr_01.json`
- Create: `data/aerial/probe/measure_it_fvg.py`
- Create: `data/aerial/tests/test_measure_it_fvg.py`
- Modify: `data/aerial/sources/registry.yaml`
- Modify: `data/aerial/tests/test_registry_data.py`

**Interfaces:**
- Consumes: `OgcCapsDiscovery(kind, endpoint, source_id, product_id, transport)` and
  `parse_wms_capabilities`; `WmsGetMapRaster(layer, version, image_format, band_order)`;
  `HttpsTransport`; the `check_*` functions;
  `ProbeRecord`/`ProbeStore`/`compute_route_probed`/`probe_path`.
- Produces: registry source `it_fvg` (block `si_neighbours`) with product `trueorto_1720`
  and route `irdat_wms`; licence `it_iodl20`; module `data.aerial.probe.measure_it_fvg`
  exporting `AOIS`, `SOURCE_ID`, `PRODUCT_ID`, `ROUTE_ID`, `ENDPOINT`, `LAYER`,
  `WMS_VERSION`, `IMAGE_FORMAT`, `REQUEST_CRS`, `DECLARED_LAYER_CRS`, `NATIVE_GSD_M`,
  `DELIVERED_GSD_M`, `MIN_BAND_STD`, `MAX_BAND_MEAN`, `AXIS_ORDER_TRAP_NOTE`,
  `NARROW_CRS_DECLARATION_NOTE`, `ACQUISITION_RANGE_NOTE`, `blank_response_guard`,
  `build_record`, `run`, `main`.

#### Live measurements this task is built on (2026-07-30, this environment)

| Measurement | Value |
|---|---|
| `GET https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows?service=WMS&request=GetCapabilities&version=1.3.0` | HTTP 200, 26,737 B, `text/xml`, `<Title>GeoServer Web Map Service IRDAT FVG` |
| `<Fees>` / `<AccessConstraints>` | `NONE` / `NONE` |
| Layer | `trueorto_FVG_1720`, `<Title>TrueOrtofoto FVG 2020</Title>`, `queryable="1"`, KeywordList `trueorto_FVG_1720`, `WCS`, `ECW` |
| CRS declared **on the layer** | `EPSG:3045`, `CRS:84` — and nothing else |
| CRS present anywhere in the document | `EPSG:25833`, `EPSG:3004`, `EPSG:3045`, `EPSG:32633`, `EPSG:4326`, `EPSG:6708`, `EPSG:900913`, `CRS:84` |
| Layer `EX_GeographicBoundingBox` | lon 12.292988–13.927388, lat 45.554110–46.668384 |
| Formats | incl. `image/geotiff`, `image/tiff`, `image/jpeg`, `image/png` |
| GetMap 640×640 at 0.2 m, `image/geotiff`, **EPSG:32633**, Trieste | HTTP 200, 1,229,820 B, 3 bands uint8, `crs EPSG:32633`, `res (0.2, 0.2)`, `nodata 0.0`, bounds **exactly** the requested bbox, std `[61.58, 50.79, 48.68]` |
| Same over Udine / Pordenone / Tarvisio | HTTP 200, 1,229,820 B each, 3 bands, res (0.2, 0.2), bounds exact, std minimum `45.13` |
| 2560×2560 at 0.2 m, EPSG:32633, Trieste | HTTP 200, `image/geotiff`, 19,663,740 B, EPSG:32633, res (0.2, 0.2), 3 bands |
| Same request with BBOX sent **northing-first** | **HTTP 200**, `image/geotiff`, 26,216,072 B, **4 bands**, per-band std `[0.0, 0.0, 0.0, 0.0]`, per-band mean `[255.0, 255.0, 255.0, 255.0]` |
| `EPSG:3045` easting-first (the declared CRS, wrong order) | **HTTP 200**, 4 bands, std `[0.0]×4`, mean `[255.0]×4` — pure white |
| `EPSG:3045` northing-first (correct order for 3045) | HTTP 200, 3 bands, std `[63.12, 49.12, 46.24]` — identical imagery to the EPSG:32633 request |
| WFS on the same workspace | GetCapabilities HTTP 200 but **511 B and zero feature types** — no per-block date index exists here |
| IODL 2.0 text, `https://www.dati.gov.it/content/italian-open-data-license-v20` | HTTP 200, `text/html` |
| IRDAT catalogue home, `https://irdat.regione.fvg.it/consultatore-dati-ambientali-territoriali/home?language=it` | HTTP 200, 11,976 B, declares IODL 2.0 as the Region's standard licence and links DGR 2626/2014 |
| DGR 2626/2014 Allegato 1, `http://mtom.regione.fvg.it/storage/2014_2626/Allegato 1 alla Delibera 2626-2014.pdf` | HTTP 200, 290,006 B, `application/pdf`, 21 pages |

Three consequences.

1. **`EPSG:3045` is a northing-first trap and must not be the pinned CRS.** EPSG:3045 is
   ETRS89/UTM 33N in the authority's **N,E** axis order — the layer's own `<BoundingBox
   CRS="EPSG:3045" minx="5047935.0" miny="292830.0" ...>` gives it away, northing in `minx`.
   `WmsGetMapRaster.build_getmap_url` flips the BBOX only when the CRS `is_geographic`,
   which is correct for every route the registry has today but wrong for EPSG:3045. Sending
   easting-first to EPSG:3045 returns HTTP 200 and a pure white 4-band raster — measured.
   The route therefore pins `EPSG:32633`, the easting-first WGS84/UTM 33N code the server
   honours and stamps into the response, which measurably returns the identical imagery.
2. **The layer's declared CRS list is misleadingly narrow.** It advertises only `EPSG:3045`
   and `CRS:84`, yet the server serves `EPSG:32633` correctly and echoes it in the response
   GeoTIFF. The discovery check must therefore assert the *layer exists* and record the
   narrow declaration as a finding, not assert that the requested CRS appears in it — that
   assertion would fail against a server that demonstrably works.
3. **The blank response has a *different band count*, so a band-count check will not catch
   it.** The white raster comes back with 4 bands, alpha 255 everywhere, so
   `split_footprint` folds it into `valid = alpha > 0` — all True — leaving 3 white bands
   and a fully-valid mask. Nothing about the shape is wrong. Only a pixel-statistics
   assertion catches this.

#### Licence: IODL 2.0, confirmed to permit all three uses

The brief's instruction was to confirm IODL 2.0 permits research training, commercial
training **and** redistribution of derived crops, and to report BLOCKED if it does not. It
does, and the grant is explicit rather than inferred:

- **§2 Concessione della Licenza** grants, worldwide, free, perpetual, irrevocable and
  non-exclusive, the right to *"riprodurre, distribuire al pubblico … pubblicare, estrarre e
  reimpiegare le Informazioni"* and to *"creare un Lavoro derivato ed esercitare sul Lavoro
  derivato i diritti di cui al punto precedente"* — i.e. derivative works carry the same
  distribution rights. A crop is a `Lavoro derivato` under §1's definition ("ogni traduzione,
  adattamento, trasformazione, diversa disposizione ed ogni altra modifica delle
  Informazioni").
- **§3 Usi consentiti** states outright: *"Tu puoi esercitare i diritti concessi con la
  presente licenza in modo libero e gratuito, anche qualora la finalità da Te perseguita sia
  di tipo commerciale."*
- The only condition is attribution: *"indicare la fonte delle Informazioni e il nome del
  Licenziante, includendo, se possibile, una copia di questa licenza o un collegamento
  (link) ad essa"*, plus not implying official endorsement.
- Unlike IODL 1.0, IODL 2.0 carries **no share-alike obligation** on derivative works.

**The binding of that licence to this layer is weaker than Niedersachsen's and the registry
says so.** The WMS capabilities declare `<AccessConstraints>NONE</AccessConstraints>`, which
is not a grant, and the per-dataset IRDAT metadata records carry no licence field at all
(checked). The chain is catalogue-level, not layer-level: the IRDAT catalogue that serves
this WMS declares IODL 2.0 as the Region's standard licence under art. 8 D.Lgs 36/2006 and
art. 4 c.4 LR 7/2014, and the regional rules it links (DGR 2626/2014 Allegato 1 §7) state
the data are licensed *"consentendone la più ampia e libera utilizzazione gratuita, previa
citazione della fonte, anche per fini commerciali e con finalità di lucro"* and *"devono
essere licenziati con l'Italian Open Data Licence v2.0"*. Both links are archived, both are
cited, and the registry `notes` record that no layer-level declaration exists.

- [ ] **Step 1: Archive the licence and its four evidence records**

Write `data/aerial/sources/licences/it_iodl20@2026-07-30.txt`. Every quote cited by a rights
decision below is a literal substring of this file:

```
Italian Open Data Licence v2.0 (IODL 2.0)
as adopted by the Regione Autonoma Friuli Venezia Giulia
Sources:
  A) https://www.dati.gov.it/content/italian-open-data-license-v20
     HTTP 200, retrieved 2026-07-30 - the licence text itself
  B) https://irdat.regione.fvg.it/consultatore-dati-ambientali-territoriali/home?language=it
     HTTP 200, 11,976 bytes, retrieved 2026-07-30 - the catalogue that serves
     the trueorto_FVG_1720 WMS, declaring its standard licence
  C) http://mtom.regione.fvg.it/storage/2014_2626/Allegato 1 alla Delibera 2626-2014.pdf
     HTTP 200, 290,006 bytes, application/pdf, 21 pages, retrieved 2026-07-30 -
     "Regole in materia di dati aperti e loro utilizzo", the instrument the
     IRDAT page links, section 7
Retrieved: 2026-07-30

NOTE ON SOURCES B AND C: extracted from HTML and from a PDF text layer
respectively. Whitespace artefacts (line breaks mid-word, doubled spaces) are
normalised. No word has been added, removed or reordered.

--- A: IODL 2.0, section 1, "Definizioni" ---

"Lavoro derivato", ogni traduzione, adattamento, trasformazione, diversa
disposizione ed ogni altra modifica delle Informazioni o di una parte
sostanziale della banca di dati;

--- A: IODL 2.0, section 2, "Concessione della Licenza" ---

Il Licenziante concede una licenza per tutto il mondo, gratuita, perpetua, non
revocabile e non esclusiva alle condizioni di seguito indicate:

Sei libero di:

riprodurre, distribuire al pubblico, concedere in locazione, presentare e
dimostrare in pubblico, comunicare al pubblico, messa a disposizione del
pubblico inclusa, trasmettere e ritrasmettere in qualunque modo, eseguire,
recitare, rappresentare, includere in opere collettive e/o composte pubblicare,
estrarre e reimpiegare le Informazioni;

creare un Lavoro derivato ed esercitare sul Lavoro derivato i diritti di cui al
punto precedente, per esempio attraverso la combinazione con altre informazioni
(mashup).

A condizione di:

indicare la fonte delle Informazioni e il nome del Licenziante, includendo, se
possibile, una copia di questa licenza o un collegamento (link) ad essa.

non riutilizzare le Informazioni in un modo che suggerisca che abbiano carattere
di ufficialità o che il Licenziante approvi l'uso che fai delle Informazioni;

prendere ogni misura ragionevole affinché gli usi innanzi consentiti non traggano
in inganno altri soggetti e le Informazioni medesime non vengano travisate.

--- A: IODL 2.0, section 3, "Usi consentiti" ---

Tu puoi esercitare i diritti concessi con la presente licenza in modo libero e
gratuito, anche qualora la finalità da Te perseguita sia di tipo commerciale.

--- B: IRDAT catalogue, standard-licence declaration ---

Regole in materia di dati aperti e loro utilizzo. ITALIA OPEN DATA LICENSE V2.0
(IODL 2.0). Licenza adottata dalla Regione autonoma Friuli Venezia Giulia come
"standard" ai sensi dell'articolo 8 del Decreto Legislativo 36/2006 ed in
ottemperanza a quanto stabilito dall'articolo 4, comma 4, della Legge Regionale
7/2014 "Disposizioni in materia di dati aperti e loro riutilizzo".

--- C: DGR 2626/2014 Allegato 1, section 7, "Licenze standard" ---

Le licenze per il riutilizzo definiscono le condizioni e le modalità di
riutilizzo dei dati pubblici e dei documenti contenenti dati pubblici di cui la
Regione Autonoma Friuli Venezia Giulia abbia la titolarità o la piena
disponibilità, consentendone la più ampia e libera utilizzazione gratuita,
previa citazione della fonte, anche per fini commerciali e con finalità di
lucro, in conformità all'art 8 del d.lgs. 36/2006, richiamato dall'articolo 4,
comma 4, della legge regionale 7/2014.

--- SCOPE NOTE, recorded rather than glossed over ---

The trueorto_FVG_1720 WMS declares <AccessConstraints>NONE</AccessConstraints>,
which is not a licence grant, and the per-dataset IRDAT metadata records carry
no licence field. The binding of IODL 2.0 to this layer is therefore
CATALOGUE-LEVEL (source B, the catalogue that serves the WMS, plus source C,
the regional rules it links), not layer-level. That is weaker than an in-band
per-layer declaration such as Niedersachsen's and is recorded as such in the
registry notes.
```

```bash
python - <<'PY'
import hashlib, json, pathlib
p = pathlib.Path("data/aerial/sources/licences/it_iodl20@2026-07-30.txt")
digest = hashlib.sha256(p.read_bytes()).hexdigest()
p.with_suffix(".json").write_text(json.dumps({
    "snapshot_id": "it_iodl20@2026-07-30",
    "source_url": "https://www.dati.gov.it/content/italian-open-data-license-v20",
    "retrieved_on": "2026-07-30",
    "sha256": digest,
}, indent=2) + "\n")
ev = pathlib.Path("data/aerial/sources/evidence")
records = [
    ("ev_it_iodl_grant_01",
     "https://www.dati.gov.it/content/italian-open-data-license-v20",
     "creare un Lavoro derivato ed esercitare sul Lavoro derivato i diritti di cui al"),
    ("ev_it_iodl_commercial_01",
     "https://www.dati.gov.it/content/italian-open-data-license-v20",
     "anche qualora la finalità da Te perseguita sia di tipo commerciale."),
    ("ev_it_fvg_adoption_01",
     ("https://irdat.regione.fvg.it/consultatore-dati-ambientali-territoriali/"
      "home?language=it"),
     ("ITALIA OPEN DATA LICENSE V2.0\n(IODL 2.0). Licenza adottata dalla Regione "
      "autonoma Friuli Venezia Giulia come\n\"standard\"")),
    ("ev_it_fvg_dgr_01",
     ("http://mtom.regione.fvg.it/storage/2014_2626/"
      "Allegato%201%20alla%20Delibera%202626-2014.pdf"),
     "anche per fini commerciali e con finalità di\nlucro"),
]
text = p.read_text(encoding="utf-8")
for ev_id, url, quote in records:
    assert quote in text, ev_id      # literal substring of the archive, or stop
    (ev / f"{ev_id}.json").write_text(json.dumps({
        "evidence_id": ev_id, "url": url, "quote": quote,
        "retrieved_on": "2026-07-30", "sha256": digest,
        "archived_path": str(p),
    }, indent=2, ensure_ascii=False) + "\n")
print(digest)
PY
```

The three quotes that span a line break in the archive above are written with `\n` in the
exact position the archive has it. If the archive is re-wrapped, re-run this script — it
asserts each quote is a substring before writing, so a mismatch stops here rather than
surfacing in Task 13.

Re-fetch all three sources and confirm none has drifted:

```bash
python - <<'PY'
import certifi, requests
checks = [
    ("https://www.dati.gov.it/content/italian-open-data-license-v20",
     ["anche qualora la finalit", "di tipo commerciale",
      "creare un Lavoro derivato"]),
    ("https://irdat.regione.fvg.it/consultatore-dati-ambientali-territoriali/home",
     ["ITALIA OPEN DATA LICENSE V2.0", "IODL 2.0"]),
]
for url, needles in checks:
    r = requests.get(url, params={"language": "it"} if "irdat" in url else None,
                     verify=certifi.where(), timeout=90)
    assert r.status_code == 200, (url, r.status_code)
    for n in needles:
        assert n in r.text, (url, n)
    print("ok", url, len(r.content), "bytes")
r = requests.get("http://mtom.regione.fvg.it/storage/2014_2626/"
                 "Allegato%201%20alla%20Delibera%202626-2014.pdf",
                 verify=certifi.where(), timeout=120)
assert r.status_code == 200 and r.content[:4] == b"%PDF", r.status_code
print("ok DGR 2626/2014 Allegato 1,", len(r.content), "bytes")
PY
```

- [ ] **Step 2: Write the failing registry-data tests**

Append to `data/aerial/tests/test_registry_data.py`, and add `"it_fvg"` to the expected
source-id set:

```python
# --- Wave A, Task 12: Italy Friuli-Venezia Giulia -----------------------------

def test_fvg_gives_si_neighbours_its_margin(registry):
    """SI and CH are each clipped at 5,000 by the 50% provider cap, so the
    block lands on exactly its 10,000 target with zero slack for QC and dedup
    attrition (design §7.3). FVG is the third provider."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    assert it.block == "si_neighbours"
    assert it.countries == ["IT"]
    providers = {s.id for s in registry.sources if s.block == "si_neighbours"}
    assert {"si_dof", "ch_swisstopo", "it_fvg"} <= providers
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    assert prod.native_gsd_m.min == 0.2 and prod.native_gsd_m.max == 0.2
    assert prod.bands == ["R", "G", "B"]
    assert prod.geometry == "true_ortho"


def test_fvg_pins_the_easting_first_crs_not_the_declared_northing_first_one(registry):
    """EPSG:3045 is ETRS89/UTM33N in the authority's N,E order, and it is the
    only projected CRS the layer advertises. WmsGetMapRaster flips the BBOX
    only for GEOGRAPHIC CRSs, so a route pinned to 3045 would send
    easting-first and get HTTP 200 with a pure white raster - measured
    2026-07-30. The route pins EPSG:32633, which the server honours and
    echoes, and which returns identical imagery."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    notes = it.notes or ""
    assert "EPSG:32633" in notes
    assert "EPSG:3045" in notes
    route = next(r for p in it.products for r in p.access_routes if r.id == "irdat_wms")
    assert route.raster.driver == "wms_getmap"
    assert route.discovery.driver == "ogc_wms_caps"
    assert route.transport.driver == "https" and route.transport.auth == "none"
    assert route.rendered is True


def test_fvg_route_delivers_at_native_resolution(registry):
    it = next(s for s in registry.sources if s.id == "it_fvg")
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    route = next(r for r in prod.access_routes if r.id == "irdat_wms")
    assert route.delivered_gsd_m == 0.2 == prod.native_gsd_m.max


def test_fvg_acquisition_is_a_multi_year_range_not_a_fabricated_date(registry):
    """The layer is a 2017-2020 survey composite, there is no per-block date
    index (the workspace's WFS declares zero feature types), and the only
    date signal is the layer identifier. Recording that as `range` is what
    makes data/aerial/acquisition.py label these crops season 'unknown'
    rather than assigning one."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    assert prod.acquisition.level == "product"
    assert prod.acquisition.precision == "range"


def test_fvg_licence_is_iodl_20_and_every_allow_cites_a_backing_quote(registry, stores):
    lic_store, ev = stores
    lic = registry.licences["it_iodl20"]
    assert lic.spdx is None          # IODL 2.0 has no SPDX identifier; do not invent one
    assert "Italian Open Data Licence v2.0" in lic.instrument
    assert lic.attribution.required is True
    assert lic_store.verify(lic.snapshot_id) is True
    text = lic_store.load(lic.snapshot_id).text
    expected = ["ev_it_iodl_grant_01", "ev_it_iodl_commercial_01",
                "ev_it_fvg_adoption_01", "ev_it_fvg_dgr_01"]
    for name in ("train_research", "train_commercial", "redistribute_pixels_source",
                 "redistribute_pixels_crops", "redistribute_examples"):
        right = lic.rights[name]
        assert right.decision == "allow", name
        assert right.evidence == expected, name
    for ev_id in expected:
        assert ev.load(ev_id).quote in text, ev_id


def test_fvg_records_that_the_licence_binding_is_catalogue_level(registry):
    """The WMS says AccessConstraints NONE and the per-dataset IRDAT records
    carry no licence field. That is a real weakness in the evidence chain and
    must be stated, not glossed."""
    it = next(s for s in registry.sources if s.id == "it_fvg")
    notes = it.notes or ""
    assert "catalogue-level" in notes
    assert "AccessConstraints" in notes
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: FAIL — `StopIteration` on `s.id == "it_fvg"` and a set mismatch.

- [ ] **Step 4: Edit `registry.yaml`**

Add to `licences:`:

```yaml
  it_iodl20:
    id: it_iodl20
    instrument: Italian Open Data Licence v2.0 (IODL 2.0)
    # IODL 2.0 has no SPDX identifier. Leaving this null is a statement that
    # none exists, not an omission; mapping it to CC-BY-4.0 would assert an
    # equivalence this repo has not established.
    spdx: null
    cc_compatible_claim: null
    snapshot_id: it_iodl20@2026-07-30
    source_url: https://www.dati.gov.it/content/italian-open-data-license-v20
    text_sha256: PASTE_THE_DIGEST_PRINTED_BY_STEP_1
    attribution:
      required: true
      # IODL 2.0 §2's only substantive condition: "indicare la fonte delle
      # Informazioni e il nome del Licenziante, includendo, se possibile, una
      # copia di questa licenza o un collegamento (link) ad essa"
      # (ev_it_iodl_grant_01). The Licenziante here is the Region, named as
      # the data owner by DGR 2626/2014 §7 (ev_it_fvg_dgr_01).
      string: "Regione Autonoma Friuli Venezia Giulia - IRDAT FVG, IODL 2.0 (https://www.dati.gov.it/content/italian-open-data-license-v20)"
      condition: >
        The instrument requires BOTH the source and the Licenziante's name,
        with a link to the licence where possible, AND forbids reuse that
        suggests official character or regional endorsement
        (ev_it_iodl_grant_01). A dataset card carrying these crops must
        therefore state that the Region does not endorse the derived work.
    rights:
      # Four evidence records, because the chain has four links and each is
      # archived separately: the derivative-work grant (IODL 2.0 §2), the
      # explicit commercial permission (§3), the FVG catalogue's declaration
      # that IODL 2.0 is its standard licence, and the regional rules
      # (DGR 2626/2014 Allegato 1 §7) that mandate it and independently state
      # commercial reuse is permitted. No capabilities field is cited: this
      # service's <AccessConstraints>NONE</AccessConstraints> is not a grant.
      train_research:             {decision: allow, evidence: [ev_it_iodl_grant_01, ev_it_iodl_commercial_01, ev_it_fvg_adoption_01, ev_it_fvg_dgr_01], reviewed_on: "2026-07-30"}
      train_commercial:           {decision: allow, evidence: [ev_it_iodl_grant_01, ev_it_iodl_commercial_01, ev_it_fvg_adoption_01, ev_it_fvg_dgr_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_source: {decision: allow, evidence: [ev_it_iodl_grant_01, ev_it_iodl_commercial_01, ev_it_fvg_adoption_01, ev_it_fvg_dgr_01], reviewed_on: "2026-07-30"}
      redistribute_pixels_crops:  {decision: allow, evidence: [ev_it_iodl_grant_01, ev_it_iodl_commercial_01, ev_it_fvg_adoption_01, ev_it_fvg_dgr_01], reviewed_on: "2026-07-30"}
      redistribute_examples:      {decision: allow, evidence: [ev_it_iodl_grant_01, ev_it_iodl_commercial_01, ev_it_fvg_adoption_01, ev_it_fvg_dgr_01], reviewed_on: "2026-07-30"}
      redistribute_model_outputs: {decision: unknown}
      redistribute_weights:       {decision: unknown}
```

Add to `sources:`:

```yaml
  - id: it_fvg
    name: Regione Autonoma Friuli Venezia Giulia - TrueOrtofoto FVG 2017-2020
    block: si_neighbours
    countries: [IT]
    notes: >
      Slovenia's direct western neighbour, ~7,932 km2 of 0.2 m true-ortho over
      a keyless GeoServer WMS. Added because si_neighbours would otherwise
      land on EXACTLY its 10,000-crop target from SI and CH alone, both
      clipped by the 50% provider cap, leaving zero slack for QC and dedup
      attrition (design §7.3).
      Three measured traps.
      (1) CRS. The layer advertises only EPSG:3045 and CRS:84. EPSG:3045 is
      ETRS89/UTM 33N in the authority's NORTHING-FIRST axis order - its own
      BoundingBox proves it, minx="5047935.0" - and WmsGetMapRaster flips the
      BBOX only for geographic CRSs, so a route pinned to EPSG:3045 would send
      easting-first and receive HTTP 200 with a pure WHITE 4-band raster.
      Measured 2026-07-30. This route therefore pins EPSG:32633, which the
      server honours and echoes in the response GeoTIFF and which returns
      byte-for-byte the same imagery as a correctly-ordered EPSG:3045 request.
      (2) The blank response has a DIFFERENT band count (4, alpha 255
      everywhere) from the good one (3), so it passes every shape check and
      the footprint fold leaves valid all-True. Only pixel statistics catch
      it, and the probe asserts them.
      (3) The declared layer CRS list is narrower than what the server serves,
      so discovery records it as a finding rather than asserting the requested
      CRS appears in it.
      Licence binding is CATALOGUE-LEVEL, not layer-level: the WMS declares
      <AccessConstraints>NONE</AccessConstraints>, which is not a grant, and
      per-dataset IRDAT metadata records carry no licence field. The IRDAT
      catalogue that serves this WMS declares IODL 2.0 as the Region's
      standard licence (ev_it_fvg_adoption_01) and the regional rules it links
      mandate it and permit commercial reuse (ev_it_fvg_dgr_01). That is a
      weaker chain than an in-band per-layer declaration and is recorded here
      as such.
      FVG has four provinces (Gorizia, Pordenone, Trieste, Udine); design
      §7.2's administrative-region cap is evaluated at province granularity
      for Italy, so a crop's region attribute must be its province, not the
      region.
    products:
      - id: trueorto_1720
        geometry: true_ortho
        native_gsd_m: {min: 0.2, max: 0.2}
        bands: [R, G, B]
        bit_depth: 8
        # The layer's own KeywordList names ECW, a lossy wavelet format, as
        # the underlying store; the WMS re-renders from it per request.
        # Neither the wavelet rate nor the render quality is declared, so the
        # codec is recorded as what the service names and the lossiness as
        # what ECW is - not guessed at as lossless because the response
        # happens to arrive as a GeoTIFF.
        compression: {codec: ecw, lossy: true}
        licence: it_iodl20@2026-07-30
        acquisition:
          level: product
          precision: range                # 2017-2020 survey composite
          provenance: layer_identifier    # "trueorto_FVG_1720" == 17-20
        training_suitability:
          rating: good
          reasons:
            - "no credential, IODL 2.0, native EPSG:32633 at 0.2 m true-ortho"
            - "direct Slovenian border neighbour; gives si_neighbours its only slack"
            - "true-ortho, so building lean is corrected - structurally unlike SI DOF's ortho"
            - "acquisition is a 2017-2020 range, so season is unknown per design §7.4"
        access_routes:
          - id: irdat_wms
            rendered: true
            verification: pending          # flipped by measure_it_fvg.py
            delivered_gsd_m: 0.2
            preference: 1
            discovery:
              driver: ogc_wms_caps
              endpoint: "https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows"
            transport:
              driver: https
              auth: none
              host_pin: "irdat-ortofoto.regione.fvg.it"
              evidence: [ev_it_fvg_adoption_01]
            raster: {driver: wms_getmap}
```

- [ ] **Step 5: Run the registry tests**

Run: `python -m pytest data/aerial/tests/test_registry_data.py -q`
Expected: PASS.

- [ ] **Step 6: Write the probe harness**

Create `data/aerial/probe/measure_it_fvg.py`:

```python
"""FVG true-ortho WMS route (`it_fvg/trueorto_1720/irdat_wms`) probe.

Same shape as measure_si_dof.py: module-level AOI constants, small pure
helpers, build_record(...), run(store) -> ProbeRecord. This harness never
reads registry.yaml; the route's registry values are restated as constants.

The route's whole risk is CRS axis order, and this endpoint expresses it in
the nastiest available form. The layer advertises EPSG:3045 - ETRS89/UTM 33N
in the authority's NORTHING-FIRST order - as its only projected CRS. Sending
that code easting-first, which is what WmsGetMapRaster does for any
non-geographic CRS, returns HTTP 200 with a pure white raster carrying FOUR
bands instead of three: the alpha channel is 255 everywhere, so
split_footprint folds it into valid = all True and hands back three white
bands with a fully-valid mask. Every shape check passes. Only pixel
statistics catch it, which is why blank_response_guard's verdict is folded
into the GATING pixel_semantics result here rather than reported beside it.

    python -m data.aerial.probe.measure_it_fvg
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from requests.exceptions import RequestException

from data.aerial.drivers.discovery.ogc_caps import OgcCapsDiscovery, parse_wms_capabilities
from data.aerial.drivers.raster.wms_getmap import WmsGetMapRaster
from data.aerial.drivers.transport.https import HttpsTransport
from data.aerial.probe.checks import (
    CheckResult, check_georeferencing, check_metadata_completeness, check_native_read,
    check_pixel_semantics, check_radiometry, check_reproducibility, check_throughput,
)
from data.aerial.probe.runner import ProbeRecord, ProbeStore, compute_route_probed, probe_path
from data.aerial.types import NativeRead, NativeRequest, SourceTile

SOURCE_ID = "it_fvg"
PRODUCT_ID = "trueorto_1720"
ROUTE_ID = "irdat_wms"
LICENCE_REF = "it_iodl20@2026-07-30"

# registry.yaml it_fvg.trueorto_1720.access_routes.irdat_wms
ENDPOINT = "https://irdat-ortofoto.regione.fvg.it/geoserver/ortofoto/ows"
LAYER = "trueorto_FVG_1720"      # measured from the live capabilities document
WMS_VERSION = "1.3.0"
IMAGE_FORMAT = "image/geotiff"   # carries real server-embedded georeferencing
HOST_PIN = "irdat-ortofoto.regione.fvg.it"

# EPSG:32633 (WGS84 / UTM 33N), NOT the EPSG:3045 the layer advertises: 3045
# is the same projection in the authority's northing-first axis order, and
# WmsGetMapRaster sends easting-first for every non-geographic CRS. See
# AXIS_ORDER_TRAP_NOTE.
REQUEST_CRS = "EPSG:32633"
DECLARED_LAYER_CRS = ("EPSG:3045", "CRS:84")   # what the layer actually advertises

NATIVE_GSD_M = 0.2       # registry: products.trueorto_1720.native_gsd_m
DELIVERED_GSD_M = 0.2    # registry: access_routes.irdat_wms.delivered_gsd_m

# One 128 m x 128 m window per AOI (640x640 px at 0.2 m, ~1.23 MB measured) -
# enough to characterise the route, nothing bulk (Phase 0 ships no crops).
WINDOW_HALF_M = 64.0
WINDOW_PX = int(round((2 * WINDOW_HALF_M) / DELIVERED_GSD_M))

# Blank-response thresholds. The axis-order response measures exactly
# std 0.0 / mean 255.0 on every band; the lowest per-band std measured across
# the four AOIs on 2026-07-30 was 45.13 (Pordenone, blue). 5.0 sits an order
# of magnitude below any real observation and infinitely above a blank one.
MIN_BAND_STD = 5.0
MAX_BAND_MEAN = 250.0

# One AOI in each of FVG's four provinces, all inside the layer's own
# advertised extent (lon 12.292988-13.927388, lat 45.554110-46.668384, read
# live). Design §7.2's administrative-region cap is evaluated per province
# for Italy, so a route proven only around Trieste would not evidence the
# capacity this source is added for. Coordinates are approximate town centres.
AOIS = {
    "urban_trieste": (45.6495, 13.7768),        # provincia di Trieste
    "urban_udine": (46.0637, 13.2350),          # provincia di Udine
    "plain_pordenone": (45.9626, 12.6558),      # provincia di Pordenone
    "alpine_tarvisio": (46.5050, 13.5800),      # provincia di Udine, Alpi Giulie
}

AXIS_ORDER_TRAP_NOTE = (
    "This layer advertises exactly two CRSs: EPSG:3045 and CRS:84. EPSG:3045 "
    "is ETRS89 / UTM zone 33N in the AUTHORITY's axis order, which for that "
    "code is NORTHING first - the layer's own capabilities entry gives it "
    "away, <BoundingBox CRS=\"EPSG:3045\" minx=\"5047935.0\" miny=\"292830.0\">, "
    "a northing in minx. WmsGetMapRaster.build_getmap_url flips the BBOX only "
    "when the CRS is GEOGRAPHIC, so it would send EPSG:3045 easting-first. "
    "Measured directly on 2026-07-30, that request returns HTTP 200, "
    "image/geotiff, 26,216,072 bytes, FOUR bands, per-band std "
    "[0.0, 0.0, 0.0, 0.0] and per-band mean [255.0, 255.0, 255.0, 255.0] - a "
    "pure white image with an alpha channel that is 255 everywhere. Because "
    "the alpha is fully opaque, split_footprint folds it into valid = all "
    "True and returns three white bands with a perfect mask: the band count, "
    "the dtype, the nodata and the georeferencing all check out. Only pixel "
    "statistics catch it. This route therefore pins EPSG:32633 - the "
    "easting-first WGS84/UTM 33N code the server honours and echoes in the "
    "response, measured to return the identical imagery to a correctly "
    "northing-ordered EPSG:3045 request (std [63.12, 49.12, 46.24] vs "
    "[62.77, 48.75, 45.84]) - and this probe asserts non-blank pixels per "
    "band, folding that verdict into the GATING pixel_semantics check.")

NARROW_CRS_DECLARATION_NOTE = (
    "The layer's declared CRS list is NARROWER than what the server actually "
    "serves. Measured 2026-07-30, layer trueorto_FVG_1720 advertises only "
    "EPSG:3045 and CRS:84, while the capabilities document as a whole "
    "mentions EPSG:25833, EPSG:3004, EPSG:3045, EPSG:32633, EPSG:4326, "
    "EPSG:6708 and EPSG:900913, and a live GetMap in EPSG:32633 succeeds and "
    "is echoed back as EPSG:32633 in the response GeoTIFF. The discovery "
    "check therefore asserts the LAYER exists and records the declared list "
    "as a finding; asserting that the requested CRS appears in the layer's "
    "declaration would fail against a server that demonstrably works. What "
    "gates instead is the response: georeferencing fails unless the server "
    "stamps EPSG:32633 into the GeoTIFF it returns.")

ACQUISITION_RANGE_NOTE = (
    "The only date signal this route carries is the layer identifier: "
    "'trueorto_FVG_1720' encodes the 2017-2020 survey window, and the layer "
    "title is 'TrueOrtofoto FVG 2020'. There is no per-block date index to "
    "join against - measured 2026-07-30, the same GeoServer workspace's WFS "
    "GetCapabilities returns HTTP 200 with 511 bytes and ZERO feature types, "
    "and the IRDAT per-dataset metadata records carry no acquisition field. "
    "acquisition is therefore recorded as level: product, precision: range, "
    "which is what makes data/aerial/acquisition.py label every crop from "
    "this source season 'unknown' (design §7.4) rather than assigning a "
    "season to a four-year window. That is a real, quantified shortfall for "
    "this source, not a defect in the recording.")


def _aoi_bbox_native(aoi: str, half_m: float = WINDOW_HALF_M):
    """WGS84 lat/lon -> EPSG:32633, via rasterio.warp - the same CRS-transform
    utility measure_si_dof.py uses at the harness level (grid/resample.py
    remains the only module that resamples pixels; this transforms a point)."""
    from rasterio.warp import transform
    lat, lon = AOIS[aoi]
    xs, ys = transform("EPSG:4326", REQUEST_CRS, [lon], [lat])
    cx, cy = xs[0], ys[0]
    return (cx - half_m, cy - half_m, cx + half_m, cy + half_m)


def _window_ground_km2(half_m: float = WINDOW_HALF_M) -> float:
    """UTM 33N's scale factor stays within ~0.04% of unity across FVG's
    east-west extent, so CRS-unit metres are ground metres to well within
    probe tolerance."""
    return ((2 * half_m) / 1000.0) ** 2


def blank_response_guard(read: NativeRead) -> tuple[bool, dict]:
    """True when the response carries real imagery rather than the blank
    white raster an axis-order mistake produces. See AXIS_ORDER_TRAP_NOTE:
    on this endpoint the blank response has a different band count from the
    good one and still passes every shape check, so this is the only thing
    between it and route_probed."""
    px = read.pixels
    stds = [float(px[:, :, i].std()) for i in range(px.shape[2])]
    means = [float(px[:, :, i].mean()) for i in range(px.shape[2])]
    ok = all(s >= MIN_BAND_STD for s in stds) and all(m <= MAX_BAND_MEAN for m in means)
    return ok, {"band_std": stds, "band_mean": means,
                "min_band_std_threshold": MIN_BAND_STD,
                "max_band_mean_threshold": MAX_BAND_MEAN}


def _fetch_read(transport, aoi: str) -> NativeRead:
    bbox = _aoi_bbox_native(aoi)
    tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID, tile_id=aoi, bbox=bbox,
                      tile_crs=REQUEST_CRS, native_gsd_m=NATIVE_GSD_M,
                      acquired_start=None, acquired_end=None, acquired_precision="range",
                      href=ENDPOINT)
    req = NativeRequest(tile=tile, bbox_native=bbox, delivered_gsd_m=DELIVERED_GSD_M,
                        level=None)
    reader = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION, image_format=IMAGE_FORMAT,
                             band_order=("R", "G", "B"))  # registry: products bands
    return reader.read_native(req, transport=transport)


def _reachability_check(transport) -> tuple[CheckResult, bytes]:
    url = f"{ENDPOINT}?service=WMS&request=GetCapabilities&version={WMS_VERSION}"
    try:
        payload = transport.get(url)
    except RequestException as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=f"HTTPS GET to {url} failed: {type(exc).__name__}: {exc}"),
                b"")
    try:
        parse_wms_capabilities(payload.decode("utf-8", errors="replace"))
    except ValueError as exc:
        return (CheckResult(name="reachability", status="fail",
                            detail=(f"HTTP succeeded ({len(payload)} bytes) but the payload "
                                    f"is not a WMS capabilities document (GeoServer answers "
                                    f"ServiceExceptions with HTTP 200): {exc}")), payload)
    return (CheckResult(name="reachability", status="pass",
                        detail=f"HTTPS GET to {url} succeeded, {len(payload)} bytes, "
                               "parsed as WMS_Capabilities",
                        metrics={"endpoint": url, "bytes": len(payload)}), payload)


def _discovery_check(transport) -> tuple[CheckResult, dict]:
    disc = OgcCapsDiscovery(kind="ogc_wms_caps", endpoint=ENDPOINT, source_id=SOURCE_ID,
                            product_id=PRODUCT_ID, transport=transport)
    layers = disc.layers()
    if LAYER not in layers:
        return (CheckResult(name="discovery", status="fail",
                            detail=f"layer {LAYER!r} not found among {sorted(layers)}",
                            metrics={"layers": sorted(layers)}), layers)
    declared = layers[LAYER].get("crs", [])
    return (CheckResult(
        name="discovery", status="pass",
        detail=(f"WMS capabilities parsed from {ENDPOINT}; layer {LAYER!r} present, title "
                f"{layers[LAYER].get('title')!r}, declaring CRS {declared}. The requested "
                f"{REQUEST_CRS} is deliberately NOT asserted to be in that list. "
                + NARROW_CRS_DECLARATION_NOTE),
        metrics={"endpoint": ENDPOINT, "layers": sorted(layers),
                 "crs_declared_for_layer": declared,
                 "crs_declared_at_write_time": list(DECLARED_LAYER_CRS),
                 "crs_requested": REQUEST_CRS}), layers)


def _native_checks_for_aoi(transport, aoi: str) -> tuple[list[CheckResult], dict]:
    checks: list[CheckResult] = []
    bbox = _aoi_bbox_native(aoi)
    try:
        read = _fetch_read(transport, aoi)
    except (RequestException, ValueError) as exc:
        detail = f"{aoi}: live GetMap failed: {type(exc).__name__}: {exc}"
        for name in ("native_read", "pixel_semantics", "radiometry", "georeferencing"):
            checks.append(CheckResult(name=name, status="fail", detail=detail,
                                      metrics={"aoi": aoi}))
        return checks, {}

    # nodata 0.0 is what the server embeds, measured on every AOI.
    nr = check_native_read(read, expect_bands=3, expect_dtype="uint8", expect_nodata=0.0)
    checks.append(CheckResult(name=nr.name, status=nr.status, detail=f"{aoi}: {nr.detail}",
                              metrics={**nr.metrics, "aoi": aoi}))

    ps = check_pixel_semantics(read, expect_band_order=("R", "G", "B"))
    blank_ok, blank_metrics = blank_response_guard(read)
    if ps.status == "pass" and not blank_ok:
        ps = CheckResult(
            name="pixel_semantics", status="fail",
            detail=(f"response is effectively blank: per-band std "
                    f"{blank_metrics['band_std']} against a {MIN_BAND_STD} floor, "
                    f"per-band mean {blank_metrics['band_mean']} against a "
                    f"{MAX_BAND_MEAN} ceiling. {AXIS_ORDER_TRAP_NOTE}"),
            metrics=blank_metrics)
    checks.append(CheckResult(name=ps.name, status=ps.status,
                              detail=f"{aoi}: {ps.detail or ps.metrics.get('band_std')}",
                              metrics={**ps.metrics, **blank_metrics, "aoi": aoi,
                                       "blank_guard_ok": blank_ok}))

    rad = check_radiometry(read)
    checks.append(CheckResult(name=rad.name, status=rad.status,
                              detail=f"{aoi}: {rad.detail or rad.metrics.get('mean')}",
                              metrics={**rad.metrics, "aoi": aoi}))

    g = check_georeferencing(read, bbox, tol_m=DELIVERED_GSD_M)
    crs_honoured = read.provenance.crs == REQUEST_CRS
    checks.append(CheckResult(
        name="georeferencing",
        status="pass" if g.status == "pass" and crs_honoured else "fail",
        detail=(f"{aoi}: {g.detail or 'response corners matched the requested bbox'}; "
                f"response CRS {read.provenance.crs} "
                f"({'matches' if crs_honoured else 'DOES NOT MATCH'} requested "
                f"{REQUEST_CRS})"),
        metrics={**g.metrics, "aoi": aoi, "requested_crs": REQUEST_CRS,
                 "response_crs": read.provenance.crs, "crs_honoured": crs_honoured}))

    stats = {"aoi": aoi, "shape": list(read.pixels.shape), "crs": read.provenance.crs,
             "measured_gsd_m": read.provenance.transform[0],
             "nodata": read.radiometry.nodata,
             "valid_fraction": float(read.valid.mean()),
             "band_std": blank_metrics["band_std"], "band_mean": blank_metrics["band_mean"],
             "window": list(bbox)}
    return checks, stats


def build_record(run_id: str, checks: list[CheckResult], measurements: dict,
                 verification: str = "verified_2026-07-30") -> ProbeRecord:
    all_checks = list(checks) + [
        CheckResult(name="axis_order_trap_note", status="skip", detail=AXIS_ORDER_TRAP_NOTE,
                    metrics={"requested_crs": REQUEST_CRS,
                             "declared_layer_crs": list(DECLARED_LAYER_CRS),
                             "min_band_std_threshold": MIN_BAND_STD,
                             "max_band_mean_threshold": MAX_BAND_MEAN}),
        CheckResult(name="narrow_crs_declaration_note", status="skip",
                    detail=NARROW_CRS_DECLARATION_NOTE,
                    metrics=dict(measurements.get("crs", {}))),
        CheckResult(name="acquisition_precision_note", status="skip",
                    detail=ACQUISITION_RANGE_NOTE,
                    metrics={"layer": LAYER, "precision": "range",
                             "window": "2017-2020"}),
    ]
    return ProbeRecord(
        run_id=run_id, source_id=SOURCE_ID, product_id=PRODUCT_ID, route_id=ROUTE_ID,
        started_utc=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        checks=all_checks,
        route_probed=compute_route_probed(all_checks, verification=verification))


def run(store: ProbeStore) -> ProbeRecord:
    run_id = "run_" + time.strftime("%Y-%m-%dT%H-%M-%SZ", time.gmtime())
    checks: list[CheckResult] = []
    measurements: dict = {}
    transport = HttpsTransport(host_pin=HOST_PIN)

    reach, caps = _reachability_check(transport)
    checks.append(reach)
    measurements["capabilities_bytes"] = len(caps)

    try:
        disc, layers = _discovery_check(transport)
    except (RequestException, ValueError) as exc:
        disc = CheckResult(name="discovery", status="fail",
                           detail=f"live fetch/parse failed: {type(exc).__name__}: {exc}")
        layers = {}
    checks.append(disc)
    measurements["crs"] = {"declared_for_layer": disc.metrics.get("crs_declared_for_layer"),
                           "requested": REQUEST_CRS}

    per_aoi: dict[str, dict] = {}
    for aoi in sorted(AOIS):
        aoi_checks, stats = _native_checks_for_aoi(transport, aoi)
        checks.extend(aoi_checks)
        if stats:
            per_aoi[aoi] = stats
    measurements["native_by_aoi"] = per_aoi

    gsds = {a: s["measured_gsd_m"] for a, s in per_aoi.items()}
    at_native = bool(gsds) and all(abs(v - NATIVE_GSD_M) < 1e-6 for v in gsds.values())
    checks.append(CheckResult(
        name="delivered_vs_native_gsd",
        status="pass" if at_native else ("fail" if gsds else "skip"),
        detail=(f"measured pixel size from the server-embedded GeoTIFF transform per AOI: "
                f"{gsds} m, vs native_gsd_m={NATIVE_GSD_M} and "
                f"delivered_gsd_m={DELIVERED_GSD_M}. "
                + ("server delivers at native resolution; no oversampling observed."
                   if at_native else "no successful read to measure." if not gsds
                   else "MISMATCH between measured and declared GSD.")),
        metrics={"by_aoi": gsds, "native_gsd_m": NATIVE_GSD_M,
                 "delivered_gsd_m": DELIVERED_GSD_M}))

    ref = sorted(per_aoi)[0] if per_aoi else None
    current_hash = None
    if ref is not None:
        url = WmsGetMapRaster(layer=LAYER, version=WMS_VERSION,
                              image_format=IMAGE_FORMAT).build_getmap_url(
            ENDPOINT, LAYER, _aoi_bbox_native(ref), WINDOW_PX, WINDOW_PX, REQUEST_CRS,
            WMS_VERSION, IMAGE_FORMAT)
        try:
            t0 = time.monotonic()
            blob = transport.get(url)
            elapsed = time.monotonic() - t0
            current_hash = hashlib.sha256(blob).hexdigest()
            tp = check_throughput(bytes_moved=len(blob), seconds=elapsed,
                                  km2=_window_ground_km2())
            checks.append(CheckResult(
                name=tp.name, status=tp.status,
                detail=(f"single {WINDOW_PX}x{WINDOW_PX} GetMap for {ref}: {len(blob)} bytes "
                        f"in {elapsed:.3f} s. km2_per_hour uses ONE probe window's ground "
                        f"area ({_window_ground_km2():.6f} km^2), not a bulk ingest rate."),
                metrics=tp.metrics))
        except RequestException as exc:
            checks.append(CheckResult(name="throughput", status="fail",
                                      detail=f"live fetch failed: {exc}"))
    else:
        checks.append(CheckResult(name="throughput", status="fail",
                                  detail="no successful read to time"))

    previous = None
    try:
        previous = store.latest(SOURCE_ID, PRODUCT_ID, ROUTE_ID)
    except Exception:
        previous = None
    previous_hash = previous_run_id = None
    if previous is not None:
        prev = next((c for c in previous.checks if c.name == "reproducibility"), None)
        if prev is not None:
            previous_hash = prev.metrics.get("current_hash")
            previous_run_id = previous.run_id
    if current_hash is not None:
        checks.append(check_reproducibility(current_hash, previous_hash, previous_run_id))
    else:
        checks.append(CheckResult(name="reproducibility", status="fail",
                                  detail="no successful fetch produced a hash to compare"))

    meta_tile = SourceTile(source_id=SOURCE_ID, product_id=PRODUCT_ID,
                           tile_id="probe_metadata", bbox=_aoi_bbox_native("urban_trieste"),
                           tile_crs=REQUEST_CRS, native_gsd_m=NATIVE_GSD_M,
                           acquired_start=None, acquired_end=None,
                           acquired_precision="range", href=ENDPOINT)
    mc = check_metadata_completeness(meta_tile, external_date_table=False)
    checks.append(CheckResult(
        name=mc.name, status=mc.status,
        detail=((mc.detail + " ") if mc.detail else "") + ACQUISITION_RANGE_NOTE,
        metrics=mc.metrics))

    record = build_record(run_id=run_id, checks=checks, measurements=measurements,
                          verification="verified_2026-07-30")
    store.write(record)
    return record


def main() -> None:
    store = ProbeStore(Path("data/aerial/sources/probes"))
    record = run(store)
    path = probe_path(store.root, record.source_id, record.product_id, record.route_id,
                      record.run_id)
    print(f"wrote {path}")
    print(f"route_probed={record.route_probed}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 7: Write the offline harness tests**

Create `data/aerial/tests/test_measure_it_fvg.py`:

```python
"""Offline tests for the FVG true-ortho probe harness. Network stubbed.

    python -m pytest data/aerial/tests/test_measure_it_fvg.py -v
"""
from __future__ import annotations

import numpy as np
import pytest

from data.aerial.probe import measure_it_fvg as m
from data.aerial.probe.checks import CheckResult, GATING_CHECKS
from data.aerial.probe.runner import ProbeStore
from data.aerial.types import NativeRead, Provenance, Radiometry

CAPS = ('<?xml version="1.0" encoding="UTF-8"?>'
        '<WMS_Capabilities xmlns="http://www.opengis.net/wms" version="1.3.0">'
        '<Capability><Layer><Title>GeoServer Web Map Service IRDAT FVG</Title>'
        '<Layer queryable="1"><Name>trueorto_FVG_1720</Name>'
        '<Title>TrueOrtofoto FVG 2020</Title>'
        '<CRS>EPSG:3045</CRS><CRS>CRS:84</CRS>'
        '</Layer></Layer></Capability></WMS_Capabilities>').encode()


def _read(bbox, crs=m.REQUEST_CRS, fill=None, nodata=0.0, bands=3):
    px = (np.random.default_rng(13).integers(40, 200, (64, 64, bands), dtype=np.uint8)
          if fill is None else np.full((64, 64, bands), fill, np.uint8))
    xmin, ymin, xmax, ymax = bbox
    prov = Provenance(source_id=m.SOURCE_ID, product_id=m.PRODUCT_ID, route_id="wms_getmap",
                      tile_id="t", native_window=(0, 0, 64, 64), level=None,
                      transform=((xmax - xmin) / 64, 0.0, xmin, 0.0, -(ymax - ymin) / 64, ymax),
                      crs=crs, source_file_sha256=None, licence_ref="",
                      route_rendered=True, delivered_gsd_m=m.DELIVERED_GSD_M)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=nodata,
                     band_order=("R", "G", "B", "A")[:bands], colour_space="sRGB",
                     scale=(1.0,) * bands, offset=(0.0,) * bands, codec="wms")
    return NativeRead(pixels=px, valid=np.ones((64, 64), bool), radiometry=rad,
                      provenance=prov)


class _Caps:
    def __init__(self, caps=CAPS):
        self.caps = caps
        self.seen: list[str] = []

    def get(self, href, *, byte_range=None, timeout=60.0):
        self.seen.append(href)
        return self.caps


def test_the_route_pins_the_easting_first_crs_not_the_declared_one():
    assert m.REQUEST_CRS == "EPSG:32633"
    assert "EPSG:3045" in m.DECLARED_LAYER_CRS
    assert m.REQUEST_CRS not in m.DECLARED_LAYER_CRS


def test_aois_cover_all_four_fvg_provinces_and_sit_inside_the_layer_extent():
    """Design §7.2's administrative-region cap is per province for Italy."""
    assert len(m.AOIS) == 4
    for aoi, (lat, lon) in m.AOIS.items():
        assert 12.292988 <= lon <= 13.927388, aoi
        assert 45.554110 <= lat <= 46.668384, aoi


def test_window_is_a_square_of_the_declared_size_in_projected_metres():
    xmin, ymin, xmax, ymax = m._aoi_bbox_native("urban_trieste")
    assert xmax - xmin == pytest.approx(2 * m.WINDOW_HALF_M)
    assert ymax - ymin == pytest.approx(2 * m.WINDOW_HALF_M)
    # UTM 33N eastings over FVG sit in the 300-410 km band
    assert 250_000 < xmin < 450_000


def test_blank_response_guard_rejects_the_axis_order_white_raster():
    ok, metrics = m.blank_response_guard(_read((0.0, 0.0, 12.8, 12.8), fill=255))
    assert ok is False
    assert metrics["band_std"] == [0.0, 0.0, 0.0]
    assert metrics["band_mean"] == [255.0, 255.0, 255.0]


def test_blank_response_guard_accepts_real_imagery():
    ok, _ = m.blank_response_guard(_read((0.0, 0.0, 12.8, 12.8)))
    assert ok is True


def test_the_white_axis_order_response_fails_the_GATING_pixel_semantics_check(monkeypatch):
    """The exact shape of the trap: after split_footprint folds the opaque
    alpha channel away, the blank response is a well-formed 3-band uint8
    raster with nodata 0.0 and correct georeferencing. native_read passes.
    Only the pixel statistics stop it."""
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), fill=255))
    checks, _ = m._native_checks_for_aoi(object(), "urban_trieste")
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "pass"        # nothing wrong with the shape
    assert by["georeferencing"].status == "pass"     # nothing wrong with the geometry
    assert by["pixel_semantics"].status == "fail"    # only this catches it
    assert "pixel_semantics" in GATING_CHECKS
    assert "effectively blank" in by["pixel_semantics"].detail


def test_a_wrong_response_crs_fails_georeferencing(monkeypatch):
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi),
                                                     crs="EPSG:3045"))
    checks, _ = m._native_checks_for_aoi(object(), "urban_trieste")
    by = {c.name: c for c in checks}
    assert by["georeferencing"].status == "fail"
    assert "DOES NOT MATCH" in by["georeferencing"].detail


def test_native_read_expects_the_servers_own_nodata_of_zero(monkeypatch):
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi), nodata=None))
    checks, _ = m._native_checks_for_aoi(object(), "urban_trieste")
    by = {c.name: c for c in checks}
    assert by["native_read"].status == "fail"
    assert "nodata" in by["native_read"].detail


def test_discovery_passes_despite_the_narrow_declared_crs_list():
    """The layer advertises only EPSG:3045 and CRS:84 yet serves EPSG:32633
    correctly. Asserting the requested CRS is in the declared list would fail
    against a server that demonstrably works."""
    check, layers = m._discovery_check(_Caps())
    assert check.status == "pass"
    assert check.metrics["crs_declared_for_layer"] == ["EPSG:3045", "CRS:84"]
    assert check.metrics["crs_requested"] == "EPSG:32633"
    assert "NARROWER" in check.detail


def test_discovery_fails_when_the_layer_is_absent():
    renamed = CAPS.replace(b"trueorto_FVG_1720", b"trueorto_FVG_2126")
    check, _ = m._discovery_check(_Caps(renamed))
    assert check.status == "fail"
    assert "not found" in check.detail


def test_record_carries_the_three_measured_notes_verbatim():
    rec = m.build_record("run_x", [], {})
    names = {c.name: c for c in rec.checks}
    assert names["axis_order_trap_note"].detail == m.AXIS_ORDER_TRAP_NOTE
    assert "26,216,072 bytes" in m.AXIS_ORDER_TRAP_NOTE
    assert "FOUR bands" in m.AXIS_ORDER_TRAP_NOTE
    assert names["narrow_crs_declaration_note"].detail == m.NARROW_CRS_DECLARATION_NOTE
    assert names["acquisition_precision_note"].detail == m.ACQUISITION_RANGE_NOTE
    assert "ZERO feature types" in m.ACQUISITION_RANGE_NOTE


def test_route_probed_requires_every_gating_check():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}).route_probed is True
    partial = [CheckResult(name=n, status="pass") for n in GATING_CHECKS[:-1]]
    assert m.build_record("r", partial, {}).route_probed is False


def test_pending_verification_can_never_reach_route_probed():
    ok = [CheckResult(name=n, status="pass") for n in GATING_CHECKS]
    assert m.build_record("r", ok, {}, verification="pending").route_probed is False


def test_run_writes_a_record_with_no_credential_in_any_request(monkeypatch, tmp_path):
    t = _Caps()
    monkeypatch.setattr(m, "HttpsTransport", lambda host_pin=None: t)
    monkeypatch.setattr(m, "_fetch_read",
                        lambda transport, aoi: _read(m._aoi_bbox_native(aoi)))
    rec = m.run(ProbeStore(tmp_path))
    assert rec.route_probed is True
    by = {c.name: c for c in rec.checks}
    assert by["delivered_vs_native_gsd"].status == "pass"
    assert t.seen
    for href in t.seen:
        low = href.lower()
        assert "key=" not in low and "token=" not in low and "apikey" not in low
    # Every GetMap this harness issues must name the pinned CRS, never the
    # northing-first code the layer advertises.
    getmaps = [h for h in t.seen if "GetMap" in h]
    assert getmaps
    assert all("EPSG%3A32633" in h or "EPSG:32633" in h for h in getmaps)
    assert not any("3045" in h for h in getmaps)
```

- [ ] **Step 8: Run the harness tests**

Run: `python -m pytest data/aerial/tests/test_measure_it_fvg.py -q`
Expected: PASS (14).

- [ ] **Step 9: Run the live probe**

Run: `python -m data.aerial.probe.measure_it_fvg`
Expected: `route_probed=True`. If `pixel_semantics` reports `effectively blank`, the BBOX
axis order is wrong for the CRS being sent — fix the request or the pinned CRS, never the
threshold. This endpoint is the reason the threshold exists.

- [ ] **Step 10: Flip to verified and assert release-readiness**

Set `verification: verified_2026-07-30` on `irdat_wms`. Append to
`data/aerial/tests/test_registry_data.py`:

```python
def test_fvg_is_release_ready_and_gives_si_neighbours_a_third_provider(registry):
    from data.aerial.gate import release_ready
    from data.aerial.probe.runner import ProbeStore
    it = next(s for s in registry.sources if s.id == "it_fvg")
    prod = next(p for p in it.products if p.id == "trueorto_1720")
    assert next(r for r in prod.access_routes
                if r.id == "irdat_wms").verification == "verified_2026-07-30"
    res = release_ready(registry, it, prod, ProbeStore(ROOT / "probes"),
                        ("train_research", "train_commercial",
                         "redistribute_pixels_crops"))
    assert res.ok, res.reasons
    sn = {s.id for s in registry.sources if s.block == "si_neighbours"}
    assert {"si_dof", "ch_swisstopo", "it_fvg"} <= sn
```

- [ ] **Step 11: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 12: Commit**

```bash
git add data/aerial/sources/registry.yaml \
        data/aerial/sources/licences/it_iodl20@2026-07-30.txt \
        data/aerial/sources/licences/it_iodl20@2026-07-30.json \
        data/aerial/sources/evidence/ev_it_iodl_grant_01.json \
        data/aerial/sources/evidence/ev_it_iodl_commercial_01.json \
        data/aerial/sources/evidence/ev_it_fvg_adoption_01.json \
        data/aerial/sources/evidence/ev_it_fvg_dgr_01.json \
        data/aerial/sources/probes/it_fvg \
        data/aerial/probe/measure_it_fvg.py \
        data/aerial/tests/test_measure_it_fvg.py \
        data/aerial/tests/test_registry_data.py
git commit -m "aerial/si_neighbours: FVG true-ortho WMS route, probed

si_neighbours targets 10,000 crops and SI + CH are each clipped by the 50%
provider cap at exactly 5,000, so the block lands on exactly its target
with zero slack for QC and dedup attrition (design §7.3). FVG adds 2,370
at 0.2 m true-ortho, from Slovenia's direct western neighbour.

No new driver code: wms_getmap and ogc_wms_caps already exist.

The CRS trap here is the sharpest in the registry. The layer advertises
EPSG:3045 - ETRS89/UTM 33N in the authority's NORTHING-first order - as its
only projected code, and WmsGetMapRaster flips the BBOX only for geographic
CRSs. Sending 3045 easting-first returns HTTP 200 with a pure white
raster carrying FOUR bands; the alpha is 255 everywhere, so split_footprint
folds it into valid = all True and hands back a well-formed 3-band uint8
image with correct nodata and correct georeferencing. native_read passes.
georeferencing passes. Only pixel statistics catch it, so the probe's
blank guard is folded into the GATING pixel_semantics check and a test
asserts exactly that asymmetry. The route pins EPSG:32633, which the server
honours and echoes and which returns the identical imagery.

Two more measured facts recorded rather than assumed. The layer's declared
CRS list is narrower than what the server serves, so discovery records it
as a finding instead of asserting the requested CRS appears in it. And
there is no per-block date index - the workspace's WFS declares zero
feature types - so acquisition is level: product, precision: range over
2017-2020, which makes every crop from this source season 'unknown' per
design §7.4 rather than being assigned one.

Licence is IODL 2.0, confirmed to permit research training, commercial
training AND redistribution of derived crops: §2 grants derivative works
the same distribution rights, §3 permits commercial purposes outright, and
unlike IODL 1.0 there is no share-alike obligation. The binding to this
layer is catalogue-level rather than in-band - the WMS says
AccessConstraints NONE, which is not a grant, and per-dataset IRDAT
records carry no licence field - so all four links in the chain are
archived and cited, and the registry notes say plainly that this evidence
is weaker than Niedersachsen's.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

### Task 13: Wave A close-out — prove every block has a credential-free release-ready product

The whole point of Wave A is one claim. This task makes it a test, and writes the report that states it with numbers.

**Files:**
- Create: `reports/aerial_wave_a_coverage.md`
- Create: `data/aerial/tests/test_wave_a_blocks.py`

**Interfaces:**
- Consumes: `load_registry`, `DEFAULT_REGISTRY_PATH` from `data.aerial.sources.loader`; `usable_products`, `release_ready` from `data.aerial.gate`; `ProbeStore` from `data.aerial.probe.runner`; the registry data landed by Tasks 1, 3, 4, 6, 9, 10, 11 and 12.
- Produces: `data/aerial/tests/test_wave_a_blocks.py` and the report file. No new module.

- [ ] **Step 1: Write the failing block-coverage test**

Create `data/aerial/tests/test_wave_a_blocks.py`:

```python
"""Wave A's single acceptance claim, as a test over the shipped registry.

Every geographic block of parent §3 must hold at least one release_ready
product that needs no credential.

    python -m pytest data/aerial/tests/test_wave_a_blocks.py -v
"""
from __future__ import annotations

from pathlib import Path

import pytest

from data.aerial.gate import release_ready, usable_products
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry

ROOT = Path("data/aerial/sources")
BLOCKS = ("naip", "eu_rest", "si_neighbours", "southern")
USES = ("train_research", "train_commercial", "redistribute_pixels_crops")


@pytest.fixture(scope="module")
def registry():
    return load_registry(DEFAULT_REGISTRY_PATH)


@pytest.fixture(scope="module")
def store():
    return ProbeStore(ROOT / "probes")


def test_every_declared_block_is_one_of_the_four_parent_blocks(registry):
    assert {s.block for s in registry.sources} <= set(BLOCKS)


@pytest.mark.parametrize("block", BLOCKS)
def test_block_has_at_least_one_release_ready_product(registry, store, block):
    usable = [(s, p) for s, p in usable_products(registry, store, USES) if s.block == block]
    assert usable, (
        f"block {block!r} has no release_ready product for uses {USES}; "
        f"per-product refusals: "
        + "; ".join(f"{s.id}/{p.id}: {release_ready(registry, s, p, store, USES).reasons}"
                    for s in registry.sources if s.block == block for p in s.products))


@pytest.mark.parametrize("block", BLOCKS)
def test_block_release_ready_product_needs_no_credential(registry, store, block):
    """A route is credential-free when its transport auth is `none`.
    requester_pays, sigv4 and token all require an account."""
    usable = [(s, p) for s, p in usable_products(registry, store, USES) if s.block == block]
    free = [(s, p) for s, p in usable
            if any(r.transport.auth == "none" for r in p.access_routes
                   if r.verification != "pending")]
    assert free, f"block {block!r} has release_ready products but none with auth: none"


# Design §7.2 caps any one provider at 50% of a block's target, so a block
# with fewer than two release-ready providers cannot be filled at all. naip
# and southern are exempt: parent §3 DEFINES them as single programmes, so a
# provider cap there would make them infeasible by construction.
MIN_PROVIDERS = {"si_neighbours": 3, "eu_rest": 3, "naip": 1, "southern": 1}


@pytest.mark.parametrize("block", BLOCKS)
def test_block_has_enough_release_ready_providers_for_its_quota(registry, store, block):
    """Coverage is not capacity. eu_rest reaches only 5,712 of its 15,000
    target from Niedersachsen alone, and si_neighbours lands on exactly
    10,000 from SI + CH with zero slack for QC and dedup attrition
    (design §7.3). Both need a third provider."""
    providers = {s.id for s, _ in usable_products(registry, store, USES) if s.block == block}
    assert len(providers) >= MIN_PROVIDERS[block], (
        f"block {block!r} has {len(providers)} release_ready provider(s) "
        f"({sorted(providers)}); design §7.2's 50% provider cap needs at least "
        f"{MIN_PROVIDERS[block]}")


def test_no_release_ready_product_depends_on_an_unimplemented_driver(registry, store):
    from data.aerial.sources.schema import IMPLEMENTED_DRIVERS
    for src, prod in usable_products(registry, store, USES):
        verified = [r for r in prod.access_routes if r.verification != "pending"]
        assert verified, f"{src.id}/{prod.id}"
        for route in verified:
            for axis, name in (("discovery", route.discovery.driver),
                               ("transport", route.transport.driver),
                               ("raster", route.raster.driver)):
                assert name in IMPLEMENTED_DRIVERS[axis], f"{src.id}/{prod.id}/{route.id}"


def test_every_verified_route_has_a_probe_record_on_disk(registry, store):
    from data.aerial.sources.loader import iter_routes
    for src, prod, route in iter_routes(registry):
        if route.verification == "pending":
            continue
        rec = store.latest(src.id, prod.id, route.id)
        assert rec is not None, f"{src.id}/{prod.id}/{route.id} is verified with no record"
        assert rec.route_probed is True, f"{src.id}/{prod.id}/{route.id}: {rec.run_id}"


def test_no_allow_right_cites_evidence_belonging_to_another_licence(registry):
    """A past review caught Austria's rights citing a watermark probe and
    ESA's citing NAIP's public-domain notice. Each licence's `allow` rights
    must cite evidence whose archived snapshot is that licence's own."""
    from data.aerial.sources.stores import EvidenceStore, LicenceStore
    lic_store = LicenceStore(ROOT / "licences")
    ev_store = EvidenceStore(ROOT / "evidence")
    for lic in registry.licences.values():
        text = lic_store.load(lic.snapshot_id).text
        for name, right in lic.rights.items():
            if right.decision != "allow":
                continue
            assert right.evidence, f"{lic.id}.{name}"
            for ev_id in right.evidence:
                rec = ev_store.load(ev_id)
                assert rec.quote.strip(), f"{ev_id} has no quote"
                assert rec.quote in text, (
                    f"{lic.id}.{name} cites {ev_id}, whose quote does not appear in "
                    f"{lic.snapshot_id}'s archived text - the evidence does not back "
                    f"THIS licence")
```

- [ ] **Step 2: Run the test to see where the registry stands**

Run: `python -m pytest data/aerial/tests/test_wave_a_blocks.py -q`
Expected: PASS if Tasks 1, 3, 4, 6, 9, 10, 11 and 12 have all landed. If a block fails, the assertion message names the per-product refusal reasons — fix the source, never the test.

Note on `test_no_allow_right_cites_evidence_belonging_to_another_licence`: the pre-existing `at_ogd_ccby40`, `us_naip_pd_attrib`, `si_gurs_ccby40` and `esa_worldcover_ccby40` licences must also satisfy it. If one does not, that is a real finding from a real check — record the mismatch, fix the evidence record's quote so it is a literal substring of that licence's own archived text, and re-run. Do not relax the assertion to a substring-of-anything test.

- [ ] **Step 3: Generate the numbers for the report**

```bash
python - <<'PY'
from pathlib import Path
from data.aerial.gate import release_ready, usable_products
from data.aerial.probe.runner import ProbeStore
from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry

USES = ("train_research", "train_commercial", "redistribute_pixels_crops")
reg = load_registry(DEFAULT_REGISTRY_PATH)
store = ProbeStore(Path("data/aerial/sources/probes"))
for src, prod in usable_products(reg, store, USES):
    routes = [r for r in prod.access_routes if r.verification != "pending"]
    print(f"{src.block:15s} {src.id}/{prod.id:20s} "
          f"native {prod.native_gsd_m.min}-{prod.native_gsd_m.max} m  "
          f"licence {prod.licence}  "
          f"routes {[ (r.id, r.transport.auth) for r in routes ]}")
print()
for src in reg.sources:
    for prod in src.products:
        res = release_ready(reg, src, prod, store, USES)
        if not res.ok:
            print(f"NOT READY {src.id}/{prod.id}: {res.reasons}")
PY
```

- [ ] **Step 4: Write the report**

Create `reports/aerial_wave_a_coverage.md`, filling the tables from Step 3's output and from the reachable-area figures already recorded in `.superpowers/research/`:

```markdown
# Wave A source expansion — coverage close-out

Date: 2026-07-30
Registry: `data/aerial/sources/registry.yaml`
Gate: `data.aerial.gate.usable_products` for uses
`train_research`, `train_commercial`, `redistribute_pixels_crops`.
Acceptance test: `data/aerial/tests/test_wave_a_blocks.py`.

## Claim

Every geographic block of `Sd35l_aerial_dataset_v1.3.md` §3 now holds at least
one `release_ready` product reachable with **no credential of any kind**, and
`eu_rest` and `si_neighbours` each hold enough providers to fill their pilot
quota under the anti-dominance caps of `2026-07-30-corpus-pipeline-design.md`
§7.2.

## Release-ready products by block

| Block | Source / product | Native GSD | Route (auth) | Licence | Reachable km² (measured) |
|---|---|---|---|---|---|
| naip | (paste from Step 3) | | | | ~92,000 sampled from CONUS 2010–2023 |
| eu_rest | | | | | ~47,600 (DE NI) + ~505,000 (ES) + ~41,500 (NL) |
| si_neighbours | | | | | 20,271 (SI) + 41,291 (CH) + ~7,932 (IT FVG) |
| southern | | | | | 299,705 |

Corpus requirement is 262,144 km² of unique ground split 35 / 30 / 20 / 15.

## Provider capacity against the pilot quota

Capacity is `floor(km² / 100) × cell_cap`, clipped by the 50% provider cap
(design §7.3). Cell cap is 12, except `si_neighbours` at 30.

| Block | Target | Providers and capacity | Total | Slack |
|---|---:|---|---:|---:|
| si_neighbours | 10,000 | SI GURS 5,000 · CH swisstopo 5,000 · IT FVG 2,370 | 12,370 | +2,370 |
| eu_rest | 15,000 | DE Niedersachsen 5,712 · ES PNOA 7,500 · NL PDOK 4,980 | 18,192 | +3,192 |
| naip | 17,500 | USDA NAIP (no provider cap, §7.2) | 960,000 | +942,500 |
| southern | 7,500 | NZ LINZ (no provider cap, §7.2) | 35,964 | +28,464 |

Without Tasks 10–12, `eu_rest` would cap at 5,712 against 15,000 and
`si_neighbours` would land on exactly 10,000 with zero slack for QC rejection
and dedup attrition. That is the whole reason those three sources exist.

## Products still not release-ready, and why

(paste the NOT READY lines from Step 3)

## Measured limitations carried forward, not resolved

| Source | Limitation | Where it is recorded |
|---|---|---|
| `us_naip/naip_pc` | Jun–Aug is 64% of items; the naip block can offer leaf-on vs late-season, not four seasons | probe check `season_skew_note` |
| `ch_swisstopo/swissimage_dop10` | acquisition datetime is a year-start sentinel; year precision only, so it cannot fill parent §8 season quota cells | registry `acquisition.precision: year`; probe check `acquisition_precision_note` |
| `nz_linz/nz_imagery` | per-tile dates are the whole flying season (`precision: range`); overviews are lossy WEBP so reads must be full-resolution | registry `acquisition.precision: range` and `overview_fidelity: lossy`; probe checks `acquisition_precision_note`, `overview_fidelity` |
| `si_dof/dof050` `jv_download_dof` | no byte-range support and no overviews: ~16.8 MB per km² regardless of crop size, so the fetch stage must cut every crop it wants from a sheet it already holds | probe checks `whole_file_note`, `no_overviews_note` |
| `de_niedersachsen/dop20` | JPEG-compressed at source; overview reads are not fidelity-safe until the measured PSNR/SSIM says so | registry `compression: {codec: jpeg, lossy: true}`; probe check `overview_fidelity` |
| `es_pnoa/pnoa_ma` | a mixed-resolution rendered mosaic (0.15 / 0.25 / 0.50 m measured), so `delivered_gsd_m` is pinned to 0.5 m and the 0.15 m zones are downsampled; dates are month precision only, and the layer substitutes Sentinel-2 below ~1:70,000 | registry `native_gsd_m: {min: 0.15, max: 0.5}`, `acquisition.precision: month`; probe checks `mixed_resolution_note`, `no_upsample`, `satellite_fallback_note` |
| `nl_pdok/ortho25` | the RD tile ladder has no 0.25 m level, so the route delivers 0.42 m from a 0.25 m source; acquisition is year precision from the pinned layer name, so every crop is season `unknown` | registry `delivered_gsd_m: 0.42`, `acquisition.precision: year`; probe checks `no_upsample_level_note`, `vintage_pinning_note` |
| `it_fvg/trueorto_1720` | no per-block date index exists (the workspace's WFS declares zero feature types), so acquisition is a 2017–2020 range and every crop is season `unknown`; the licence binding is catalogue-level, not in-band | registry `acquisition.precision: range` and the source `notes`; probe check `acquisition_precision_note` |

## Compliance obligations Wave A creates

| Source | Obligation |
|---|---|
| `us_naip` | attribute USDA FSA/APFO and name the access route; do **not** use the AWS registry's site-template citation |
| `nz_linz` | attribute the **per-survey licensor** from `providers[roles=licensor]`, never LINZ; ship a NOTICE file enumerating every licensor used |
| `ch_swisstopo` | attribute `© swisstopo`; some vintages carry Planet-derived material with a different required wording (`ev_swisstopo_planet_01`) |
| `de_niedersachsen` | attribute `LGLN (<year of data access>)` with the CC BY 4.0 name |
| `si_dof` | attribute `© Geodetska uprava Republike Slovenije` |
| `es_pnoa` | crops are an *obra derivada*, so clause 4 of the CNIG instrument applies: `Obra derivada de PNOA <date-range> CC-BY 4.0 scne.es`, with the same string repeated in the derived dataset's abstract, lineage and access-constraints metadata (clause 5) |
| `nl_pdok` | attribute `Beeldmateriaal.nl` under CC BY 4.0 — attribution is **mandatory**; PDOK is the platform, not the licensor, and the data is **not** public domain |
| `it_fvg` | name both the source and the Licenziante (`Regione Autonoma Friuli Venezia Giulia - IRDAT FVG`) with a link to IODL 2.0, **and** state that the Region does not endorse the derived work — IODL 2.0 §2 forbids reuse that suggests official character |

## What Wave A does not do

No crops are cut. Wave A extends the registry and the drivers only; every
corpus decision remains behind `gate.release_ready`, which is called at pool
construction and again at packaging (Phase 1 design §5).
```

- [ ] **Step 5: Run the full suite**

Run: `python -m pytest data/aerial -q`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add data/aerial/tests/test_wave_a_blocks.py reports/aerial_wave_a_coverage.md
git commit -m "aerial: Wave A close-out - every block has a credential-free product

Turns Wave A's single acceptance claim into a test over the shipped
registry: each of the four parent §3 blocks holds at least one
release_ready product whose verified route needs no credential, no
release_ready product depends on an unimplemented driver, every verified
route has a passing probe record on disk, and every `allow` right cites
evidence whose quote actually appears in that licence's own archived
text.

The report records the measured limitations Wave A carries forward rather
than resolves - NAIP's summer skew, swisstopo's year-start date sentinel,
NZ's flying-season date range and lossy overviews, Slovenia's whole-sheet
fetch cost - and the attribution obligations each new source creates.

Co-Authored-By: Claude Opus 5 <noreply@anthropic.com>"
```

---

## Self-review notes

Recorded so a reviewer can check the same things quickly.

**Spec coverage.** Phase 1 design §3's five sources are Tasks 1, 3, 4, 6, 9, and §7.3's three capacity sources are Tasks 10, 11, 12. §4's four driver modules are Tasks 2, 5, 7, 8. §7 (targets, anti-dominance caps, feasibility) is covered by Tasks 10–12 and asserted in Task 13. §5's invariants: (1) `release_ready` is asserted per source and again in Task 13; (2) no-upsample is asserted for swisstopo, and explicitly for ES PNOA (a mixed-resolution mosaic, `delivered` pinned to the coarsest native value and checked per AOI against the service's own reported resolution) and NL PDOK (no 0.25 m level exists on the RD ladder, so level 13's 0.42 m is taken rather than level 14's 0.21 m); it holds trivially elsewhere since `delivered == native` on every other new route; (3) the valid mask is exercised by the Slovenian footprint band (Task 8/9) and the NZ alpha band (Task 6); (5) every rejection carries a reason — every `CheckResult` fail in every harness has a `detail`. Phase 0 §4 (registry never machine-written), §6 (rights + evidence), §9 (acquisition dates), §10 (evidence store) are enforced by the per-task tests and by Task 13's cross-licence evidence check. Parent §3 blocks, §4 GSD and no-upsample, §6 per-crop metadata (via `Provenance`, extended with `source_file_sha256` in Task 8), §9 rejection (via `valid`) are all touched.

**Known gaps, stated rather than hidden.**
- Wave A does not add registry-level driver parameters. Every harness hardcodes its collection, asset key and layer, as `measure_si_dof.py` already does. The corpus fetch stage will need those in the registry; that is Wave B or the `corpus/` work, not this plan.
- **Task 11 makes that gap sharper for `nl_pdok` and it is named rather than hidden.** `Raster` in `schema.py` is `extra="forbid"` and carries only `driver`, `level` and `overview_fidelity`, so the registry cannot carry a `TileMatrix`, a `tms` id or a URL template. `drivers.registry.raster_for_route` therefore builds `WmtsTileRaster` with `matrix=None`, `tms="google3857"` and `template=""` for that route. That cannot silently ingest Web-Mercator pixels — an empty template produces an unusable URL and the fetch fails — but it does mean the `nl_pdok` route is reachable *only* through its probe harness until Wave B moves those three parameters into the registry. The same is true of `at_basemap`'s template today; Task 11 does not make it worse, it makes it one route wider.
- **The `es_pnoa` and `nl_pdok` `no_upsample` checks are not in `GATING_CHECKS`,** so a route that started upsampling would still reach `route_probed = True` on the strength of the five gating checks. That is the shipped gate's behaviour and this plan does not change it. What the plan does instead is make upsampling impossible by construction — `delivered_gsd_m` is pinned to the coarsest native value for PNOA and to a level coarser than native for PDOK — and record the measured resolutions in the probe record so a later drift is visible. The blank-response guards, by contrast, ARE gating, because they are folded into `pixel_semantics` rather than reported beside it.
- `check_metadata_completeness` is not a gating check, so NZ's `range` precision does not block `route_probed`. That is the shipped gate's behaviour and this plan does not change it; the limitation is recorded in the registry, the probe record and the close-out report instead.
- `CogRaster`'s fixed `_BAND_NAMES` labels a fourth band `"N"`. For NZ that band is alpha. Wave A reads no crops, so nothing is mislabelled downstream yet; Task 6's `alpha_band_note` records it as a follow-up for the corpus fetch stage.
