# Build-spec — Slovenia S2→sub-meter urban super-resolution dataset

Status: planning / blueprint (2026-06-15). GPU-free design doc; no code yet.
Goal: a national-scale, tightly co-registered **Sentinel-2 (10 m) → DOF (0.25 m)** dataset for
Slovenia, urban-focused but multi-class, to train/evaluate the cascade in this repo.

> Why it can beat the public sets: the HR source is **0.25 m lidar-orthorectified DOF**, far
> sharper than WorldStrat's SPOT 6/7 @1.5 m or SEN2NAIP's synthetic-from-NAIP @2.5 m. The risk
> is entirely **scale ratio, alignment, temporal change, and geographic narrowness** — each
> silently corrupts training (→ hallucination) if unmanaged. This spec is organized around
> controlling exactly those.

---

## 1. The decisions that frame everything

### 1.1 Scale ratio → build a **resolution pyramid**, not one ratio
S2 10 m → DOF 0.25 m is **40×**. Pure 40× is fully generative (no faithful detail recoverable);
4× (→2.5 m) is the realistic "faithful" ceiling. So downsample the 0.25 m DOF into a pyramid and
mint supervised pairs at every ratio:

| Pyramid level | HR GSD | Ratio vs S2 10 m | Regime |
|---|---|---|---|
| L0 | 0.25 m | 40× | fully generative |
| L1 | 0.50 m | 20× | generative |
| L2 | 1.25 m | 8× | mostly generative |
| L3 | 2.5 m | 4× | **faithful SR ceiling** |
| L4 | 5.0 m | 2× | faithful |

Multi-scale supervision is the dataset's core strength: train a faithful 4× stage and a
generative 8–40× stage *separately*, and supervise multi-scale consistency. (DOF025 is a 0.25 m
product; underlying aerial GSD is often ~0.16–0.25 m — treat **0.25 m as the usable ceiling**.)

### 1.2 Master grid / CRS
- **Master CRS = EPSG:3794 (D96/TM)** with **DOF as master**; warp everything onto it.
- Imagery resampling: **cubic / Lanczos**; masks/labels: **nearest**. Every reprojection blurs
  HR — minimize reprojections of the HR.
- CRS zoo to reconcile: DOF **EPSG:3794** (legacy D48 files / EPSG:3912), S2 **EPSG:32633**
  (UTM 33N — all of Slovenia is in zone 33N / MGRS band T), OSM **EPSG:4326**.

### 1.3 Canonical tile
Define the scene tile on the **S2 grid** to avoid the 40× tile-size blowup:
- **S2 256×256 px ≈ 2.56 km** scene pairs (WorldStrat/SEN2NAIP convention).
- Each scene pair holds: full **multi-date S2 stack** + co-registered **HR mosaic clip**
  (~10,240² @0.25 m, stored as COG) + conditioning rasters. Training patches are sampled at the
  desired pyramid level from these aligned pairs.

---

## 2. Caveats → design constraints (priority order)

| # | Risk | Mitigation (binding constraint) |
|---|---|---|
| a | **Temporal mismatch / content change** (DOF 2–4 yr cycle, leaf-on, per-sheet dates 2023–25; S2 continuous) → model invents change | Read **per-sheet DOF acquisition date** from GURS metadata; build each S2 stack from a window **around that date, same phenological season**. Urban: filter **construction change** via OSM/cadastre or a cheap change detector. |
| b | **Co-registration** — S2 absolute geolocation ~8–12 m (≈1 S2 px ≈ 40 HR px slip) | One **global S2→DOF sub-pixel align per tile** (AROSICS-style phase correlation) against a 10 m downsample of the HR. S2 multitemporal (GRI-refined) registration is already sub-pixel, so per-date chaos is avoided. |
| c | **DOF building lean** — classic DOF orthorectified to DEM but tall objects lean (>1.2 m near seams) | **Prefer true-ortho POF/POFI** where available (lidar+aerial flown together → lean removed; POFI adds NIR). CLSS lidar 2023–25 finishing → POF coverage growing. Where only classic DOF exists, anchor with **OSM building footprints**. |
| d | **S2 processing-baseline discontinuity** — baseline 04.00 (2022-01-25) added BOA offset (−1000 / `BOA_ADD_OFFSET`) | Pull from a **harmonized** collection (MS Planetary Computer / Earth Search apply the offset back) **or** correct from metadata. Always **SCL-mask** cloud/shadow/snow/cirrus; filter by scene cloud cover. |
| e | **Geographic narrowness** — ~20,300 km², ~58% forest; modest urban (Ljubljana, Maribor, Celje, Kranj) | Keep **multi-class** (urban + forest/farm/water/rock), **rebalance** so forest doesn't swamp urban. It's a temperate-Central-European prior — won't teach desert/tropical/megacity morphology. |
| f | **RemoteCLIP is a selector, not ground truth, and HR-only** | Apply RemoteCLIP to **DOF tiles** (in-domain), **never S2** (off-domain). Define "urban" by the more authoritative **cadastre/RABA building-density** (+ ESA WorldCover 10 m backstop); use RemoteCLIP only to **sub-categorize** (residential/industrial/historic) and cull bad tiles. |
| g | **Licensing** (clean even if published) | DOF **CC-BY 4.0**, S2 free-open Copernicus, OSM **ODbL** — attribution only. |
| h | **Bulk-download auth gotcha** | JGP/NNP need **Slovenian digital certificate + SI-PASS**. No eID → use **open OGC services** (WMTS/WMS/WCS, no auth). |

---

## 3. Sources & endpoints

| Layer | Product | Res / CRS | Dates | How |
|---|---|---|---|---|
| **HR target** | DOF025 (RGB), DOF050, DOF050IR; **POF/POFI** true-ortho | 0.25/0.5 m; EPSG:3794 | CAS 2–4 yr; latest **2023–25**; per-sheet dates in metadata | original raster: **JGP** (SI-PASS+cert) / **NNP** (large orders); no-auth: **WMTS/WMS**, **WCS** for raster |
| **LR input** | Sentinel-2 **L2A** + **SCL** (L1C optional) | 10/20/60 m; UTM 33N | 2015–present; ~2–3 day effective revisit | **CDSE** (STAC/OData/S3) or harmonized **MS Planetary Computer** / **AWS Earth Search** |
| **Vectors** | OSM roads/buildings/water/landuse | vector; EPSG:4326 | daily | **Geofabrik** Slovenia `.osm.pbf` / **Overpass** for AOIs |
| **Urban/semantics** | RemoteCLIP (selector); RABA land-use; building cadastre; ESA WorldCover / Dynamic World | — | — | RemoteCLIP GitHub/HF; RABA + building outlines via GURS WFS/JGP; WorldCover via CDSE/Zenodo |

**Concrete endpoints**
- **DOF no-auth tiles (WMTS):** `prostor4.gov.si/ows2-gwc-pub/service/wmts?request=GetCapabilities`
  — layers e.g. `SI.GURS.ZPDZ:DOF050`, plus a published `DOF025` layer. EPSG:3794, CC-BY 4.0.
  WMTS tiles are 8-bit/compressed; for **original-quality raster use the WCS** endpoint (grab the
  exact WCS/WFS URLs from the "Povezave/Links" tab on the e-prostor *javni-dostop* page). DOF is
  tiled on the **1:5000 (TTN5)** sheet grid → mosaic sheets.
- **DOF bulk app (auth):** JGP `ipi.eprostor.gov.si/jgp/`; large-area orders via NNP.
- **Sentinel-2 CDSE:** portal `dataspace.copernicus.eu`; STAC `stac.dataspace.copernicus.eu/v1`
  (collection `sentinel-2-l2a`; filter `eo:cloud_cover`, `datetime`; sort `snow_cover`). Spec
  1.1.0; legacy `catalogue.dataspace.copernicus.eu/stac` **deprecated from 2025-11-17**. OData/
  OpenSearch download needs a free account + token; new STAC also exposes an **S3 interface**
  (CDSE S3 keys, no token refresh, full spectral set). CDSE replaced the retired SciHub.
- **Easier S2 (recommended for prototyping):** MS Planetary Computer
  `planetarycomputer.microsoft.com` (`sentinel-2-l2a`) and AWS Earth Search
  `earth-search.aws.element84.com/v1` (`sentinel-2-l2a`, `sentinel-2-c1-l2a`) — harmonized L2A
  COGs, baseline offset already handled, no SAFE archives.
- **S2 tiles:** Slovenia ≈ a dozen 100 km tiles in 33Txx; resolve exact IDs per AOI from the
  catalog or the S2 tiling-grid KML.
- **OSM:** `download.geofabrik.de/europe/slovenia.html` (daily `.osm.pbf`) or Overpass per-AOI.
- **RemoteCLIP:** `github.com/ChenDelong1999/RemoteCLIP` (+ HF mirror) — OpenCLIP **ViT-L-14**
  (the same checkpoint already used in this repo at `data/tiling/remoteclip_classify.py`).

---

## 4. Build pipeline (8 phases)

- **P0 — Fix targets & grid.** Set master CRS EPSG:3794 (DOF master); set canonical S2-256px tile
  (≈2.56 km) → HR clip ~10,240² @0.25 m COG. Define the pyramid levels (§1.1).
- **P1 — Define urban AOIs.** Rasterize building cadastre / RABA → per-cell **building-density**
  grid → threshold → urban cells. Optionally rank/sub-classify with RemoteCLIP on a DOF thumbnail.
  Keep a **parallel non-urban-class sample** for the semantic model.
- **P2 — Acquire HR.** Per AOI fetch **DOF025, preferring POF/POFI**, via WCS (original raster) or
  JGP. **Record per-sheet acquisition date** (needed in P3). Mosaic, clip to grid, hold at 0.25 m,
  build the downsample pyramid.
- **P3 — Acquire S2 temporal stack.** STAC query over bbox, `datetime` **windowed around the DOF
  date** (same season), `cloud_cover` < ~10–20%. Pull 10 m (B2,B3,B4,B8) + 20 m (B5,B6,B7,B8A,
  B11,B12) + **SCL** (+60 m optional). Harmonize baseline offset; SCL-mask; keep **N best clear
  dates (≥18, Satlas convention)** — the stack is the most reliable source of *real* sub-pixel
  detail, so don't skimp.
- **P4 — Co-register & resample.** Reproject to master grid. Global **S2→HR** align (AROSICS vs a
  10 m HR downsample). Resample HR pyramid onto the exact tile grid → LR/HR pixel-aligned at
  integer ratios.
- **P5 — Vectors & semantic channels.** Clip OSM (roads/buildings/water/landuse) per tile,
  rasterize to HR grid as conditioning channels. Add land-cover class map (RABA / WorldCover).
  This enables SPADE/ControlNet/OSM-conditioned generation (fixes dead-end roads, impossible roofs).
- **P6 — QC & filtering** (the anti-hallucination gate — see §5). Reject/flag on misregistration,
  cloud/shadow, large temporal change. Store a per-tile **alignment score**; keep clean vs noisy
  splits for curriculum.
- **P7 — Package & split.** Store aligned scene pairs (COG / Zarr / WebDataset):
  `{S2 stack [T×C×H×W], HR pyramid [levels], OSM+semantic rasters, masks, metadata: dates, CRS,
  offsets, alignment score}`. **Split geographically** (hold out whole regions — random tiling
  leaks across the HR/LR pair); stratify by land-cover / urban subtype.

---

## 5. QC thresholds (numeric, P6)

| Check | Keep if | Action otherwise |
|---|---|---|
| Post-coreg residual (S2→HR) | RMSE **< 0.5 S2 px (≈5 m)**, ideally < 3 m | > threshold → "noisy" split or reject |
| DOF positional accuracy | RMSE **< 1.0 m** (ASPRS 1.21 m @95% for 2017+ orthos) | prefer POF; flag classic-DOF urban |
| Building lean (urban, classic DOF) | < **1.2 m** | use POF/POFI; else down-weight |
| S2 scene cloud cover | **< 10–20 %** | drop scene |
| S2 per-pixel SCL | not cloud/shadow/snow/cirrus | mask pixel; require ≥X% valid |
| Clear dates per tile | **≥ 18** (else ≥ N usable) | drop tile or mark low-T |
| Temporal change (DOF-date HR vs S2 median) | below change-score thr | flag construction (OSM/cadastre); curriculum |
| Baseline offset | applied (harmonized) or corrected | reject uncorrected baseline-crossing stacks |

Store **alignment + cloud QC scores per tile** → curriculum learning and per-stage metric gating.

---

## 6. "Strongest possible" upgrades (each maps to a repo lever)
1. **POF/POFI true-ortho** for urban → lean-free, far better building registration.
2. **Resolution pyramid** → multi-scale supervision; separate faithful-4× and generative-8–40× stages.
3. **Full S2 temporal stack** (not one frame) → real recovered detail; enables a multi-temporal baseline.
4. **OSM + RABA/WorldCover conditioning channels** baked in → structure-/semantic-aware generation.
5. **Keep NIR both sides** (DOF050IR + S2 B8/B8A) → NDVI/vegetation conditioning.
6. **Tight date-matching + change-filtering** → less hallucinated change (biggest silent failure).
7. **Per-tile alignment + cloud QC scores** → curriculum + gating.

---

## 7. Open decisions to confirm before scaling
1. **Original-raster route:** is public **WCS/WMTS** 0.25 m coverage sufficient, or do target AOIs
   need the **NNP order** route (and a Slovenian eID for JGP/NNP)? WMTS 0.25 m exists but is
   compressed — WCS for training-grade raster.
2. **Per-sheet DOF dates** for the target cities — drives the entire S2 windowing (P3).
3. **S2 source for v1:** start on harmonized **Planetary Computer / Earth Search** (offset handled,
   COGs) and only fall back to **CDSE** for anything they lack.
4. **Urban definition primary key:** cadastre/RABA density (recommended) with RemoteCLIP as
   sub-classifier — vs RemoteCLIP-primary (more false positives).

## 8. First implementable slice (suggested v0, no auth required)
One AOI (Ljubljana centre), public WMTS/WCS DOF + harmonized Earth Search S2 stack, OSM from
Geofabrik, single pyramid pair at **L3 (2.5 m, 4×)** to validate the **co-registration + QC**
machinery end-to-end before scaling to the pyramid and the national tile set. Deliverables: the
STAC S2-stack downloader, the WCS DOF fetch+mosaic, and the AROSICS S2→HR align step.

## 8b. v0 implementation status (2026-06-15) — `data/slovenia/build_pair.py` ✅ DOWNLOAD; ⚠ COREG
**Built & validated end-to-end** on Ljubljana centre (1.28 km tile, no auth):
- **Endpoints (via cluster proxy):** S2 Earth Search / Planetary Computer / CDSE `[200]`,
  Geofabrik `[200]` ✅. **GURS old `prostor4.gov.si` is DEAD `[000]`** — use the NEW WMS
  `https://storitve.eprostor.gov.si/ows-pub-wms/SI.GURS.ZPDZ/ows`, layer **`DOF5`**, CRS
  **EPSG:3794** or **CRS:84** (NOT EPSG:4326 → blank tile).
- **Download works both sides:** DOF WMS GetMap @0.5 m (2560²) real imagery; S2 L2A best-clear
  (harmonized Earth Search) windowed-read → 128² @10 m reflectance.
- **First pair:** `data/sat_data/slovenia_v0/ljubljana_centre.npz` {lr [3,128,128] refl,
  hr [3,2560,2560] sRGB, hr_l3 [3,512,512] @2.5 m, meta}; preview
  `reports/assets/slovenia_v0_ljubljana_centre.png` — visually well-aligned (castle hill/river/
  old town), DOF far sharper than S2 (value proposition confirmed).
- **Deps present:** rasterio, pystac_client, geopandas, shapely, pyproj, skimage, requests.
  **MISSING:** arosics, stackstac, owslib.

**Open issue — coregistration (make-or-break):** naive global phase correlation (raw /
Sobel-gradient / high-pass) **fails to lock** (err=1.000, spurious ~69 m shift) on S2-reflectance
vs DOF-sRGB. Pairs are still **nominally aligned** via the shared EPSG:3794 bbox (residual ≤ S2
geoloc ~8–12 m, visually good). Next: try **AROSICS** (local multi-window + reliability filtering)
or feature-based align; until then treat v0 pairs as ~1-S2-pixel aligned and QC-flag.
**Also unresolved:** radiometric harmonization (S2 reflectance vs DOF 8-bit sRGB).

## 8c. Coregistration stage (2026-06-15) — `data/slovenia/coregister_pairs.py`
Coreg is now a **separate, idempotent, batchable** stage (build_pair.py only downloads + writes a
**schema_version=2** .npz with a read MARGIN (default 4 S2 px) + alignment placeholders).

**Architecture (done):** scene-grouped (one rigid shift per S2 scene, estimated from the most
edge-rich AOI), registration at a **common working GSD** (default 10 m) on **Sobel-gradient**
images, **matcher ladder** AROSICS→ECC→MI→bounded-NCC (first confident lock wins), then sub-pixel
`ndimage.shift` applied to the full-res S2 with the **margin cropped back**. **Guards:** reject if
post-NCC < `CONF_FLOOR=0.25` OR |shift| ≥ `0.9·max_shift` (boundary drift = no interior peak) OR
|shift| > `--max-shift-m` (default 15 m). Builds a **DOF pyramid** (0.5/1.25/2.5/5 m) and tags each
level `fidelity` vs `conditioning_only` by `residual_m/level_gsd ≤ 1.5 px` → `trusted_scales`.
Writes back to the .npz (+ .json + per-scene sidecar) and a **PRE/POST edge-overlay** PNG.
Idempotent (skips done pairs; `--force` re-runs). Installed **SimpleITK 2.5.5** (MI active);
AROSICS still blocked (no GDAL, and the venv had **no pip** — bootstrapped via `ensurepip`).

**Empirical result on Ljubljana centre — NO classical lock (conclusive):** NCC, ECC, **and MI**
all drift to the max-shift boundary with peak/metric ≈ 0.05–0.12 across working-GSD {10,5,2.5} and
{vis,NIR} channels. The correlation surface is **flat/weak** → there is no exploitable cross-modal
peak for this vegetation-dominated (castle-hill) summer pair. The stage therefore **correctly
rejects → nominal** (shift 0, conf 0.12, residual ~8.8 m, `trusted_scales=[]` → all levels
conditioning-grade). This is the guard working as intended ("no-peak must not pick noise"), not a
bug: the pairs remain ~1-S2-pixel aligned via the shared bbox and are usable at **conditioning
grade**; none reach **fidelity grade** until a real lock is achieved.

### Decisive diagnostic (2026-06-15, `--diagnose`) → verdict + fixes
Ran an **unbounded ±60–80 m NCC-surface** diagnostic (TASK A, `coregister_pairs.py --diagnose`)
with peak-to-sidelobe ratio (PSR) + RGB pre/post overlays, to separate three hypotheses:
- **(C) transform/grid bug — RULED OUT.** DOF & S2 are fetched on the *identical* EPSG:3794
  bbox, both north-up, so a gross offset is structurally impossible; luminance is **+0.069 at
  zero-shift with its peak near zero (−20,0)** → pairs are *roughly nominally aligned*. The
  per-feature argmax directions are **inconsistent** (grad→−60dy, lum_inv→+60,+60, nir→+50,−20)
  — a real offset would be one consistent direction. **However the diagnostic DID expose a real
  state bug:** the coreg writer overwrote `lr`/`hr` with the cropped core, so each `--force`
  re-cropped the margin and **progressively shrank the tile** (136→96 px). **Fixed:** writes are
  now **non-destructive** — original margin-extended `lr`/`hr` are preserved; coregistered core
  goes to `lr_coreg`/`hr_core` + pyramid `hr_<gsd>`; idempotent across repeated `--force`.
- **(B) guard too tight — RULED OUT.** No sharp peak exists even unbounded at ±60–80 m
  (PSR ≤ 1.21 everywhere); raising `--max-shift-m` to 40 does not help.
- **(A) genuinely weak signal — CONFIRMED.** Flat correlation across gradient+luminance+MI,
  GSD {10,5,2.5}, vis+NIR, at **both 1.3 km and 5 km** windows (5 km PSR ≤ 1.19, peak ≤ 0.07).
  S2's smooth 10 m MTF + cross-modal radiometry + the vegetation-dominated scene leave no
  lockable structure. Prime suspect per caveat (a): **DOF acquisition date ≠ S2 date** (content
  drift) — get the per-sheet DOF date and window S2 to it.

**Resolution / current state:**
- **TASK C** `--scene-window E,N,SIZE` (large-window scene shift applied to all tiles of a scene)
  is implemented; on this scene it correctly reports **LOCKED=False → leaves nominal** (it will
  lock and propagate a shift on scenes that *do* have signal).
- **TASK D** gate honored: verdict is **not INSIDE**, so **AROSICS/GDAL is NOT installed** (no
  sharp peak for tie-points either). A clearly-marked **CFOG / phase-congruency** matcher stub
  (`_match_cfog`) is left as the next upgrade — a dense cross-modal descriptor is the right tool
  when intensity/gradient NCC is flat.
- Ljubljana pair stands at **nominal / conditioning-grade** (`residual ~9 m`, `trusted_scales=[]`).
  Path to fidelity-grade: (1) **date-match DOF↔S2** (most likely root cause), (2) implement
  **CFOG** matching, (3) try **low-vegetation industrial AOIs**, then (4) AROSICS if a sharp peak
  appears. Installed this session: **SimpleITK 2.5.5** (MI active), **pip** (via `ensurepip`).

**To actually reach fidelity-grade (next):** (1) **AROSICS with GDAL** (apt `libgdal-dev` + matching
`gdal` wheel) — local multi-window tie-points + RANSAC are built for exactly this S2-vs-reference
case and should lock where global metrics can't; (2) register on a **larger context window**
(more roads/edges) and apply the scene shift to small tiles; (3) try **structure-rich, low-vegetation
urban AOIs** (industrial grids) where edge correlation is stronger; (4) a learned cross-modal matcher.
Until then, pairs are tagged conditioning-only and the `--force`-reproducible numbers above stand.

## 8d. ROOT-CAUSE diagnosis (2026-06-15) — VERDICT: **DATE/SEASON (phenology)**, not modality/grid
Ran 2 discriminating experiments + a sanity check + a windowing-hygiene check to decide the binding
constraint *before* committing to the expensive date-matching build. CPU+network only; reused
`coregister_pairs.py --diagnose`; new driver `data/slovenia/diag_rootcause.py` (multi-date sweep +
mono-modal sanity). Artifacts: `data/sat_data/slovenia_exp1/{btc_industrial,brnik_airport}.npz`
(real structured pairs), `data/sat_data/slovenia_prop/ljubljana_grid.npz`, named overlays
`reports/assets/slovenia_diag_{btc_summer_LOCK,ljubljana_spring_LOCK,ljubljana_summer_FLAT}.png`.

**VERDICT — the binding constraint is DATE/SEASON, modulated by CONTENT/SCALE; it is NOT modality
and NOT a transform/grid bug.** Evidence:
- **SANITY (mono-modal, rules out matcher/geoloc bug):** two S2 **summer** dates over the Ljubljana
  AOI register to *each other* at **(0,0), peak 0.758, PSR 1.69** (sharp). So the FFT-NCC matcher
  works and S2 absolute geoloc is already sub-pixel — the cross-modal summer flatness is neither a
  matcher bug nor a gross offset. (My first sanity pick — Feb-14 vs Nov-05, the two lowest-sun
  scenes 9 mo apart — wrongly failed; close same-season pairs are the correct control.)
- **EXP2 (date sweep, SAME DOF + SAME AOI, only the S2 date varies):** the ONLY genuine *interior*
  lock across the year is **leaf-off early-spring 2024-03-20** — vis **(0,0) PSR 1.40 zeroNCC 0.496**,
  nir **PSR 1.84**. Summer **07-18 PSR 1.24 / 09-21 PSR 1.04 are FLAT (boundary argmax)**; winter
  02-14 & autumn 11-05 give boundary-pinned PSR≈1.37 at ±60 m with peak≈0.03–0.19 = low-sun noise,
  NOT real locks. ⇒ **PSR depends on season; the leaf-off date rescues the very tile that fails in
  summer.** This is spec **caveat (a)** confirmed empirically: leaf-on canopy + veg reflectance
  hides the ground/built structure that the DOF shows; leaf-off exposes it.
- **EXP1 (structure, summer):** **BTC** big-footprint retail/industrial (huge flat roofs, wide
  roads, parking — coarse >10–20 m geometry that survives S2's 10 m MTF) **LOCKS in summer**:
  diagnose (0,0) **PSR 1.94**; production ladder picks **ECC, conf 0.415, shift (−1.9,−3.6) m**
  (≈4 m, plausible), **NOT rejected → first real production lock**, `trusted_scales=[5.0]`. The
  fine-grained historic **Ljubljana grid** is **flat even in its own granule/date** (33TVL 07-18,
  PSR 1.04). **Brnik airport** = aligned but broad (zeroNCC 0.80, PSR 1.13: flat aprons, few edges).
  ⇒ **CONTENT/SCALE modulates**: coarse built structure can lock leaf-on; fine-grained/vegetated
  needs the leaf-off date.
- **HYGIENE:** `_ncc_surface` already applies **Hann taper + zero-mean** before the FFT xcorr;
  re-running the clean pair still boundary-pins at (−60,0) PSR 1.24 ⇒ the flatness is a *genuinely
  flat surface*, not spectral leakage (windowing did not change the argmax).
- **Granule note:** Ljubljana sits on the **33TVL/33TVM MGRS seam** (centre/grid = 33TVL; BTC/Brnik
  = 33TVM). On 2024-07-18 the 33TVL granule is 3.2 % cloud but 33TVM is 30 % — so structured tiles
  were date-shifted to the clear **2024-08-07 33TVM** scene (same season). Scene-shift propagation
  groups by `s2_scene_id`, so a 33TVM lock can't be propagated to a 33TVL tile (different granule);
  the `ljubljana_grid`(33TVL) propagation test correctly **rejected → nominal** because that scene
  has no leaf-on lock to propagate.

**Recommended next tool (in priority): (1) DATE-WINDOW the S2 stack to leaf-off / pre-green-up
acquisitions** (late autumn–early spring) matched to the per-sheet DOF date — the cheap,
high-impact fix; locks land at ≈0 shift, confirming the shared-bbox nominal is already correct
where signal exists. (2) **Scene-propagation** (already working) to carry a structured-tile lock to
quiet tiles *within the same granule*. (3) **Replace the residual proxy** `residual_m=(1−NCC)·gsd`
with the actual peak offset / peak sharpness — cross-modal NCC ceilings at ~0.4–0.5, so even clean
locks (peak at 0,0) report ~5–6 m residual and only earn the 5 m level fidelity; the *geometric*
residual is sub-pixel, so this proxy — not the alignment — is what currently blocks 2.5 m fidelity.
(4) **CFOG / AROSICS** reserved for the residual hard cases (leaf-on fine-grained tiles). Net: the
make-or-break coregistration is **solvable** — pick leaf-off S2 and/or coarse-structure AOIs, and
fix the residual metric — no learned matcher required for v1.

## 8e. The coregistration RECIPE — anchor-scene + PSR-calibrated residual (2026-06-15) ✅ FIDELITY
Two changes turn §8d's diagnosis into a working recipe that earns **2.5 m (and 1.25 m) fidelity
grade without a learned matcher**. Both implemented in `data/slovenia/coregister_pairs.py`
(+`build_pair.py`), validated on pairs we already had. CPU+network only.

### CHANGE 1 — Anchor-scene design (decouple shift MEASUREMENT from training INPUT)
The DOF is leaf-on summer, so the **training LR** must be leaf-on near the DOF date (content-matched
— don't teach the SR model spring→summer green-up), but leaf-on cross-modal locks are flat (§8d).
Resolve by **separating roles**:
- **ANCHOR scene** (one per MGRS granule): the clearest **leaf-off / pre-green-up** S2 acquisition,
  used ONLY to **measure** the S2→DOF geometric shift (this locks).
- **TRAINING LR**: clearest leaf-on S2 near the per-sheet DOF date.
The measured shift is applied to the training pair(s). Justification: the offset is **sensor/orbit
geometry, not season** — SANITY (§8d) proved S2 intra-granule registration is sub-pixel, so a shift
measured on any date of a granule transfers to all its dates. Implementation: `--anchor-window
START/END` mode groups pairs **strictly by MGRS tile** (`mgrs_tile()`), fetches the **k clearest
leaf-off candidates of that tile** (`build_pair.list_s2_candidates`, tile-filtered), measures each on
vis+nir via NCC-surface argmax + PSR + c2f sub-pixel refine (`measure_anchor_shift`), keeps the
**best lock** (PSR≥`PSR_LOCK`=1.3 and |shift|≤max), and applies it to every training pair of the
granule. **Never crosses the 33TVL/33TVM seam** — each granule needs its own anchor. (Lowest-cloud
alone is a poor selector — a clear leaf-off scene can still be flat; hence k candidates.)

### CHANGE 2 — PSR-calibrated geometric residual (replace `(1−NCC)·gsd`)
`data/slovenia/calibrate_residual.py` injects known shifts {0.25,0.5,1,2,4} px (x&y) on locking
tiles and measures recovered-vs-injected localization RMSE vs the surface PSR:

| tile | PSR | peak | localization RMSE | RMSE px |
|---|---|---|---|---|
| ljubljana leaf-on (flat) | 1.24 | 0.328 | **18.6 m** | 1.86 |
| brnik (broad peak) | 1.13 | 0.796 | 0.97 m | 0.097 |
| ljubljana leaf-off | 1.40 | 0.496 | 0.58 m | 0.058 |
| BTC (sharp) | 1.94 | 0.371 | 1.12 m | 0.112 |

**Finding:** once a lock clears the **PSR≥1.3 gate**, localization is **sub-pixel (0.6–1.1 m)**,
~flat in PSR; the only catastrophic case (18.6 m) sits **below** the gate and is correctly rejected.
So PSR is the **gate**, and within the locked regime residual is a conservative ~1–2 m envelope over
the measured points (vs the old proxy's modality-contaminated 5–9 m). Encoded as
`residual_m_from_psr(psr)` = monotone interp over anchors `[(1.30,2.0),(1.40,1.6),(1.94,1.2),
(2.20,1.0)]` m @10 m grid; PSR<1.3 ⇒ residual = working_gsd (conditioning only). `trusted_scales`
derive from it via the existing `grade_levels` (fidelity iff residual_px ≤ 1.5 at the level GSD).

### End-to-end validation (per granule; schema_version bumped 2→3, idempotent, keys backward-compat)
- **33TVM** (btc_industrial, brnik_airport, + the seam AOI ljubljana_centre rebuilt on 33TVM):
  anchor **S2B_33TVM_20240320 (leaf-off), PSR 2.19, shift (−1,−3) m** → calibrated residual
  **1.01 m** → **`trusted_scales=[1.25, 2.5, 5.0]`** for all. **2.5 m AND 1.25 m fidelity now
  honestly earned** for a (0,0)-class sharp lock (vs the old proxy on BTC: ECC conf 0.415 →
  residual 5.85 m → only `[5.0]`). 0.5 m stays conditioning = the generative/ControlNet target.
- **33TVL** (ljubljana_centre/grid as originally built): the granule's own leaf-off view of these
  **seam-edge fine-grained** tiles is flat on every March candidate (PSR 0.8–1.0) → **correctly
  rejected → nominal/conditioning**. This is the no-cross-seam guard working, not a failure: Ljubljana
  sits on the **33TVL/33TVM seam** and 33TVL images it at its degraded **eastern edge**.
  **Recipe consequence (build-side):** build seam AOIs from the granule that images them well
  (here **33TVM**) — then they lock and reach fidelity (demonstrated: `ljubljana_centre_vm` →
  `[1.25,2.5,5.0]`). Generalize in P1/P3: pick each AOI's covering granule, not whichever
  `build_pair` defaulted to.

### Net
The coregistration is **finalized for v1**: per-granule leaf-off **anchor** measures the shift,
applies it to leaf-on **training** pairs, and the **PSR-calibrated** residual earns honest
**2.5 m + 1.25 m fidelity** on locked granules — no CFOG, no AROSICS. Remaining work is build-side
(granule selection for seam AOIs; per-sheet DOF-date windowing of the training LR) and scaling the
anchor pass across the national tile set. Artifacts: `coregister_pairs.py --anchor-window`,
`calibrate_residual.py`, grade sidecars under `data/sat_data/slovenia_anchor_val{,2}/`.

## 9. NATIONAL corpus build v1 (2026-06-15) — pipeline + validated slice
End-to-end national corpus pipeline, reusing `build_pair.py` + the finalized `coregister_pairs.py`.
Four scripts, idempotent / resumable / batchable; CPU+network only.

### Data sources resolved (investigation)
- **AOI scorer = ESA WorldCover 2021 10 m**, public AWS COG (`esa-worldcover.s3...`, **no auth**) —
  built-up class 50 for urban, tree 10 / crop 40 / water 80 / bare 60 for the tail.
- **DOF acquisition date: NOT exposed by GURS** — `DOF5` GetFeatureInfo returns only RGB band
  values, no date field (the layer is an ImagePyramid mosaic). → per-cell **`date_match_path =
  cas_fallback_2024`** (clearest leaf-on summer S2 of the recent CAS year); per-sheet date remains
  spec open-decision #2 (would need the GURS CAS index, not the WMS).
- **HR**: live `DOF5` WMS GetMap @0.5 m EPSG:3794; **LR/anchor**: Earth Search S2 L2A.

### Pipeline (STEP 1→5)
1. `select_aois.py` — tiles Slovenia on the EPSG:3794 1.28 km grid; **urban** = densest built-up
   cells around 20 city seeds (WorldCover built-up frac ≥ 0.30, top-k per city); **tail** =
   national grid stratified by dominant non-urban class. → `aoi_manifest.csv`
   (**127 cells: 75 urban / 20 cities + 52 tail**). Cheap (windowed COG reads only).
2. `build_corpus.py` — per cell: **seam-aware granule choice** (try covering granules in cloud
   order, keep the first with ~full S2 valid coverage → operationally implements the §8e
   33TVL/33TVM lesson, no tile geometry needed), CAS-fallback leaf-on S2 + DOF5, save schema-3-ready
   npz with WorldCover class/scores + chosen granule + date-match path. Resumable (skip built).
3. `coregister_pairs.py <dir> --anchor-window` — per-granule leaf-off **anchor pass** (multi-
   candidate, vis+nir), now also records **vis_shift / nir_shift / vis-nir agreement / peak
   curvature** per granule and per pair; calibrated residual → `trusted_scales`.
4. `make_manifest.py` — one-row-per-pair `manifest.{csv,parquet}` + QC summary + contact sheet;
   splits **`scales_fidelity_earned` (≥2.5 m) vs `scales_provisional` (1.25 m)** so 1.25 m is
   flagged, not asserted.

### Validated slice (18 cells requested → 15 built, 3 skipped)
- **3 skips** = tail cells the national grid sampled **outside Slovenia** (WorldCover 3° bbox
  spills into HR/AT/IT/Adriatic) → DOF5 returns a blank tile → caught by the blank-DOF guard and
  skipped. (Fix for full run: clip the tail grid to the national boundary.)
- **15 pairs over 6 granules, 100 % fidelity, full S2 coverage, cloud 0–7.6 %:**

  | granule | cells | anchor (leaf-off) | PSR | residual | grade |
  |---|---|---|---|---|---|
  | 33TWM (Maribor/Celje/Ptuj/…) | 5 | 2024-03-20 | 2.51 | 1.0 m | fidelity |
  | 33TVM (Ljubljana/Kranj/Velenje/…) | 5 | 2024-03-20 | 2.55 | 1.0 m | fidelity |
  | 33TUL (Koper/N.Gorica) | 2 | 2024-03-20 | 1.43 | 1.58 m | fidelity |
  | 33TWL (Novo Mesto) | 1 | 2024-03-20 | 3.15 | 1.0 m | fidelity |
  | 33TVL (Postojna) | 1 | 2024-03-25 | 2.59 | 1.0 m | fidelity |
  | 33TUM (tail) | 1 | 2024-03-25 | 1.41 | 1.60 m | fidelity |

  **6/6 granules locked.** Confirms the recipe at national scope: one leaf-off anchor per granule
  propagates a sub-pixel shift to all its cells (incl. non-structured/tail cells), and the
  PSR-calibrated residual earns 2.5 m fidelity (1.25 m provisional). 33TVL locks here (PSR 2.59)
  where the §8e seam test failed — because the granule's lead is a well-covered interior cell
  (Postojna), not the seam-edge Ljubljana tile.

### Deliverables & how to scale
- `data/sat_data/slovenia_corpus/{aoi_manifest.csv, pairs/*.npz, manifest.csv, manifest.parquet}`;
  contact sheet `reports/assets/slovenia_corpus_contact.png`; per-granule anchor sidecars.
- **Full national run** (resumable): `python data/slovenia/build_corpus.py` (all 127 cells) then
  `python data/slovenia/coregister_pairs.py data/sat_data/slovenia_corpus/pairs --anchor-window
  2024-02-15/2024-04-15 --force` then `python data/slovenia/make_manifest.py`. Only a representative
  slice was downloaded in-session (each pair ≈ 90 s of DOF+S2 fetch).
- **Known limitations / next**: (a) clip the tail grid to the Slovenia boundary (avoids the
  out-of-country blank-DOF skips); (b) urban count is tunable — lower `--urban-min-built` or raise
  `--per-city`/`--city-radius` to reach the spec's 150–300 urban cells; (c) radiometric
  harmonization (S2 reflectance vs DOF 8-bit sRGB) still UNRESOLVED; (d) per-sheet DOF dates (CAS
  index) would replace the CAS-year fallback for tighter content matching.

## 10. Overnight QC / hardening pass (2026-06-16) — `data/slovenia/overnight.py`
Read-only/ADDITIVE pass on the **complete national corpus (128 pairs, 7 granules)** — gated on the
build, log-and-continue, source arrays never touched (additive JSON-sidecar writes + manifest
regen). Report: `reports/overnight_2026-06-16.md`; per-task JSON under
`data/sat_data/slovenia_corpus/overnight/`.

**Build outcome (full nation): 128 pairs, 7/7 granules locked (anchor PSR 1.41–2.78), 100% fidelity
in EVERY land-cover class** (urban 91, forest 17, farmland 10, water 5, karst-rock 5). The expected
"tail = conditioning" did NOT hold — and the reason is the design, reported honestly: grade is
**per-granule** (one leaf-off anchor per MGRS granule, applied to all its cells), and every Slovenian
granule contains a structured (usually urban) cell whose leaf-off anchor locks, so forest/farm/water/
karst cells **inherit** their granule's sub-pixel shift → fidelity. Per-cell rural lockability is
irrelevant once the granule anchor locks.

**T1 — integrity/leakage:** 0 hard failures (no NaN/inf/shape/missing-field/duplicate). A per-pair
own-registration cross-check (each pair's own leaf-on NCC lock vs the applied granule shift, sub-pixel
refined) **FLAGGED 4 pairs** (`misreg_flag=True`: celje_03 6.2 m, tail_crop_06 10.4 m, tail_tree_00
6.8 m, tail_water_04 6.0 m) where the granule-uniform shift leaves ~1 S2-px local residual → their
2.5 m fidelity is suspect (treat as conditioning ≤2.5 m or re-register per-cell). Honest implication:
the single-shift-per-granule model is good to ~1 px but not exact for ~3% of cells (DOF sheet-mosaic
/ local geoloc variation). Flagged, **not** quarantined (kept in the dataset).

**T2 — geographic split (whole-granule, leakage-safe, seed=1234):** train 92 / val 18 / test 18
(72/14/14). Largest granules → train (33TVM, 33TWM); val={33TWL,33TUL}; test={33TVL,33TUM,33TXM}.
Honest limitation: with 7 granules and class clustering, val/test can't be fully class-stratified —
**water is train-only** (its 5 seeded cells fall in 33TVM/33TWM) and karst concentrates in test.
Leakage-safety (whole-granule holdout) is correctly prioritized over perfect stratification; more
granules (finer national tiling) would improve it.

**T3 — calibration hardening:** shift-recovery {0.25…4 px} on all 7 locking granule anchors;
hardened residuals **0.71–1.29 m** (all < the 1.875 m = 1.5 px@1.25 m fidelity bar) → **1.25 m is
geometrically supported on automated evidence for every granule**. The joint fit residual~
f(PSR,curvature,agreement) returned R²=0.73 but on **n=7 with 4 params — overfit, not reliable**;
treat the per-granule recovered RMSEs (not the fit) as the evidence. **1.25 m remains PROVISIONAL** —
absolute tie-point validation vs independent GCPs is NOT automated and needs a human (flagged, not
fabricated).

**T4 — radiometric characterization (saved, NOT applied):** per-class linear S2-reflectance→DOF-sRGB
fits are **weak and class-dependent** — mean channel R²: water 0.63, urban 0.48, forest 0.29, karst
0.13, farmland 0.08 (farmland even shows a negative red slope); per-class slopes vary 0.1→4.1.
**Verdict: harmonization ADVISABLE before training** (a single linear map won't reconcile the
modalities; expect a per-class or learned/histogram approach). Transform saved to
`overnight/task4_radiometric_transform.json` — **not applied**.

**T5 — OSM conditioning:** skipped cleanly (no `pyrosm`/`osmium` parser; install not permitted to
keep deps frozen). Geofabrik `.pbf` → rasterize roads/buildings/water/landuse as ADDITIVE per-pair
sidecars is the documented next step (never overwrite arrays).

**Manifest** (`manifest.{csv,parquet}`, 45 cols) now carries: `quarantine/quarantine_reason`,
`misreg_flag`, `split`, `own_psr/own_shift_m/own_vs_anchor_m`, `residual_m_hardened/
trusted_scales_hardened`, and `scales_fidelity_earned` (2.5/5 m) vs `scales_provisional` (1.25 m).

**Morning bottom line:** corpus is integrity-clean and split leakage-safe; fidelity is real at
**2.5 m + 5 m** nationally, **1.25 m geometrically supported but provisional** (needs human GCPs);
the two genuine pre-training to-dos are **radiometric harmonization** (T4) and per-cell re-registration
of the **4 misreg-flagged** tiles; OSM conditioning + per-sheet DOF dates remain optional upgrades.

### 10a. Alignment-inspection viewer (2026-06-16) — `data/slovenia/export_align_viewer.py`
Human eyeball-the-registration tool. READ-ONLY on the corpus (exports COPIES; never touches .npz).
Curates **10 tiles** — 3 clean high-PSR urban (Domžale 33TVM/PSR 2.78, Brežice 33TWL, Celje 33TWM),
**all 4 misreg_flag** (celje_03, tail_crop_06, tail_tree_00, tail_water_04 — so a human can SEE the
~1 S2-px residual), and 1 per remaining granule spanning forest/farmland/water/karst (koper 33TUL,
tail_bare 33TUM, tail_bare 33TVL) → all 7 granules + all 5 classes.

Per tile it exports three pixel-identical 1000² PNG layers to `reports/assets/align_viewer/`: S2 RGB
(2–98 % stretch, **NEAREST** upsample to the DOF grid so the blocky 10 m pixels stay visible), DOF
RGB (same extent), and an S2 Sobel-edge overlay. **Open `reports/assets/align_viewer/align_viewer.html`
in any browser** — self-contained, vanilla-JS canvas, no CDN; tile metadata is embedded inline (opens
under `file://`, no fetch), the PNGs are referenced relatively (23 MB folder; ship the folder with the
HTML). Modes: per-layer opacity (S2/DOF/edges), draggable **swipe** divider (side toggle), **blink**
1–4 Hz, **manual nudge** (arrows / shift+drag, 0.5 m = 1 HR-px steps) with a live "your nudge = (m, HR-px)"
readout for a DIY residual check, **zoom/pan** (wheel/drag), **difference** + **checkerboard** modes,
and a nearest↔bilinear S2 toggle. The misreg-flagged tiles are labelled with their own-vs-anchor offset
so the ~1-px error is findable by nudging until the edges snap.

### 10b. OSM alignment-TRUTH layer (2026-06-16) — Overpass, no pbf/parser/install
Added a vector OSM layer to the viewer that sidesteps the §10/T5 pbf-parser blocker: per curated tile,
`export_align_viewer.py` queries the **Overpass API** over the tile bbox (EPSG:3794→WGS84) for
`highway`/`building`/`natural=water`/`waterway`/`landuse` via plain HTTP→JSON (stdlib `urllib`,
`out geom;`, ~2 s pause between the 10 small queries). Geometry is reprojected WGS84→EPSG:3794→tile
pixel coords and stored as **pixel-space polylines/polygons embedded in the HTML** (6,338 features over
10 tiles; HTML now 1.2 MB). The raw per-tile **WGS84 GeoJSON is cached** to
`reports/assets/align_viewer/osm/<tile>.geojson` (2.8 MB) — the concrete **start of the T5
conditioning channels** (roads/buildings/water/landuse already fetched & cached nationally-extensible).

Rendered as **crisp vectors** (not rasterized — stay sharp under zoom): roads = thin yellow lines,
buildings = cyan outlines, water = blue translucent fill+outline; with an OSM opacity slider and
separate roads/buildings/water toggles. OSM is pinned to the **DOF/master (EPSG:3794) grid and is NOT
moved by the S2 nudge**, which makes it the alignment reference: **OSM-on-DOF checks HR georeferencing;
OSM+DOF vs the (nudgeable) S2 checks S2 registration.** Verified: OSM road centerlines and building
footprints land exactly on the DOF features (Domžale: 1040 roads / 1487 buildings overlay the real
streets/roofs), independently confirming the HR georef and the reprojection.

### 10c. OSM water bug-fix + railways (2026-06-16)
**Diagnosed** the "water fills half the tile (over houses)" report → **our-side rendering bug, not OSM.**
OSM is correct: rivers are linear `waterway=river/stream` ways; Overpass `out geom;` returns each way's
FULL geometry (nodes km beyond the 1.28 km tile — e.g. domzale river span 20,975 m, celje 7,266 m).
The viewer wrongly `closePath()+fill()`-ed **every** water feature, so a river's first→last node (far
off-tile) was joined into a giant filled chord across half the tile. **Fix (rendering/classifier):**
(1) split area-water (`natural=water`/`water=*`/`landuse=reservoir,basin`/`waterway=riverbank,dock`)
from linear waterways; (2) **fill only genuinely-closed rings**, draw linear waterways as thin blue
LINES (never filled); (3) **clip the OSM layer to the tile extent** on the canvas. Verified on Celje:
the Savinja now renders as a river line (water=1 closed lake fill, waterway=7 lines) — no half-tile fill.

**Added vectors:** **railways** (`railway=rail/light_rail/tram/subway/narrow_gauge/monorail` → magenta
dashed line; excellent straight alignment refs — Koper port 144, Celje station 53, Domžale 12) and
**coastline** (`natural=coastline` → blue line, for the coastal Koper tile), each fetched, cached in the
GeoJSON, and given a viewer toggle (roads / **railways** / buildings / water). `landuse` stays cached
(not drawn). The Overpass query now covers highway/railway/building/natural=water/water/waterway/
natural=coastline/landuse — a fuller T5 conditioning-channel set.

### 10d. Dataset card (2026-06-16)
Consolidated, model-builder-facing **dataset card** at
`data/sat_data/slovenia_corpus/DATASET_CARD.md` — intended use, full `.npz` schema (schema_version 3)
+ manifest columns, resolution pyramid & grades (2.5/5 m earned · 1.25 m provisional · 0.5 m
generative), the leakage-safe geographic split (+ stratification caveat), QC (misreg flags, anchor
PSR), the radiometric-harmonization warning, OSM/landcover conditioning, licensing/attribution, and a
PyTorch loading example. Start here to train.
