"""Per-crop season (parent §8, design §7.4).

A THIN ADAPTER over `data/aerial/acquisition.py`, which already owns every
rule about what a date may claim. This module contributes exactly two things
acquisition.py cannot know: which latitude to use (the crop centroid) and how
to aggregate and report the result.

There is deliberately no season logic here. A second copy of the rules is how
a fabricated winter would get into the corpus, and `test_corpus_season.py`
monkeypatches `season_for` to prove the delegation rather than assume it.

What the Wave A sources can actually supply, measured, not assumed:

  * `ch_swisstopo` reports `datetime` as `YYYY-01-01T00:00:00Z`, 600 of 600
    items sampled across six pages, so every swisstopo crop is `unknown`.
  * `nz_linz` items carry the collection's flying-season range rather than a
    per-tile date, and those ranges cross a season boundary, so most NZ crops
    are `unknown`.
  * `it_fvg` carries no acquisition field anywhere in its metadata - the only
    date signal is a layer title naming a four-year programme - so every
    it_fvg crop is `unknown`.
  * `us_naip` carries real flight timestamps, but the programme is
    growing-season: over 525 items sampled 2026-07-30 across ten CONUS sites
    the month histogram was Jan 6, May 18, Jun 86, Jul 163, Aug 73, Sep 103,
    Oct 46, Nov 24, Dec 6 - Jun-Aug is 61% and Dec-Feb is 12 of 525.

No Wave A source supplies northern-hemisphere winter. Parent §8's "all
seasons represented" is therefore UNMET for the pilot. It is reported here as
a quantified shortfall and is never satisfied by relabelling an `unknown`
date as winter.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from data.aerial.acquisition import SEASONS, season_for

REAL_SEASONS = tuple(s for s in SEASONS if s != "unknown")
# Above this share of `unknown` in a block, the block cannot support parent §8's
# per-block season quotas at all, which is itself a reportable fact.
MOSTLY_UNKNOWN_FRACTION = 0.5


def season_for_candidate(candidate) -> str:
    """The season this crop may honestly claim, or `"unknown"`.

    The only judgement made here is that the crop's own centroid latitude is
    the hemisphere that matters; everything else is acquisition.py's.
    """
    _lon, lat = candidate.centroid_lonlat
    return season_for(candidate.acquired_start, candidate.acquired_end,
                      candidate.acquired_precision, latitude=lat)


def season_table(candidates: Sequence) -> dict[str, str]:
    return {c.crop_id: season_for_candidate(c) for c in candidates}


def season_counts(seasons: Mapping[str, str]) -> dict[str, int]:
    """Counts over every label in `SEASONS`, including zeros. A season that is
    absent has to appear as 0, not be missing from the report."""
    counts = {s: 0 for s in SEASONS}
    for value in seasons.values():
        counts[value] += 1
    return counts


def _counts_by(candidates: Sequence, seasons: Mapping[str, str], attr: str
               ) -> dict[tuple[str, str], int]:
    keys = sorted({getattr(c, attr) for c in candidates})
    counts = {(k, s): 0 for k in keys for s in SEASONS}
    for c in candidates:
        counts[(getattr(c, attr), seasons[c.crop_id])] += 1
    return counts


def season_counts_by_block(candidates: Sequence, seasons: Mapping[str, str]
                           ) -> dict[tuple[str, str], int]:
    """Parent §8 enforces season quotas WITHIN each block, so the per-block
    table is the one the quota is actually checked against."""
    return _counts_by(candidates, seasons, "block")


def season_counts_by_source(candidates: Sequence, seasons: Mapping[str, str]
                            ) -> dict[tuple[str, str], int]:
    """Per-source counts, because "has no usable date" is a property of a
    source's metadata, not of the block it happens to land in."""
    return _counts_by(candidates, seasons, "source_id")


@dataclass(frozen=True)
class SeasonShortfall:
    kind: str
    block: str | None
    season: str | None
    count: int
    description: str
    source_id: str | None = None


def season_shortfalls(candidates: Sequence, seasons: Mapping[str, str]
                      ) -> tuple[SeasonShortfall, ...]:
    """Every season parent §8 asks for and the corpus cannot supply.

    A statistic the pilot cannot produce is a shortfall and is reported as
    one (design §7.5). Nothing here alters a label to close a gap.
    """
    out: list[SeasonShortfall] = []
    counts = season_counts(seasons)
    if counts["winter"] == 0:
        out.append(SeasonShortfall(
            kind="winter_not_claimed", block=None, season="winter", count=0,
            description=(
                "No crop in the corpus carries a trustworthy winter date. "
                "National mapping agencies avoid snow, cloud and low sun, and "
                "no Wave A source supplies northern-hemisphere winter imagery "
                "(NAIP: 12 of 525 items sampled fall in Dec-Feb). Parent §8's "
                "'all seasons represented' is UNMET; it is not satisfied by "
                "relabelling unknown dates as winter.")))

    per_block = season_counts_by_block(candidates, seasons)
    blocks = sorted({c.block for c in candidates})
    for block in blocks:
        total = sum(per_block[(block, s)] for s in SEASONS)
        for season in REAL_SEASONS:
            if per_block[(block, season)] == 0:
                out.append(SeasonShortfall(
                    kind="season_absent_in_block", block=block, season=season,
                    count=0,
                    description=(f"block {block} has no crop labelled {season}; "
                                 f"parent §8 enforces season quotas within each "
                                 f"block, so this quota is unfillable")))
        unknown = per_block[(block, "unknown")]
        if total and unknown / total > MOSTLY_UNKNOWN_FRACTION:
            out.append(SeasonShortfall(
                kind="season_mostly_unknown", block=block, season="unknown",
                count=unknown,
                description=(f"{unknown} of {total} crops in block {block} have "
                             f"no date good enough for a season; the block "
                             f"cannot support per-block season quotas")))

    per_source = season_counts_by_source(candidates, seasons)
    for source_id in sorted({c.source_id for c in candidates}):
        total = sum(per_source[(source_id, s)] for s in SEASONS)
        unknown = per_source[(source_id, "unknown")]
        if total and unknown == total:
            out.append(SeasonShortfall(
                kind="source_dateless", block=None, season="unknown",
                count=unknown, source_id=source_id,
                description=(f"all {total} crops from source {source_id} are "
                             f"season 'unknown': the source publishes no date "
                             f"this pipeline may trust. Reported, not guessed "
                             f"(design §7.4)")))
    return tuple(out)
