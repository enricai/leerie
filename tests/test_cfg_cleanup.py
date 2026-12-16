"""Tests for the per-run staging-dir (`~/.cache/leerie/cfg-*`) cleanup.

Each `./leerie` run stages a copy of `~/.claude` (creds + small config) into a
fresh `mktemp -d …/cfg-<launcher pid>-XXXXXX` and removes it on exit via an EXIT trap. A
SIGKILL (OOM, `nerdctl kill`) or hard crash bypasses the trap and leaks the
dir; historically 500+ leaked, tens of GB. Two defenses, both pinned here:

1. A startup sweep removes every `cfg-*` entry whose launch is over: one
   named for a launcher PID that no longer runs at once, any other once
   untouched for a day (DESIGN §6 *A staged copy of the credentials lives
   only as long as its launch*).
2. The launch's end (`_launch_done`), which removes `$STAGE`, is set before
   the `mktemp`, so the ~250 lines of stage assembly below it (which include
   an `exit 1` on bad config) can't leak the dir.

The tests run the launcher's own text; that the end removes the stage after
its helpers have ended is `tests/test_launch_helpers_end_first.py`.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

from tests.launcher_argv_extract import launch_helpers_span, launch_stage_span
from tests.model_time import HANG_SEC

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"


def _sweep_function() -> str:
    """The launcher's real `_sweep_stale_stages`, so the tests run it, not a
    copy."""
    src = LAUNCHER.read_text()
    m = re.search(r"^_sweep_stale_stages\(\) \{\n.*?^\}\n", src,
                  re.DOTALL | re.MULTILINE)
    assert m, "could not locate _sweep_stale_stages in the launcher"
    return m.group(0)


def _sweep(home: Path) -> None:
    """Run the sweep in the foreground with HOME at `home`."""
    subprocess.run(["/bin/bash", "-c", _sweep_function() + "_sweep_stale_stages"],
                   env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                   check=True, timeout=HANG_SEC)


def _age(p: Path, hours: float) -> None:
    t = time.time() - hours * 3600
    os.utime(p, (t, t), follow_symlinks=False)


def _dead_pid() -> int:
    """A PID that ran and is gone (reaped)."""
    pr = subprocess.Popen(["/bin/true"])
    pr.wait()
    return pr.pid


def test_startup_sweep_removes_old_but_keeps_fresh(tmp_path):
    """A stage with no launcher PID in its name (a launcher from before the
    rule) goes once untouched for a day; fresh ones and non-cfg dirs stay."""
    cache = tmp_path / ".cache" / "leerie"
    cache.mkdir(parents=True)
    old = cache / "cfg-OLD001"
    fresh = cache / "cfg-NEW001"
    other = cache / "pnpm-store"  # a non-cfg cache dir must survive
    for d in (old, fresh, other):
        d.mkdir()
        (d / "marker").write_text("x")
    _age(old, 48)
    _age(other, 48)
    _sweep(tmp_path)
    assert not old.exists(), "old cfg-* dir should be swept"
    assert fresh.exists(), "fresh cfg-* dir must be preserved"
    assert other.exists(), "non-cfg cache dirs must be preserved"


def test_one_day_means_one_day(tmp_path):
    """Documented as a day: 30 h untouched goes (the old `-mtime +1` kept
    it to 48 h), 23 h stays."""
    cache = tmp_path / ".cache" / "leerie"
    cache.mkdir(parents=True)
    d30, d23 = cache / "cfg-Abc30h", cache / "cfg-Abc23h"
    for d, h in ((d30, 30), (d23, 23)):
        d.mkdir()
        _age(d, h)
    _sweep(tmp_path)
    assert not d30.exists() and d23.exists()


def test_every_entry_type_is_swept(tmp_path):
    """A 0-byte regular `cfg-*` file (one sat on the live host since
    2026-08-03) and a `cfg-*` link go too; a link goes as a link."""
    cache = tmp_path / ".cache" / "leerie"
    cache.mkdir(parents=True)
    f = cache / "cfg-KkTZzc"
    f.write_bytes(b"")
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("x")
    link = cache / "cfg-Link01"
    link.symlink_to(target)
    _age(f, 48)
    _age(link, 48)
    _sweep(tmp_path)
    assert not os.path.lexists(f) and not os.path.lexists(link)
    assert (target / "keep").exists(), "the sweep followed a link"


def test_a_stage_whose_launcher_is_gone_goes_at_once(tmp_path):
    """Named for its launcher: a dead launcher's stage goes however fresh;
    a live launcher's stays; a live PID's stage untouched for a day (a
    reused PID — a live launch's keepalive touches it hourly) goes."""
    cache = tmp_path / ".cache" / "leerie"
    cache.mkdir(parents=True)
    dead = cache / f"cfg-{_dead_pid()}-AbCdEf"
    live = cache / f"cfg-{os.getpid()}-AbCdEf"
    reused = cache / f"cfg-{os.getpid()}-ZyXwVu"
    for d in (dead, live, reused):
        (d / ".claude").mkdir(parents=True)
    _age(reused, 30)
    _sweep(tmp_path)
    assert not dead.exists(), "a dead launcher's stage must go at once"
    assert live.exists(), "a live launcher's stage must stay"
    assert not reused.exists()


def _run_stage(tmp_path: Path, body: str, **env: str
               ) -> subprocess.CompletedProcess:
    """The launcher's own text from the sweep to the keepalive, then `body`.
    The end's last step leaves `~/ended`."""
    (tmp_path / ".cache/leerie").mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        ["/bin/bash", "-c", "set -euo pipefail\n_repo_build_done() { :; }\n"
         "_code_snapshot_done() { :; }\nleerie_unlock() { : > \"$HOME/ended\"; }\n"
         + launch_helpers_span() + launch_stage_span() + body],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", **env},
        capture_output=True, text=True, timeout=60)


def test_every_launch_sweeps_beside_itself(tmp_path):
    """The launcher's own text starts the sweep: a dead launch's stage goes
    while this launch goes on."""
    cache = tmp_path / ".cache" / "leerie"
    dead = cache / f"cfg-{_dead_pid()}-AbCdEf"
    dead.mkdir(parents=True)
    r = _run_stage(tmp_path, f'while [ -e "{dead}" ]; do sleep 0.01; done\n'
                             '[ -d "$STAGE" ] && echo LIVE\n')
    assert (r.returncode, r.stdout) == (0, "LIVE\n"), r.stderr
    assert list(cache.iterdir()) == []


def test_an_exit_right_after_the_stage_is_made_removes_it(tmp_path):
    """The stage assembly after `mktemp` holds an `exit 1`; the launch's end
    is set before the directory exists, so no exit leaks it, with a code of
    the launch's own, and a TERM the same."""
    for body, rc in (("exit 1\n", 1), ("kill -TERM $$\nsleep 5\n", -15)):
        r = _run_stage(tmp_path, 'mkdir -p "$STAGE/cli"; echo "$STAGE"\n'
                                 + body)
        assert r.returncode == rc, r.stderr
        assert Path(r.stdout.strip()).name.startswith("cfg-")
        assert list((tmp_path / ".cache/leerie").iterdir()) == []


def test_the_end_is_set_before_the_stage_is_made(tmp_path):
    """A TERM while `mktemp` makes the stage: the launch's end is already
    set, so it runs, and a `STAGE` the operator exported is not taken for
    the launch's own. The signal comes from a stand-in `mktemp`, so it lands
    there every time. Falsified: the trap set after `mktemp` (no end runs);
    `STAGE=""` dropped (the exported directory is removed)."""
    bindir, exported = tmp_path / "bin", tmp_path / "exported"
    bindir.mkdir()
    exported.mkdir()
    (bindir / "mktemp").write_text(
        '#!/bin/bash\np="${2##*/cfg-}"\nkill -TERM "${p%%-*}"\n'
        'exec /usr/bin/mktemp "$@"\n')
    (bindir / "mktemp").chmod(0o755)
    r = _run_stage(tmp_path, "echo WENT-ON\n", STAGE=str(exported),
                   PATH=f"{bindir}:/usr/bin:/bin")
    assert (r.returncode, r.stdout) == (-15, ""), r.stderr
    assert (tmp_path / "ended").exists()
    assert exported.is_dir()


def test_keepalive_touch_protects_a_live_dir_from_the_sweep(tmp_path):
    """The keepalive `touch`es `$STAGE` so a live long-running dir never looks
    stale to the `-mmin +1440` sweep, even when its nested files are old. Pin the
    behavior the keepalive relies on (top-level touch resets -mtime) so a future
    refactor can't silently reintroduce the frozen-mtime deletion of live dirs."""
    import os
    cache = tmp_path / ".cache" / "leerie"
    cache.mkdir(parents=True)
    live = cache / "cfg-LIVE"
    dead = cache / "cfg-DEAD"
    old = time.time() - 3 * 86400
    for d in (live, dead):
        (d / ".claude").mkdir(parents=True)
        (d / ".claude" / "f").write_text("x")
        os.utime(d / ".claude" / "f", (old, old))
        os.utime(d, (old, old))  # both dirs start stale
    (live).touch()  # keepalive freshens the live dir only

    _sweep(tmp_path)
    assert live.exists(), "keepalive-touched (live) dir must survive the sweep"
    assert not dead.exists(), "stale (untouched) dir must be swept"
