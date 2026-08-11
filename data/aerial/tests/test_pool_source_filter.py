"""`--only-source`: scope a fetch run to one source, so lanes can run apart.

The chosen shape for the multi-source push is one detached job per source. The
alternative - one process fanning across every host - couples them: a source
whose host is slow holds worker slots that another source's crops could have
used, and a run that has to be restarted restarts all of them.

Filtering the shared pool is what makes that possible without splitting the
corpus on disk. Crop filenames are already `<product>__<crs>__<tile>`, so two
lanes writing into the same `crops/` tree cannot collide; only the pool
selection and the run's own lock need to be per-lane.

The filter is on `source_id` rather than on host, deliberately. A host can
serve several sources (three German states share nothing but a hostname
pattern; OpenAerialMap serves MA, MX and GH from one bucket), and a source can
move hosts between runs. The source is the thing a lane owns.
"""
from __future__ import annotations

import pytest

import dataclasses

from data.aerial.corpus.plan_pool import PoolEntry
from scripts.smoke_build import filter_pool_by_source


def _entry(crop_id: str, source_id: str) -> PoolEntry:
    """A real `PoolEntry`, with every field this test does not care about
    filled by introspection.

    Built this way rather than by listing all twenty-odd fields so that adding
    a field to `PoolEntry` cannot break a test that has nothing to do with it -
    while still exercising the genuine type rather than a stub that would pass
    even if the attribute were renamed.
    """
    blanks = {"str": "x", "float": 0.0, "int": 0, "bool": False}
    kw = {}
    for f in dataclasses.fields(PoolEntry):
        name = str(f.type)
        if "tuple" in name:
            kw[f.name] = (0.0, 0.0, 0.0, 0.0) if "float" in name else ()
        elif "None" in name:
            kw[f.name] = None
        else:
            kw[f.name] = next((v for k, v in blanks.items() if k in name), None)
    kw["crop_id"], kw["source_id"] = crop_id, source_id
    return PoolEntry(**kw)


ENTRIES = [_entry("a", "at_bev"), _entry("b", "us_naip"),
           _entry("c", "at_bev"), _entry("d", "ch_swisstopo")]


def test_none_means_every_source():
    """The default must be the whole pool, so an existing run is unchanged."""
    assert filter_pool_by_source(ENTRIES, None) == ENTRIES
    assert filter_pool_by_source(ENTRIES, []) == ENTRIES


def test_one_source_keeps_only_its_entries():
    kept = filter_pool_by_source(ENTRIES, ["at_bev"])
    assert [e.crop_id for e in kept] == ["a", "c"]


def test_several_sources_are_a_union():
    kept = filter_pool_by_source(ENTRIES, ["at_bev", "ch_swisstopo"])
    assert [e.crop_id for e in kept] == ["a", "c", "d"]


def test_pool_order_is_preserved():
    """Fetch dispatch round-robins across hosts using the pool's own order;
    reordering here would silently change that interleaving."""
    kept = filter_pool_by_source(ENTRIES, ["ch_swisstopo", "at_bev"])
    assert [e.crop_id for e in kept] == ["a", "c", "d"]


def test_a_source_absent_from_the_pool_is_refused_not_silently_empty():
    """An empty lane is indistinguishable from a finished one: it writes no
    crops, reports no rejections and exits 0. A typo'd source id would look
    exactly like success, and the lane would never be noticed as missing."""
    with pytest.raises(SystemExit, match="at_bevv"):
        filter_pool_by_source(ENTRIES, ["at_bevv"])


def test_the_error_names_what_the_pool_does_hold():
    with pytest.raises(SystemExit, match="at_bev"):
        filter_pool_by_source(ENTRIES, ["nope"])
