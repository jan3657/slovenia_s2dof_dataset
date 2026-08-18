"""Frame selection for s2stack_v1.0 (spec §5.1–§5.2), pure and lazily
probed: admissibility (crop-local cloud fraction, data coverage) costs an
SCL window read, so the builder passes a `probe` callback and this module
calls it only for candidates it actually has to inspect, closest-first.

Anchor slots select before the burst: when one scene is both the closest
near-date observation and an anchor's closest observation, the spec gives
the slot to the anchor and the near-date selector takes the next closest.
"""
from __future__ import annotations

import calendar
import datetime
from dataclasses import dataclass

from data.sidecars.s2stack_core import (ANCHOR_MAX_DOY_DIST, ANCHOR_MMDD,
                                        CLOUD_MAX, MIN_COVERAGE)

ANCHOR_LABELS = ("anchor_jan", "anchor_apr", "anchor_jul", "anchor_oct")
N_BURST = 6


@dataclass
class Slot:
    slot_type: str
    candidate: dict | None
    cloud_frac: float | None = None
    coverage: float | None = None

    @property
    def frame_valid(self) -> bool:
        return self.candidate is not None


def select_frames(candidates: list[dict], ref_date: datetime.date,
                  probe) -> list[Slot]:
    """10 slots: 6 near-date + 4 DOY anchors, deduplicated, valid frames
    chronological first, unfillable slots masked (threshold never relaxed).

    Each candidate is {"key", "date", ...}; `probe(candidate)` returns
    (cloud_frac, coverage) and is called at most once per candidate.
    """
    stats: dict = {}

    def measured(c) -> tuple[float, float]:
        if c["key"] not in stats:
            stats[c["key"]] = probe(c)
        return stats[c["key"]]

    def admissible(c) -> bool:
        cloud, cov = measured(c)
        return cloud <= CLOUD_MAX and cov >= MIN_COVERAGE

    used: set = set()
    picks: list[Slot] = []

    # Anchors: closest admissible by circular day-of-year distance within
    # the reference calendar year (identical across hemispheres, §5.1).
    year_days = 366 if calendar.isleap(ref_date.year) else 365
    in_year = [c for c in candidates if c["date"].year == ref_date.year]
    for label, (month, day) in zip(ANCHOR_LABELS, ANCHOR_MMDD):
        target_doy = datetime.date(ref_date.year, month, day).timetuple().tm_yday
        def doy_dist(c):
            linear = abs(c["date"].timetuple().tm_yday - target_doy)
            return min(linear, year_days - linear)
        ranked = sorted((c for c in in_year
                         if doy_dist(c) <= ANCHOR_MAX_DOY_DIST),
                        key=lambda c: (doy_dist(c), c["date"]))
        chosen = next((c for c in ranked
                       if c["key"] not in used and admissible(c)), None)
        if chosen is None:
            picks.append(Slot(label, None))
        else:
            used.add(chosen["key"])
            picks.append(Slot(label, chosen, *stats[chosen["key"]]))

    # Near-date burst: alternate before/after the reference date, closest
    # first, starting on the closer side; one-sided once a side runs dry.
    before = sorted((c for c in candidates if c["date"] <= ref_date),
                    key=lambda c: (ref_date - c["date"], c["date"]))
    after = sorted((c for c in candidates if c["date"] > ref_date),
                   key=lambda c: (c["date"] - ref_date, c["date"]))

    def next_admissible(queue: list[dict]) -> dict | None:
        while queue:
            c = queue.pop(0)
            if c["key"] not in used and admissible(c):
                return c
        return None

    def head_distance(queue: list[dict]) -> datetime.timedelta:
        return (abs(ref_date - queue[0]["date"]) if queue
                else datetime.timedelta.max)

    side = "before" if head_distance(before) <= head_distance(after) else "after"
    n_near = 0
    while n_near < N_BURST and (before or after):
        queue = before if side == "before" else after
        other = after if side == "before" else before
        chosen = next_admissible(queue)
        if chosen is None and other:
            chosen = next_admissible(other)
        if chosen is None:
            break
        used.add(chosen["key"])
        picks.append(Slot("near", chosen, *stats[chosen["key"]]))
        n_near += 1
        if other:
            side = "after" if side == "before" else "before"
    picks.extend(Slot("near", None) for _ in range(N_BURST - n_near))

    valid = sorted((s for s in picks if s.frame_valid),
                   key=lambda s: (s.candidate["date"], s.candidate["key"]))
    masked = ([s for s in picks if not s.frame_valid and s.slot_type == "near"]
              + [s for s in picks
                 if not s.frame_valid and s.slot_type != "near"])
    return valid + masked
