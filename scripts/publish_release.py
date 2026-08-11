#!/usr/bin/env python
"""The single door out of a package directory, and it fails closed.

Any publish, freeze-for-release or distributable-export must come through
`verify_publishable`. There was no such entry point before, which is worse than
an unguarded one: the first person to need it would have written their own, and
theirs would not have known about the build stamp.

What it checks, in this order and for this reason:

1. the build stamp - was this built under a distributable profile at all? This
   is first because it is the question a licence review cannot answer. A corpus
   fetched through a gate that only ever asked about research use does not
   become publishable when redistribution rights are obtained afterwards; the
   crops were selected without ever claiming them. The remedy is a rebuild.
2. only then, the licences, via the packaged `gate.json`.

A directory with no `build.json` is refused rather than assumed publishable -
absence of evidence is not permission, the same rule the rights gate applies.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from data.aerial.corpus.package import (  # noqa: E402
    PackagingRefused, verify_distributable,
)


def verify_publishable(package_dir: Path) -> dict:
    """Refuse unless this package may leave the machine. Returns the stamp."""
    package_dir = Path(package_dir)
    stamp_path = package_dir / "build.json"
    if not stamp_path.exists():
        raise PackagingRefused(
            f"{package_dir} has no build.json, so it cannot be shown to have "
            "been built under the release gate. Absence of evidence is not "
            "permission - refusing to publish it.")
    stamp = json.loads(stamp_path.read_text())

    # Stamp first: see the module docstring. A licence check that passed here
    # would be answering a question nobody asked at fetch time.
    verify_distributable(stamp)

    gate_path = package_dir / "gate.json"
    if not gate_path.exists():
        raise PackagingRefused(
            f"{package_dir} has no gate.json; the licence gate's own record of "
            "what it checked is missing, so publication cannot be justified.")
    gate = json.loads(gate_path.read_text())
    bad = [p for p in gate.get("products", []) if not p.get("ok", False)]
    if bad:
        names = ", ".join(f"{p.get('source_id')}/{p.get('product_id')}" for p in bad)
        raise PackagingRefused(
            f"the packaged licence gate records failures for: {names}")
    return stamp


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("package_dir", type=Path)
    args = ap.parse_args(argv)
    try:
        stamp = verify_publishable(args.package_dir)
    except PackagingRefused as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    print(f"publishable: profile={stamp['build_profile']} "
          f"uses={stamp['intended_uses']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
