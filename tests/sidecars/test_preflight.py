import pytest

from data.sidecars import preflight


def _fake_getxattr(values):
    def fake(path, name):
        return str(values[name]).encode()
    return fake


def test_quota_free_bytes(monkeypatch):
    monkeypatch.setattr(preflight.os, "getxattr", _fake_getxattr(
        {"ceph.quota.max_bytes": 2_000_000_000_000,
         "ceph.dir.rbytes": 1_500_000_000_000}))
    assert preflight.quota_free_bytes() == 500_000_000_000


def test_require_headroom_aborts(monkeypatch):
    monkeypatch.setattr(preflight.os, "getxattr", _fake_getxattr(
        {"ceph.quota.max_bytes": 2_000_000_000_000,
         "ceph.dir.rbytes": 1_950_000_000_000}))
    with pytest.raises(SystemExit):
        preflight.require_headroom(100 * 2**30)


def test_require_headroom_passes(monkeypatch):
    monkeypatch.setattr(preflight.os, "getxattr", _fake_getxattr(
        {"ceph.quota.max_bytes": 2_000_000_000_000,
         "ceph.dir.rbytes": 1_000_000_000_000}))
    assert preflight.require_headroom(100 * 2**30) == 1_000_000_000_000
