"""Byte-bounded, single-flight tile cache and native-window slicing.

    python -m pytest data/aerial/tests/test_corpus_tile_cache.py -v
"""
from __future__ import annotations

import threading

import numpy as np
import pytest

from data.aerial.corpus.tile_cache import (
    DEFAULT_CACHE_BYTES, WHOLE_FILE_RASTER_DRIVERS, NativeReadCache, TileWindowError,
    window_native_read,
)
from data.aerial.types import NativeRead, Provenance, Radiometry


def _read(n=64, origin=(460_800.0, 101_376.0), gsd=1.0, fill=7):
    pixels = np.full((n, n, 3), fill, np.uint8)
    pixels[:, :, 0] = np.arange(n, dtype=np.uint8)[None, :]
    valid = np.ones((n, n), bool)
    rad = Radiometry(dtype="uint8", bit_depth=8, nodata=None,
                     band_order=("R", "G", "B"), colour_space="sRGB",
                     scale=(1.0,) * 3, offset=(0.0,) * 3, codec="deflate")
    prov = Provenance(source_id="si_dof", product_id="dof050", route_id="native",
                      tile_id="D0510", native_window=(0, 0, n, n), level=None,
                      transform=(gsd, 0.0, origin[0], 0.0, -gsd, origin[1]),
                      crs="EPSG:3794", source_file_sha256="b" * 64,
                      licence_ref="lic@2026-07-29", route_rendered=False,
                      delivered_gsd_m=gsd)
    return NativeRead(pixels=pixels, valid=valid, radiometry=rad, provenance=prov)


def _nbytes(read):
    return read.pixels.nbytes + read.valid.nbytes


# ── constants ─────────────────────────────────────────────────────────────────
def test_the_byte_bound_is_two_gibibytes():
    assert DEFAULT_CACHE_BYTES == 2 * 1024 ** 3


def test_range_read_drivers_are_not_whole_file():
    assert "cog" not in WHOLE_FILE_RASTER_DRIVERS
    assert "wms_getmap" not in WHOLE_FILE_RASTER_DRIVERS
    assert "wmts_tile" not in WHOLE_FILE_RASTER_DRIVERS
    assert "geotiff" in WHOLE_FILE_RASTER_DRIVERS


# ── windowing ─────────────────────────────────────────────────────────────────
def test_window_slices_the_requested_ground():
    whole = _read(n=64)
    # rows 8..24 from the top, columns 16..48
    bbox = (460_800.0 + 16.0, 101_376.0 - 24.0, 460_800.0 + 48.0, 101_376.0 - 8.0)
    cut = window_native_read(whole, bbox)
    assert cut.pixels.shape == (16, 32, 3)
    assert np.array_equal(cut.pixels, whole.pixels[8:24, 16:48, :])
    assert np.array_equal(cut.valid, whole.valid[8:24, 16:48])


def test_window_rewrites_the_transform_and_the_native_window():
    whole = _read(n=64)
    bbox = (460_800.0 + 16.0, 101_376.0 - 24.0, 460_800.0 + 48.0, 101_376.0 - 8.0)
    cut = window_native_read(whole, bbox)
    assert cut.provenance.transform == (1.0, 0.0, 460_816.0, 0.0, -1.0, 101_368.0)
    assert cut.provenance.native_window == (16, 8, 32, 16)
    assert cut.provenance.source_file_sha256 == "b" * 64   # still the same file


def test_window_keeps_the_radiometry_of_the_whole_read():
    whole = _read()
    cut = window_native_read(whole, (460_800.0, 101_312.0, 460_832.0, 101_376.0))
    assert cut.radiometry == whole.radiometry


def test_window_refuses_a_rotated_transform():
    whole = _read()
    rotated = whole.provenance.__class__(
        **{**whole.provenance.__dict__, "transform": (1.0, 0.3, 0.0, 0.2, -1.0, 0.0)})
    read = NativeRead(pixels=whole.pixels, valid=whole.valid,
                      radiometry=whole.radiometry, provenance=rotated)
    with pytest.raises(TileWindowError, match="rotated"):
        window_native_read(read, (0.0, 0.0, 8.0, 8.0))


def test_window_refuses_ground_outside_the_read():
    whole = _read(n=64)
    with pytest.raises(TileWindowError, match="outside"):
        window_native_read(whole, (500_000.0, 0.0, 500_064.0, 64.0))


def test_window_does_not_alias_the_cached_arrays():
    """The cache hands the SAME object to every crop of a tile, so a window
    that returned a view would let one crop's later processing corrupt the
    next crop's pixels."""
    whole = _read(n=64)
    cut = window_native_read(whole, (460_816.0, 101_352.0, 460_848.0, 101_368.0))
    cut.pixels[:] = 0
    assert whole.pixels[8:24, 16:48, :].any()


# ── cache ─────────────────────────────────────────────────────────────────────
def test_a_second_get_is_a_hit_and_does_not_call_the_loader():
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    calls = []

    def loader():
        calls.append(1)
        return _read()

    a = cache.get_or_load("k", loader)
    b = cache.get_or_load("k", loader)
    assert a is b
    assert len(calls) == 1
    assert cache.stats.hits == 1 and cache.stats.misses == 1


def test_eviction_is_by_bytes_and_actually_evicts():
    one = _nbytes(_read(n=64))
    cache = NativeReadCache(max_bytes=2 * one + 1)
    for key in ("a", "b", "c"):
        cache.get_or_load(key, lambda: _read(n=64))
    assert cache.stats.evictions >= 1
    assert cache.stats.bytes_held <= 2 * one + 1

    calls = []

    def loader():
        calls.append(1)
        return _read(n=64)

    cache.get_or_load("a", loader)          # 'a' was the least recent -> evicted
    assert calls == [1]


def test_a_hit_refreshes_recency():
    one = _nbytes(_read(n=64))
    cache = NativeReadCache(max_bytes=2 * one + 1)
    cache.get_or_load("a", lambda: _read(n=64))
    cache.get_or_load("b", lambda: _read(n=64))
    cache.get_or_load("a", lambda: _read(n=64))   # 'a' becomes most recent
    cache.get_or_load("c", lambda: _read(n=64))   # evicts 'b', not 'a'
    calls = []
    cache.get_or_load("a", lambda: calls.append(1) or _read(n=64))
    assert calls == []


def test_an_object_larger_than_the_bound_is_returned_but_not_stored():
    cache = NativeReadCache(max_bytes=1024)
    got = cache.get_or_load("big", lambda: _read(n=64))
    assert got.pixels.shape == (64, 64, 3)
    assert cache.stats.bytes_held == 0
    assert cache.stats.oversized == 1


def test_discard_frees_the_entry():
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    cache.get_or_load("k", lambda: _read())
    assert cache.stats.bytes_held > 0
    cache.discard("k")
    assert cache.stats.bytes_held == 0


def test_single_flight_loads_a_key_once_under_concurrency():
    """Two workers hitting one cold key must not both download the sheet."""
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    started = threading.Event()
    release = threading.Event()
    calls = []

    def slow_loader():
        calls.append(1)
        started.set()
        assert release.wait(timeout=5.0)
        return _read()

    results = {}

    def worker(name):
        results[name] = cache.get_or_load("k", slow_loader)

    t1 = threading.Thread(target=worker, args=("a",))
    t1.start()
    assert started.wait(timeout=5.0)
    t2 = threading.Thread(target=worker, args=("b",))
    t2.start()
    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(calls) == 1
    assert results["a"] is results["b"]


def test_a_failing_loader_does_not_wedge_the_key():
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    with pytest.raises(OSError):
        cache.get_or_load("k", lambda: (_ for _ in ()).throw(OSError("boom")))
    got = cache.get_or_load("k", lambda: _read())
    assert got.pixels.shape[0] == 64


def test_a_failed_leader_releases_every_waiter():
    """A follower blocked on a leader that raised must not deadlock; it takes
    over the load rather than waiting on an event nobody will set again."""
    cache = NativeReadCache(max_bytes=DEFAULT_CACHE_BYTES)
    started = threading.Event()
    release = threading.Event()
    errors = {}
    results = {}

    def failing_loader():
        started.set()
        assert release.wait(timeout=5.0)
        raise OSError("connection reset")

    def leader():
        try:
            cache.get_or_load("k", failing_loader)
        except OSError as exc:
            errors["leader"] = exc

    def follower():
        results["follower"] = cache.get_or_load("k", lambda: _read())

    t1 = threading.Thread(target=leader)
    t1.start()
    assert started.wait(timeout=5.0)
    t2 = threading.Thread(target=follower)
    t2.start()
    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert not t1.is_alive() and not t2.is_alive()
    assert isinstance(errors["leader"], OSError)
    assert results["follower"].pixels.shape[0] == 64
