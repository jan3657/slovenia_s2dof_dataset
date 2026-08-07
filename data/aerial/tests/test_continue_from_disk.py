"""The checkpointed, network-free continuation (V2.3 §4.1).

Offline end to end: a synthetic mini-corpus of real PNGs + sidecars in
tmp_path (the IngestRecord sidecar schema, the shape `fetch.py`'s writer
produces), a monkeypatched WorldCover opener, `--skip-scene` for the encoder.
The demo of correctness is that the second run SKIPS every completed stage -
the real corpus is never touched from a test.

    python -m pytest data/aerial/tests/test_continue_from_disk.py -v
"""
from __future__ import annotations

import fcntl
import json
import os
from datetime import date
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from rasterio.transform import from_origin

import scripts.continue_from_disk as cfd
from data.aerial.corpus.fetch import (
    CROP_PX, IngestRecord, valid_mask_path, write_ingest_record,
)
from data.aerial.types import Provenance

CRS = "EPSG:3794"
DEG = 1.0 / 12000.0


# ── the synthetic mini-corpus ────────────────────────────────────────────────
def _write_crop(out_root: Path, i: int) -> IngestRecord:
    """One fetched crop the way `fetch.py` leaves it: a real PNG, a full valid
    mask, and the `<crop_id>.json` sidecar written by `write_ingest_record`.

    On the crop lattice (bbox is the lattice's own arithmetic for the cell,
    which `CropCandidate` enforces), three cells apart so the allocator's 2 km
    separation cap never binds, with per-crop survey and admin region so the
    15%/20% share caps at a target this small do not zero the block.
    """
    ix, iy = 450 + 3 * i, 98
    crop_id = f"dof050__epsg3794__{ix}_{iy}"
    bbox = (ix * 1024.0, iy * 1024.0, (ix + 1) * 1024.0, (iy + 1) * 1024.0)
    rel_png = f"crops/si_neighbours/sb/{crop_id}.png"

    y, x = np.mgrid[0:CROP_PX, 0:CROP_PX].astype(np.float64)
    base = (110.0 + 35.0 * np.sin((x + i) / 21.0)
            + 28.0 * np.cos((y + i) / 17.0) + 9.0 * np.sin((x + y) / 6.0))
    base = base + np.random.default_rng(300 + i).normal(
        0.0, 2.0, size=(CROP_PX, CROP_PX))
    rgb = np.stack([np.clip(base + 10.0, 0, 255), np.clip(base, 0, 255),
                    np.clip(base - 10.0, 0, 255)], axis=-1).astype(np.uint8)
    png_path = out_root / rel_png
    png_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgb, mode="RGB").save(png_path)

    provenance = Provenance(
        source_id="si_dof", product_id="dof050", route_id="r",
        tile_id=f"t{i:03d}", native_window=(0, 0, CROP_PX, CROP_PX),
        level=None, transform=(1.0, 0.0, bbox[0], 0.0, -1.0, bbox[3]),
        crs=CRS, source_file_sha256=None, licence_ref="lic@2026-07-29",
        route_rendered=False, delivered_gsd_m=1.0)
    record = IngestRecord(
        crop_id=crop_id, source_id="si_dof", product_id="dof050",
        route_id="r", tile_id=provenance.tile_id, block="si_neighbours",
        provider="GURS", survey_id=f"s{i}", admin_region=f"SI-{i:02d}",
        crs=CRS, bbox=bbox, centroid_lonlat=(14.0 + i * 0.05, 46.0),
        spatial_cell_id=f"sc{i}", split_block_id="sb", geo_identity=f"g{i}",
        canonical_crop_hash=f"h{i}", native_gsd_m=1.0, delivered_gsd_m=1.0,
        acquired_start=date(2023, 1, 1), acquired_end=date(2023, 12, 31),
        acquired_precision="year", valid_fraction=1.0, png_path=rel_png,
        provenance=provenance, licence_ref="lic@2026-07-29",
        route_rendered=False, geometry="ortho", provenances=(provenance,))

    mask = np.full((CROP_PX, CROP_PX), 255, dtype=np.uint8)
    mask_path = out_root / valid_mask_path(record)
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(mask, mode="L").save(mask_path)
    write_ingest_record(record, png_path.with_suffix(".json"))
    return record


def _mini_corpus(out_root: Path, n: int) -> list[IngestRecord]:
    (out_root / "pool.json").write_text(json.dumps({"entries": []}))
    return [_write_crop(out_root, i) for i in range(n)]


# ── the monkeypatched cover opener ───────────────────────────────────────────
class _UniformTile:
    """A synthetic WorldCover tile of one class, generated per window."""

    def __init__(self, code: int, transform):
        self.code = code
        self.transform = transform
        self.width = 36000
        self.height = 36000

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, band, window):
        return np.full((int(window.height), int(window.width)), self.code,
                       dtype=np.uint8)

    def window_transform(self, window):
        import rasterio.windows

        return rasterio.windows.transform(window, self.transform)


class _FakeOpener:
    """Drop-in for `LocalFirstTileOpener`: same constructor shape, same
    callable-and-report surface, pure tree_cover everywhere, and a CLASS
    counter so the test can assert the cover stage never re-opened a tile."""

    calls = 0

    def __init__(self, root=None, *, remote_opener=None, absent=()):
        pass

    def __call__(self, key: str):
        type(self).calls += 1
        from data.aerial.corpus.label_cover import tile_name_of_key

        tile = tile_name_of_key(key)
        lat_sw = int(tile[1:3]) * (1 if tile[0] == "N" else -1)
        lon_sw = int(tile[4:7]) * (1 if tile[3] == "E" else -1)
        return _UniformTile(10, from_origin(lon_sw, lat_sw + 3, DEG, DEG))

    def report(self):
        return {"root": "synthetic", "local": type(self).calls, "remote": 0,
                "missing_tiles": {}, "absent_tiles": {}}


def _argv(out_root: Path, *extra: str) -> list[str]:
    return ["--out", str(out_root), "--g1-option", "c", "--limit", "40",
            "--skip-scene", "--workers", "2", *extra]


# ── the §4.1 integration demo ────────────────────────────────────────────────
def test_the_second_run_skips_every_completed_stage(tmp_path, monkeypatch):
    """THE LOAD-BEARING TEST. Run the continuation twice up to allocate; the
    second run must skip qc (no `load_records` call at all), cover (no tile
    opened), split and allocate (tables byte-stable), and leave state.json
    exactly as the first run wrote it."""
    from data.aerial.corpus import fetch as fetch_module
    from data.aerial.corpus import label_cover

    _mini_corpus(tmp_path, n=8)
    monkeypatch.setattr(label_cover, "LocalFirstTileOpener", _FakeOpener)
    _FakeOpener.calls = 0
    argv = _argv(tmp_path, "--stop-after", "allocate")

    assert cfd.main(list(argv)) == 0

    cont = tmp_path / cfd.CONTINUATION_DIRNAME
    state1 = json.loads((cont / cfd.STATE_FILENAME).read_text())
    assert set(state1["stages"]) == {"qc", "dedup", "cover", "scene",
                                     "split", "allocate"}
    for stage in ("qc", "dedup", "cover", "split", "allocate"):
        assert (cont / cfd.STAGE_TABLES[stage]).exists(), stage
    # a skipped scene is a recorded decision, never a completed stage
    assert not (cont / cfd.STAGE_TABLES["scene"]).exists()
    assert state1["stages"]["scene"]["skipped"] is True

    # the ruling is recorded, the allocation is G1-c, southern's shortfall is
    # in the report and NAIP (zero supply here) got nothing
    row = state1["stages"]["allocate"]
    assert (row["g1_option"], row["cap_mode"], row["limit"]) == ("c", "realized", 40)
    assert row["rows"] > 0
    blocks = {b["block"]: b for b in row["blocks"]}
    assert blocks["southern"]["target"] == 6      # renormalized demand
    assert blocks["southern"]["deficit"] == 6     # recorded, best-effort
    assert blocks["naip"]["filled"] == 0
    selected1 = cfd.read_allocation(cont / cfd.STAGE_TABLES["allocate"])
    assert len(selected1) == row["rows"]

    signatures = {p.name: (p.stat().st_mtime_ns, p.stat().st_size)
                  for p in cont.glob("*.parquet")}
    calls_run1 = _FakeOpener.calls
    assert calls_run1 == 8, "one WorldCover window per shipped crop"

    # run 2: records must NOT be rebuilt and no tile may be re-opened
    monkeypatch.setattr(
        fetch_module, "load_records",
        lambda root: (_ for _ in ()).throw(AssertionError("qc re-ran")))
    assert cfd.main(list(argv)) == 0

    assert _FakeOpener.calls == calls_run1
    assert json.loads((cont / cfd.STATE_FILENAME).read_text()) == state1
    assert {p.name: (p.stat().st_mtime_ns, p.stat().st_size)
            for p in cont.glob("*.parquet")} == signatures
    assert cfd.read_allocation(cont / cfd.STAGE_TABLES["allocate"]) == selected1

    # ...and a third run under a DIFFERENT ruling is refused, because the
    # allocation checkpoint answers for the ruling it was made under
    with pytest.raises(SystemExit, match="ruling"):
        cfd.main(["--out", str(tmp_path), "--g1-option", "a", "--limit", "40",
                  "--skip-scene", "--workers", "2"])


def test_a_changed_corpus_snapshot_is_refused(tmp_path, monkeypatch):
    """state.json pins the A1 snapshot; a fetch that added crops since makes
    every checkpoint unaccountable, so the run refuses (re-audit first)."""
    _mini_corpus(tmp_path, n=2)
    argv = _argv(tmp_path, "--stop-after", "qc")
    assert cfd.main(list(argv)) == 0

    _write_crop(tmp_path, i=10)
    with pytest.raises(SystemExit, match="snapshot"):
        cfd.main(list(argv))


def test_a_live_fetch_lock_refuses_to_start(tmp_path):
    fd = os.open(tmp_path / cfd.FETCH_LOCK_FILENAME,
                 os.O_RDWR | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(SystemExit, match="fetch is live"):
            cfd.main(_argv(tmp_path))
    finally:
        os.close(fd)


def test_the_unratified_g1_options_are_refused_by_name(tmp_path):
    with pytest.raises(SystemExit, match="G1-b"):
        cfd.main(["--out", str(tmp_path), "--g1-option", "b", "--limit", "10"])
    with pytest.raises(SystemExit, match="G1-d"):
        cfd.main(["--out", str(tmp_path), "--g1-option", "d", "--limit", "10"])


def test_a_dry_run_reports_and_writes_nothing(tmp_path, capsys):
    _mini_corpus(tmp_path, n=1)
    assert cfd.main(_argv(tmp_path, "--dry-run")) == 0
    out = capsys.readouterr().out
    assert "qc: pending" in out
    assert "scene: skipped (--skip-scene)" in out
    assert not (tmp_path / cfd.CONTINUATION_DIRNAME).exists()


# ── checkpoint tables round-trip ─────────────────────────────────────────────
def test_cover_labels_survive_the_parquet_round_trip(tmp_path):
    from data.aerial.corpus.label_cover import CoverLabel

    labels = {"c1": CoverLabel(
        crop_id="c1", proportions=(("grassland", 0.25), ("tree_cover", 0.75)),
        entropy_bits=0.8113, is_transition=False, covered_fraction=1.0,
        worldcover_version="v200-2021", worldcover_keys=("k1", "k2"),
        usable=True)}
    path = tmp_path / "cover_labels.parquet"
    cfd.write_cover_labels(labels, path)
    assert cfd.read_cover_labels(path) == labels


def test_scene_labels_survive_the_parquet_round_trip(tmp_path):
    from data.aerial.corpus.label_scene import SceneLabel

    labels = {"c1": SceneLabel(
        crop_id="c1", primary_family="forest", disputed=False,
        dispute_reason=None, top1_family="forest", top1_posterior=0.9,
        posterior=(("forest", 0.9), ("mountain", 0.1)),
        secondary_families=("mountain",), model_id="m", table_version="v1",
        admissible_families=("forest", "mountain"),
        encoder_top1_family="forest", encoder_top1_posterior=0.8)}
    path = tmp_path / "scene_labels.parquet"
    cfd.write_scene_labels(labels, path)
    assert cfd.read_scene_labels(path) == labels
