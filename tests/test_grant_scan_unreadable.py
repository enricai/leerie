"""A grant scan that cannot read raises and names the path (ENOENT stays
distinct), and a nested shim gets the outer grants through the carrier with
no per-string limit, with the state root inside a directory of 2000+
siblings."""
from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import pytest

MAX_ARG_STRLEN = 131072


def _deny(monkeypatch, target: str, code=errno.EACCES):
    real = os.scandir

    def scandir(p="."):
        if str(p) == target:
            raise OSError(code, os.strerror(code), target)
        return real(p)
    monkeypatch.setattr(os, "scandir", scandir)


def test_unreadable_listing_raises_naming_the_path(leerie, tmp_path,
                                                   monkeypatch):
    root = tmp_path / "a" / "state"
    root.mkdir(parents=True)
    _deny(monkeypatch, str(tmp_path))
    with pytest.raises(OSError) as ei:
        leerie._beside(tmp_path, root)
    assert str(tmp_path) in str(ei.value)
    assert ei.value.errno == errno.EACCES


def test_enoent_listing_is_not_an_unreadable_one(leerie, tmp_path,
                                                 monkeypatch):
    root = tmp_path / "a" / "state"
    _deny(monkeypatch, str(tmp_path), errno.ENOENT)
    assert leerie._beside(tmp_path, root) == []


def test_reads_outside_unreadable_root_raises(leerie, tmp_path, monkeypatch):
    _deny(monkeypatch, "/")
    with pytest.raises(OSError) as ei:
        leerie._reads_outside(tmp_path / "s", tmp=False)
    assert "/" in str(ei.value) and "cannot list" in str(ei.value)


def test_around_unreadable_names_the_path(leerie, tmp_path, monkeypatch):
    root = tmp_path / "x" / "state"
    root.mkdir(parents=True)
    _deny(monkeypatch, str(tmp_path))
    with pytest.raises(OSError) as ei:
        leerie._around([str(tmp_path)], root)
    assert str(tmp_path) in str(ei.value)
    with pytest.raises(OSError):
        leerie._apart([str(tmp_path)], root)


def test_pivot_to_owned_root_unreadable_root_names_slash(leerie, monkeypatch):
    lk = leerie._landlock()
    monkeypatch.setattr(lk, "_mount", lambda *a, **k: 0)
    monkeypatch.setattr(lk, "_must", lambda *a, **k: None)

    def deny(p):
        raise OSError(errno.EACCES, "denied", p)
    monkeypatch.setattr(os, "listdir", deny)
    with pytest.raises(lk.IsolationError) as ei:
        lk.pivot_to_owned_root([], [], sandbox=False)
    assert "/" in str(ei.value) and "list" in str(ei.value)


def test_listing_names_path_and_errno(leerie, monkeypatch):
    lk = leerie._landlock()

    def deny(p):
        raise OSError(errno.EACCES, "denied", p)
    monkeypatch.setattr(os, "listdir", deny)
    with pytest.raises(lk.IsolationError) as ei:
        lk._listing("/some/dir")
    assert "/some/dir" in str(ei.value)


def test_carrier_round_trips_huge_entries_and_many_grants(leerie):
    lk = leerie._landlock()
    big = "/" + "d" * (MAX_ARG_STRLEN + 500)
    rw = [f"/g/rw{i}" for i in range(3000)] + [big]
    ro = [f"/g/ro{i}" for i in range(3000)]
    before = dict(os.environ)
    fd = lk.publish_carrier(rw, ro)
    try:
        grown = {k: v for k, v in os.environ.items() if before.get(k) != v}
        assert set(grown) == {lk.GRANTS_FD_ENV}
        assert all(len(v) < 64 for v in grown.values())
        g = lk.read_carrier()
        assert g["rw"] == rw and g["ro"] == ro
        assert lk.read_carrier()["ro"] == ro  # repeat read is safe
        assert "/" not in g["rw"] + g["ro"]
    finally:
        os.close(fd)
        os.environ.pop(lk.GRANTS_FD_ENV, None)


def test_carrier_error_says_why(leerie, monkeypatch):
    lk = leerie._landlock()
    monkeypatch.setenv(lk.GRANTS_FD_ENV, "x")
    with pytest.raises(OSError, match="not carried"):
        lk.read_carrier()


def test_nested_outer_reads_with_2000_siblings_from_carrier(
        leerie, tmp_path, monkeypatch):
    parent = tmp_path / "parent"
    for i in range(2000):
        (parent / f"sib{i}").mkdir(parents=True)
    root = parent / "state"
    root.mkdir()
    grants = leerie._beside(parent, root)
    assert len(grants) == 2000
    lk = leerie._landlock()
    fd = lk.publish_carrier(grants, grants)
    try:
        monkeypatch.setattr(leerie, "_reads_outside",
                            lambda *a, **k: pytest.fail("scanned /"))
        got = leerie._outer_reads(root)
        assert got == grants and "/" not in got
        assert all(len(v) < 64 for k, v in os.environ.items()
                   if k == lk.GRANTS_FD_ENV)
    finally:
        os.close(fd)


def test_nested_outer_reads_report_why_unavailable(leerie, tmp_path,
                                                   monkeypatch):
    lk = leerie._landlock()
    monkeypatch.setenv(lk.GRANTS_FD_ENV, "999999")
    with pytest.raises(OSError, match="grant carrier"):
        leerie._outer_reads(tmp_path)


def test_confined_argv_carries_no_scaling_env(leerie):
    """The shim's argv is the caller's grants; the carrier adds nothing to
    env however many grants it holds."""
    lk = leerie._landlock()
    fd = lk.publish_carrier([f"/g/{i}" for i in range(3000)], [])
    try:
        assert len(os.environ[lk.GRANTS_FD_ENV]) < 16
    finally:
        os.close(fd)
        os.environ.pop(lk.GRANTS_FD_ENV, None)
