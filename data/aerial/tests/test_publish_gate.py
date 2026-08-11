"""The publish door refuses the artefacts the private path actually writes.

Driven against real `package()` output rather than hand-built directories, so
the thing refused is the thing produced.
"""
from __future__ import annotations

import json

import pytest

from data.aerial.corpus.package import PackagingRefused
from data.aerial.gate import PRIVATE_RESEARCH_USES
from data.aerial.tests.test_corpus_package import (  # noqa: F401 - fixtures
    MODEL_ID, _registry, corpus, licence_store, probe_store,
)
from data.aerial.tests.test_private_package_integration import _package
from scripts.publish_release import main, verify_publishable


def test_a_private_package_is_refused(corpus, tmp_path, probe_store, licence_store):
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    with pytest.raises(PackagingRefused, match="private_research"):
        verify_publishable(tmp_path / "private")


def test_a_release_package_passes(corpus, tmp_path, probe_store, licence_store):
    _package(corpus, tmp_path / "release", probe_store, licence_store)
    stamp = verify_publishable(tmp_path / "release")
    assert stamp["distributable"] is True


def test_a_directory_with_no_stamp_is_refused(tmp_path):
    (tmp_path / "mystery").mkdir()
    with pytest.raises(PackagingRefused, match="(?i)no build.json|permission"):
        verify_publishable(tmp_path / "mystery")


def test_deleting_the_stamp_does_not_unlock_publication(
        corpus, tmp_path, probe_store, licence_store):
    """The obvious way to defeat the guard is to remove the file that trips
    it. That must fail closed, not open."""
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    (tmp_path / "private" / "build.json").unlink()
    with pytest.raises(PackagingRefused):
        verify_publishable(tmp_path / "private")


def test_hand_editing_the_stamp_to_true_is_still_refused(
        corpus, tmp_path, probe_store, licence_store):
    """distributable=true with private intended_uses is incoherent, and the
    incoherence is resolved against publication."""
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    p = tmp_path / "private" / "build.json"
    stamp = json.loads(p.read_text())
    stamp["distributable"] = True
    p.write_text(json.dumps(stamp))
    with pytest.raises(PackagingRefused, match="(?i)disagree"):
        verify_publishable(tmp_path / "private")


def test_cli_returns_nonzero_on_refusal(corpus, tmp_path, probe_store,
                                        licence_store, capsys):
    _package(corpus, tmp_path / "private", probe_store, licence_store,
             uses=PRIVATE_RESEARCH_USES)
    assert main([str(tmp_path / "private")]) == 2
    assert "REFUSED" in capsys.readouterr().err


def test_cli_returns_zero_for_a_release(corpus, tmp_path, probe_store,
                                        licence_store, capsys):
    _package(corpus, tmp_path / "release", probe_store, licence_store)
    assert main([str(tmp_path / "release")]) == 0
    assert "publishable" in capsys.readouterr().out
