"""Pure logic for the Phase 0 S2 availability census (spec §2 selection,
approximated at scene level: eo:cloud_cover stands in for footprint
cloud/shadow, so census numbers are predictions, not build results)."""
from __future__ import annotations

import datetime

import pandas as pd

_SEASONS_N = {"winter": 12, "spring": 3, "summer": 6, "autumn": 9}

# Global Sentinel-2 L2A coverage begins in 2019; HR reference dates before
# this are outside the archive by construction (not a coverage gap in the
# archive itself). The CLI clamps the search anchor to this date when a
# pre-archive ref_date returns zero candidates.
ARCHIVE_START = datetime.date(2019, 1, 1)


def search_window(ref_date: datetime.date
                  ) -> tuple[datetime.date, datetime.date]:
    """The +/-270 day STAC search window around an anchor date, capped so
    the end never reaches into the last week (fresh scenes may be
    unprocessed)."""
    start = ref_date - datetime.timedelta(days=270)
    end = min(ref_date + datetime.timedelta(days=270),
              datetime.date.today() - datetime.timedelta(days=7))
    return start, end


def stratified_sample(crops: pd.DataFrame, n: int = 500,
                      seed: int = 0) -> pd.DataFrame:
    strata = crops.groupby(["source_id", "acquired_precision"], sort=True)
    keys, parts, floors = [], {}, {}
    for key, grp in strata:
        pool = len(grp)
        k = max(5, round(n * pool / len(crops)))
        sampled = grp.sample(min(k, pool), random_state=seed)
        keys.append(key)
        parts[key] = list(sampled.index)   # seeded order; tail = trim order
        floors[key] = min(5, pool)         # this stratum's protected minimum
    total = sum(len(v) for v in parts.values())
    while total > n:
        # Trim only from strata still above their own floor; among those,
        # the largest stratum first (ties broken by stratum key order), and
        # within a stratum drop from the tail of its seeded sample -- both
        # deterministic given the seed.
        candidates = [k for k in keys if len(parts[k]) > floors[k]]
        if not candidates:                 # floors alone already exceed n
            break
        victim = min(candidates, key=lambda k: (-len(parts[k]), k))
        parts[victim].pop()
        total -= 1
    idx = [i for key in keys for i in parts[key]]
    return crops.loc[idx].sort_values("crop_id").reset_index(drop=True)


def season_windows(ref_date: datetime.date, hemisphere: str
                   ) -> dict[str, tuple[datetime.date, datetime.date]]:
    shift = 6 if hemisphere == "S" else 0
    out = {}
    for name, start_month in _SEASONS_N.items():
        m = (start_month - 1 + shift) % 12 + 1
        start = datetime.date(ref_date.year - (1 if m == 12 else 0), m, 1)
        end_m = (m - 1 + 3) % 12 + 1
        end_y = start.year + (1 if end_m <= m else 0)
        end = datetime.date(end_y, end_m, 1) - datetime.timedelta(days=1)
        out[name] = (start, end)
    return out


def predict_status(items: list[dict], ref_date: datetime.date,
                   hemisphere: str, cloud_max: float) -> dict:
    clear = [i for i in items if i["cloud"] <= cloud_max]
    dates = [datetime.date.fromisoformat(i["datetime"][:10]) for i in clear]
    n_burst = min(6, len(dates))
    seasons = season_windows(ref_date, hemisphere)
    n_seasonal_ok = sum(1 for (a, b) in seasons.values()
                        if any(a <= d <= b for d in dates))
    n_valid = min(10, n_burst + n_seasonal_ok)
    status = ("ok" if n_valid >= 6 else
              "degraded" if n_valid >= 4 else "rejected")
    return {"n_candidates": len(items), "n_clear": len(clear),
            "n_burst": n_burst, "n_seasonal_ok": n_seasonal_ok,
            "n_valid": n_valid, "status": status}
