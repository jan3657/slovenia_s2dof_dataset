"""Registry loading and schema_valid tests (design §4).

    python -m pytest data/aerial/tests/test_loader.py -v
"""
from __future__ import annotations

import hashlib
import os
import json

import pytest
import yaml

from data.aerial.sources.loader import iter_routes, load_registry, schema_valid
from data.aerial.sources.schema import RIGHTS
from data.aerial.sources.stores import EvidenceStore, LicenceStore

SNAP = "test_lic@2026-07-29"
TEXT = "Test licence.\n"


def _registry_dict(**overrides):
    rights = {r: {"decision": "allow", "evidence": ["ev_ok"], "reviewed_on": "2026-07-29"}
              for r in RIGHTS}
    rights["redistribute_model_outputs"] = {"decision": "unknown"}
    rights["redistribute_weights"] = {"decision": "unknown"}
    d = {
        "licences": {"test_lic": {
            "id": "test_lic", "instrument": "Test Open Licence (CC BY 4.0)", "spdx": "CC-BY-4.0",
            "snapshot_id": SNAP, "source_url": "https://example.org/licence",
            "text_sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
            "attribution": {"required": True, "string": "© Test"},
            "rights": rights,
        }},
        "sources": [{
            "id": "test_src", "name": "Test Source", "block": "eu_rest",
            "countries": ["SI"],
            "products": [{
                "id": "test_prod", "geometry": "ortho",
                "native_gsd_m": {"min": 0.5, "max": 0.5}, "bands": ["R", "G", "B"],
                "bit_depth": 8, "compression": {"codec": "jpeg", "quality": 90, "lossy": True},
                "licence": SNAP,
                "acquisition": {"level": "tile", "precision": "day",
                                "provenance": "external_table"},
                "training_suitability": {"rating": "preferred", "reasons": ["anchor"]},
                "access_routes": [{
                    "id": "wms", "rendered": True, "verification": "verified_2026-07-29",
                    "delivered_gsd_m": 0.5,
                    "discovery": {"driver": "ogc_wms_caps", "endpoint": "https://x/ows"},
                    "transport": {"driver": "https", "auth": "none"},
                    "raster": {"driver": "wms_getmap"},
                }],
            }],
        }],
        "stratification_sources": [],
    }
    d.update(overrides)
    return d


@pytest.fixture()
def env(tmp_path):
    lic = tmp_path / "licences"; lic.mkdir()
    (lic / f"{SNAP}.txt").write_text(TEXT)
    (lic / f"{SNAP}.json").write_text(json.dumps({
        "snapshot_id": SNAP, "source_url": "https://example.org/licence",
        "retrieved_on": "2026-07-29", "sha256": hashlib.sha256(TEXT.encode()).hexdigest()}))
    ev = tmp_path / "evidence"; ev.mkdir()
    (ev / "ev_ok.json").write_text(json.dumps({
        "evidence_id": "ev_ok", "url": "https://example.org", "quote": "permits reuse",
        "retrieved_on": "2026-07-29", "sha256": "d" * 64, "archived_path": None}))
    return tmp_path, LicenceStore(lic), EvidenceStore(ev)


def _write(tmp_path, d):
    p = tmp_path / "registry.yaml"
    p.write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True))
    return p


def test_clean_registry_has_no_issues(env):
    tmp_path, lic, ev = env
    reg = load_registry(_write(tmp_path, _registry_dict()))
    assert schema_valid(reg, licence_store=lic, evidence_store=ev) == []


def test_unresolvable_licence_ref_is_an_error(env):
    tmp_path, lic, ev = env
    d = _registry_dict()
    d["sources"][0]["products"][0]["licence"] = "ghost_lic@2026-07-29"
    src_id = d["sources"][0]["id"]
    prod_id = d["sources"][0]["products"][0]["id"]
    route_id = d["sources"][0]["products"][0]["access_routes"][0]["id"]
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "ghost_lic" in i.message for i in issues)
    # This check runs inside iter_routes, so its locator must be the
    # route's own src/prod/route path - not a licence: locator - and it
    # must be *this* route, not any other, in a registry with only one.
    expected_where = f"{src_id}/{prod_id}/{route_id}"
    assert any(i.where == expected_where and i.level == "error"
               and "ghost_lic" in i.message for i in issues)


def test_licence_checksum_mismatch_is_an_error(env):
    tmp_path, lic, ev = env
    (lic.root / f"{SNAP}.txt").write_text("tampered\n")
    reg = load_registry(_write(tmp_path, _registry_dict()))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "sha256" in i.message for i in issues)


def test_missing_licence_snapshot_is_an_error(env):
    """loader.py catches MissingSnapshotError as a sibling of
    ChecksumMismatchError (design §4) and turns it into an error-level
    issue naming the missing snapshot id, without letting the exception
    escape schema_valid. Every existing fixture always writes the snapshot
    files, so this branch was previously never exercised."""
    tmp_path, lic, ev = env
    d = _registry_dict()
    lic_id = next(iter(d["licences"]))
    assert lic_id == "test_lic"
    (lic.root / f"{SNAP}.txt").unlink()
    (lic.root / f"{SNAP}.json").unlink()
    reg = load_registry(_write(tmp_path, d))

    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)

    # schema_valid must return normally (a list), not propagate
    # MissingSnapshotError out to the caller.
    assert isinstance(issues, list)
    errors = [i for i in issues if i.level == "error" and SNAP in i.message]
    assert errors, f"expected an error-level issue naming {SNAP!r}; got {issues!r}"
    assert errors[0].where == f"licence:{lic_id}"
    # And it must not have been downgraded to a warning.
    assert not any(i.level == "warning" and SNAP in i.message for i in issues)


def test_missing_evidence_ref_is_an_error(env):
    tmp_path, lic, ev = env
    d = _registry_dict()
    d["licences"]["test_lic"]["rights"]["train_research"]["evidence"] = ["ev_missing"]
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "ev_missing" in i.message for i in issues)


def test_declared_but_unimplemented_driver_is_a_warning_not_an_error(env):
    """Design §4: declaring a pending route must stay schema_valid."""
    tmp_path, lic, ev = env
    d = _registry_dict()
    bulk_route = {
        "id": "bulk", "rendered": False, "verification": "pending", "delivered_gsd_m": 0.5,
        "discovery": {"driver": "static_manifest", "endpoint": "https://x"},
        "transport": {"driver": "https", "auth": "token"},
        "raster": {"driver": "geotiff"},
    }
    d["sources"][0]["products"][0]["access_routes"].append(bulk_route)
    src_id = d["sources"][0]["id"]
    prod_id = d["sources"][0]["products"][0]["id"]
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert [i for i in issues if i.level == "warning"]
    assert [i for i in issues if i.level == "error"] == []
    # The unimplemented drivers (discovery: static_manifest, raster:
    # geotiff) live on the "bulk" route specifically, not on the "wms"
    # route or on the licence - pin the exact route locator so a bug that
    # swapped `where` between the licence-ref check and this check (both
    # emit issues from the same loop) would be caught.
    warnings = [i for i in issues if i.level == "warning"]
    expected_where = f"{src_id}/{prod_id}/{bulk_route['id']}"
    assert warnings, "expected at least one warning for the unimplemented drivers"
    assert all(i.where == expected_where for i in warnings)
    assert not any(i.where.startswith("licence:") for i in warnings)


def test_iter_routes_yields_every_route_with_its_parents(env):
    tmp_path, _, _ = env
    d = _registry_dict()
    d["sources"][0]["products"][0]["access_routes"].append({
        "id": "bulk", "rendered": False, "verification": "pending", "delivered_gsd_m": 0.5,
        "discovery": {"driver": "static_manifest", "endpoint": "https://x"},
        "transport": {"driver": "https", "auth": "token"},
        "raster": {"driver": "geotiff"},
    })
    reg = load_registry(_write(tmp_path, d))
    got = [(s.id, p.id, r.id) for s, p, r in iter_routes(reg)]
    assert got == [("test_src", "test_prod", "wms"), ("test_src", "test_prod", "bulk")]


def test_malformed_yaml_raises_on_load(tmp_path):
    p = tmp_path / "registry.yaml"
    p.write_text("licences: {}\nsources: not-a-list\n")
    with pytest.raises(Exception):
        load_registry(p)


def test_the_same_registry_is_parsed_once_not_once_per_caller(env, monkeypatch):
    """`load_registry` is on the fetch's PER-GROUP path and had no cache.

    `driver_for(entry)` -> each product's `raster_driver()` -> `load_registry`,
    once per crop group, each time re-reading the file and re-running the full
    pydantic validation. Measured 2026-08-05: 80.6 ms per call warm, so a
    27,786-crop run spends over half an hour of GIL-held parsing doing nothing
    else - and because the GIL serialises it, sixty-four fetch workers do not
    make it faster, they queue.

    That is what a stack dump of the wedged login-node run actually showed:
    22 of 26 threads inside `load_registry`, six of them blocked in
    `read_text` on the shared filesystem, and NOT ONE in a network call.
    """
    tmp_path, lic, ev = env
    path = _write(tmp_path, _registry_dict())

    parses = []
    real = yaml.safe_load
    monkeypatch.setattr(yaml, "safe_load", lambda s: (parses.append(1), real(s))[1])

    first = load_registry(path)
    for _ in range(20):
        load_registry(path)

    assert len(parses) == 1, (
        f"the registry was parsed {len(parses)} times for 21 loads; on the "
        f"fetch path that is 80ms of GIL per crop group")
    assert load_registry(path) is first, "callers should share one instance"


def test_a_registry_edited_on_disk_is_not_served_from_the_cache(env):
    """A cache that outlives the file it cached is a correctness bug, not an
    optimisation: the smoke run edits registries between stages and the tests
    above rewrite them per case."""
    tmp_path, lic, ev = env
    d = _registry_dict()
    path = _write(tmp_path, d)
    assert load_registry(path).sources[0].id

    d["excluded"] = {"some_source": "withdrawn for the test"}
    os.utime(path, None)
    _write(tmp_path, d)

    assert load_registry(path).excluded == {"some_source": "withdrawn for the test"}, (
        "a stale registry was served after the file changed")


def test_two_different_registry_files_do_not_share_a_cache_entry(env):
    """Keyed by path, not by 'the last one loaded'."""
    tmp_path, lic, ev = env
    a = _write(tmp_path, _registry_dict())
    other = tmp_path / "other"
    other.mkdir()
    d = _registry_dict()
    d["pending_candidates"] = ["only_in_b"]
    b = other / "registry.yaml"
    b.write_text(yaml.safe_dump(d, sort_keys=False, allow_unicode=True))

    assert load_registry(a).pending_candidates == []
    assert load_registry(b).pending_candidates == ["only_in_b"]
    assert load_registry(a).pending_candidates == []
