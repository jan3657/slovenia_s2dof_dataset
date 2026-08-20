# s_core_v3.0 build report (2026-08-20)

64,626 / 64,626 crops usable — census all-accounted, zero failures, zero
checksum drift on the 20-crop determinism rebuild. Payloads: 7.8 GiB of
compressed NPZ at $VEGA_DATA/sidecars/s_core_v3/ (keys: s_core
[6,1024,1024] uint8, channels names array).

- Store: osm_store_v2, single Geofabrik snapshot 2026-08-17 (10 extracts,
  sha256 + header vintage in osm_snapshot_manifest.json), rebuilt from a
  metadata.parquet-derived cell set after the v1 audit found the US only
  12.8% present and 9% of Niedersachsen's cells unplanned.
- Beyond §6 baseline, two defect-driven additions: ocean fill from
  natural=coastline ways (sea on the right of digitisation direction) and
  relation-assembled water (outer rings fill, inner rings carve islands;
  US via shapely assembly after libosmium timed out on NHD mega-relations;
  130 unclosed US relations skipped and counted).
- osm_incomplete = 4,842 crops (§6: built_up > 0.15 and building coverage
  < 0.03) — metadata, not a removal rule.
- osm_to_hr_vintage_days: 161..5481 where HR is dated; null for the
  18,301 fallback-date crops per the "where dates exist" rule.
- Visual gates: 19-crop overlay report (user-reviewed) + 100-crop
  composite sample, 100/100 vision PASS incl. 60 water crops re-inspected
  after the relation fix; orchestrator SIGNOFF_APPROVED received before
  the full run.
- reports/relation_touched_crops.txt: 21,570 crops whose enrichment
  predates the relation-water appends (for downstream re-enrichment).
