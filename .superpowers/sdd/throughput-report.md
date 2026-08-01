# Throughput: what the parallelisation actually did

Task 7 of `docs/superpowers/plans/2026-07-31-pipeline-throughput.md`, measured
2026-08-01 on `nsc-vfp002` (32 cores via `sched_getaffinity`, 5x A100-40GB).

## Method

The honest comparison is a **warm** run: the frozen 2026-07-31 baseline
(`data/aerial/corpus_smoke/`, 242 candidates, produced by the serial code) has
all 288 of its crops on disk, so re-running the parallelised code over a copy of
that directory fetches nothing —

    pool 252 -> written 0, rejected 0, skipped 252

— and every second of difference is CPU, not network. Same seed (20260731), same
limit (300), same machine.

This matters because the fetch stage currently suffers an unrelated fault (see
"What this does not measure"), and mixing it in would have made the CPU numbers
meaningless.

## Did any output byte change?

`candidates.parquet`, **242 rows, all 31 columns:**

| check | result |
|---|---|
| row count | 242 = 242 |
| `crop_id` order | identical |
| columns that differ | **NONE** |

That is the plan's central invariant, held on real crops: QC verdicts, dedup
groups, valid fractions, quality scores, provenance, licence refs — all
bit-identical to the serial build.

`release/metadata.parquet`, 101 packaged rows: one column differs, `ccr_v1`, in
69 rows. Decomposed, exactly one sub-field moved:

    /slots/scene_family/confidence:  69 rows   e.g. 0.553438 -> 0.552366

No assigned label string differs. Scene families moved by **one crop** in 235:
`family_disputed` 14 -> 13, `suburban` 36 -> 37 — a low-margin tie resolving.
`encoder_agreement` 0.5872 -> 0.5915, same checkpoint sha256, same 427,616,513
parameters.

This is spec D4's stated exemption and nothing beyond it: the GPU is the
production path, and the crops that can flip are exactly those the `low_margin`
dispute rule already excludes from quota units.

## Measured speedup

| stage | serial (baseline) | parallel | speedup |
|---|---:|---:|---:|
| discovery | 12.1 s | 11.9 s | 1.0x |
| ingest (QC + dedup + parquet) | 473.7 s | 39.4 s | **12.0x** |
| label (cover + scene) | 153.1 s | 33.2 s | **4.6x** |
| — of which scene encode | 143.3 s | 21.1 s | 6.8x, on `cuda` |
| package | 0.6 s | 0.4 s | 1.5x |
| **total** | **639.5 s** | **84.9 s** | **7.5x** |

Allocation is unchanged and still selects 123 of 300; packaging still ships 101.

## Did the projection hold?

Per-crop, and extrapolated to 250,000 — stated plainly, including where the plan
was optimistic.

| stage | plan projected | measured per crop | 250k at measured rate |
|---|---|---|---|
| QC / ingest | 132.6 h -> **4.1 h** | 1.957 s -> **0.163 s** | 136 h -> **11.3 h** |
| label | 45 h -> **"minutes"** | 0.651 s -> **0.090 s** | 45 h -> **6.2 h** |
| dedup | 3.3 h -> 0.10 h | folded into ingest above | — |

**The direction held; two of the magnitudes did not.**

- QC came in at 12x, not the ~32x the plan assumed from 32 cores. Process-pool
  transfer and the serial parquet write are the difference. 11.3 h at 250k, not
  4.1 h.
- Labelling is 6.2 h at 250k, not "minutes". Task 5 already recorded this
  correction with its cause — the plan blamed inference, but 89% of the cost was
  serial PNG decode, and fixing the feed is what produced the speedup.

A projection that missed is information, not a failure to hide. The CPU/GPU
stages total roughly **17.5 h at 250k** and about **3.5 h at 50k**.

## What this does not measure

Fetch. It is deliberately excluded here because the fetch path has a fault
unrelated to the parallelisation: under real multi-host load it wedged
permanently — one run sat 10.5 h at 51 crops — with every worker thread blocked
in an unbounded network wait that GDAL's configured timeouts never broke. It
reproduces at 8 groups in flight as readily as at 64, so it is not a consequence
of the per-host concurrency change.

Tasks 8's guards make that fault bounded, loud and survivable rather than silent:
runs now terminate and name the hosts and rules involved. Measured at 300 crops,
cold:

    pass 1: pool 252 -> written 130, rejected 122   (4 hosts tripped)
    pass 2: pool 230 -> written  51, rejected  49   (1 host tripped)

Timeout and breaker rejections are deliberately **not** persisted as sidecars, so
passes converge rather than compounding. Every host that tripped is a GDAL
`/vsicurl` COG range-read route; the whole-file download route and the three
rendered WMS routes took zero timeouts. Root cause remains open.
