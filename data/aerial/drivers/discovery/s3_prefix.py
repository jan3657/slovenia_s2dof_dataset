"""S3 prefix listing discovery, for buckets with no STAC index."""
from __future__ import annotations

from data.aerial.types import SourceTile


class S3PrefixDiscovery:
    name = "s3_prefix_listing"

    def __init__(self, endpoint: str = "", source_id: str = "", product_id: str = "",
                 transport=None, native_gsd_m: float = 0.6) -> None:
        # native_gsd_m is a caller-supplied constant (the product's known,
        # registry-declared GSD), never inferred from a listed key - a key
        # listing carries no per-object metadata to infer it from in the
        # first place. Do not read this default as a parsed/discovered value.
        self.endpoint = endpoint
        self.source_id = source_id
        self.product_id = product_id
        self.transport = transport
        self.native_gsd_m = native_gsd_m

    def search(self, aoi_wgs84, *, vintage=None, limit: int = 50) -> list[SourceTile]:
        """Prefix listing cannot filter spatially; callers must post-filter.

        Returns tiles with acquired_precision 'range' and no dates, because a
        key listing carries no acquisition metadata (design §9: absence is
        recorded, not invented).
        """
        bucket, _, prefix = self.endpoint.removeprefix("s3://").partition("/")
        client = self.transport._client()  # noqa: SLF001 - deliberate, same package
        kw = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": limit}
        if getattr(self.transport, "auth", "none") == "requester_pays":
            kw["RequestPayer"] = "requester"
        resp = client.list_objects_v2(**kw)
        out = []
        for obj in resp.get("Contents", []):
            key = obj["Key"]
            if not key.lower().endswith((".tif", ".tiff")):
                continue
            out.append(SourceTile(
                source_id=self.source_id, product_id=self.product_id, tile_id=key,
                bbox=tuple(aoi_wgs84), tile_crs="EPSG:4326",
                native_gsd_m=self.native_gsd_m, acquired_start=None, acquired_end=None,
                acquired_precision="range", href=f"s3://{bucket}/{key}"))
        return out
