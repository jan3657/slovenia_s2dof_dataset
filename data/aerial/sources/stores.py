"""Archived licence and evidence snapshots (design §6.5, §10).

Every licence ref and every non-obvious technical claim resolves to a file on
disk with a checksum. When a provider changes terms, validation surfaces a
diff instead of a surprise.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path


class MissingSnapshotError(FileNotFoundError):
    pass


class ChecksumMismatchError(ValueError):
    pass


@dataclass(frozen=True)
class LicenceSnapshot:
    snapshot_id: str
    text: str
    source_url: str
    retrieved_on: str
    sha256: str


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    url: str
    quote: str
    retrieved_on: str
    sha256: str
    archived_path: str | None


class LicenceStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _paths(self, snapshot_id: str) -> tuple[Path, Path]:
        return self.root / f"{snapshot_id}.txt", self.root / f"{snapshot_id}.json"

    def load(self, snapshot_id: str) -> LicenceSnapshot:
        txt, meta = self._paths(snapshot_id)
        if not txt.exists() or not meta.exists():
            raise MissingSnapshotError(f"no archived licence snapshot for {snapshot_id}")
        m = json.loads(meta.read_text())
        # Read as raw bytes and decode explicitly rather than txt.read_text():
        # text-mode reads apply universal-newline translation, which would make
        # the digest depend on how the file happens to be read rather than on
        # its content. UTF-8 decode/encode is lossless, so hashing
        # text.encode() later reproduces exactly these bytes.
        raw = txt.read_bytes()
        return LicenceSnapshot(snapshot_id=snapshot_id, text=raw.decode("utf-8"),
                               source_url=m["source_url"], retrieved_on=m["retrieved_on"],
                               sha256=m["sha256"])

    def verify(self, snapshot_id: str) -> bool:
        snap = self.load(snapshot_id)
        # Hash the archived text as UTF-8 bytes, matching how the metadata
        # sidecar's sha256 is produced (hashlib.sha256(text.encode())). Since
        # load() decoded from raw bytes (no newline translation), this digest
        # is exactly the sha256 of the file's bytes as stored.
        actual = hashlib.sha256(snap.text.encode()).hexdigest()
        if actual != snap.sha256:
            raise ChecksumMismatchError(
                f"{snapshot_id}: archived text sha256 {actual} != recorded {snap.sha256}")
        return True


class EvidenceStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, evidence_id: str) -> Path:
        return self.root / f"{evidence_id}.json"

    def exists(self, evidence_id: str) -> bool:
        return self._path(evidence_id).exists()

    def load(self, evidence_id: str) -> EvidenceRecord:
        p = self._path(evidence_id)
        if not p.exists():
            raise MissingSnapshotError(f"no evidence record {evidence_id}")
        d = json.loads(p.read_text())
        # An empty or whitespace-only quote is not evidence: a URL alone is
        # not a claim you can audit against. Reject both, not just "".
        if not d.get("quote", "").strip():
            raise ValueError(f"{evidence_id}: evidence requires a verbatim quote")
        return EvidenceRecord(evidence_id=d["evidence_id"], url=d["url"], quote=d["quote"],
                              retrieved_on=d["retrieved_on"], sha256=d["sha256"],
                              archived_path=d.get("archived_path"))
