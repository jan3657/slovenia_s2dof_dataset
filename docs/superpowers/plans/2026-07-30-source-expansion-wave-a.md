# Wave A Source Expansion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Land four new access drivers and five new/replacement imagery sources in the aerial source registry so that all four geographic blocks of the corpus (`naip`, `eu_rest`, `si_neighbours`, `southern`) each hold at least one `release_ready` product reachable with no credentials.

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
- **Merge points.** `data/aerial/sources/registry.yaml` and `data/aerial/tests/test_registry_data.py` are edited by Tasks 1, 3, 4, 6 and 9. When those run in parallel worktrees, expect textual conflicts in the `sources:` list and in the expected-source-id set. Resolution is always the **union**; the final Wave A source-id set is exactly:
  `{"us_naip", "si_dof", "at_basemap", "de_niedersachsen", "ch_swisstopo", "nz_linz"}`.
- **Commit one commit per task**, using the exact message given in that task's final step.

### Live measurements this plan is built on (all 2026-07-30, this environment)

These supersede three claims in `docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md`; the plan follows the measurements.

| Claim in the design | Measured today | Consequence |
|---|---|---|
| swisstopo has **no** `/search` | `GET` and `POST https://data.geo.admin.ch/api/stac/v0.9/search` both return HTTP 200 with real features | `stac_items` is still needed, but for the *real* reasons: `StacDiscovery` returns one page and never follows `rel: next`, and swisstopo items carry no `properties.gsd` and no fixed asset key |
| Niedersachsen needs no new driver | items carry `bodenpixelgroesse: 20` (centimetres, sometimes int, sometimes string) and **no** `properties.gsd`, **no** `proj:epsg` | Niedersachsen also goes through `stac_items`, using property promotion rather than asset promotion |
| SI DOF sheet index is at `storitve.eprostor.gov.si/wfs-si-gurs/wfs` | that host returns **HTTP 404**; `https://ipi.eprostor.gov.si/wfs-si-gurs/wfs` returns HTTP 200 | use the `ipi.` host |
| `WmsGetMapRaster` mislabels a 4th band as NIR | already fixed in the shipped code: `band_order` is a constructor argument and a `declared + 1` band count drives `valid` | risk retired; `GeoTiffFileRaster` reuses the same convention |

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
| `data/aerial/sources/registry.yaml` | NAIP PC product + attribution fix + AWS demotion; new sources `de_niedersachsen`, `ch_swisstopo`, `nz_linz`; SI native route + corrected `dof050.compression` |
| `data/aerial/tests/test_registry_data.py` | expected source set per task; GSD-band test re-pointed at V1.3's rule |
| `data/aerial/tests/test_schema.py`, `test_gate.py`, `test_drivers_base.py` | re-point the "declared but unimplemented" assertions from `geotiff` to `mrf` |
| `data/aerial/probe/measure_si_dof.py` | one comment corrected (JPEG is a transit encoding, not the source codec) |

---

## Task dependency and parallelism

| Task | Depends on | Parallel-safe with |
|---|---|---|
| 1 — NAIP Planetary Computer | — | 2, 5, 7, 8 |
| 2 — `StacItemsDiscovery` | — | 1, 5, 7, 8 |
| 3 — Niedersachsen DOP20 | 1, 2 | 4, 6, 9 |
| 4 — swisstopo SWISSIMAGE | 1, 2 | 3, 6, 9 |
| 5 — `StacStaticDiscovery` | — | 1, 2, 7, 8 |
| 6 — NZ LINZ nz-imagery | 1, 5 | 3, 4, 9 |
| 7 — `WfsFeatureDiscovery` | — | 1, 2, 5, 8 |
| 8 — `GeoTiffFileRaster` | — | 1, 2, 5, 7 |
| 9 — SI DOF native route | 7, 8 | 3, 4, 6 |
| 10 — Wave A close-out | 1, 3, 4, 6, 9 | — |

Task 1 must precede 3, 4 and 6 only because it carries the V1.3 GSD-band test correction that those three sources need. Tasks 3, 4, 6 and 9 all edit `registry.yaml` and `test_registry_data.py`; see the merge-point note in Global Constraints.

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

### Task 10: Wave A close-out — prove every block has a credential-free release-ready product

The whole point of Wave A is one claim. This task makes it a test, and writes the report that states it with numbers.

**Files:**
- Create: `reports/aerial_wave_a_coverage.md`
- Create: `data/aerial/tests/test_wave_a_blocks.py`

**Interfaces:**
- Consumes: `load_registry`, `DEFAULT_REGISTRY_PATH` from `data.aerial.sources.loader`; `usable_products`, `release_ready` from `data.aerial.gate`; `ProbeStore` from `data.aerial.probe.runner`; the registry data landed by Tasks 1, 3, 4, 6 and 9.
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
Expected: PASS if Tasks 1, 3, 4, 6 and 9 have all landed. If a block fails, the assertion message names the per-product refusal reasons — fix the source, never the test.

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
one `release_ready` product reachable with **no credential of any kind**.

## Release-ready products by block

| Block | Source / product | Native GSD | Route (auth) | Licence | Reachable km² (measured) |
|---|---|---|---|---|---|
| naip | (paste from Step 3) | | | | ~92,000 sampled from CONUS 2010–2023 |
| eu_rest | | | | | ~47,600 |
| si_neighbours | | | | | 20,271 (SI) + 41,291 (CH) |
| southern | | | | | 299,705 |

Corpus requirement is 262,144 km² of unique ground split 35 / 30 / 20 / 15.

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

## Compliance obligations Wave A creates

| Source | Obligation |
|---|---|
| `us_naip` | attribute USDA FSA/APFO and name the access route; do **not** use the AWS registry's site-template citation |
| `nz_linz` | attribute the **per-survey licensor** from `providers[roles=licensor]`, never LINZ; ship a NOTICE file enumerating every licensor used |
| `ch_swisstopo` | attribute `© swisstopo`; some vintages carry Planet-derived material with a different required wording (`ev_swisstopo_planet_01`) |
| `de_niedersachsen` | attribute `LGLN (<year of data access>)` with the CC BY 4.0 name |
| `si_dof` | attribute `© Geodetska uprava Republike Slovenije` |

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

**Spec coverage.** Phase 1 design §3's five sources are Tasks 1, 3, 4, 6, 9. §4's four driver modules are Tasks 2, 5, 7, 8. §5's invariants: (1) `release_ready` is asserted per source and again in Task 10; (2) no-upsample is asserted for swisstopo and holds trivially elsewhere since `delivered == native` on every new route; (3) the valid mask is exercised by the Slovenian footprint band (Task 8/9) and the NZ alpha band (Task 6); (5) every rejection carries a reason — every `CheckResult` fail in every harness has a `detail`. Phase 0 §4 (registry never machine-written), §6 (rights + evidence), §9 (acquisition dates), §10 (evidence store) are enforced by the per-task tests and by Task 10's cross-licence evidence check. Parent §3 blocks, §4 GSD and no-upsample, §6 per-crop metadata (via `Provenance`, extended with `source_file_sha256` in Task 8), §9 rejection (via `valid`) are all touched.

**Known gaps, stated rather than hidden.**
- Wave A does not add registry-level driver parameters. Every harness hardcodes its collection, asset key and layer, as `measure_si_dof.py` already does. The corpus fetch stage will need those in the registry; that is Wave B or the `corpus/` work, not this plan.
- `check_metadata_completeness` is not a gating check, so NZ's `range` precision does not block `route_probed`. That is the shipped gate's behaviour and this plan does not change it; the limitation is recorded in the registry, the probe record and the close-out report instead.
- `CogRaster`'s fixed `_BAND_NAMES` labels a fourth band `"N"`. For NZ that band is alpha. Wave A reads no crops, so nothing is mislabelled downstream yet; Task 6's `alpha_band_note` records it as a follow-up for the corpus fetch stage.
