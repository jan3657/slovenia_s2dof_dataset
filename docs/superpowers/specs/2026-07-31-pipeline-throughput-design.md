# Pipeline throughput design

Authority: `Sd35l_aerial_dataset_v1.3.md` (frozen parent spec).
Predecessor: `docs/superpowers/specs/2026-07-30-corpus-pipeline-design.md` (Phase 1,
corpus pipeline — complete).
Measured against: the 2026-07-31 smoke runs, cold (`09:07Z`) and warm (`12:35Z`),
242 candidates / 235 QC-pass.

Phase 1 answered *what ships*. This answers *how do we acquire 250,000 crops in
hours instead of weeks, without changing a single output byte we did not
deliberately choose to change*.

---

## 1. The measurement

Everything below is derived from two real runs, not from reading code. The cold
run fetched all 242 crops; the warm run re-ran with every crop already on disk
(`fetch_written: 0, fetch_skipped: 252`), which isolates the CPU stages from the
network.

| stage | cold | warm | what the difference isolates |
|---|---|---|---|
| discovery | 11.9 s | 12.1 s | neither, it is network-trivial |
| ingest | 990.3 s | 473.7 s | fetch ≈ 516.6 s wall at 8 workers |
| label | 522.2 s | 153.1 s | cold includes the 1.7 GB checkpoint download |
| allocate + package | 0.3 s | 0.6 s | negligible, ignore |
| **total** | **1524.7 s** | 639.5 s | **6.3 s/crop end to end** |

Per-crop unit costs, which is what extrapolates:

| unit | cost | basis |
|---|---|---|
| fetch + decode | **17.1 thread-s/crop** | `(990.3 − 473.7) × 8 ÷ 242` |
| QC | **1.910 s/crop** | warm ingest per crop minus measured dedup |
| dedup, production path | **0.047 s/crop** | PNG decode + pHash per representative |
| ├ PNG decode | 37.0 ms | `Image.open().convert("RGB")` |
| └ pHash | 9.9 ms | `phash_for` |
| dedup embedding | 157.7 ms | `default_embedding` — **never runs**, see below |
| scene label | **0.65 s/crop** | warm `label_s ÷ 235`, ViT-L/14 on CPU |

The embedding is measured but **not** part of the production cost. Both live runs
report `embeddings_computed: 0` and `pairs_compared: 2`: every candidate pair
fails the pHash gate before an embedding is ever requested. Dedup's real per-crop
work is the unconditional decode + pHash over representatives, 47 ms.

Extrapolated to 250,000 crops on the current code:

| stage | serial / as-is | why |
|---|---|---|
| fetch | **148 h** | 17.1 s/crop ÷ 8 concurrent |
| QC | **132.6 h** | strictly serial loop |
| label | 45 h | strictly serial |
| dedup | 3.3 h | strictly serial |

≈ **13 days**, and that is the number this design attacks.

### 1.1 A correction, recorded on purpose

An earlier reading of this pipeline claimed dedup was `O(n²)` — 31 billion pairs
at 250k — and therefore intractable. **That was wrong, and the error is worth
keeping visible** because it nearly sent the work to the wrong place.

`phash_buckets` is LSH banding: a 64-bit pHash split into `PHASH_BANDS = 4`
bands of 16 bits, and two crops are compared only if some band matches exactly.
Measured on 60 real crops that is **40 within-bucket pairs against 1,770
all-pairs**. The production dedup path is effectively linear in the corpus.

The 17,517-pair figure that prompted the claim is from `dedup_measurement`, a
**calibration diagnostic** that deliberately compares all pairs to set
thresholds. It is not the production path.

So the `O(n²)` concern is real but belongs to *calibration only* — see D5.

The true serial bottleneck is **QC at 1.753 s/crop, 8.5× dedup**.

---

## 2. Decisions

### D1 — Fetch concurrency is per host, not global

`fetch.py` caps the pool at `DEFAULT_WORKERS = 8`, annotated "the measured
concurrency knee for OGC routes". That knee is a property of *one endpoint*, but
it is applied as one global cap across eight independent sources, so seven
sources idle while one is served.

Replace it with a **per-host semaphore of 8**, with groups from all hosts
scheduled concurrently. Host identity comes from the route's URL authority, so
two products served by one agency share a limit.

*Rationale.* No agency sees more load than Phase 0 already measured as safe,
while aggregate concurrency rises ~8×. Fetch drops 148 h → **~18.6 h**.

*Rejected:* probing each endpoint for its true limit. It means deliberately
testing public national mapping services to their breaking point, and a 429 or a
ban mid-pilot costs far more than the hours saved.

*Rejected:* multi-node distribution. We are bound by politeness, not hardware;
more nodes would mean the same endpoints from more IPs, which is the same
posture by another route.

**Fetch remains the floor at ~18.6 h.** That is a deliberate choice, not a
limitation to be optimised away later.

### D2 — QC runs in a process pool, order preserved

`qc_candidates` (`ingest.py:51`) is a serial loop: `load_rgb` + `load_valid_mask`
+ `run_qc` per record, appending to a list. Each iteration is independent, pure
with respect to the others, and returns one `CropCandidate`.

Move it to a `ProcessPoolExecutor` over the 32 available cores. Results are
collected **by input index**, not by completion order, so `candidates.parquet` is
byte-identical to the serial build.

*Rationale.* This is the single largest serial cost in the pipeline: 132.6 h →
**~4.1 h**. Processes, not threads: `run_qc` is CPU-bound numpy and the GIL would
serialise it.

*Rationale for pickling crops rather than sharing memory:* a crop is 3 MB and
the work per crop is 1.75 s, so transfer is well under 1% of the work. Shared
memory would be a real complication for no measurable gain.

### D3 — Dedup descriptors are parallel; bucketing and union-find stay serial

The unconditional work is one decode + `phash_for` per dedup representative.
Compute those in the same process pool. **Leave `phash_buckets`, the pair loop,
and the union-find serial** — they take microseconds, and the union-find is
order-sensitive, so parallelising it would risk changing group membership for no
gain.

3.3 h → **~0.10 h**.

*The embedding stays lazy, and is not precomputed.* Both live runs report
`embeddings_computed: 0` and `pairs_compared: 2` — every candidate pair fails the
pHash gate before an embedding is requested. Eagerly precomputing embeddings
would add 157.7 ms × 250,000 ≈ 11 h of work that currently never runs, to
parallelise a code path that is already free. If a future corpus has enough
near-duplicates to make the gate pass often, revisit with that measurement in
hand.

### D4 — Scene labelling batches on one A100, and the GPU is authoritative

Labelling is serial CPU inference at 0.65 s/crop. Batch it on one A100-40GB
(five are idle).

GPU float kernels differ from CPU in the last few decimals, so near-tied crops
can change family. Rather than chase bit-exactness:

- the **GPU path is the production path**;
- `data/aerial/tests/scene_validation_fixture.npz` is rebuilt from it;
- the report records `device` and `dtype`, so a run is reproducible on like
  hardware.

*Rationale.* The crops that can flip are exactly those with a small top1−top2
margin, which the `low_margin` dispute rule already catches and excludes from
quota units. The measured 53% accuracy is a property of the *ordering* fix, not
of the last decimal of a cosine.

*Rejected:* deterministic kernels with TF32 and AMP disabled. It sacrifices much
of the speedup to defend a guarantee the dispute rule already provides.

### D5 — Calibration samples; it never runs at corpus scale

`dedup_measurement` compares all pairs. At 250k that is 31 billion — the one
place the `O(n²)` worry is real.

Calibration runs on a **bounded random sample** (default 2,000 crops, ~2M pairs),
and the sample size and seed are written to the report. `--skip-calibrate`
already exists and remains the way to skip it entirely.

*Rationale.* Thresholds are distributional; they do not need every pair, and a
seeded sample is reproducible. Note the existing `dedup_gaps` caveat already
warns the calibration sample is small and geographically clustered — sampling
does not make that worse, and recording the seed makes it auditable.

### D6 — Stage barriers stay

Crops could stream fetch → QC → label through queues, overlapping network with
compute. **We are not doing this.** Once labelling is minutes against 18.6 h of
fetch, overlap saves ~1%, and it would cost the stage boundaries that
resumability (per-crop sidecars), the per-stage timing report, and the shortfall
reporting are all built on.

---

## 3. What must not change

These are the invariants that make "faster without affecting quality" checkable
rather than merely asserted. Each gets a test.

| invariant | how it is held |
|---|---|
| `candidates.parquet` byte-identical | results collected by input index, not completion order |
| QC verdicts identical | same `run_qc`, same inputs, only the loop changes |
| dedup groups identical | LSH bucketing and union-find untouched and serial |
| crop pixels identical | fetch changes scheduling only, never reads or resampling |
| per-crop sidecars / resumability | untouched; an interrupted run still restarts by re-invocation |
| **scene labels** | **deliberately exempt** — see D4 |

---

## 4. Testing

Each parallel stage gets a **determinism test**: run the stage serially and in
parallel over a fixed input set and assert the outputs are equal — for QC the
full `CropCandidate` tuple, for dedup the group assignment and survivor flags.
This is the property that makes the invariant table above enforceable.

Additionally:

- a **per-host scheduling test** asserting that no more than 8 requests are ever
  in flight to one host while several hosts run concurrently, using a fake
  transport that records timestamps per authority — no network;
- a **calibration sampling test** asserting the pair count is bounded by the
  sample size and that a fixed seed reproduces the same sample;
- the GPU label path must **skip cleanly with no GPU**, so the suite stays green
  on CPU-only machines; the committed fixture keeps scoring offline.

No test may reach the network, and none of the 1,329 existing tests may be
weakened to accommodate any of this.

---

## 5. Projected result

| stage | now | after | how |
|---|---|---|---|
| fetch | 148 h | **18.6 h** | per-host concurrency (D1) |
| QC | 132.6 h | **4.1 h** | process pool (D2) |
| dedup | 3.3 h | **0.10 h** | parallel pHash (D3) |
| label | 45 h | **~min** | A100 batching (D4) |
| **250k total** | **~13 days** | **~23 h** | |
| **50k pilot** | ~2.6 days | **~4.6 h** | |

Fetch is then ~80% of the remaining runtime and is capped by choice. Any further
speedup would have to come from leaning harder on public endpoints, which this
design refuses.

---

## 6. Out of scope

- Streaming/no-barrier pipelining (D6).
- Multi-node distribution (D1).
- Any change to dedup's algorithm — LSH banding is already near-linear (§1.1).
- The §8 winter-season shortfall. Aerial survey programmes avoid snow and cloud,
  so winter imagery at this quality largely does not exist; that is a spec
  question about season quotas, not a throughput question, and it is tracked
  separately.
- Scene-family accuracy. 53% is a labelling question, already landed and
  measured against `data/aerial/corpus/scene_validation.json`.
