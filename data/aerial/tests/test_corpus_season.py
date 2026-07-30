"""Per-crop season, delegated to data/aerial/acquisition.py.

Design §7.4 and parent §8: season is REPORTED, never fabricated, and the
pilot will not claim winter coverage.

    python -m pytest data/aerial/tests/test_corpus_season.py -v
"""
from __future__ import annotations

from datetime import date

from data.aerial.acquisition import SEASONS
from data.aerial.corpus import season as season_mod
from data.aerial.corpus.season import (
    MOSTLY_UNKNOWN_FRACTION, season_counts, season_counts_by_block,
    season_counts_by_source, season_for_candidate, season_shortfalls,
    season_table,
)
from data.aerial.tests.corpus_factory import make_candidate


def test_a_real_summer_flight_is_summer():
    c = make_candidate(acquired_start=date(2022, 7, 14),
                       acquired_end=date(2022, 7, 14), acquired_precision="day")
    assert season_for_candidate(c) == "summer"


def test_a_year_precision_date_is_unknown_not_winter():
    """swisstopo reports YYYY-01-01T00:00:00Z, 600 of 600 sampled. Reading it
    literally would label Swiss summer photography as January winter."""
    c = make_candidate(acquired_start=date(2017, 1, 1),
                       acquired_end=date(2017, 12, 31), acquired_precision="year")
    assert season_for_candidate(c) == "unknown"


def test_a_range_crossing_a_season_boundary_is_unknown():
    """NZ LINZ carries the collection's flying-season range."""
    c = make_candidate(acquired_start=date(2022, 11, 25),
                       acquired_end=date(2023, 1, 22), acquired_precision="range",
                       centroid_lonlat=(174.76, -36.85))
    assert season_for_candidate(c) == "unknown"


def test_a_missing_date_is_unknown():
    c = make_candidate(acquired_start=None, acquired_end=None,
                       acquired_precision="year")
    assert season_for_candidate(c) == "unknown"


def test_the_southern_hemisphere_is_flipped_by_the_crop_centroid():
    c = make_candidate(acquired_start=date(2023, 1, 15),
                       acquired_end=date(2023, 1, 15), acquired_precision="day",
                       centroid_lonlat=(174.76, -36.85))
    assert season_for_candidate(c) == "summer"


def test_the_module_delegates_rather_than_reimplementing(monkeypatch):
    """A second copy of the season rules is how a fabricated winter gets in.
    This asserts the adapter calls acquisition.season_for with the crop's own
    latitude and nothing else."""
    seen = {}

    def fake(start, end, precision, *, latitude):
        seen.update(start=start, end=end, precision=precision, latitude=latitude)
        return "spring"

    monkeypatch.setattr(season_mod, "season_for", fake)
    c = make_candidate(acquired_start=date(2021, 4, 2),
                       acquired_end=date(2021, 4, 2), acquired_precision="day",
                       centroid_lonlat=(15.5, 46.05))
    assert season_for_candidate(c) == "spring"
    assert seen == {"start": date(2021, 4, 2), "end": date(2021, 4, 2),
                    "precision": "day", "latitude": 46.05}


def test_season_table_and_counts_cover_every_season_label():
    a = make_candidate(ix=100, acquired_start=date(2022, 7, 1),
                       acquired_end=date(2022, 7, 1), acquired_precision="day")
    b = make_candidate(ix=101, acquired_start=None, acquired_end=None,
                       acquired_precision="year")
    table = season_table((a, b))
    assert table == {a.crop_id: "summer", b.crop_id: "unknown"}
    counts = season_counts(table)
    assert set(counts) == set(SEASONS)
    assert counts["summer"] == 1
    assert counts["unknown"] == 1
    assert counts["winter"] == 0


def test_counts_are_reported_per_block():
    cands = (
        make_candidate(ix=100, block="naip", acquired_start=date(2022, 7, 1),
                       acquired_end=date(2022, 7, 1), acquired_precision="day"),
        make_candidate(ix=101, block="si_neighbours",
                       acquired_start=date(2021, 4, 2), acquired_end=date(2021, 4, 2),
                       acquired_precision="day"),
    )
    table = season_table(cands)
    counts = season_counts_by_block(cands, table)
    assert counts[("naip", "summer")] == 1
    assert counts[("si_neighbours", "spring")] == 1
    assert counts[("naip", "winter")] == 0


def test_counts_are_reported_per_source():
    """The shortfall report has to be able to name WHICH source cannot supply
    a date - swisstopo's sentinel, NZ's collection ranges, it_fvg's absent
    metadata are three different facts about three different sources."""
    cands = (
        make_candidate(ix=100, source_id="ch_swisstopo",
                       acquired_start=date(2017, 1, 1),
                       acquired_end=date(2017, 12, 31), acquired_precision="year"),
        make_candidate(ix=101, source_id="us_naip", acquired_start=date(2022, 7, 1),
                       acquired_end=date(2022, 7, 1), acquired_precision="day"),
    )
    table = season_table(cands)
    counts = season_counts_by_source(cands, table)
    assert counts[("ch_swisstopo", "unknown")] == 1
    assert counts[("us_naip", "summer")] == 1
    assert counts[("us_naip", "unknown")] == 0


def test_absent_winter_is_reported_as_a_shortfall_not_relabelled():
    cands = (make_candidate(ix=100, block="naip",
                            acquired_start=date(2022, 7, 1),
                            acquired_end=date(2022, 7, 1),
                            acquired_precision="day"),)
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    kinds = {(s.kind, s.block, s.season) for s in shorts}
    assert ("winter_not_claimed", None, "winter") in kinds
    assert ("season_absent_in_block", "naip", "winter") in kinds
    assert all(s.count == 0 for s in shorts
               if s.kind in ("winter_not_claimed", "season_absent_in_block"))
    # The shortfall must SAY that no Wave A source supplies it, not merely
    # that the number is zero.
    winter = next(s for s in shorts if s.kind == "winter_not_claimed")
    assert "UNMET" in winter.description
    assert "relabelling" in winter.description


def test_a_block_that_is_mostly_unknown_is_reported():
    cands = tuple(
        make_candidate(ix=200 + i, block="si_neighbours",
                       acquired_start=date(2017, 1, 1), acquired_end=date(2017, 12, 31),
                       acquired_precision="year")
        for i in range(4))
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    mostly = [s for s in shorts
              if s.kind == "season_mostly_unknown" and s.block == "si_neighbours"]
    assert len(mostly) == 1
    assert mostly[0].count == 4
    assert "4 of 4" in mostly[0].description


def test_a_source_with_no_usable_date_at_all_is_named():
    """swisstopo's YYYY-01-01 sentinel and it_fvg's absent acquisition
    metadata are per-SOURCE facts; a per-block count would hide them behind
    whatever else shares the block."""
    cands = (
        make_candidate(ix=300, block="eu_rest", source_id="ch_swisstopo",
                       acquired_start=date(2017, 1, 1),
                       acquired_end=date(2017, 12, 31), acquired_precision="year"),
        make_candidate(ix=301, block="eu_rest", source_id="de_niedersachsen",
                       acquired_start=date(2022, 4, 10),
                       acquired_end=date(2022, 4, 10), acquired_precision="day"),
    )
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    dateless = [s for s in shorts if s.kind == "source_dateless"]
    assert [s.source_id for s in dateless] == ["ch_swisstopo"]
    assert dateless[0].count == 1


def test_no_shortfall_is_emitted_for_a_block_with_all_four_seasons():
    days = {"winter": date(2022, 1, 10), "spring": date(2022, 4, 10),
            "summer": date(2022, 7, 10), "autumn": date(2022, 10, 10)}
    cands = tuple(make_candidate(ix=400 + i, block="eu_rest", acquired_start=v,
                                 acquired_end=v, acquired_precision="day")
                  for i, v in enumerate(days.values()))
    table = season_table(cands)
    shorts = season_shortfalls(cands, table)
    assert not [s for s in shorts if s.block == "eu_rest"]
    assert not [s for s in shorts if s.kind == "winter_not_claimed"]


def test_unknown_is_never_counted_as_a_real_season():
    """`unknown` is a first-class label, not a bucket that quietly satisfies
    a season quota."""
    assert "unknown" in SEASONS
    assert "unknown" not in season_mod.REAL_SEASONS
    assert set(season_mod.REAL_SEASONS) == {"winter", "spring", "summer", "autumn"}
    assert 0.0 < MOSTLY_UNKNOWN_FRACTION < 1.0
