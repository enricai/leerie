"""The shim's list of the files a held-out run wrote (`--written-fd`,
DESIGN §6 *A held-out evaluation runs alone*, §8 *Delivery detection*).

`_written_files` compares the overlay's upper layer with the view beneath
it. Neither needs an overlay to be tested: an upper directory and a lower
directory stand in for them, so this runs on a host that cannot build a
sandbox (the sandbox itself: `tests/test_landlock_isolation.py`'s
`test_the_files_the_run_wrote_come_out`)."""
from __future__ import annotations

import importlib.util
import os
import struct
from pathlib import Path

SHIM = Path(__file__).resolve().parent.parent / "scripts" / "landlock_exec.py"


def _shim_module():
    spec = importlib.util.spec_from_file_location("_ll_written", SHIM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LL = _shim_module()
OLD = 1_577_836_800


def _layers(tmp_path: Path) -> tuple[Path, Path]:
    lower, upper = tmp_path / "lower", tmp_path / "upper"
    (lower / "src").mkdir(parents=True)
    (upper / "src").mkdir(parents=True)
    for rel in ("src/a.ts", "src/meta.ts", "src/link.ts"):
        (lower / rel).write_text(rel)
        os.utime(lower / rel, (OLD, OLD))
    return lower, upper


def test_new_and_rewritten_files_only(tmp_path):
    lower, upper = _layers(tmp_path)
    # Rewritten: another modification time than beneath.
    (upper / "src" / "a.ts").write_text("changed")
    # A copy-up alone (chmod, touch -a): the lower's time kept.
    (upper / "src" / "meta.ts").write_text("src/meta.ts")
    os.utime(upper / "src" / "meta.ts", (5, OLD))
    # New, in a new directory.
    (upper / "gen").mkdir()
    (upper / "gen" / "schema.ts").write_text("new")
    # A link is never a written file, even over a regular one.
    os.symlink("a.ts", upper / "src" / "link.ts")
    # A placed held-out file is leerie's, not the run's.
    (upper / "probe").mkdir()
    (upper / "probe" / "p.py").write_text("probe")
    fd = os.open(lower, os.O_PATH | os.O_DIRECTORY)
    try:
        got = LL._written_files(str(upper), fd, {"probe/p.py"})
    finally:
        os.close(fd)
    assert got == ["gen/schema.ts", "src/a.ts"]


def test_a_regular_file_over_a_lower_link_is_written(tmp_path):
    """Beneath, a link: the regular file above it is the run's."""
    lower, upper = _layers(tmp_path)
    os.symlink("a.ts", lower / "src" / "l2.ts")
    (upper / "src" / "l2.ts").write_text("x")
    os.utime(upper / "src" / "l2.ts", (OLD, OLD))
    fd = os.open(lower, os.O_PATH | os.O_DIRECTORY)
    try:
        assert LL._written_files(str(upper), fd, set()) == ["src/l2.ts"]
    finally:
        os.close(fd)


def test_the_listing_is_bounded(tmp_path, monkeypatch):
    lower, upper = _layers(tmp_path)
    for i in range(5):
        (upper / f"f{i}.ts").write_text("x")
    monkeypatch.setattr(LL, "WRITTEN_MAX", 3)
    fd = os.open(lower, os.O_PATH | os.O_DIRECTORY)
    try:
        assert LL._written_files(str(upper), fd, set()) == [
            "f0.ts", "f1.ts", "f2.ts"]
    finally:
        os.close(fd)


def test_written_fd_needs_a_sandbox():
    assert LL._parse(["--written-fd", "5", "--", "true"]) == (
        "landlock_exec.py: --view, --place, --replace, --remove, --report, "
        "--taken-fd and --written-fd need --sandbox")
    assert LL._parse(["--sandbox", "--view", "/v", "--written-fd", "x",
                      "--", "true"]) == "landlock_exec.py: bad --written-fd 'x'"
    o = LL._parse(["--sandbox", "--view", "/v", "--written-fd", "7", "--",
                   "true"])
    assert o["written_fd"] == 7


# --- what the run made and removed (#847) -----------------------------------
# The upper layer at the end lacks a file the code under test generated and
# the test's own teardown removed; the shim records the names the run made
# while it ran (`_UpperWatch`). Its pieces are tested here on records built
# the way the kernel writes them; the watch itself, on a real overlay:
# `tests/test_landlock_isolation.py`'s
# `test_a_file_the_run_made_and_removed_is_written`.

def test_a_file_made_and_removed_is_written_unless_the_tree_has_it(tmp_path):
    lower, upper = _layers(tmp_path)
    (upper / "gen").mkdir()
    (upper / "gen" / "schema.ts").write_text("new")
    created = [
        "out-41/nested/gen.ts",   # made, then removed by the teardown
        "src/a.ts",               # a tree file the run removed: no write
        "probe/p.py",             # placed by leerie
        "gen/schema.ts",          # still there: the walk judges it
        "out-41/nested/gen.ts",   # recorded twice, listed once
    ]
    fd = os.open(lower, os.O_PATH | os.O_DIRECTORY)
    try:
        got = LL._written_files(str(upper), fd, {"probe/p.py"}, created)
    finally:
        os.close(fd)
    assert got == ["gen/schema.ts", "out-41/nested/gen.ts"]


def test_made_and_removed_files_stay_within_the_bound(tmp_path, monkeypatch):
    lower, upper = _layers(tmp_path)
    (upper / "f0.ts").write_text("x")
    monkeypatch.setattr(LL, "WRITTEN_MAX", 2)
    fd = os.open(lower, os.O_PATH | os.O_DIRECTORY)
    try:
        got = LL._written_files(str(upper), fd, set(),
                                ["g1.ts", "g2.ts", "g3.ts"])
    finally:
        os.close(fd)
    assert got == ["f0.ts", "g1.ts"]


def _handle(n: int) -> bytes:
    return n.to_bytes(8, "little")


def _key(n: int) -> bytes:
    return LL._handle_key(1, _handle(n))


def _info(kind: int, handle: bytes, name: str | None) -> bytes:
    body = (b"\0" * 8 + struct.pack("=Ii", len(handle), 1) + handle
            + (os.fsencode(name) + b"\0" if name is not None else b""))
    body += b"\0" * (-(4 + len(body)) % 4)
    return struct.pack("=BBH", kind, 0, 4 + len(body)) + body


def _event(mask: int, parent: int, name: str, own: int) -> bytes:
    infos = (_info(LL._FAN_INFO_DFID_NAME, _handle(parent), name)
             + _info(LL._FAN_INFO_FID, _handle(own), None))
    meta = LL._EVENT_META.size
    return LL._EVENT_META.pack(meta + len(infos), 3, 0, meta, mask, -1,
                               1) + infos


def test_the_kernels_records_rebuild_the_paths():
    """A directory made in the upper layer's root, one in it, a file in
    that, renamed; a file in the overlay's work directory (no path to the
    root); a file made in a directory that was there before the watch."""
    root, pre = _key(1), _key(9)
    buf = (_event(LL._FAN_CREATE | LL._FAN_ONDIR, 1, "out-7", 2)
           + _event(LL._FAN_CREATE | LL._FAN_ONDIR, 2, "nested", 3)
           + _event(LL._FAN_CREATE, 3, "tmp.ts", 4)
           + _event(LL._FAN_MOVED_TO, 3, "gen.ts", 4)
           + _event(LL._FAN_CREATE, 50, "#1f", 5)
           + _event(LL._FAN_CREATE, 9, "side.ts", 6))
    events = LL._fan_events(buf)
    assert events == [
        (LL._FAN_CREATE | LL._FAN_ONDIR, _key(1), _key(2), "out-7"),
        (LL._FAN_CREATE | LL._FAN_ONDIR, _key(2), _key(3), "nested"),
        (LL._FAN_CREATE, _key(3), _key(4), "tmp.ts"),
        (LL._FAN_MOVED_TO, _key(3), _key(4), "gen.ts"),
        (LL._FAN_CREATE, _key(50), _key(5), "#1f"),
        (LL._FAN_CREATE, _key(9), _key(6), "side.ts")]
    dirs = {pre: (root, "probe")}
    names = []
    for mask, d, o, n in events:
        if mask & LL._FAN_ONDIR:
            dirs[o] = (d, n)
        else:
            names.append((d, n))
    assert sorted(LL._created_paths(root, dirs, names)) == [
        "out-7/nested/gen.ts", "out-7/nested/tmp.ts", "probe/side.ts"]


def test_the_watch_drains_its_records_into_paths():
    """`_UpperWatch.drain` over a descriptor holding the kernel's records:
    directories go to the chain, files to the names, an overflow record
    is passed over, and `finish` returns the paths."""
    r, w = os.pipe()
    os.set_blocking(r, False)
    os.write(w, _event(LL._FAN_CREATE | LL._FAN_ONDIR, 1, "out-3", 2)
             + _event(LL._FAN_CREATE, 2, "gen.ts", 3)
             + LL._EVENT_META.pack(LL._EVENT_META.size, 3, 0,
                                   LL._EVENT_META.size, LL._FAN_Q_OVERFLOW,
                                   -1, 0))
    os.close(w)
    watch = LL._UpperWatch(r, _key(1), {})
    assert watch.finish() == ["out-3/gen.ts"]
