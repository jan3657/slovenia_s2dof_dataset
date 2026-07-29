# SD3.5L Aerial Adaptation Dataset — V1.2 (FROZEN)

Status: frozen for implementation. Changes require a version bump and changelog entry.
Scope: HR-only corpus for SD3.5L aerial-prior adaptation (training ladder F1–F3). Not a paired-SR dataset.

## Changelog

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

**Neighbour block composition.** The 20% block requires ~52,400 km² of unique ground.
Croatia (DGU DOF5 is cost-recovery purchase) and Hungary (imagery under 10 years old
restricted to 12.5 m downloads) are **excluded on licence grounds**. The block is drawn
instead from Slovenia (~20k km² available), Austria (~84k), Switzerland (~41k) and NE
Italy (~26k, licence pending) — ~171k km² of candidate area, so ~30% sampling density.
Alpine, Pannonian-fringe and N-Adriatic/Karst morphologies all remain reachable.

**Source classification.** Licence and access status per programme is authoritative in
`data/aerial/sources/registry.yaml`; the summary below is indicative only and may lag it.
No source may be ingested until it is `release_ready` in the registry.

- *Verified (2026-07-29):* USDA NAIP, NZ LINZ, CH swisstopo, ES PNOA, SI DOF, NL PDOK,
  DE Hessen, DE Bayern, AT basemap.at (max-resolution route only — see §9).
- *Pending verification:* FR IGN BD ORTHO (licence open; endpoint migrated), DE NRW,
  IT FVG / Veneto, DK SDFI, FI NLS, EE Maa-amet, LU, Catalonia ICGC, AU state programmes.
- *Excluded:* HR DGU (purchase), HU Lechner (resolution-restricted),
  DE BKG DOP20 nationwide (ZSGT/AdV fee schedules — not open data).

Anti-dominance rules (unchanged from draft): cap any single country / provider / programme; balance urban–rural independently of availability; avoid correlations between region, season, GSD and provider/style.

## 4. Resolution handling

- Accept imagery whose **native GSD** is **0.25–1.0 m**. "Native GSD" is the true ground
  sampling distance of the source imagery, recorded per product. It is **not** the grid a
  particular access route delivers on (`delivered_gsd`), which may be finer or coarser
  because of tile-pyramid level choice. Admission binds on native GSD; `delivered_gsd` is
  recorded separately per crop.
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

## 7. Scene distribution

Primary scene family via RemoteCLIP (or comparable RS encoder) + geospatial-label checks + manual audits; RemoteCLIP is not ground truth. Each crop: one primary family (quota unit), secondary labels, land-cover proportions.

| Primary scene family | Share |
| --- | ---: |
| Agriculture, pasture, open rural | 22% |
| Forest and semi-natural vegetation | 18% |
| Rural villages / mixed settlement–agriculture | 15% |
| Suburban, low-density residential | 12% |
| Dense urban | 8% |
| Industrial, commercial, logistics | 7% |
| Roads, rail, airports, transport corridors | 5% |
| Rivers, lakes, wetlands, coastline | 5% |
| Mountains, bare rock, karst | 4% |
| Construction, quarrying, energy | 4% |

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