"""S3 transport for anonymous and requester-pays buckets.

NAIP's three buckets are all requester-pays; LINZ's nz-imagery is anonymous
(--no-sign-request). The distinction is a route-level field, not a guess.

Auth-mode validation is two-tiered against a single source of truth,
``data.aerial.sources.schema.AUTH_MODES`` (design §6 / schema.py):

- a name that is not in ``AUTH_MODES`` at all is not a real auth mode
  (typo, unschema'd value) -> plain ``ValueError``;
- a name that *is* in ``AUTH_MODES`` but that this transport does not
  implement in Phase 0 (currently ``"token"``) -> ``UnsupportedAuthModeError``,
  a distinct ``ValueError`` subclass. A route legitimately declaring
  ``auth: token`` validates against the schema; it must fail loudly and
  specifically here, not be silently accepted or conflated with a typo.
"""
from __future__ import annotations

import boto3
from botocore import UNSIGNED
from botocore.config import Config

from data.aerial.drivers.transport import egress
from data.aerial.drivers.transport.gdal_net import gdal_network_env
from data.aerial.sources.schema import AUTH_MODES

# The subset of the schema's AUTH_MODES this transport actually implements
# in Phase 0. Do not treat this as the validation enum - AUTH_MODES is.
_SUPPORTED_AUTH_MODES = ("none", "requester_pays", "sigv4")


class UnsupportedAuthModeError(ValueError):
    """Raised for an auth mode that is valid per the schema enum but that
    S3Transport does not implement in Phase 0."""


class S3Transport:
    name = "s3"

    def __init__(self, auth: str = "none", region: str = "us-west-2",
                 egress_mode: str | None = None) -> None:
        if auth not in AUTH_MODES:
            raise ValueError(f"auth must be one of {AUTH_MODES}, got {auth!r}")
        if auth not in _SUPPORTED_AUTH_MODES:
            raise UnsupportedAuthModeError(
                f"auth mode {auth!r} is a valid schema value but is not supported by "
                f"S3Transport in Phase 0 (supported: {_SUPPORTED_AUTH_MODES})")
        self.auth = auth
        self.region = region
        # AWS is not exempt: measured 2026-08-11 from vfp004, noaa-eri-pds,
        # nz-imagery and phil-lidar-taal all fail direct and all pass through
        # the proxy. See `transport/egress.py`.
        self.egress_mode = egress_mode or egress.mode_for_node()

    def _boto_config(self, **kw) -> Config:
        proxies = {k: v for k, v in egress.proxies_for_mode(self.egress_mode).items()
                   if v is not None}
        return Config(proxies=proxies, **kw)

    def _client(self):
        if self.auth == "none":
            return boto3.client("s3", region_name=self.region,
                                config=self._boto_config(signature_version=UNSIGNED))
        return boto3.client("s3", region_name=self.region, config=self._boto_config())

    def gdal_env(self) -> dict[str, str]:
        """Auth and region for /vsis3, over the shared network timeouts.

        /vsis3 is built on the same VSICurl handler as /vsicurl and defaults
        the same way - to no timeout at all - so it takes the same bounds; see
        `gdal_net`. No CA bundle: unlike the pinned HTTPS hosts of design §5.8,
        AWS endpoints verify against this environment's default store."""
        env = {"AWS_REGION": self.region, **gdal_network_env(),
               **egress.gdal_egress_env(self.egress_mode)}
        if self.auth == "none":
            env["AWS_NO_SIGN_REQUEST"] = "YES"
        elif self.auth == "requester_pays":
            env["AWS_REQUEST_PAYER"] = "requester"
        return env

    def get(self, href: str, *, byte_range: tuple[int, int] | None = None,
            timeout: float = 60.0) -> bytes:
        bucket, _, key = href.removeprefix("s3://").partition("/")
        kw = {"Bucket": bucket, "Key": key}
        if self.auth == "requester_pays":
            kw["RequestPayer"] = "requester"
        if byte_range is not None:
            kw["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        return self._client().get_object(**kw)["Body"].read()

    def open_path(self, href: str) -> str:
        return "/vsis3/" + href.removeprefix("s3://")
