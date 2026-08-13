# Smoke corpus inspection set

Generated from the completed 2026-07-31 smoke release. The release contains
101 packaged 1024 x 1024 RGB crops at an effective 1 m/pixel.

Open `index.html` for a filterable gallery of all 101 shipped images. Clicking
an image opens its full-resolution PNG; expanding **Full metadata** shows the
complete Parquet row, decoded `ccr_v1` record, WorldCover proportions, and
refetch provenance.

`representative_contact_sheet.jpg` contains up to three high-QC examples from
each assigned scene family, preferring different providers. It has 26 images
because construction and mountain have only one shipped example each.

`representative_metadata.csv` is a compact table for those 26 examples.
`representative_metadata.json` preserves their complete nested metadata.

## Important interpretation notes

- `family` is an automatic RemoteCLIP + ESA WorldCover label, not a hand label
  or prose caption. The smoke release scored 53.7% accuracy on the 41 validation
  crops that also shipped, so visual review is expected to find questionable
  classifications.
- `acquired_start` and `acquired_end` must be read together with
  `acquired_precision`. A year-wide range is not an exact flight date.
- `season: unknown` means the available acquisition record cannot support a
  trustworthy seasonal claim.
- WorldCover is a 2021, coarser independent land-cover product. Its proportions
  are useful conditioning and validation signals, but can disagree with the
  aerial image because of resolution, alignment, or acquisition-year differences.
- `quality_score` is a composite QC ranking, not a semantic-label confidence.
- `ccr_v1` is a structured conditioning record. Its `slots` may later be
  rendered into model conditioning, but this release does not contain manually
  written image captions.

The authoritative packaged data remain in `../release/metadata.parquet` and
`../release/shards/crops-00000.tar`; this directory is only a review aid.
