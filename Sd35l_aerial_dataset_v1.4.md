# SD3.5L Aerial Adaptation Dataset — V1.4 (FROZEN)

Status: frozen for implementation. Changes require a version bump and changelog entry.
Scope: HR-only corpus for SD3.5L aerial-prior adaptation (training ladder F1–F3). Not a paired-SR dataset.

## Changelog

- **V1.4 (2026-08-02)** — **§7's quota is now six units, not ten families.** The five
  built families — suburban 12%, dense urban 8%, industrial 7%, transport 5%,
  construction 4% — merge into one **built 36%** quota unit. The other five families keep
  their shares unchanged. One change, confined to §7's table.

  *Rationale.* The quota unit has to be something a candidate cell can be sorted into
  **before** it is fetched. National-scale discovery draws candidate cells from each
  product's real footprint and must decide, per cell, which quota it would fill; with a
  ten-family quota, five of the ten cells could only ever be filled by guesswork, because
  no cheap global layer separates them. ESA WorldCover collapses all built-up ground into
  a single class 50. GHS-SMOD's degree-of-urbanisation gradient separates settlement
  **density**, not **function** — it cannot tell an industrial estate from a dense
  residential block, which is exactly the distinction the five families are made of.
  A quota that cannot be measured is not a quota; it is a deficit report waiting to
  happen.

  *Rejected, on measured evidence: OSM `landuse` tags.* Schultz et al., *Scientific Data*
  2025 (OSMlanduse) find only **61.8% of total EU area** is directly labelable from OSM
  tags, with per-country direct coverage spanning 16.3%–99.1%. Slovenia and the
  Netherlands are above 90%, but **Italy and Spain are both below 40%** — two of the
  eight release-ready sources, in the blocks that carry 50% of the corpus. New Zealand is
  complete only for the classes LINZ bulk-imported (forest, airports, quarries);
  `landuse=residential` was never imported and there is no farmland layer. The US TIGER
  import was roads-only, so there is no landuse baseline at all. Overture's
  `base/land_use` is this same OSM data repackaged as GeoParquet — convenient access,
  not an independent source.

  *Rejected, although it fits: CORINE Land Cover.* Its Level-3 nomenclature maps onto
  **7 of the 10 families almost perfectly**, with dedicated codes for industrial units,
  construction sites, mineral extraction, road/rail and airports. It is rejected anyway
  because the official 44-class 100 m product requires **EU Login registration to
  download**, including through the CLMS API, which fails this project's standing
  no-credential-gated-sources rule. The unauthenticated alternatives are CLC+ Backbone
  (different, coarser nomenclature) and a third-party CC-BY-SA reproduction — neither a
  drop-in. NLCD was noted and not adopted: it is US public domain and open, but its
  16-class legend has no industrial, rail, airport or quarry class (quarries and
  construction both fall into class 31 Barren Land, undifferentiated from natural bare
  ground), and its S3 route is requester-pays.

  *What did NOT change.* **Every crop still carries its ten-family RemoteCLIP label.** It
  is still assigned by the same §7 procedure, still recorded per crop, still exported in
  the shipped table, and still feeds the `ccr_v1` conditioning slot. The realised built
  sub-shares are reported in `shortfalls.json` for every run. We stop *quota-ing* on the
  five built sub-families; we do not stop *recording* them, so nothing downstream loses a
  field and any drift in the built mix stays visible rather than silent. Only the unit the
  corpus is **allocated against** changed. §1–§6 and §8–§13 are untouched.

  *Consequences.* `plan_pool.QUOTA_FAMILY_SHARES` holds the six units and
  `plan_pool.QUOTA_UNIT_OF` is the single ten-to-six bridge; `allocate` now refuses a
  quota cell that names a scene family rather than a unit, in both directions, because a
  cell keyed on the wrong vocabulary can only ever report a 100% deficit and a 100%
  deficit reads exactly like ordinary scarcity. Supply for the six units is measured
  before any fetch, from two CC BY 4.0 global rasters (GHS-BUILT-S and GHS-SMOD, 1 km,
  registered as stratification sources), against a built-fraction threshold recorded per
  run. Design: `docs/superpowers/specs/2026-08-01-national-discovery-design.md`, D1–D2.
- **V1.3 (2026-07-30)** — **the 0.25 m native-GSD floor is removed.** §4 now admits
  imagery whose native GSD is **1.0 m or finer**, with no lower bound. One change,
  confined to §4, plus the consequential source-status refresh in §3.

  *Rationale.* The V1.2 rule read "accept native GSD 0.25–1.0 m", which rejected imagery
  **sharper** than 0.25 m. That is backwards for this corpus: every crop is
  area-downsampled to the 1.0 m canonical grid, and a 1 m pixel synthesised from 0.10 m
  source carries strictly more real information than one synthesised from 0.50 m source.
  The floor protected nothing — the property that actually matters, *never fabricate
  detail*, is enforced separately by the never-upsample rule below and by the release
  gate's `_upsample_reason` check, both of which are unchanged.

  *Evidence that forced the change* (live-probed 2026-07-30, recorded in
  `.superpowers/research/`). The floor made §3's 20% neighbour block **unsatisfiable**.
  CH swisstopo publishes no 0.25 m asset at all — all 502 STAC collections were paged;
  only 0.1 m and 2.0 m exist — so the floor rejected swisstopo's native COGs while
  admitting `ch.swisstopo.swissimage`, a *rendered EPSG:3857 JPEG pyramid of the same
  photography*. Under the literal rule the block yielded only Slovenia's 20,271 km²
  against a 52,429 km² requirement. The floor additionally rejected LU (0.10 m),
  DE NRW (0.10 m), AT Tirol and Styria (0.20 m), FR BD ORTHO (0.20 m), NL PDOK,
  and IT FVG / Südtirol (0.20 m) — roughly 1.5 million km² of open, licence-clean
  imagery, in a corpus that needs 262,144 km².

  *Consequences.* `native_gsd_m` must still be > 0 (a non-positive GSD is a corrupt
  record, not fine imagery). `data/aerial/sources/schema.py` enforces the new bound;
  `data/aerial/gate.py` `_upsample_reason` becomes the sole guard against fabricated
  resolution and its docstring now says so. §3's source classification is refreshed to
  the 2026-07-30 measured status. Nothing in §1, §2, §5–§13 changes.
- **V1.2 (2026-07-29)** — reconciled with the Phase 0 source-registry design
  (`docs/superpowers/specs/2026-07-29-aerial-source-registry-design.md`) after
  provider-documentation verification and live probing of candidate sources.
  Four changes, all outside §11:
  - **§4: the native-imagery archive is withdrawn.** V1 keeps only the 1 m corpus.
    A per-crop **re-fetch record** replaces wholesale native archival. The 0.25 m
    PiD corpus (V2 item 2) will require a re-fetch pass, not a local cut.
  - **§4: native GSD and delivered GSD are now distinct fields.** The 0.25–1.0 m
    admission rule binds on *native* GSD of the source imagery, not on the grid a
    given access route happens to deliver.
  - **§3: the neighbour block is re-composed.** Croatia and Hungary are excluded on
    licence grounds; the block is drawn from SI, AT, CH and NE Italy. The candidate
    source list is replaced by a verified / pending / excluded classification.
  - **§6 and §9: route provenance is now required per crop**, and §9's watermark
    rejection is stated as a *route-and-level* property rather than a source property.
- **V1.1 (2026-07-29)** — §11 rewritten: the caption research programme concluded
  (Semantic Conditioning Spec V1, `semantic_conditioning/docs/spec_v1_semantic_conditioning.md`).
  Metadata tokens (GSD, season/date, style/provider, region) move OUT of caption slots into
  the structured concept record + metadata MLP; temporal-spectral slots added per the
  ratification audit; slot-varied rendering is mandatory (single invariant template
  prohibited). Everything outside §11 unchanged.
- **V1 (frozen)** — initial version.

---

## 1. Operating point

| Parameter | Value | Rationale |
| --- | --- | --- |
| Canonical GSD | **1.0 m** | Latent-stage operating point |
| Crop size | **1024 × 1024** | SD3.5L native training resolution; prior at full strength |
| Footprint | 1.024 × 1.024 km | Matches ~102² S2 pixels @ 10 m |
| Latent grid | 128 × 128 | SD3.5 8× VAE |
| SR factor (latent stage) | **10× single hop** (10 m → 1 m) | One trainable/governable stage; mitigated by S2 re-degradation loss, `S_core`, temporal stack, generate–score–select |
| PiD decode | 4× → **4096² @ 0.25 m** | Matches Slovenian DOF native GSD → direct native-res evaluation of game-asset output |
| Fidelity evaluation | 1.0 m (area-downsampled) | Primary factual metric plane |

Flag: 4096² PiD tiles are expensive at mosaic scale — acceptable for V1 evaluation, revisit tiling economics before production mosaics.

## 2. Corpus size — two tiers

| Tier | Size (post-QC, post-dedup) | Trigger |
| --- | --- | --- |
| Tier 1 | **250,000 crops**, fully balanced | Default; sufficient for F1 (LoRA) and F2 (partial unfreeze), multiple epochs |
| Tier 2 | Scale to **1,000,000** | Only if F3 (full fine-tune) triggers; same pipeline and quotas, extended |

Validation / test: **3,000 crops each**, geographically blocked (rules in §8).

## 3. Geographic scope and mix

Global, open-license only. Shares of final corpus:

| Block | Share | Notes |
| --- | ---: | --- |
| Slovenia + morphological neighbours (Alpine, Central-European, Pannonian, N-Adriatic) | 20% | Target-domain anchor. Composed from **SI + AT + CH + NE Italy** — see below |
| Rest of Europe | 30% | Style and morphology diversity |
| USDA NAIP (capped, stratified by region and season) | 35% | Bulk diversity, public domain; will dominate if unweighted — hard cap enforced |
| NZ LINZ / AU / other verified-open | 15% | Southern-hemisphere seasonality, morphological outliers |

Asia: excluded from V1 (no open sub-metre ortho at scale; licensing hygiene over coverage).

> **⚠ Measured 2026-08-03: the southern 15% does not survive Tier 1, and this is
> a spec decision waiting to be made — not an engineering gap.**
>
> The binding unit is built ground at ≥10% built-up surface fraction (GHS-BUILT-S
> E2020 R2023A, 1 km equal-area). The pilot needs 2,831 km² of it in `southern`;
> Tier 1 needs **14,156 km²**.
>
> | | built km² available | vs Tier 1 need |
> |---|---:|---:|
> | NZ LINZ alone (today) | 2,153 | 0.15× |
> | + Queensland + Uruguay (promotable) | 6,257 | **0.44×** |
> | + every Australian state, if all were licence-clean | ~16,400 | 1.16× |
>
> At **50k the share is reachable** (2.2× with the two promotions). At **250k it
> is not**: even the optimistic row means sampling 86% of all southern built
> ground before QC attrition, which no quota system can deliver. The share the
> open southern-hemisphere imagery actually supports at Tier 1 is **~4%**.
>
> Two ways out, both owner decisions: rebalance the block shares for Tier 1, or
> resolve South Africa's licence — 17,661 km² of built ground that currently has
> **no licence instrument at all**, which is the single largest open question in
> the corpus's geography. Full evidence in
> `.superpowers/sdd/southern-block-sources.md`.

**Neighbour block composition.** The 20% block requires ~52,400 km² of unique ground.
Croatia (DGU DOF5 is cost-recovery purchase) and Hungary (imagery under 10 years old
restricted to 12.5 m downloads) are **excluded on licence grounds**. The block is drawn
instead from Slovenia, Austria, Switzerland and NE Italy. Measured 2026-07-30, the
routes actually confirmed reachable with no credential total **105,941 km²** — SI 20,271
+ CH 41,291 + AT Tirol 12,648 + AT Styria 16,401 + IT FVG 7,932 + IT Südtirol 7,398 —
so ~50% sampling density, or 64,650 km² even excluding Switzerland. Alpine,
Pannonian-fringe and N-Adriatic/Karst morphologies all remain reachable. Note this
total depends on V1.3's removal of the 0.25 m floor: under V1.2 only Slovenia qualified
and the block was unsatisfiable.

**Source classification.** Licence and access status per programme is authoritative in
`data/aerial/sources/registry.yaml`; the summary below is indicative only and may lag it.
No source may be ingested until it is `release_ready` in the registry.

- *Live-probed and licence-clean, no credential required (2026-07-30):* USDA NAIP via the
  Microsoft Planetary Computer blob (`naipeuwest.blob.core.windows.net/naip` — anonymous,
  native 4-band 0.6 m COGs; the AWS requester-pays buckets 403 anonymously and are **not**
  the preferred route), NZ LINZ via `s3://nz-imagery` (anonymous, CC-BY-4.0 International),
  CH swisstopo (STAC + native COG), SI DOF via the `ipi.eprostor.gov.si` native GeoTIFF
  download API, AT Tirol (WCS) and AT Styria (ImageServer), IT FVG and Südtirol, ES PNOA,
  FR IGN BD ORTHO (via the ATOM archive — its WMS is Web-Mercator-only), NL PDOK, LU (CC0),
  CZ ČÚZK, DE NRW / Niedersachsen / Bayern / Hessen / Brandenburg and ~8 further states,
  BE Flanders, PT DGT, EE Maa-amet, QLD.
- *Available but not needed:* FI NLS and DK SDFI (free account required); Catalonia ICGC
  (subsumed by ES PNOA); AT basemap.at (rendered cache — superseded by the native
  provincial routes, and see §9).
- *Pending licence resolution:* BE Wallonia (per-dataset CC-BY conflicts with a legacy
  terms-of-service forbidding commercial reproduction), DE Sachsen-Anhalt and
  Mecklenburg-Vorpommern (fee ordinances cited in live capabilities), PL GUGiK
  (no archivable licence text; endpoint unstable).
- *Excluded:* HR DGU (purchase), HU Lechner (resolution-restricted),
  DE BKG DOP20 nationwide (ZSGT/AdV fee schedules — not open data),
  IT Veneto (terms forbid reproduction), NO Kartverket (`AccessIsOpendata: false`),
  UK / IE / SE (closed or gated).

Anti-dominance rules (unchanged from draft): cap any single country / provider / programme; balance urban–rural independently of availability; avoid correlations between region, season, GSD and provider/style.

## 4. Resolution handling

- Accept imagery whose **native GSD** is **1.0 m or finer** (V1.3; the former 0.25 m floor
  is withdrawn — see changelog). There is deliberately **no lower bound**: finer native
  imagery downsamples to the 1.0 m canonical grid carrying more real information, not less.
  `native_gsd_m` must nonetheless be strictly greater than 0. "Native GSD" is the true
  ground sampling distance of the source imagery, recorded per product. It is **not** the
  grid a particular access route delivers on (`delivered_gsd`), which may be finer or
  coarser because of tile-pyramid level choice. Admission binds on native GSD;
  `delivered_gsd` is recorded separately per crop.
- Area-antialiased downsampling to 1.0 m; **never upsample** into the corpus. A route that
  delivers an upsampled intermediate (delivered_gsd < native_gsd) is permitted **only**
  when native GSD is still finer than 1.0 m, so the 1 m product remains a genuine
  downsample of real information.
- **No wholesale native-resolution archive.** V1 stores only the 1 m corpus. Every crop
  instead carries a **re-fetch record** (§6) sufficient to reconstruct the native window
  on demand. Consequence, accepted: the 0.25 m satellite-PiD corpus (V2 item 2) requires a
  re-fetch pass, and is exposed to source rotation in the interim.
- Non-overlapping crops by default; ≤25% overlap only for rare scenes or block boundaries

## 5. Radiometry: conditioning, not harmonisation

- Convert to a consistent RGB colour space; **no dataset-level radiometric harmonisation**
- **Style/provider ID is a first-class conditioning token** (caption slot + metadata conditioner). With NAIP in the mix this is mandatory — its radiometry differs visibly from European programmes
- At inference, DOF style is requested explicitly via the style token
- No per-crop histogram equalisation; no artificial sharpening

## 6. Required metadata (per crop)

Source ID · product ID · **route ID** · geographic footprint · country/region block ·
acquisition date (with precision and level, per the registry design §9) · season ·
**native GSD** · **delivered GSD** · effective GSD · crop coordinates · sensor/provider ID ·
style/radiometry ID · **license ref (`<licence_id>@<snapshot>`) and per-use rights** ·
**`route_rendered` flag** · QC status · dedup hashes.

**Re-fetch record** (replaces the withdrawn native archive): source tile ID, native pixel
window, pyramid/overview level used, transform, source CRS, `source_file_sha256`, and the
route ID that produced it. Sufficient to reconstruct the native window without re-running
selection or QC.

## 7. Scene distribution (V1.4)

Primary scene family via RemoteCLIP (or comparable RS encoder) + geospatial-label checks + manual audits; RemoteCLIP is not ground truth. Each crop: one primary family (ten families, below), secondary labels, land-cover proportions.

**The corpus is allocated against six quota units.** The five built families merge into
one; the other five families are their own unit unchanged.

| Quota unit | Share | Scene families it is filled from |
| --- | ---: | --- |
| Built | **36%** | Suburban, low-density residential; Dense urban; Industrial, commercial, logistics; Roads, rail, airports, transport corridors; Construction, quarrying, energy |
| Agriculture | 22% | Agriculture, pasture, open rural |
| Forest | 18% | Forest and semi-natural vegetation |
| Rural village | 15% | Rural villages / mixed settlement–agriculture |
| Water | 5% | Rivers, lakes, wetlands, coastline |
| Mountain | 4% | Mountains, bare rock, karst |

The ten primary scene families are unchanged and every crop still carries exactly one of
them, recorded per crop and exported in the shipped table. The five that merge above kept
their V1.3 shares — suburban 12%, dense urban 8%, industrial 7%, transport 5%,
construction 4%, summing to the 36% the merged unit takes — and those realised
sub-shares are reported per run in `shortfalls.json`. What changed is the unit the
allocator fills, not the label a crop wears. See the V1.4 changelog entry for why no
cheap global layer can separate the five before a crop is fetched, and for the OSM and
CORINE options that were measured and rejected.

Transition quota: ≥30% of crops with land-cover proportion entropy above threshold (operationalised measure; direct "transition" labelling is not reliable).

## 8. Seasonal coverage

- All seasons represented, **quotas enforced within each geographic block** (prevents e.g. NAIP defining "summer" globally)
- Target style (leaf-off / early-spring DOF) explicitly represented and reachable via the **season token** — no global uniform balance for its own sake
- Limited snow imagery permitted, labelled

## 9. Quality rejection (unchanged)

Reject: clouds/shadows/haze; missing pixels and source borders; mosaic seams; watermarks/labels/overlays; oblique imagery; severe compression or sharpening halos; false colour; strong colour failures; major orthorectification errors; geographic or visual duplicates (embedding + hash dedup).

**Watermarks are a route-and-level property, not a source property.** Some providers
burn labels into some pyramid levels and not others, so a source must be rejected only if
the *route actually used for ingestion* fails. Verified example: basemap.at
`bmaporthofoto30cm` carries a flight-year watermark at levels 17–18 and is clean at
levels 19–20 (probed 2026-07-29, urban and rural). Austria is therefore admissible via
the level-19 route and inadmissible via level 17 or 18. Every route's watermark status
must be established by probe on real pixels, in both urban and rural samples, and is
recorded per route in the registry.

## 10. Splits

- 90 / 5 / 5 by **geographic blocks**, but val/test capped at 3k each (§2); surplus goes to train
- ≥10 km buffer between splits; overlapping crops, all dates/resolutions of one location, and adjacent source tiles stay in one split
- Region, scene, season and provider balanced within each split

## 11. Captions (V1.1 — per Semantic Conditioning Spec V1, ratification-audited)

The caption research programme is concluded; this section replaces the V1 placeholder.

- **Metadata is NOT caption content.** GSD, season/date, style/provider, and region block
  move out of the caption into the structured concept record, injected at train/inference
  via the numeric metadata MLP (zero-init, pooled-embedding path; DiffusionSat precedent).
- **Caption slots** (deterministic template, common vocabulary, rendered by the single
  shared renderer `semcond/renderer.py`): scene family (+ secondary), settlement density
  (3-bin), terrain, land-cover nouns (coarse proportions, no counts), material adjectives
  (train-time only where labels support them; dropped at inference), plus the
  audit-surviving temporal-spectral slots: **phenology state, vegetation sub-type
  (inference-coarsened to forest/grassland/cropland), crop-cultivated flag, snow flag
  (from SCL)**. `flood` is DEFERRED (no evidenced extraction reliability).
- **Slot-varied rendering is mandatory** — a single invariant template string is prohibited
  (dominated by empty-prompt training; see spec §2.3). Whole-caption dropout 30%,
  per-slot 10%, per-metadata-field 10%.
- No object counts, no unsupported fine detail, no VLM anywhere in the caption path.
- The dataset pipeline stores the **structured concept record** (`ccr_v1`, with per-field
  provenance) per crop regardless of renderer, so rendering can change without
  re-ingestion. Style/genre wording ("satellite imagery", "terrain texture") is banned as
  fixed anchors (frozen-prior probe finding 3).

## 12. Training ladder (context, not part of dataset spec)

| Stage | Trains | Trigger |
| --- | --- | --- |
| F1 | LoRA r=128–256 (attn+FFN), 1024² | Default |
| F2 | LoRA + top ~25% blocks | F1 generation-audit gate fails (texture/scale realism) |
| F3 | Full FT (FSDP, ~1e-5, EMA, 5–10% general-distribution regularisation mix) | F2 shows prior-domination artefacts |

Gate probe: unconditional + prompt-only generation audit — nadir geometry, roof-scale statistics, road-width distribution, canopy-texture radial PSD vs DOF reference.

## 13. V1 exclusions

No native imagery >1 m; no S2 or other 10 m imagery; no NIR/red-edge/SWIR/SAR; no `S_core`; no synthetic LR; no paired SR conditions. These belong to the ControlNet and satellite-PiD datasets.

---

# V2 — what needs to be done next

1. **Tier 2 scale-up (250k → 1M)** if F3 triggers: same quotas, extended sources; main work is NAIP stratified expansion + additional EU programmes.
2. **Satellite-PiD corpus (0.25 m)**: cut from the archived native-resolution imagery; new spec needed — 0.25 m canonical, larger crops or 4096² tiles, paired with the 1 m latent plane; DOF native alignment is the anchor.
3. **Paired conditioning datasets** (separate specs): S2 temporal stacks co-registered to HR crops (T=10, cloud masks, acquisition metadata); `S_core` rasters per crop; temporal-agreement / change masks for masked-loss training.
4. **Caption/conditioning finalisation**: outcome of the caption research programme applied to the stored structured concept records; corpus re-captioned without re-ingestion.
5. **Historical HR reference layer**: prior-epoch orthophotos co-registered per crop + change-confidence masks (for reference adapter and future PiD conditioning).
6. **Harmonisation revisit**: if style conditioning proves insufficient (style leakage across tokens), evaluate learned harmonisation as an alternative — decision deferred until F1 generation audits.
7. **Dedup hardening at Tier 2**: cross-provider near-duplicate detection (same territory, different programmes/years) becomes a real risk at 1M scale.
8. **License audit deliverable**: machine-readable per-source license manifest; required before any model or dataset release, and before commercial game-asset use (interacts with PiD non-commercial weights issue).