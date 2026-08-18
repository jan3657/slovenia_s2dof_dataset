"""Measure what the ccr_v2 caption tiers actually deliver on real crops.

Run from the repository root:

    python scripts/captions_v2_demo.py

Draws a stratified sample (default 250 crops per block, seed 0, capped at
what a block holds) from the pilot50k matched pairs, and for each crop does
the full fresh-build path end to end: WorldCover cover label read live off
the local tile mirror, calendar season from the sidecar dates, HR texture
statistics from the PNG itself, `build_ccr_v2`, then both caption tiers.

Everything is read-only against the corpus and the mirror; all outputs land
in reports/captions_v2_demo/ in THIS repo:

    captions_v2_demo.parquet   one row per crop: cover vector, both captions,
                               both canonical semantic tuples
    captions_v2_demo.md        per block x tier: distinct captions, caption
                               entropy (bits), word counts; Chao1 support
                               estimates; the canonical SEMANTIC-CONTENT
                               diversity per tier (distinct (slot, category)
                               atom tuples BEFORE any paraphrase/synonym/
                               order seeding - surface entropy measures
                               wording, this measures what is actually said);
                               example tier-0 vs tier-1 pairs; the
                               forced-derangement dose (fraction of
                               within-block pairs whose dominant cover class
                               differs - the number the experiment-control
                               design needs); cover-label failure rates

A crop whose cover window cannot be read (mirror gap, tile-seam crop) is
counted and skipped, never guessed at - the same rule the labelling stage
itself follows.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from data.aerial.corpus.captions_v2 import (          # noqa: E402
    _BAND_FRAMES, _RENDERABLE_SEASONS, _SEASON_RENDER_PRECISIONS,
    _SETTLEMENT_FRAMES, _cover_mentions, _mix_kind, _scene_fragment,
    _slot_value, CAPTION_POLICY_VERSION, render_caption,
)
from data.aerial.corpus.ccr_v2 import (               # noqa: E402
    CANONICAL_COVER_CLASSES, build_ccr_v2,
)
from data.aerial.corpus.label_cover import (          # noqa: E402
    LocalFirstTileOpener, absent_tiles_from_lock, cover_label,
    read_cover_window,
)
from data.aerial.corpus.season import season_for_candidate  # noqa: E402
from data.aerial.corpus.texture_stats import texture_stats  # noqa: E402

# The pilot corpus is STRICTLY READ-ONLY (a fetch may be appending to it).
CORPUS_CROPS = Path("/ceph/hpc/data/s26t09-02-users/corpus/pilot50k/crops")
# The worktree checkout holds only the mirror's lockfile; the tiles live in
# the main checkout (gitignored build artifact, ~11 GB, read-only here).
DEFAULT_MIRROR = Path("/ceph/hpc/home/drolej/projects/slovenia_s2dof_dataset"
                      "/data/aerial/corpus/worldcover")
BLOCKS = ("naip", "si_neighbours", "eu_rest", "southern")
DERANGEMENT_PAIRS = 500


def _parse_date(value):
    return date.fromisoformat(value[:10]) if value else None


def matched_pairs(block: str) -> list[Path]:
    """JSON sidecars whose PNG partner exists - the only crops that can run
    the full HR path."""
    out = []
    for sidecar in sorted((CORPUS_CROPS / block).glob("*/*.json")):
        if sidecar.with_suffix(".png").exists():
            out.append(sidecar)
    return out


def label_one(meta: dict, opener) -> object:
    bbox = tuple(meta["bbox"])
    codes, transform, keys = read_cover_window(
        bbox, meta["crs"], open_dataset=opener)
    return cover_label(meta["crop_id"], codes, transform,
                       crop_crs=meta["crs"], crop_bbox=bbox, keys=keys)


def build_row(sidecar: Path, opener) -> dict:
    meta = json.loads(sidecar.read_text(encoding="utf-8"))
    cover = label_one(meta, opener)

    shim = SimpleNamespace(
        crop_id=meta["crop_id"],
        centroid_lonlat=tuple(meta["centroid_lonlat"]),
        acquired_start=_parse_date(meta.get("acquired_start")),
        acquired_end=_parse_date(meta.get("acquired_end")),
        acquired_precision=meta.get("acquired_precision") or "year")
    season = season_for_candidate(shim)

    with Image.open(sidecar.with_suffix(".png")) as png:
        stats = texture_stats(png, cover.as_dict())

    record = build_ccr_v2(meta, cover,
                          {"season": season,
                           "precision": shim.acquired_precision},
                          scene=None, hr_texture=stats)
    tier0 = render_caption(record, tier=0)
    tier1 = render_caption(record, tier=1)

    vector = record["slots"]["cover_proportions"]["value"]
    dominant = max(vector, key=lambda k: (vector[k], k))
    row = {"crop_id": meta["crop_id"], "block": meta["block"],
           "dominant_class": dominant if vector[dominant] > 0.0 else None,
           "entropy_bits": cover.entropy_bits,
           "covered_fraction": cover.covered_fraction,
           "usable": cover.usable, "season": season,
           "acquired_precision": shim.acquired_precision,
           "caption_tier0": tier0, "caption_tier1": tier1,
           "words_tier0": len(tier0.split()),
           "words_tier1": len(tier1.split()),
           "canonical_tier0": "|".join(
               f"{slot}={category}"
               for slot, category in canonical_atoms(record, 0)),
           "canonical_tier1": "|".join(
               f"{slot}={category}"
               for slot, category in canonical_atoms(record, 1))}
    for name in CANONICAL_COVER_CLASSES:
        row[f"cover_{name}"] = vector[name]
    return row


_BAND_NAMES = ("mostly", "about_half", "quarter", "some", "patches")


def _band_name(p: float) -> str:
    for (threshold, _), name in zip(_BAND_FRAMES, _BAND_NAMES):
        if p >= threshold:
            return name
    raise AssertionError(f"proportion {p} below the naming floor")


def canonical_atoms(record: dict, tier: int) -> tuple[tuple[str, str], ...]:
    """The canonical semantic content of one caption: the sorted tuple of
    (slot, category) atoms the renderer commits to BEFORE any paraphrase,
    synonym or ordering draw. Two captions with the same tuple say the same
    thing in different words; surface entropy above canonical entropy is
    pure wording."""
    atoms: list[tuple[str, str]] = []
    for name, p in _cover_mentions(record):
        atoms.append((f"cover:{name}", _band_name(p)))
    density = _slot_value(record, "settlement_density")
    if density in _SETTLEMENT_FRAMES:
        atoms.append(("settlement", density))
    if _slot_value(record, "cropland_present") is True:
        atoms.append(("cropland", "present"))
    season_slot = (record.get("slots") or {}).get("season_calendar") or {}
    if (season_slot.get("precision") in _SEASON_RENDER_PRECISIONS
            and season_slot.get("value") in _RENDERABLE_SEASONS):
        atoms.append(("season", season_slot["value"]))
    if _scene_fragment(record, None) is not None:
        atoms.append(("scene", str(_slot_value(record, "scene_family"))))
    if tier == 1:
        atoms.append(("mix", _mix_kind(record)))
        stats = _slot_value(record, "hr_texture") or {}
        for stat_name in ("edge_density", "orientation_coherence",
                          "greenness", "shadow_fraction"):
            stat = stats.get(stat_name)
            category = stat.get("category") if isinstance(stat, dict) else None
            if category:
                atoms.append((f"texture:{stat_name}", category))
    return tuple(sorted(atoms))


def caption_entropy_bits(captions) -> float:
    counts = Counter(captions)
    total = sum(counts.values())
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def chao1(captions) -> float:
    """Chao1 lower-bound estimate of caption support: how many distinct
    strings the regime would show at scale, from singleton/doubleton counts
    in the sample."""
    counts = Counter(captions)
    observed = len(counts)
    f1 = sum(1 for c in counts.values() if c == 1)
    f2 = sum(1 for c in counts.values() if c == 2)
    if f2 > 0:
        return observed + f1 * f1 / (2.0 * f2)
    return observed + f1 * (f1 - 1) / 2.0


def tier_stats(rows: list[dict], tier: int) -> dict:
    captions = [r[f"caption_tier{tier}"] for r in rows]
    words = [r[f"words_tier{tier}"] for r in rows]
    return {"n": len(captions), "distinct": len(set(captions)),
            "entropy_bits": caption_entropy_bits(captions),
            "chao1": chao1(captions),
            "mean_words": statistics.mean(words),
            "median_words": statistics.median(words)}


def canonical_stats(rows: list[dict], tier: int) -> dict:
    tuples = [r[f"canonical_tier{tier}"] for r in rows]
    return {"n": len(tuples), "distinct": len(set(tuples)),
            "entropy_bits": caption_entropy_bits(tuples),
            "chao1": chao1(tuples)}


def derangement_dose(rows: list[dict], rng: random.Random,
                     pairs: int) -> dict:
    """Fraction of within-block crop pairs whose dominant cover class
    differs: the share of forced swaps that actually change the semantic
    target, which is the dose a caption-derangement control arm delivers."""
    by_block: dict[str, list[dict]] = {}
    for row in rows:
        by_block.setdefault(row["block"], []).append(row)
    eligible = [b for b, members in by_block.items() if len(members) >= 2]
    weights = [len(by_block[b]) for b in eligible]
    per_block: dict[str, list[bool]] = {b: [] for b in eligible}
    for _ in range(pairs):
        block = rng.choices(eligible, weights=weights)[0]
        a, b = rng.sample(by_block[block], 2)
        per_block[block].append(a["dominant_class"] != b["dominant_class"])
    overall = [d for differs in per_block.values() for d in differs]
    return {"overall_pairs": len(overall),
            "overall_fraction": sum(overall) / len(overall),
            "per_block": {block: {"pairs": len(d),
                                  "fraction": (sum(d) / len(d)) if d else None}
                          for block, d in per_block.items()}}


def pick_examples(rows: list[dict], count: int = 10) -> list[dict]:
    """Round-robin across blocks so the examples show every block, ordered
    by cover entropy within a block for variety."""
    by_block: dict[str, list[dict]] = {}
    for row in rows:
        by_block.setdefault(row["block"], []).append(row)
    for members in by_block.values():
        members.sort(key=lambda r: -r["entropy_bits"])
    out, layer = [], 0
    while len(out) < count and any(by_block.values()):
        for block in BLOCKS:
            members = by_block.get(block) or []
            if layer < len(members) and len(out) < count:
                out.append(members[layer])
        layer += 1
    return out


def write_report(path: Path, rows: list[dict], failures: dict,
                 sampled: dict, dose: dict) -> None:
    lines = [
        "# captions_v2 demo measurement",
        "",
        f"Generated {datetime.now().isoformat(timespec='seconds')} by "
        f"`scripts/captions_v2_demo.py` (caption policy "
        f"`{CAPTION_POLICY_VERSION}`, seed 0, fresh `build_ccr_v2` path: "
        f"live WorldCover mirror labels + calendar season + `hr_texture`, "
        f"scene labelling not run).",
        "",
        "## Sample",
        "",
        "| block | sampled | labelled | cover-label failures | failure rate |",
        "|---|---|---|---|---|",
    ]
    for block in BLOCKS:
        n_s = sampled.get(block, 0)
        n_f = len(failures.get(block, []))
        n_ok = n_s - n_f
        rate = f"{n_f / n_s:.1%}" if n_s else "-"
        lines.append(f"| {block} | {n_s} | {n_ok} | {n_f} | {rate} |")
    total_s = sum(sampled.values())
    total_f = sum(len(v) for v in failures.values())
    lines.append(f"| **total** | {total_s} | {total_s - total_f} | {total_f} "
                 f"| {total_f / total_s:.1%} |")

    lines += ["", "## Caption diversity per block x tier", "",
              "| block | tier | n | distinct | entropy (bits) | Chao1 | "
              "mean words | median words |", "|---|---|---|---|---|---|---|---|"]
    by_block: dict[str, list[dict]] = {}
    for row in rows:
        by_block.setdefault(row["block"], []).append(row)
    for block in BLOCKS:
        members = by_block.get(block) or []
        if not members:
            continue
        for tier in (0, 1):
            s = tier_stats(members, tier)
            lines.append(
                f"| {block} | {tier} | {s['n']} | {s['distinct']} | "
                f"{s['entropy_bits']:.2f} | {s['chao1']:.0f} | "
                f"{s['mean_words']:.1f} | {s['median_words']:.0f} |")
    for tier in (0, 1):
        s = tier_stats(rows, tier)
        lines.append(
            f"| **all** | {tier} | {s['n']} | {s['distinct']} | "
            f"{s['entropy_bits']:.2f} | {s['chao1']:.0f} | "
            f"{s['mean_words']:.1f} | {s['median_words']:.0f} |")

    lines += [
        "", "## Canonical semantic content vs surface strings", "",
        "The canonical tuple of one caption is the sorted set of (slot, "
        "category) atoms the renderer commits to BEFORE any paraphrase, "
        "synonym or ordering draw: per-class cover band names, the mix "
        "kind, the settlement band, the cropland flag, the season value "
        "and the texture category names. Surface entropy above canonical "
        "entropy is pure wording variety, not extra semantic content.",
        "",
        "| tier | n | distinct canonical | canonical entropy (bits) | "
        "canonical Chao1 | distinct surface | surface entropy (bits) |",
        "|---|---|---|---|---|---|---|"]
    for tier in (0, 1):
        c = canonical_stats(rows, tier)
        s = tier_stats(rows, tier)
        lines.append(
            f"| {tier} | {c['n']} | {c['distinct']} | "
            f"{c['entropy_bits']:.2f} | {c['chao1']:.0f} | "
            f"{s['distinct']} | {s['entropy_bits']:.2f} |")

    lines += ["", "## Forced-derangement dose", "",
              f"Over {dose['overall_pairs']} within-block pairs, the "
              f"dominant WorldCover class differs in "
              f"**{dose['overall_fraction']:.1%}** - the fraction of forced "
              f"caption swaps that actually change the semantic target.", "",
              "| block | pairs | dominant-class differs |", "|---|---|---|"]
    for block in BLOCKS:
        d = dose["per_block"].get(block)
        if d:
            lines.append(f"| {block} | {d['pairs']} | {d['fraction']:.1%} |")

    lines += ["", "## Examples (tier 0 vs tier 1, same crop)", ""]
    for row in pick_examples(rows):
        lines += [f"**{row['crop_id']}** ({row['block']}, dominant "
                  f"{row['dominant_class']}, cover entropy "
                  f"{row['entropy_bits']:.2f} bits)", "",
                  f"- tier 0: {row['caption_tier0']}",
                  f"- tier 1: {row['caption_tier1']}", ""]

    unusable = sum(1 for r in rows if not r["usable"])
    lines += ["## Notes", "",
              f"- {unusable} of {len(rows)} labelled crops have "
              f"`covered_fraction` below the usable floor; they are kept "
              f"here (the record carries `usable=False`) and would be "
              f"excluded by the allocator.",
              "- Failures are mirror gaps (tile not mirrored / not "
              "published) and tile-seam crops whose window spans several "
              "WorldCover tiles; both are counted above and skipped, never "
              "guessed."]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--per-block", type=int, default=250)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--mirror", type=Path, default=DEFAULT_MIRROR)
    parser.add_argument("--out-dir", type=Path,
                        default=REPO_ROOT / "reports" / "captions_v2_demo")
    args = parser.parse_args(argv)

    rng = random.Random(args.seed)
    opener = LocalFirstTileOpener(
        root=args.mirror, absent=absent_tiles_from_lock(args.mirror))

    rows: list[dict] = []
    failures: dict[str, list[tuple[str, str]]] = {}
    sampled: dict[str, int] = {}
    for block in BLOCKS:
        pool = matched_pairs(block)
        take = min(args.per_block, len(pool))
        chosen = rng.sample(pool, take)
        sampled[block] = take
        print(f"{block}: {len(pool)} matched pairs, sampling {take}",
              flush=True)
        for sidecar in chosen:
            try:
                rows.append(build_row(sidecar, opener))
            except Exception as exc:                       # noqa: BLE001
                failures.setdefault(block, []).append(
                    (sidecar.stem, f"{type(exc).__name__}: {exc}"))
    if not rows:
        print("no crops labelled; nothing to report", file=sys.stderr)
        return 1

    dose = derangement_dose(rows, random.Random(args.seed),
                            DERANGEMENT_PAIRS)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    frame = pd.DataFrame(rows)
    frame.to_parquet(args.out_dir / "captions_v2_demo.parquet", index=False)
    write_report(args.out_dir / "captions_v2_demo.md", rows, failures,
                 sampled, dose)
    print(f"wrote {len(rows)} rows -> {args.out_dir}")
    print(f"opener: {json.dumps(opener.report()['missing_tiles'])}")
    for block, items in failures.items():
        print(f"{block}: {len(items)} failures; first: "
              f"{items[0][1] if items else '-'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
