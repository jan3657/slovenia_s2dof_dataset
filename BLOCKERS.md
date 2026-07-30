# What is blocking the aerial dataset

Date: 2026-07-30. Target: `Sd35l_aerial_dataset_v1.3.md` — 250,000 crops of 1024×1024 at 1.0 m,
which is **262,144 km² of unique ground**, split into four blocks.

---

## Short answer

**You need to set up nothing. You need to pay nothing.**

Every source we need is free and works without any account, key, or login. We tested them today.

The things stopping us are all *ours*, not the data providers':

1. ~~One rule in our own frozen spec threw away the best imagery.~~ **RESOLVED — V1.3 bump done.**
2. Our source registry points at the wrong doors. **We fix this, ~2 days.**
3. The actual dataset pipeline does not exist yet. Only the source-vetting layer was built. **~3 weeks.**
4. One quality check (watermark detection) has failed three times. **Blocks Austria's rendered route only — and we no longer need that route.**

---

## Credentials you need

**None.** Not one.

| Thing you might expect to need | Actually needed? |
|---|---|
| AWS account (for NAIP) | **No** — Microsoft's free copy is fully open |
| Microsoft / Azure account | **No** — the storage answers anonymously |
| Google Earth Engine account | **No** — not needed at all |
| LINZ API key (New Zealand) | **No** — their open S3 bucket needs nothing |
| Slovenia GURS login | **No** — the download API does not enforce it |
| Finland / Denmark free accounts | **No** — we have 21× more Europe than we need without them |

---

## Money you need

**$0.**

For completeness, here is what the routes we are *not* using would cost:

| Route we rejected | Cost | Why we don't need it |
|---|---|---|
| NAIP via AWS requester-pays | ~$70 (at 0.6 m), ~$314 (at 0.3 m) | The free Microsoft copy has the same original pixels |
| Google Earth Engine, commercial use | $500–2,000 / month | Not needed; also resamples the pixels |
| Croatia DOF5 | Pay-per-order | Already excluded on licence grounds |

Storage: we need about **3 TB** of downloads. You have **3.8 PB free**. Not a problem.

Time: measured, not guessed. Slovenia gives **18,750 km²/hour**; NAIP gives **41 MB/s**.
The whole corpus is a few days of downloading, not months.

---

## What we can already get, for free, today

| Block | We need | We can get | Ratio |
|---|---:|---:|---|
| Slovenia + Alps neighbours | 52,429 km² | 105,941 km² | 2.0× ✅ |
| Rest of Europe | 78,643 km² | ~1,640,000 km² | 21× ✅ |
| USA (NAIP) | 91,750 km² | the whole lower-48 | huge ✅ |
| Southern hemisphere | 39,322 km² | 299,705 km² (New Zealand) | 7.6× ✅ |

Every number above was checked with a live request today, not looked up.

The best doors, per block:

- **USA** — Microsoft Planetary Computer blob storage. Original 4-band 0.6 m COGs. No key. 0.88 TB, ~6 hours.
- **Europe** — Czechia, North Rhine-Westphalia, Lower Saxony, Spain, France, Netherlands, and ~15 more. All open, all keyless.
- **Alps** — Slovenia's native GeoTIFF download API, Swiss swisstopo COGs, Tirol, Styria, Friuli, South Tyrol.
- **New Zealand** — the `nz-imagery` open S3 bucket. 1.4 million files, 90 TB, CC-BY, no key.

---

## Blocker 1 — our own resolution rule ✅ RESOLVED 2026-07-30

Spec §4 *used to say*: accept imagery whose native resolution is **0.25 m to 1.0 m**.

Read strictly, that rejects imagery that is **sharper** than 0.25 m. But sharper is *better* —
we shrink everything to 1.0 m anyway, and shrinking from 0.10 m gives a cleaner 1 m image than
shrinking from 0.50 m. The rule was almost certainly written to stop us *blowing up* blurry
imagery, not to stop us using sharp imagery.

**What it was costing us:**

| Source | Native | Old rule said |
|---|---|---|
| Switzerland swisstopo | 0.10 m | ❌ rejected |
| Luxembourg | 0.10 m | ❌ rejected |
| North Rhine-Westphalia | 0.10 m | ❌ rejected |
| Austria (Tirol, Styria) | 0.20 m | ❌ rejected |
| France, Netherlands, most German states | 0.20 m | ❌ rejected |
| NE Italy (Friuli, South Tyrol) | 0.20 m | ❌ rejected |

The Alps block **failed** under the old rule: only Slovenia survives, at 20,271 km² against a
52,429 km² target. Worse, Switzerland publishes **no** 0.25 m product at all — we checked all 502
of their collections. The strict rule rejects their sharp original pixels while *allowing* a
blurry re-rendered Web-Mercator copy of the same photos. That was backwards.

**The change:** the rule is now *native resolution **1.0 m or sharper**, always
area-downsampled to 1.0 m, never upsampled*. This keeps the real protection (no fake detail)
and unlocks ~1.5 million km² of the best imagery in Europe.

**Status: approved and done.** The spec is now `Sd35l_aerial_dataset_v1.3.md` — §4 admits
**1.0 m or finer, no lower bound**, with the full rationale and evidence in the changelog. The
code enforcing the old floor was changed test-first, and the never-upsample guard that does the
real protecting is untouched. All four blocks are now satisfiable.

---

## Blocker 2 — our registry points at the wrong doors

Our source registry lists 3 sources and 6 routes. Four of the six are unverified, and two point
at doors that are shut or worse than the alternative:

- It lists NAIP via **AWS requester-pays**, which returns "access denied" without an account.
  It does not list the **free Microsoft copy** that works.
- It lists Slovenia via a **map-image service**, which re-renders pixels. Slovenia has a
  **native GeoTIFF download API** that gives original pixels — found today, 113 MB in 9.8 s, no login.
- It lists Austria via a **rendered tile cache** with a watermark problem. Austria has **native
  downloads** in Tirol and Styria under the same open licence.

**Fix:** add ~15 verified sources with archived licence texts and evidence records, and replace
the three weak routes. This is careful hand work, not hard work.

---

## Blocker 3 — the dataset pipeline does not exist yet

This is the big one, and it is honest work remaining, not an obstacle.

**What is built and passing (380 tests):** the machinery that decides *whether a source is
allowed*. Source registry, licence and evidence stores, rights gate, download drivers,
resampling, content hashes, quality-probe framework, feasibility planner.

**What is not built at all:**

| Missing piece | What it does |
|---|---|
| Crop planner | Decides *where* on the ground to cut the 250,000 crops |
| Download orchestrator | Actually pulls the imagery, resumable, in parallel |
| Scene classifier | Sorts crops into the 10 scene families in spec §7 |
| Quota engine | Enforces the §7 scene mix and §8 season mix per block |
| Quality control | Rejects clouds, haze, seams, borders, blur, colour failures |
| Deduplication | Removes repeated ground, by hash and by embedding |
| Split generator | 90/5/5 with the 10 km buffer between splits |
| Metadata writer | The §6 per-crop record, including the re-fetch record |
| Caption layer | The `ccr_v1` concept record and slot renderer |
| Packaging | Final files, dataset card, licence manifest |

Good news: the two inputs the scene mix needs are free and already tested working —
**ESA WorldCover** land cover and **RemoteCLIP**. No credentials.

**Estimate: about 3 weeks** of build, then a few days of running.

---

## Blocker 4 — watermark detection has failed three times

Some providers burn text into their images. Spec §9 requires us to detect this per route.

Three different detection methods were tried and all three were demolished in review: they
scored ordinary ground (housing estates, orchards, field patterns) higher than actual watermarks.

**Impact is now small.** This check only gates *rendered tile caches*. Every route we actually
plan to use serves original unrendered pixels, where the problem does not arise. We keep the
rendered Austrian route out of the corpus and move on.

---

## Traps we found today (recording so we don't hit them twice)

- **Slovenia's map service returns a plain white image, with a success code, if you send the
  map corners in the wrong order.** No error. It would have silently poisoned the corpus.
- **Slovenia's GeoTIFF has a 4th band that is a coverage mask, not colour.** Crops touching the
  zero area must be thrown away, not read as black.
- **France, Luxembourg and Vienna all offer tile services that quietly re-project** to
  Web-Mercator, losing quality, even where the layer name suggests otherwise. Use their file
  downloads instead.
- **Some servers return "success" while serving their own homepage** instead of data. We must
  check what came back, not just the status code.
- **NAIP's open copies stop at 2023**, and 64% of it was flown June–August. We can promise
  "leaf-on vs late-season" for the USA, not four full seasons.
- **Veneto (Italy) is view-only** — their terms forbid reproduction. Excluded. 18,345 km² lost,
  which does not matter given the oversupply.

---

## What we need from you

**Nothing.** The one decision that was needed — the resolution rule — you approved, and the
V1.3 bump is done. No accounts, no payments, no sign-ups.

Everything remaining is work we do: fix the registry routes (Blocker 2), then build the ten
pipeline stages (Blocker 3).
