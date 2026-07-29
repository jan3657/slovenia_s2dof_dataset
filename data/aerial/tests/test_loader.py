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
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "ghost_lic" in i.message for i in issues)


def test_licence_checksum_mismatch_is_an_error(env):
    tmp_path, lic, ev = env
    (lic.root / f"{SNAP}.txt").write_text("tampered\n")
    reg = load_registry(_write(tmp_path, _registry_dict()))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert any(i.level == "error" and "sha256" in i.message for i in issues)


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
    d["sources"][0]["products"][0]["access_routes"].append({
        "id": "bulk", "rendered": False, "verification": "pending", "delivered_gsd_m": 0.5,
        "discovery": {"driver": "static_manifest", "endpoint": "https://x"},
        "transport": {"driver": "https", "auth": "token"},
        "raster": {"driver": "geotiff"},
    })
    reg = load_registry(_write(tmp_path, d))
    issues = schema_valid(reg, licence_store=lic, evidence_store=ev)
    assert [i for i in issues if i.level == "warning"]
    assert [i for i in issues if i.level == "error"] == []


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
