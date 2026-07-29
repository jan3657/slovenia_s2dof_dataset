"""Probe records: computation of route_probed, and the on-disk store.

Probe output lives entirely here, never in registry.yaml (design §4). The
registry and the probe tree are joined by path convention:

    probes/<source>/<product>/<route>/<run_id>.json
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from data.aerial.probe.checks import GATING_CHECKS, CheckResult
from data.aerial.sources.schema import VERIFICATION_RE


class CorruptProbeRecordError(Exception):
    """A stored probe record failed to parse as valid JSON.

    A corrupt record is never silently skipped: skipping it would let
    `.latest()`/`.history()` fall back to an older, valid record and look
    perfectly healthy while the on-disk history is actually damaged. Fix
    round 1, IMPORTANT 3.
    """


@dataclass(frozen=True)
class ProbeRecord:
    run_id: str
    source_id: str
    product_id: str
    route_id: str
    started_utc: str
    checks: list[CheckResult] = field(default_factory=list)
    route_probed: bool = False


def compute_route_probed(checks: Sequence[CheckResult], *, verification: str) -> bool:
    """A route is probed only when it is verified and every gating check
    passes, with no unsatisfied or duplicated gating entry.

    A route marked `verification: pending` can NEVER be probed, whatever the
    checks say. Recording an unverified route is legal; selecting it is not.
    This is checked as an explicit first statement, for clarity, even though
    the general verification-format check below would also reject "pending".

    Fail closed on `verification`: only a value of the literal form
    "verified_YYYY-MM-DD" is eligible. Anything else - "pending", malformed
    text, an empty string, None, or a value that merely LOOKS like "pending"
    (leading/trailing whitespace) - returns False. This function has no
    knowledge of the upstream Pydantic validation on the registry, so a bug
    or a future caller that bypasses that model must not silently get a
    permissive verdict here. VERIFICATION_RE is reused from
    data.aerial.sources.schema rather than re-implemented, so the two
    patterns cannot drift apart (fix round 1, IMPORTANT 1).

    A gating check name is satisfied only if at least one CheckResult with
    that name is present AND every CheckResult with that name has
    status == "pass". Duplicate entries for the same gating check no longer
    resolve last-wins: a single fail or skip among duplicates blocks the
    route regardless of position (fix round 1, IMPORTANT 2).
    """
    if verification == "pending":
        return False
    if not isinstance(verification, str) or not VERIFICATION_RE.fullmatch(verification):
        return False

    statuses_by_name: dict[str, list[str]] = {name: [] for name in GATING_CHECKS}
    for c in checks:
        if c.name in statuses_by_name:
            statuses_by_name[c.name].append(c.status)
    return all(statuses and all(s == "pass" for s in statuses)
               for statuses in statuses_by_name.values())


def _validate_id_component(value: str, label: str) -> str:
    """Reject an id component that could escape the probes root.

    ids are drawn from the hand-authored, schema-validated registry, so the
    likelihood of a hostile value is low - but `probe_path` builds a
    filesystem path directly from these components, and the constraint that
    probe output lives ONLY under the probes root is load-bearing (design
    §4). Fail closed rather than trust the caller (fix round 1, MINOR).
    """
    if not value:
        raise ValueError(f"{label} must not be empty")
    if os.path.isabs(value):
        raise ValueError(f"{label} must not be an absolute path: {value!r}")
    if "/" in value or "\\" in value:
        raise ValueError(f"{label} must not contain a path separator: {value!r}")
    if value in (".", ".."):
        raise ValueError(f"{label} must not be '.' or '..': {value!r}")
    return value


def probe_path(root: Path, source_id: str, product_id: str, route_id: str,
               run_id: str) -> Path:
    source_id = _validate_id_component(source_id, "source_id")
    product_id = _validate_id_component(product_id, "product_id")
    route_id = _validate_id_component(route_id, "route_id")
    run_id = _validate_id_component(run_id, "run_id")
    return Path(root) / source_id / product_id / route_id / f"{run_id}.json"


class ProbeStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def write(self, record: ProbeRecord) -> Path:
        path = probe_path(self.root, record.source_id, record.product_id,
                          record.route_id, record.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(record)
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"

        # Write to a same-directory temp file, then rename onto the final
        # path. Same-directory rename is atomic on POSIX, so a crash mid
        # write leaves either the previous record or the new one in place,
        # never a truncated/partial one (fix round 1, IMPORTANT 3).
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent),
                                        prefix=f".{path.name}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(tmp_name, path)
        except BaseException:
            if os.path.exists(tmp_name):
                os.remove(tmp_name)
            raise
        return path

    def _dir(self, source_id: str, product_id: str, route_id: str) -> Path:
        return self.root / source_id / product_id / route_id

    def history(self, source_id: str, product_id: str, route_id: str) -> list[ProbeRecord]:
        """Return all records for this route, oldest first.

        Ordering is a plain lexical sort of the on-disk filenames
        (`<run_id>.json`), not filesystem iteration order (which is
        unspecified). This is deterministic only because every run_id used
        throughout this codebase is a fixed-width, zero-padded ISO-8601-like
        timestamp, so lexical order coincides with chronological order; a
        run_id that is not lexically sortable would break this ordering
        (deferred - not validated here).
        """
        d = self._dir(source_id, product_id, route_id)
        if not d.exists():
            return []
        out = []
        for p in sorted(d.glob("*.json")):
            try:
                raw = json.loads(p.read_text())
            except json.JSONDecodeError as exc:
                raise CorruptProbeRecordError(
                    f"corrupt probe record, failed to parse as JSON: {p}") from exc
            raw["checks"] = [CheckResult(**c) for c in raw.get("checks", [])]
            out.append(ProbeRecord(**raw))
        return out

    def latest(self, source_id: str, product_id: str, route_id: str) -> ProbeRecord | None:
        hist = self.history(source_id, product_id, route_id)
        return hist[-1] if hist else None
