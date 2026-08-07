# caption run report

Generated 2026-08-07T12:52:32 by `scripts/generate_captions.py` (caption policy `captions_v2.1`, label code `ccr_v2_2026-08-07`).

Pinned 1000 crops; 1000 caption rows in 1 shard(s); 0 failures (0.00%).

## Throughput

- 1000 crops in 29.12 s wall on 32 workers = 0.0291 s/crop wall (34.35 crops/s).
- Worker time 0.8634 s/crop: io 0.2103, cover 0.0651, texture 0.5873, render 0.0007. Parallel efficiency 93%.
- **1M extrapolation** at 62 workers, one node: 3.87 h (measured worker-seconds per crop, ideal scaling to 62 workers on one node).

## Caption diversity (surface strings vs canonical semantic content)

Canonical = the sorted (slot, category) atom tuple the renderer commits to before any paraphrase, synonym or ordering draw; surface entropy above canonical entropy is pure wording.

| scope | tier | n | surface distinct | surface entropy (bits) | surface Chao1 | canonical distinct | canonical entropy (bits) | canonical Chao1 | mean words |
|---|---|---|---|---|---|---|---|---|---|
| all | 0 | 1000 | 367 | 7.27 | 895 | 336 | 7.12 | 790 | 16.1 |
| all | 1 | 1000 | 1000 | 9.97 | 500500 | 629 | 8.82 | 1948 | 30.4 |
| eu_rest | 0 | 250 | 127 | 6.36 | 295 | 116 | 6.23 | 249 | 16.2 |
| eu_rest | 1 | 250 | 250 | 7.97 | 31375 | 195 | 7.43 | 687 | 29.8 |
| naip | 0 | 250 | 161 | 6.88 | 413 | 156 | 6.84 | 369 | 16.5 |
| naip | 1 | 250 | 250 | 7.97 | 31375 | 207 | 7.57 | 1097 | 31.4 |
| si_neighbours | 0 | 250 | 116 | 6.10 | 272 | 103 | 5.95 | 198 | 16.6 |
| si_neighbours | 1 | 250 | 250 | 7.97 | 31375 | 183 | 7.31 | 576 | 31.3 |
| southern | 0 | 250 | 89 | 5.42 | 281 | 85 | 5.31 | 233 | 15.2 |
| southern | 1 | 250 | 250 | 7.97 | 31375 | 150 | 6.69 | 695 | 29.2 |

## Zero-contradiction sweep

- 2000 captions checked (both tiers), **0 contradictions** (PASS).

## Determinism (fresh subprocess)

- 50 crops re-rendered in a fresh interpreter across columns ccr_v2, caption_tier0, caption_tier1, canonical_tuple, semantic_hash: 0 mismatches (PASS).

## Multi-tile (mosaic) crops

- 1 crops whose WorldCover window spans several tiles were labelled successfully (previously refused outright); 0 crops still failed at the cover stage.

## Failures

- 0 of 1000 pinned crops failed (0.00%); by stage: none.
