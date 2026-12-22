"""A descriptor leerie keeps for the process's life is owned by what records
it (DESIGN §6 *A descriptor the process keeps is owned by what records it*,
#1450).

The build fence's 64 slot-file descriptors per directory (`_BUILD_SLOT_FDS`)
and the run's CPU-ledger record (`_CPU_RUN_RECORD`) were kept as bare
numbers, whose only record was the table. Forgetting the entry -- the
per-test reset putting leerie's tables back to their import state -- left
every one open with nothing that could close it, and a pytest worker ran out
of descriptors (`EMFILE`) after about fifteen tests. Each case drives the
real code, forgets the entry the way the reset does, and reads the process's
open descriptors off `/proc/self/fd`."""
from __future__ import annotations

import copy
import fcntl
import os
from pathlib import Path

import pytest


def _open_under(d: Path) -> list[str]:
    """The paths under `d` this process has open, one per descriptor."""
    root = str(d.resolve()) + os.sep
    got = []
    for name in os.listdir("/proc/self/fd"):
        try:
            target = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            continue
        if target.startswith(root):
            got.append(target)
    return sorted(got)


def test_a_forgotten_fence_leaves_no_slot_file_open(leerie, tmp_path):
    d = tmp_path / "build-slots"
    d.mkdir()
    assert leerie._take_legacy_fence(d) is True
    held = _open_under(d)
    assert held == sorted(str(d.resolve() / f"slot-{i}")
                          for i in range(leerie._LEGACY_SLOT_FENCE))
    leerie._drop_legacy_fence(d)
    assert len(_open_under(d)) == leerie._LEGACY_SLOT_FENCE   # kept (#504)

    leerie._BUILD_SLOT_FDS.clear()

    assert _open_under(d) == []


def test_a_later_directory_still_closes_the_earlier_ones(leerie, tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    assert leerie._take_legacy_fence(first) is True
    leerie._drop_legacy_fence(first)
    assert leerie._take_legacy_fence(second) is True

    assert _open_under(first) == []
    assert len(_open_under(second)) == leerie._LEGACY_SLOT_FENCE
    leerie._drop_legacy_fence(second)


def _inode(path: Path) -> tuple[int, int]:
    st = os.stat(path)
    return st.st_dev, st.st_ino


def _kept_inode(kept: object) -> tuple[int, int]:
    st = os.fstat(kept.fileno() if hasattr(kept, "fileno") else kept)
    return st.st_dev, st.st_ino


def test_a_forgotten_run_record_is_closed_and_unlocked(leerie, tmp_path,
                                                       monkeypatch):
    d = tmp_path / "cpu-ledger"
    monkeypatch.setattr(leerie, "_CPU_LEDGER_DIR", d)
    leerie._cpu_register_run()
    record = d / leerie._CPU_RUN_RECORD[1]
    assert _kept_inode(leerie._CPU_RUN_RECORD[2]) == _inode(record)
    # Opened under a temp name and linked in, so it shows under that name.
    assert len(_open_under(d)) == 1

    leerie._CPU_RUN_RECORD = None

    assert _open_under(d) == []
    other = os.open(record, os.O_RDONLY)
    try:
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)  # nobody holds it
    finally:
        os.close(other)


def test_a_replaced_run_record_closes_the_old_one(leerie, tmp_path,
                                                  monkeypatch):
    d = tmp_path / "cpu-ledger"
    monkeypatch.setattr(leerie, "_CPU_LEDGER_DIR", d)
    leerie._cpu_register_run()
    first = d / leerie._CPU_RUN_RECORD[1]
    leerie._cpu_register_run()
    second = d / leerie._CPU_RUN_RECORD[1]

    assert first != second and not first.exists()
    assert len(_open_under(d)) == 1
    assert _kept_inode(leerie._CPU_RUN_RECORD[2]) == _inode(second)


def test_closing_twice_never_closes_a_reused_number(leerie, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("a")
    b.write_text("b")
    kept = leerie._KeptFd(os.open(a, os.O_RDONLY))
    kept.close()
    reused = os.open(b, os.O_RDONLY)      # the lowest free number: kept's
    try:
        kept.close()
        del kept
        assert os.read(reused, 1) == b"b"
    finally:
        os.close(reused)


def test_a_kept_descriptor_is_never_copied(leerie, tmp_path):
    f = tmp_path / "f"
    f.write_text("f")
    kept = leerie._KeptFd(os.open(f, os.O_RDONLY))
    with pytest.raises(TypeError):
        copy.copy(kept)
    with pytest.raises(TypeError):
        copy.deepcopy({"table": [kept]})      # a table holding it, too
    assert _open_under(tmp_path) == [str(f.resolve())]
    del kept
    assert _open_under(tmp_path) == []
