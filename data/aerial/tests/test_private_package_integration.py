"""The private/release boundary through the REAL packaging path.

`verify_distributable` existed and was tested in isolation, which proved
nothing: `package()` never received a build stamp, never called it, and
defaulted `uses` to `DEFAULT_USES`. So a private build could not package at all
(its redistribution rights are `unknown`, so `verify_release_ready` refused),
and had it packaged, nothing in the output would have said it was private. A
guard nobody calls is not a guard.

These tests drive `package()` itself. What they pin:

  * a private build COMPLETES and produces a usable local package;
  * every manifest and the card carry build_profile / intended_uses /
    distributable, so a directory found later can be identified without
    guessing;
  * the output is not written or described as a "release";
  * `verify_distributable` refuses that package, and refuses it on the stamp
    rather than on the licences;
  * the release profile is completely unchanged.
"""
from __future__ import annotations

import json

import pytest

from data.aerial.corpus.package import (
    PackagingRefused, package, verify_distributable,
)
from data.aerial.gate import DEFAULT_USES, PRIVATE_RESEARCH_USES
from data.aerial.tests.test_corpus_package import (  # noqa: F401 - fixtures
    MODEL_ID, _registry, corpus, licence_store, probe_store,
)


def _package(corpus, out_dir, probe_store, licence_store, **kw):
    return package(
        corpus["shipped"], cover=corpus["cover"], scene=corpus["scene"],
        seasons=corpus["seasons"], splits=corpus["split_result"].assignment,
        ccr=corpus["ccr"], alloc=corpus["alloc"],
        split_result=corpus["split_result"],
        season_shortfalls=corpus["season_shortfalls"], registry=_registry(),
        probe_store=probe_store, licence_store=licence_store,
        out_dir=out_dir, crops_root=corpus["crops_root"],
        scene_model_id=MODEL_ID, shard_size=4, **kw)


def test_a_private_build_packages_successfully(corpus, tmp_path, probe_store,
                                               licence_store):
    """The whole point: private work must still produce a usable dataset."""
    res = _package(corpus, tmp_path / "private", probe_store, licence_store,
                   uses=PRIVATE_RESEARCH_USES)
    assert res.rows == len(corpus["shipped"])
    assert res.shards
    assert (tmp_path / "private" / "metadata.parquet").exists()


def test_the_private_package_declares_itself_in_a_manifest(
        corpus, tmp_path, probe_store, licence_store):
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    build = json.loads((tmp_path / "private" / "build.json").read_text())
    assert build["build_profile"] == "private_research"
    assert build["intended_uses"] == ["train_research"]
    assert build["distributable"] is False


def test_the_stamp_reaches_the_gate_manifest_too(corpus, tmp_path, probe_store,
                                                 licence_store):
    """gate.json is what a reader consults to see what was checked; it must
    not record a redistribution right the build never asked for."""
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    gate = json.loads((tmp_path / "private" / "gate.json").read_text())
    assert gate["uses"] == ["train_research"]
    assert gate["build"]["distributable"] is False


def test_the_card_says_private_and_never_says_release(
        corpus, tmp_path, probe_store, licence_store):
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    card = (tmp_path / "private" / "DATASET_CARD.md").read_text()
    assert "PRIVATE" in card
    assert "not distributable" in card.lower()
    # The word may legitimately appear inside a sentence explaining what this
    # is NOT, so pin the heading-level claim rather than the substring.
    assert "# Release" not in card


def test_a_private_output_directory_may_not_be_called_release(
        corpus, tmp_path, probe_store, licence_store):
    """Naming is how a directory gets mistaken for a release six months later.
    Refused structurally rather than left to whoever wires the call."""
    with pytest.raises(PackagingRefused, match="(?i)release"):
        _package(corpus, tmp_path / "release", probe_store, licence_store,
                 uses=PRIVATE_RESEARCH_USES)


def test_verify_distributable_refuses_the_package_that_was_produced(
        corpus, tmp_path, probe_store, licence_store):
    """End to end: the artefact the private path writes is the artefact the
    publish guard refuses. Not a hand-built stamp."""
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    build = json.loads((tmp_path / "private" / "build.json").read_text())
    with pytest.raises(PackagingRefused, match="private_research"):
        verify_distributable(build)


def test_the_release_path_is_unchanged(corpus, tmp_path, probe_store,
                                       licence_store):
    """Default behaviour must be byte-for-byte the old behaviour: same uses,
    a distributable stamp, and `release` remains a legal directory name."""
    res = _package(corpus, tmp_path / "release", probe_store, licence_store)
    assert res.rows == len(corpus["shipped"])
    build = json.loads((tmp_path / "release" / "build.json").read_text())
    assert build["build_profile"] == "release"
    assert build["distributable"] is True
    assert build["intended_uses"] == list(DEFAULT_USES)
    verify_distributable(build)  # must not raise


def test_an_unknown_use_set_is_refused_rather_than_guessed(
        corpus, tmp_path, probe_store, licence_store):
    """A `uses` tuple matching no declared profile cannot be stamped, and a
    package that cannot state what it was built for must not be written."""
    with pytest.raises(PackagingRefused, match="(?i)profile"):
        _package(corpus, tmp_path / "odd", probe_store, licence_store,
                 uses=("train_commercial",))
