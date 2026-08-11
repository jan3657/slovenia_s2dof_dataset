"""A privately-built corpus must fail closed on every path out of the machine.

The stamp is the mechanism. A build under `private_research` records
`distributable: false` and `intended_uses: ["train_research"]`, and the
release check refuses on that stamp BEFORE it looks at any licence.

Order matters, and it is the whole design. A later licence review could
establish redistribution rights for every source in the corpus - and the
answer must still be no, because the crops were fetched under a gate that only
ever asked about research use. Rights obtained afterwards do not retroactively
license a fetch that never claimed them. So the stamp is a fact about what was
built, and it cannot be argued away by evidence that arrives later; the corpus
has to be rebuilt under the release profile instead.

That also makes the refusal robust to the obvious mistake: someone calling the
release path with `uses=DEFAULT_USES` on a private corpus, which would
otherwise "pass" the moment the licences were upgraded.
"""
from __future__ import annotations

import pytest

from data.aerial.corpus.package import PackagingRefused, verify_distributable


def _stamp(profile, distributable, uses):
    return {"build_profile": profile, "distributable": distributable,
            "intended_uses": list(uses)}


def test_release_profile_build_passes():
    verify_distributable(_stamp("release", True,
                                ["train_research", "redistribute_pixels_crops"]))


def test_private_build_is_refused():
    with pytest.raises(PackagingRefused, match="private_research"):
        verify_distributable(_stamp("private_research", False, ["train_research"]))


def test_refusal_names_the_rebuild_as_the_remedy():
    """Anyone hitting this needs to know the fix is a rebuild, not a licence
    review - otherwise the natural next move is to go get the rights and try
    again, which is exactly the unsound path."""
    with pytest.raises(PackagingRefused, match="(?i)rebuild"):
        verify_distributable(_stamp("private_research", False, ["train_research"]))


def test_a_missing_stamp_is_refused_not_assumed_distributable():
    """Absence of evidence is not permission - the same rule `legal_gate`
    applies to rights. An unstamped corpus predates this mechanism and cannot
    be shown to have been built under the release gate."""
    with pytest.raises(PackagingRefused, match="no build stamp"):
        verify_distributable({})


def test_stamp_claiming_distributable_without_redistribution_uses_is_refused():
    """A hand-edited or hand-assembled manifest must not be able to assert
    distributability that its own recorded uses do not support."""
    with pytest.raises(PackagingRefused, match="intended_uses"):
        verify_distributable(_stamp("release", True, ["train_research"]))


def test_stamp_with_unknown_profile_is_refused():
    with pytest.raises(PackagingRefused, match="unknown"):
        verify_distributable(_stamp("something_else", True,
                                    ["train_research", "redistribute_pixels_crops"]))


def test_distributable_flag_must_agree_with_the_profile():
    """Two recorded facts that can disagree; disagreement is corruption, not
    a case to resolve in favour of the permissive one."""
    with pytest.raises(PackagingRefused, match="disagree"):
        verify_distributable(_stamp("private_research", True, ["train_research"]))
