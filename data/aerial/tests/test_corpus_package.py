"""Packaging: shards, Parquet, manifests, the second gate call, dataset card.

    python -m pytest data/aerial/tests/test_corpus_package.py -v
"""
from __future__ import annotations

import hashlib
import json
import tarfile
from datetime import date
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from PIL import Image

from data.aerial.corpus.allocate import allocate, quota_table
from data.aerial.corpus.ccr import build_ccr
from data.aerial.corpus.label_cover import CoverLabel
from data.aerial.corpus.label_scene import SceneLabel, load_family_table
from data.aerial.corpus.package import (
    CorruptCrop, PackagingRefused, build_rows, refetch_record,
    verify_release_ready, write_metadata_table, write_shards,
)
from data.aerial.corpus.plan_pool import QUOTA_FAMILY_SHARES
from data.aerial.corpus.season import season_shortfalls, season_table
from data.aerial.corpus.splits import make_splits
from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.probe.runner import ProbeRecord, ProbeStore
from data.aerial.sources.schema import (
    RIGHTS, AccessRoute, Licence, Product, Registry, Source, StratificationSource,
)
from data.aerial.sources.stores import LicenceStore
from data.aerial.tests.corpus_factory import make_pool

MODEL_ID = "chendelong/RemoteCLIP:RemoteCLIP-ViT-B-32.pt"
TABLE = load_family_table()


# --- fixtures ----------------------------------------------------------
def _rights(**overrides):
    r = {name: {"decision": "allow", "evidence": ["ev_x"],
                "reviewed_on": "2026-07-29"} for name in RIGHTS}
    r["redistribute_weights"] = {"decision": "unknown"}
    r["redistribute_model_outputs"] = {"decision": "unknown"}
    r.update(overrides)
    return r


def _registry(rights=None):
    lic = Licence(id="lic", instrument="Test Licence", spdx=None,
                  snapshot_id="lic@2026-07-29", source_url="https://x",
                  text_sha256="a" * 64,
                  attribution={"required": True, "string": "© Test Provider"},
                  rights=rights or _rights())
    route = AccessRoute(id="pc_blob", rendered=False,
                        verification="verified_2026-07-29", delivered_gsd_m=0.6,
                        discovery={"driver": "stac", "endpoint": "https://x"},
                        transport={"driver": "https", "auth": "none"},
                        raster={"driver": "cog"})
    product = Product(id="naip_60cm", geometry="ortho",
                      native_gsd_m={"min": 0.6, "max": 0.6},
                      bands=["R", "G", "B"], bit_depth=8,
                      compression={"codec": "deflate", "lossy": False},
                      licence="lic@2026-07-29",
                      acquisition={"level": "tile", "precision": "day",
                                   "provenance": "stac_item"},
                      training_suitability={"rating": "preferred",
                                            "reasons": ["anchor"]},
                      access_routes=[route])
    strat = StratificationSource(
        id="esa_worldcover", name="ESA WorldCover", gsd_m=10.0,
        licence="lic@2026-07-29", endpoint="s3://esa-worldcover",
        versions=["v200-2021"],
        attribution_string="© ESA WorldCover project 2021")
    return Registry(licences={"lic": lic},
                    sources=[Source(id="us_naip", name="NAIP", block="naip",
                                    countries=["US"], products=[product])],
                    stratification_sources=[strat])


@pytest.fixture()
def probe_store(tmp_path):
    store = ProbeStore(tmp_path / "probes")
    store.write(ProbeRecord(
        run_id="run_1", source_id="us_naip", product_id="naip_60cm",
        route_id="pc_blob", started_utc="2026-07-29T00:00:00Z",
        checks=[CheckResult(name=n, status="pass") for n in GATING_CHECKS],
        route_probed=True))
    return store


@pytest.fixture()
def licence_store(tmp_path):
    root = tmp_path / "licences"
    root.mkdir()
    text = "Test Licence text"
    digest = hashlib.sha256(text.encode()).hexdigest()
    (root / "lic@2026-07-29.txt").write_text(text)
    (root / "lic@2026-07-29.json").write_text(json.dumps(
        {"source_url": "https://x", "retrieved_on": "2026-07-29",
         "sha256": digest}))
    return LicenceStore(root)


def _cover(crop_id, transition=True):
    props = ({"cropland": 0.5, "tree_cover": 0.5} if transition
             else {"cropland": 1.0})
    return CoverLabel(crop_id=crop_id, proportions=tuple(sorted(props.items())),
                      entropy_bits=1.0 if transition else 0.0,
                      is_transition=transition, covered_fraction=1.0,
                      worldcover_version="v200-2021", worldcover_keys=("k",),
                      usable=True)


def _scene(crop_id):
    return SceneLabel(crop_id=crop_id, primary_family="agriculture",
                      disputed=False, dispute_reason=None,
                      top1_family="agriculture", top1_posterior=0.8,
                      posterior=(("agriculture", 0.8), ("forest", 0.1)),
                      secondary_families=("forest",), model_id=MODEL_ID,
                      table_version=TABLE.version,
                      admissible_families=("agriculture", "forest"),
                      encoder_top1_family="agriculture",
                      encoder_top1_posterior=0.8)


@pytest.fixture()
def corpus(tmp_path):
    """A 24-crop synthetic corpus, fully labelled, split and packaged-ready."""
    # `prefix` is how the factory names the product: it uses the tag as the
    # product id AND as the crop-id component, so passing product_id= as well
    # would be two values for one argument.
    cands = make_pool(24, block="naip", step=25_000.0, per_row=6,
                      prefix="naip_60cm",
                      licence_ref="lic@2026-07-29", source_id="us_naip",
                      route_id="pc_blob",
                      acquired_start=date(2022, 7, 14),
                      acquired_end=date(2022, 7, 14), acquired_precision="day")
    crops_root = tmp_path / "crops"
    (crops_root / "crops").mkdir(parents=True)
    for c in cands:
        Image.new("RGB", (4, 4), (10, 20, 30)).save(crops_root / c.png_path)
    cover = {c.crop_id: _cover(c.crop_id, transition=(i % 2 == 0))
             for i, c in enumerate(cands)}
    scene = {c.crop_id: _scene(c.crop_id) for c in cands}
    seasons = season_table(cands)
    # Six quota units, not the ten scene families: `allocate` groups the pool
    # by unit, so a ten-family cell could never be filled. Every crop here is
    # `agriculture`, so which cells exist does not change the selection.
    quotas = tuple(q for q in quota_table(24, QUOTA_FAMILY_SHARES)
                   if q.block == "naip")
    alloc = allocate(cands, cover=cover, scene=scene, quotas=quotas,
                     family_shares=QUOTA_FAMILY_SHARES)
    selected = [c for c in cands if c.crop_id in set(alloc.selected)]
    families = {c.crop_id: scene[c.crop_id].primary_family for c in selected}
    split_result = make_splits(selected, families=families,
                               seasons={c.crop_id: seasons[c.crop_id]
                                        for c in selected}, cap=2)
    shipped = [c for c in selected if c.crop_id in split_result.assignment]
    ccr = {c.crop_id: build_ccr(c, cover[c.crop_id], scene[c.crop_id],
                                seasons[c.crop_id]) for c in shipped}
    return {"candidates": cands, "shipped": shipped, "cover": cover,
            "scene": scene, "seasons": seasons, "alloc": alloc,
            "split_result": split_result, "ccr": ccr, "crops_root": crops_root,
            "season_shortfalls": season_shortfalls(cands, seasons)}


def _rows(corpus):
    return build_rows(corpus["shipped"], cover=corpus["cover"],
                      scene=corpus["scene"], seasons=corpus["seasons"],
                      splits=corpus["split_result"].assignment,
                      ccr=corpus["ccr"])


# --- re-fetch record ---------------------------------------------------
def test_a_crop_without_a_refetch_record_is_refused(corpus):
    """Design §5 invariant 4.

    The plan wrote this as `dataclasses.replace(candidate, provenance=None)`,
    which cannot be constructed: `CropCandidate.__post_init__` already refuses
    a missing re-fetch record, so the object never exists. That is the
    invariant holding one layer earlier, not a reason to skip it here -
    packaging is the last gate before pixels leave, and it must refuse on its
    own rather than trust its input. A stand-in carries the None past the
    contract so this layer is actually exercised.
    """
    from types import SimpleNamespace

    bad = SimpleNamespace(crop_id="c0", provenance=None)
    with pytest.raises(PackagingRefused, match="no re-fetch record"):
        refetch_record(bad)


def test_the_candidate_contract_also_refuses_a_missing_refetch_record(corpus):
    """Defence in depth: the same invariant, one layer earlier."""
    from dataclasses import replace

    with pytest.raises(Exception):
        replace(corpus["shipped"][0], provenance=None)


def test_the_refetch_record_carries_every_field_v2_needs(corpus):
    rec = refetch_record(corpus["shipped"][0])
    assert set(rec) >= {"source_id", "product_id", "route_id", "tile_id",
                        "native_window", "level", "transform", "crs",
                        "source_file_sha256"}


# --- the second gate call ----------------------------------------------
def test_packaging_calls_the_gate_again(corpus, probe_store):
    gate = verify_release_ready(_registry(), probe_store, _rows(corpus))
    assert gate["products"][0]["ok"] is True


def test_a_licence_that_flipped_since_pool_construction_refuses_packaging(
        corpus, probe_store):
    """Design §5 invariant 1: the second call is not redundant."""
    registry = _registry(rights=_rights(
        redistribute_pixels_crops={"decision": "deny"}))
    with pytest.raises(PackagingRefused, match="deny"):
        verify_release_ready(registry, probe_store, _rows(corpus))


def test_an_unprobed_route_refuses_packaging(corpus, tmp_path):
    empty = ProbeStore(tmp_path / "empty")
    with pytest.raises(PackagingRefused, match="no probe record"):
        verify_release_ready(_registry(), empty, _rows(corpus))


# --- shards ------------------------------------------------------------
def test_shards_hold_a_png_and_a_json_per_crop(corpus, tmp_path):
    rows = _rows(corpus)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    assert len(shards) == -(-len(rows) // 4)
    with tarfile.open(tmp_path / "s" / shards[0].name) as tar:
        names = tar.getnames()
    assert names == sorted(names)
    assert len(names) == 2 * len(shards[0].crop_ids)
    assert any(n.endswith(".png") for n in names)
    assert any(n.endswith(".json") for n in names)


def test_shards_are_byte_reproducible(corpus, tmp_path):
    rows = _rows(corpus)
    a = write_shards(rows, tmp_path / "a", crops_root=corpus["crops_root"],
                     shard_size=4)
    b = write_shards(rows, tmp_path / "b", crops_root=corpus["crops_root"],
                     shard_size=4)
    assert [s.sha256 for s in a] == [s.sha256 for s in b]


def test_shard_digests_match_the_files_on_disk(corpus, tmp_path):
    rows = _rows(corpus)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    for s in shards:
        blob = (tmp_path / "s" / s.name).read_bytes()
        assert hashlib.sha256(blob).hexdigest() == s.sha256


# --- parquet -----------------------------------------------------------
def test_the_metadata_table_carries_every_parent_section_6_field(corpus, tmp_path):
    rows = _rows(corpus)
    path = write_metadata_table(rows, tmp_path / "metadata.parquet")
    table = pq.read_table(path)
    for column in ("crop_id", "source_id", "product_id", "route_id",
                   "block", "acquired_start", "acquired_precision", "season",
                   "native_gsd_m", "delivered_gsd_m", "effective_gsd_m",
                   "licence_ref", "route_rendered", "refetch_record",
                   "ccr_v1", "split", "family", "qc_status", "qc_reasons",
                   "dedup_group", "geo_identity", "canonical_crop_hash"):
        assert column in table.column_names
    assert table.num_rows == len(rows)


def test_the_metadata_table_round_trips_the_ccr_record(corpus, tmp_path):
    rows = _rows(corpus)
    path = write_metadata_table(rows, tmp_path / "metadata.parquet")
    first = pq.read_table(path).to_pylist()[0]
    assert json.loads(first["ccr_v1"])["version"] == "ccr_v1"


# --- byte reproducibility, in detail -----------------------------------
def test_shard_member_metadata_is_normalised(corpus, tmp_path):
    """Fixed mtime, mode and ownership are what make two runs identical; a
    tar that inherits the umask and the clock cannot be compared."""
    rows = _rows(corpus)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    with tarfile.open(tmp_path / "s" / shards[0].name) as tar:
        members = tar.getmembers()
    assert members
    for m in members:
        assert m.mtime == 0
        assert m.mode == 0o644
        assert (m.uid, m.gid) == (0, 0)
        assert (m.uname, m.gname) == ("", "")


def test_the_same_rows_in_a_different_order_give_the_same_shard_bytes(
        corpus, tmp_path):
    """Member order is fixed by crop id, not by the caller's list order."""
    rows = _rows(corpus)
    a = write_shards(rows, tmp_path / "a", crops_root=corpus["crops_root"],
                     shard_size=4)
    b = write_shards(list(reversed(rows)), tmp_path / "b",
                     crops_root=corpus["crops_root"], shard_size=4)
    assert [s.sha256 for s in a] == [s.sha256 for s in b]


def test_every_shipped_crop_appears_in_exactly_one_shard(corpus, tmp_path):
    rows = _rows(corpus)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    seen = [cid for s in shards for cid in s.crop_ids]
    assert sorted(seen) == sorted(r["crop_id"] for r in rows)
    assert len(seen) == len(set(seen))


def test_a_shard_is_hashed_without_being_read_into_memory(corpus, tmp_path,
                                                          monkeypatch):
    """The digest is streamed, so shard size does not set peak RSS.

    `smoke_build` sizes shards as `limit // 2`, i.e. two shards for the whole
    corpus however large it is. Hashing them by `path.read_bytes()` allocates
    the entire tar: 47 GB at the 50k milestone and 943 GB at 1M. Nothing about
    a digest requires the bytes to be resident, and `freeze_release` already
    streams in 1 MiB blocks.
    """
    rows = _rows(corpus)
    original = Path.read_bytes

    def refuse(self, *a, **kw):
        if self.suffix == ".tar":
            raise AssertionError(f"whole shard read into memory: {self}")
        return original(self, *a, **kw)

    monkeypatch.setattr(Path, "read_bytes", refuse)
    shards = write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                          shard_size=4)
    monkeypatch.undo()
    for s in shards:
        blob = (tmp_path / "s" / s.name).read_bytes()
        assert hashlib.sha256(blob).hexdigest() == s.sha256
        assert s.bytes == len(blob)


def test_a_crash_mid_shard_leaves_no_shard_rather_than_half_of_one(
        corpus, tmp_path, monkeypatch):
    """A shard appears at its final name only once it is complete.

    A build that dies partway through packaging used to leave a truncated
    `crops-000NN.tar` sitting at the name a finished shard uses. It looks real
    to anything that lists the directory, and the only thing that noticed was
    the digest check - which reported it as a corrupt corpus rather than as an
    interrupted build. Those need to be distinguishable.
    """
    rows = _rows(corpus)
    real_add = tarfile.TarFile.addfile
    calls = {"n": 0}

    def die_partway(self, tarinfo, fileobj=None):
        calls["n"] += 1
        if calls["n"] > 1:          # after the first member, whatever the fixture size
            raise RuntimeError("build died mid-shard")
        return real_add(self, tarinfo, fileobj)

    monkeypatch.setattr(tarfile.TarFile, "addfile", die_partway)
    out = tmp_path / "s"
    with pytest.raises(RuntimeError, match="died mid-shard"):
        write_shards(rows, out, crops_root=corpus["crops_root"], shard_size=4)
    monkeypatch.undo()

    assert list(out.glob("crops-*.tar")) == [], (
        "a partial shard was left at a finished shard's name")


def test_a_truncated_png_refuses_to_ship(corpus, tmp_path):
    """Every crop's PNG structure is re-checked against the bytes being tarred.

    A crop is written to CephFS with no fsync (`fetch._atomic_write` does
    mkstemp+replace only), survives a resume, and is read back by a different
    process days later. On a node loss the rename can commit ahead of the data,
    leaving a truncated file whose sidecar says the crop succeeded. Nothing
    re-examined those bytes between fetch and the tar.

    `Image.verify()` checks the chunk CRCs, which is what catches truncation,
    and costs ~2.8 ms against ~17 ms for a full decode - 47 min rather than
    4.7 h over a million crops.
    """
    rows = _rows(corpus)
    victim = Path(corpus["crops_root"]) / rows[0]["png_path"]
    blob = victim.read_bytes()
    victim.write_bytes(blob[:len(blob) // 2])
    with pytest.raises(CorruptCrop, match=rows[0]["crop_id"]):
        write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                     shard_size=4)


def test_a_row_whose_png_is_missing_refuses_rather_than_shipping_a_gap(
        corpus, tmp_path):
    rows = _rows(corpus)
    Path(corpus["crops_root"] / rows[0]["png_path"]).unlink()
    with pytest.raises(FileNotFoundError):
        write_shards(rows, tmp_path / "s", crops_root=corpus["crops_root"],
                     shard_size=4)


def test_the_gate_result_names_the_uses_it_checked(corpus, probe_store):
    from data.aerial.gate import DEFAULT_USES

    gate = verify_release_ready(_registry(), probe_store, _rows(corpus))
    assert gate["uses"] == list(DEFAULT_USES)


def test_a_product_missing_from_the_registry_refuses_packaging(corpus,
                                                               probe_store):
    rows = _rows(corpus)
    for row in rows:
        row["product_id"] = "not_in_the_registry"
    with pytest.raises(PackagingRefused, match="not in the registry"):
        verify_release_ready(_registry(), probe_store, rows)


def test_build_rows_is_ordered_by_crop_id(corpus):
    rows = _rows(corpus)
    assert [r["crop_id"] for r in rows] == sorted(r["crop_id"] for r in rows)


# --- manifests ---------------------------------------------------------
from data.aerial.corpus.ccr import ccr_gaps
from data.aerial.corpus.package import (
    attribution_obligations, dataset_card, distribution_stats, licence_manifest,
    package, qc_report, shortfall_report, source_route_manifest, split_manifest,
)


def test_the_licence_manifest_archives_the_instrument_and_its_digest(
        corpus, licence_store):
    man = licence_manifest(_registry(), licence_store, ["lic@2026-07-29"])
    entry = man["corpus_licences"][0]
    assert entry["instrument"] == "Test Licence"
    assert len(entry["sha256"]) == 64
    assert entry["attribution_string"] == "© Test Provider"
    assert entry["rights"]["train_research"] == "allow"


def test_the_licence_manifest_lists_the_worldcover_stratification_source(
        corpus, licence_store):
    man = licence_manifest(_registry(), licence_store, ["lic@2026-07-29"])
    assert man["stratification_sources"][0]["id"] == "esa_worldcover"
    assert "no pixels redistributed" in man["stratification_sources"][0]["role"]


def test_the_licence_manifest_records_the_labelling_model_as_unverified(
        corpus, licence_store):
    man = licence_manifest(_registry(), licence_store, ["lic@2026-07-29"],
                           scene_model_id=MODEL_ID)
    assert man["labelling_models"][0]["model_id"] == MODEL_ID
    assert man["labelling_models"][0]["licence_status"] == "unverified"


def test_a_stale_licence_snapshot_refuses_packaging(corpus, licence_store):
    with pytest.raises(PackagingRefused, match="current snapshot"):
        licence_manifest(_registry(), licence_store, ["lic@2020-01-01"])


def test_the_source_manifest_counts_crops_per_route(corpus):
    man = source_route_manifest(_registry(), _rows(corpus))
    entry = man["sources"][0]
    assert entry["route_id"] == "pc_blob"
    assert entry["crops"] == len(_rows(corpus))
    assert entry["route_rendered"] is False
    assert entry["verification"] == "verified_2026-07-29"


def test_the_qc_report_accounts_for_every_candidate_exactly_once(corpus):
    rows = _rows(corpus)
    report = qc_report(corpus["candidates"], corpus["alloc"],
                       corpus["split_result"], rows)
    assert report["candidates"] == len(corpus["candidates"])
    assert sum(report["buckets"].values()) == len(corpus["candidates"])
    assert report["buckets"]["shipped"] == len(rows)


def test_the_qc_report_names_every_cap_even_when_it_never_bound(corpus):
    """Against CAP_NAMES itself, not a copy of it.

    A hardcoded list here says nothing about the report's contract and
    silently goes stale: it did exactly that when the corpus-wide
    `source_share` cap was added, failing on the one report that had correctly
    started naming it.
    """
    from data.aerial.corpus.allocate import CAP_NAMES

    report = qc_report(corpus["candidates"], corpus["alloc"],
                       corpus["split_result"], _rows(corpus))
    assert set(report["cap_rejections"]) == set(CAP_NAMES)


def test_distribution_statistics_cover_block_family_season_provider_region(corpus):
    stats = distribution_stats(_rows(corpus))
    assert set(stats) >= {"block", "family", "season", "provider",
                          "admin_region", "block_family_season",
                          "transition_fraction"}
    assert sum(stats["block"].values()) == len(_rows(corpus))


def test_the_split_manifest_accounts_for_the_buffer(corpus):
    man = split_manifest(corpus["split_result"])
    assert man["buffer_m"] == 10_000.0
    assert "discarded" in man
    d = man["measured_min_inter_split_distance_m"]
    assert d is None or d >= 10_000.0


def test_the_shortfall_report_names_the_winter_gap_and_the_unmeasurable_slots(
        corpus):
    report = shortfall_report(corpus["alloc"], corpus["season_shortfalls"],
                              corpus["split_result"],
                              ccr_gaps(list(corpus["ccr"].values())))
    ids = {item["id"] for item in report["items"]}
    assert any(i.startswith("season:winter_not_claimed") for i in ids)
    assert "ccr:material_adjectives" in ids
    assert "ccr:snow" in ids
    assert report["count"] == len(report["items"])


# --- end to end --------------------------------------------------------
def test_package_writes_every_required_artefact(corpus, tmp_path, probe_store,
                                                licence_store):
    result = package(
        corpus["shipped"], cover=corpus["cover"], scene=corpus["scene"],
        seasons=corpus["seasons"], splits=corpus["split_result"].assignment,
        ccr=corpus["ccr"], alloc=corpus["alloc"],
        split_result=corpus["split_result"],
        season_shortfalls=corpus["season_shortfalls"], registry=_registry(),
        probe_store=probe_store, licence_store=licence_store,
        out_dir=tmp_path / "release", crops_root=corpus["crops_root"],
        scene_model_id=MODEL_ID, shard_size=4)
    for name in ("metadata.parquet", "DATASET_CARD.md", "licences.json",
                 "sources.json", "qc_report.json", "distribution.json",
                 "splits.json", "shortfalls.json", "shards.json", "gate.json"):
        assert (tmp_path / "release" / name).exists(), name
    assert result.rows == len(corpus["shipped"])
    assert result.shards


def test_the_dataset_card_states_what_the_pilot_does_not_claim(
        corpus, licence_store):
    rows = _rows(corpus)
    licences = licence_manifest(_registry(), licence_store,
                                [r["licence_ref"] for r in rows],
                                scene_model_id=MODEL_ID)
    shortfalls = shortfall_report(corpus["alloc"], corpus["season_shortfalls"],
                                  corpus["split_result"],
                                  ccr_gaps(list(corpus["ccr"].values())))
    card = dataset_card(rows=rows, alloc=corpus["alloc"],
                        split_result=corpus["split_result"],
                        shortfalls=shortfalls, licences=licences,
                        shards=(), scene_model_id=MODEL_ID)
    assert "The pilot does not claim winter coverage" in card
    assert "provider cap is not applied to the `naip` or `southern` blocks" in card
    assert "RemoteCLIP is not ground truth" in card
    assert "<= 30 crops per 10 km cell, not 12" in card
    assert "© Test Provider" in card
    assert "© ESA WorldCover project 2021" in card
    assert "1.2%" in card


# --- the honest-limitations requirements -------------------------------
def _card(corpus, licence_store):
    rows = _rows(corpus)
    licences = licence_manifest(_registry(), licence_store,
                                [r["licence_ref"] for r in rows],
                                scene_model_id=MODEL_ID)
    shortfalls = shortfall_report(corpus["alloc"], corpus["season_shortfalls"],
                                  corpus["split_result"],
                                  ccr_gaps(list(corpus["ccr"].values())))
    return dataset_card(rows=rows, alloc=corpus["alloc"],
                        split_result=corpus["split_result"],
                        shortfalls=shortfalls, licences=licences,
                        shards=(), scene_model_id=MODEL_ID,
                        registry=_registry())


def test_the_card_names_parent_section_8_as_unmet_not_merely_incomplete(
        corpus, licence_store):
    card = _card(corpus, licence_store)
    assert "Parent §8's \"all seasons represented\" is UNMET" in card


def test_the_card_carries_the_measured_season_evidence_per_source(
        corpus, licence_store):
    """Every claim about why a season is missing is a measurement someone
    made, and the card cites it rather than asserting a mood."""
    card = _card(corpus, licence_store)
    assert "YYYY-01-01" in card and "600 of 600" in card       # swisstopo
    assert "61%" in card and "525" in card                     # NAIP
    assert "season-crossing" in card                           # NZ LINZ
    assert "it_fvg" in card and "2017-2020" in card            # IT FVG


def test_the_card_states_why_swisstopo_is_read_at_native_resolution(
        corpus, licence_store):
    card = _card(corpus, licence_store)
    assert "29.07 dB" in card
    assert "0.1 m" in card


def test_the_card_states_that_it_fvg_binds_its_licence_at_catalogue_level(
        corpus, licence_store):
    card = _card(corpus, licence_store)
    assert "catalogue-level" in card


def test_the_card_counts_the_declared_qc_gaps_rather_than_hiding_them(
        corpus, licence_store):
    from data.aerial.corpus.qc import QC_GAPS

    card = _card(corpus, licence_store)
    assert f"{len(QC_GAPS)} declared QC gaps" in card


# --- attribution obligations, per source -------------------------------
def test_attribution_obligations_are_rendered_per_source(corpus):
    obligations = attribution_obligations(_registry(), _rows(corpus))
    entry = next(o for o in obligations if o["source_id"] == "us_naip")
    assert entry["attribution_required"] is True
    assert entry["attribution_string"] == "© Test Provider"
    assert entry["crops"] == len(_rows(corpus))


def test_a_licence_condition_reaches_the_card_verbatim(corpus, licence_store):
    """A condition the instrument attaches to the attribution itself cannot be
    expressed by the bare string, so it must be rendered, not dropped."""
    registry = _registry()
    base = registry.licences["lic"]
    registry.licences["lic"] = base.model_copy(update={
        "attribution": base.attribution.model_copy(update={
            "condition": ("the licensor MUST be taken from that survey's own "
                          "collection.json")})})
    rows = _rows(corpus)
    obligations = attribution_obligations(registry, rows)
    assert "collection.json" in obligations[0]["condition"]
    licences = licence_manifest(registry, licence_store,
                                [r["licence_ref"] for r in rows],
                                scene_model_id=MODEL_ID)
    card = dataset_card(rows=rows, alloc=corpus["alloc"],
                        split_result=corpus["split_result"],
                        shortfalls=shortfall_report(
                            corpus["alloc"], corpus["season_shortfalls"],
                            corpus["split_result"],
                            ccr_gaps(list(corpus["ccr"].values()))),
                        licences=licences, shards=(), scene_model_id=MODEL_ID,
                        registry=registry)
    assert "collection.json" in card


def test_the_real_registry_renders_the_nz_per_survey_licensor_obligation():
    """37 distinct licensors over 436 collections; LINZ is licensor for only
    279, so a blanket "LINZ" string is wrong for the other 157. The obligation
    lives in the licence's attribution.condition and must survive to the
    manifest."""
    from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry

    registry = load_registry(DEFAULT_REGISTRY_PATH)
    rows = [{"source_id": "nz_linz", "product_id": p.id, "route_id": "r",
             "licence_ref": p.licence}
            for s in registry.sources if s.id == "nz_linz" for p in s.products]
    assert rows, "nz_linz is not in the registry"
    obligations = attribution_obligations(registry, rows)
    condition = " ".join(o["condition"] or "" for o in obligations)
    assert "licensor" in condition
    assert "37 distinct licensors" in condition
    assert "279" in condition and "436" in condition


def test_the_real_registry_renders_the_german_boundary_change_note(tmp_path):
    """dl-de/by-2.0 clause 3 requires marking modified data, and region labels
    ARE derived from the VG250 polygons."""
    from data.aerial.sources.loader import DEFAULT_REGISTRY_PATH, load_registry

    registry = load_registry(DEFAULT_REGISTRY_PATH)
    strat = {s.id: s for s in registry.stratification_sources}
    assert "de_bkg_vg250_kreise" in strat
    text = strat["de_bkg_vg250_kreise"].attribution_string
    assert "dl-de/by-2-0" in text
    assert "verändert" in text
