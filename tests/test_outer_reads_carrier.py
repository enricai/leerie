"""`_outer_reads` takes the outer grants from the grant carrier when the
process holds one, and never scans `/` there."""
from __future__ import annotations

import os

import pytest


def test_outer_reads_come_from_the_carrier(leerie, tmp_path, monkeypatch):
    lk = leerie._landlock()
    fd = lk.publish_carrier(["/a/rw"], ["/b/ro", "/a/rw"])
    try:
        monkeypatch.setattr(leerie, "_reads_outside",
                            lambda *a, **k: pytest.fail("scanned /"))
        assert leerie._outer_reads(tmp_path) == ["/b/ro", "/a/rw"]
    finally:
        os.close(fd)


def test_outer_reads_raise_on_a_bad_carrier(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv(leerie._landlock().GRANTS_FD_ENV, "not-a-number")
    with pytest.raises(OSError):
        leerie._outer_reads(tmp_path)
