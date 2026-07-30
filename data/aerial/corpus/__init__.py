"""Phase 1 corpus pipeline.

Ingest half (design §4): lattice, pool, fetch, QC, dedup.
Selection half (design §7): labels, allocation, splits, packaging - which
crops ship, and how.

Nothing in this package may bypass `data.aerial.gate.release_ready`
(design §5 invariant 1).
"""
