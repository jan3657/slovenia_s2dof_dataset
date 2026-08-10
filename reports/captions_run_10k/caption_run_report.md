# caption run report

Generated 2026-08-10T13:43:40 by `scripts/generate_captions.py` (caption policy `captions_v2.3`, label code `ccr_v2_2026-08-07`).

Pinned 10000 crops; 10000 caption rows in 2 shard(s); 0 failures (0.00%).

## Throughput

- 10000 crops in 149.49 s wall on 48 workers = 0.0149 s/crop wall (66.9 crops/s).
- Worker time 0.6331 s/crop: io 0.224, cover 0.0559, texture 0.3527, render 0.0005. Parallel efficiency 88%.
- **1M extrapolation** at 62 workers, one node: 2.84 h (measured worker-seconds per crop, ideal scaling to 62 workers on one node).

## Caption diversity (surface strings vs canonical semantic content)

Canonical = the sorted (slot, category) atom tuple the renderer commits to before any paraphrase, synonym or ordering draw; surface entropy above canonical entropy is pure wording.

| scope | tier | n | surface distinct | surface entropy (bits) | surface Chao1 | canonical distinct | canonical entropy (bits) | canonical Chao1 | mean words |
|---|---|---|---|---|---|---|---|---|---|
| all | 0 | 10000 | 1481 | 8.15 | 3167 | 1234 | 7.85 | 2378 | 16.5 |
| all | 1 | 10000 | 9983 | 13.28 | 2931194 | 3113 | 10.28 | 7637 | 27.4 |
| eu_rest | 0 | 3165 | 598 | 7.56 | 1120 | 476 | 7.24 | 793 | 16.4 |
| eu_rest | 1 | 3165 | 3161 | 11.63 | 1248992 | 1224 | 9.34 | 2692 | 27.1 |
| naip | 0 | 3164 | 842 | 8.19 | 1981 | 748 | 8.01 | 1468 | 16.7 |
| naip | 1 | 3164 | 3164 | 11.63 | 5007030 | 1454 | 9.61 | 4406 | 27.7 |
| si_neighbours | 0 | 3164 | 486 | 6.89 | 842 | 381 | 6.55 | 593 | 16.6 |
| si_neighbours | 1 | 3164 | 3163 | 11.63 | 5002285 | 1023 | 8.86 | 2235 | 27.6 |
| southern | 0 | 507 | 153 | 5.81 | 477 | 144 | 5.69 | 451 | 15.3 |
| southern | 1 | 507 | 507 | 8.99 | 128778 | 248 | 7.17 | 868 | 25.8 |

## Zero-contradiction sweep

- 20000 captions checked (both tiers), **0 contradictions** (PASS).

## Determinism (fresh subprocess)

- 50 crops re-rendered in a fresh interpreter across columns ccr_v2, caption_tier0, caption_tier1, canonical_tuple, semantic_hash: 0 mismatches (PASS).

## Multi-tile (mosaic) crops

- 37 crops whose WorldCover window spans several tiles were labelled successfully (previously refused outright); 0 crops still failed at the cover stage.

## Failures

- 0 of 10000 pinned crops failed (0.00%); by stage: none.
