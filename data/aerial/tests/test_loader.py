"""Registry loading and schema_valid tests (design §4).

    python -m pytest data/aerial/tests/test_loader.py -v
"""
from __future__ import annotations

import hashlib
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
    # `tile_index` and `mrf` are schema-legal names with no implementation.
    # This route used to be spelled with `static_manifest`/`geotiff`; both are
    # implemented now (geotiff since Slovenia's native route, static_manifest
    # since national discovery Task 18 registered IDEuy), so the pair was
    # swapped for two that are still declared-only. The property under test is
    # unchanged and the assertions below are untouched - what changed is only
    # WHICH unimplemented drivers the fixture route names.
    bulk_route = {
        "id": "bulk", "rendered": False, "verification": "pending", "delivered_gsd_m": 0.5,
        "discovery": {"driver": "tile_index", "endpoint": "https://x"},
        "transport": {"driver": "https", "auth": "token"},
        "raster": {"driver": "mrf"},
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
