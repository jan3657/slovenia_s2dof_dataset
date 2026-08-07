# captions_v2 demo measurement

Generated 2026-08-07T10:12:24 by `scripts/captions_v2_demo.py` (caption policy `captions_v2.1`, seed 0, fresh `build_ccr_v2` path: live WorldCover mirror labels + calendar season + `hr_texture`, scene labelling not run).

## Sample

| block | sampled | labelled | cover-label failures | failure rate |
|---|---|---|---|---|
| naip | 250 | 250 | 0 | 0.0% |
| si_neighbours | 250 | 248 | 2 | 0.8% |
| eu_rest | 250 | 250 | 0 | 0.0% |
| southern | 250 | 249 | 1 | 0.4% |
| **total** | 1000 | 997 | 3 | 0.3% |

## Caption diversity per block x tier

| block | tier | n | distinct | entropy (bits) | Chao1 | mean words | median words |
|---|---|---|---|---|---|---|---|
| naip | 0 | 250 | 152 | 6.78 | 385 | 16.8 | 17 |
| naip | 1 | 250 | 250 | 7.97 | 31375 | 31.8 | 32 |
| si_neighbours | 0 | 248 | 106 | 5.74 | 376 | 16.3 | 16 |
| si_neighbours | 1 | 248 | 248 | 7.95 | 30876 | 31.0 | 31 |
| eu_rest | 0 | 250 | 129 | 6.41 | 301 | 17.0 | 17 |
| eu_rest | 1 | 250 | 250 | 7.97 | 31375 | 30.7 | 30 |
| southern | 0 | 249 | 96 | 5.53 | 256 | 15.5 | 16 |
| southern | 1 | 249 | 249 | 7.96 | 31125 | 29.4 | 29 |
| **all** | 0 | 997 | 349 | 7.23 | 842 | 16.4 | 16 |
| **all** | 1 | 997 | 997 | 9.96 | 497503 | 30.7 | 30 |

## Canonical semantic content vs surface strings

The canonical tuple of one caption is the sorted set of (slot, category) atoms the renderer commits to BEFORE any paraphrase, synonym or ordering draw: per-class cover band names, the mix kind, the settlement band, the cropland flag, the season value and the texture category names. Surface entropy above canonical entropy is pure wording variety, not extra semantic content.

| tier | n | distinct canonical | canonical entropy (bits) | canonical Chao1 | distinct surface | surface entropy (bits) |
|---|---|---|---|---|---|---|
| 0 | 997 | 318 | 7.06 | 687 | 349 | 7.23 |
| 1 | 997 | 604 | 8.78 | 1901 | 997 | 9.96 |

## Forced-derangement dose

Over 500 within-block pairs, the dominant WorldCover class differs in **71.6%** - the fraction of forced caption swaps that actually change the semantic target.

| block | pairs | dominant-class differs |
|---|---|---|
| naip | 122 | 69.7% |
| si_neighbours | 132 | 70.5% |
| eu_rest | 130 | 70.8% |
| southern | 116 | 75.9% |

## Examples (tier 0 vs tier 1, same crop)

**naip_pc__epsg26912__414_4707** (naip, dominant cropland, cover entropy 2.40 bits)

- tier 0: Aerial photo of about a quarter cropland, about a quarter grassland, some tree cover and patches of buildings and streets, with scattered buildings.
- tier 1: Aerial image of a patchwork landscape of a quarter farmland, roughly a quarter open grass, a share of woodland and patches of buildings and streets, with an organic, irregular layout, with moderate greenery, with a loose scatter of buildings, with a moderate level of detail.

**trueorto_1720__epsg32633__315_4989** (si_neighbours, dominant grassland, cover entropy 2.20 bits)

- tier 0: Aerial photo of about half grassland, patches of bare ground and patches of water, in a sparsely settled area.
- tier 1: Overhead view of a patchwork landscape of roughly half grassland, patches of exposed ground and scattered patches of water, moderately detailed, with an organic, irregular layout, in a sparsely settled area, with moderate greenery.

**dop20__epsg25832__424_5790** (eu_rest, dominant tree_cover, cover entropy 2.08 bits)

- tier 0: Aerial photo of about a quarter tree cover, about a quarter grassland and some buildings and streets, with scattered buildings, in spring.
- tier 1: Overhead view of an intricate mosaic of a quarter forest, roughly a quarter grassland and a fair amount of built-up area, finely detailed throughout, lightly settled, with no regular alignment, during spring, with faded, low-green vegetation.

**nz_imagery__epsg2193__1815_5702** (southern, dominant tree_cover, cover entropy 2.30 bits)

- tier 0: Aerial photo of about half tree cover, some grassland and some buildings and streets, with scattered buildings.
- tier 1: Top-down aerial view of a patchwork landscape of roughly half forest, a fair amount of meadows and a fair amount of buildings and streets, with no regular alignment, showing moderate detail, with scattered buildings, moderately green.

**naip_pc__epsg26910__738_3979** (naip, dominant tree_cover, cover entropy 2.27 bits)

- tier 0: Aerial photo of about a quarter tree cover, about a quarter cropland and about a quarter grassland, in a sparsely settled area, in summer.
- tier 1: Aerial image of a patchwork landscape of roughly a quarter woodland, a quarter cultivated fields and a quarter open grass, moderately green, in the summer season, with linear features sharing a single alignment, rich in fine detail, in open countryside.

**trueorto_1720__epsg32633__340_5018** (si_neighbours, dominant built_up, cover entropy 2.16 bits)

- tier 0: Aerial photo of about a quarter buildings and streets, about a quarter water, patches of tree cover and patches of grassland, densely built.
- tier 1: Bird's-eye view of a varied patchwork of a quarter urban fabric, about a quarter water, scattered patches of woodland and traces of grassland, with a moderate level of detail, irregularly laid out, with muted, low-green vegetation, heavily built up.

**pnoa_ma__epsg25830__1014_4278** (eu_rest, dominant built_up, cover entropy 2.06 bits)

- tier 0: Aerial photo of about a quarter buildings and streets, about a quarter tree cover and patches of grassland, densely built.
- tier 1: Nadir aerial photograph of a patchwork landscape of a quarter buildings and streets, roughly a quarter woodland and traces of meadows, with faded, low-green vegetation, densely built, finely detailed throughout, with an organic, irregular layout.

**nz_imagery__epsg2193__1816_5719** (southern, dominant permanent_water, cover entropy 2.14 bits)

- tier 0: Aerial photo of about a quarter water, about a quarter buildings and streets, about a quarter grassland and some tree cover, with scattered buildings.
- tier 1: Overhead view of a varied patchwork of a quarter water, roughly a quarter urban fabric, about a quarter open grass and some tree cover, with no regular alignment, with moderate green cover, with a moderate level of detail, lightly settled.

**naip_pc__epsg26912__356_3616** (naip, dominant built_up, cover entropy 2.21 bits)

- tier 0: Aerial photo of about a quarter buildings and streets, about a quarter bare ground, some shrubland and some grassland, with scattered buildings.
- tier 1: Aerial photo of a patchwork landscape of a quarter buildings and streets, roughly a quarter exposed ground, a share of shrubland and a share of grassland, with a loose scatter of buildings, with an organic, irregular layout, with muted, low-green vegetation, with a moderate level of detail.

**trueorto_1720__epsg32633__354_4965** (si_neighbours, dominant built_up, cover entropy 2.15 bits)

- tier 0: Aerial photo of about a quarter buildings and streets, about a quarter cropland, about a quarter grassland and patches of tree cover, with scattered buildings.
- tier 1: Aerial image of a varied patchwork of a quarter buildings and streets, roughly a quarter cultivated fields, a quarter open grass and traces of forest, with dense fine-grained detail, with scattered buildings, with moderate greenery, with no regular alignment.

## Notes

- 0 of 997 labelled crops have `covered_fraction` below the usable floor; they are kept here (the record carries `usable=False`) and would be excluded by the allocator.
- Failures are mirror gaps (tile not mirrored / not published) and tile-seam crops whose window spans several WorldCover tiles; both are counted above and skipped, never guessed.
