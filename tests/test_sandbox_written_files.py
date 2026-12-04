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
