"""Licence and evidence snapshot store tests (design §6.5, §10).

    python -m pytest data/aerial/tests/test_stores.py -v
"""
from __future__ import annotations

import hashlib
import json

import pytest

from data.aerial.sources.stores import (
    ChecksumMismatchError, EvidenceStore, LicenceStore, MissingSnapshotError,
)

SNAP = "us_naip_pd_attrib@2026-07-29"
TEXT = "Public Domain with Attribution.\n"


@pytest.fixture()
def licence_root(tmp_path):
    root = tmp_path / "licences"
    root.mkdir()
    (root / f"{SNAP}.txt").write_text(TEXT)
    (root / f"{SNAP}.json").write_text(json.dumps({
        "snapshot_id": SNAP,
        "source_url": "https://registry.opendata.aws/naip/",
        "retrieved_on": "2026-07-29",
        "sha256": hashlib.sha256(TEXT.encode()).hexdigest(),
    }))
    return root


@pytest.fixture()
def evidence_root(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    (root / "ev_naip_pd_01.json").write_text(json.dumps({
        "evidence_id": "ev_naip_pd_01",
        "url": "https://registry.opendata.aws/naip/",
        "quote": "Public Domain with Attribution",
        "retrieved_on": "2026-07-29",
        "sha256": "b" * 64,
        "archived_path": "ev_naip_pd_01.html",
    }))
    return root


def test_licence_loads_text_and_metadata(licence_root):
    snap = LicenceStore(licence_root).load(SNAP)
    assert snap.text == TEXT
    assert snap.retrieved_on == "2026-07-29"


def test_licence_verify_passes_when_checksum_matches(licence_root):
    assert LicenceStore(licence_root).verify(SNAP) is True


def test_licence_verify_raises_on_checksum_mismatch(licence_root):
    (licence_root / f"{SNAP}.txt").write_text("tampered\n")
    with pytest.raises(ChecksumMismatchError, match=SNAP):
        LicenceStore(licence_root).verify(SNAP)


def test_missing_licence_snapshot_raises(licence_root):
    with pytest.raises(MissingSnapshotError, match="nope@2026-01-01"):
        LicenceStore(licence_root).load("nope@2026-01-01")


def test_evidence_loads(evidence_root):
    rec = EvidenceStore(evidence_root).load("ev_naip_pd_01")
    assert rec.quote == "Public Domain with Attribution"
    assert rec.url.startswith("https://")


def test_evidence_exists_is_false_for_unknown_id(evidence_root):
    assert EvidenceStore(evidence_root).exists("ev_nope") is False


def test_missing_evidence_raises(evidence_root):
    with pytest.raises(MissingSnapshotError, match="ev_nope"):
        EvidenceStore(evidence_root).load("ev_nope")


def test_evidence_requires_a_verbatim_quote(evidence_root):
    (evidence_root / "ev_bad.json").write_text(json.dumps({
        "evidence_id": "ev_bad", "url": "https://x", "quote": "",
        "retrieved_on": "2026-07-29", "sha256": "c" * 64, "archived_path": None,
    }))
    with pytest.raises(ValueError, match="quote"):
        EvidenceStore(evidence_root).load("ev_bad")
