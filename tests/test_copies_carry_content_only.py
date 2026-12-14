"""A copy leerie makes is of content, and a build that fails removes its
scratch (DESIGN §6 *A copy leerie makes is of content*, *A build that fails
removes its scratch*; #1212).

Measured (#1212, leerie 0.113.312, a macOS host through colima's virtiofs):
building the run's CLI-config template with `shutil.copytree`, which runs
`shutil.copystat` on every directory, raised `[Errno 1] Operation not
permitted` setting the times of one directory of the operator's synced
skills. The whole template was abandoned over one directory's timestamps,
its scratch (with a copy of the credentials) stayed in the run directory,
and five delivery re-drive groups across two runs started no worker, each
logged only as having "attempted none of the targets it was handed".

Real `_claude_config_template` against a fixture HOME; the filesystem's
refusal is injected at the attribute calls themselves. The re-drive case
drives the real `_run_delivery_redrive` on the World of
tests/test_solution_defect_driven_once.py with only the implementer
stubbed. Synthetic placeholders only."""
from __future__ import annotations

import ast
import errno
import os
import shutil
import stat
from pathlib import Path

import pytest

from tests.test_solution_defect_driven_once import _world

LEERIE_PY = Path(__file__).resolve().parents[1] / "orchestrator" / "leerie.py"


def _refuse(*_a, **_k):
    raise PermissionError(errno.EPERM, "Operation not permitted")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    c = h / ".claude"
    (c / "skills" / "synced" / "x" / "docx" / "scripts").mkdir(parents=True)
    (c / "skills" / "synced" / "x" / "docx" / "SKILL.md").write_text("skill")
    (c / "hooks").mkdir()
    (c / "hooks" / "pre.sh").write_text("#!/bin/sh\n")
    os.chmod(c / "hooks" / "pre.sh", 0o755)
    (c / ".credentials.json").write_text('{"k": 1}')
    os.chmod(c / ".credentials.json", 0o600)
    (c / "settings.json").write_text("{}")
    os.symlink("skills", c / "agents")
    (c / "projects" / "p").mkdir(parents=True)        # a session store
    (h / ".claude.json").write_text('{"a": 1}')
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return h


def _scratch_left(run_dir: Path) -> list[str]:
    return sorted(p.name for p in run_dir.glob(".claude-config.tmp-*"))


def test_the_template_is_built_when_the_filesystem_refuses_metadata(
        leerie, home, tmp_path, monkeypatch):
    """The issue's shape: every attribute call is refused. On main the
    template raised `shutil.Error` and left its scratch."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setattr(shutil, "copystat", _refuse)
    monkeypatch.setattr(os, "utime", _refuse)
    monkeypatch.setattr(os, "setxattr", _refuse, raising=False)
    t = leerie._claude_config_template(run_dir)
    assert t == run_dir / "claude-config"
    assert (t / "skills" / "synced" / "x" / "docx" / "SKILL.md"
            ).read_text() == "skill"
    assert (t / "skills" / "synced" / "x" / "docx" / "scripts").is_dir()
    assert (t / ".credentials.json").read_text() == '{"k": 1}'
    assert (t / ".claude.json").read_text() == '{"a": 1}'
    # Modes are content: the hook stays executable, the credentials stay
    # the owner's (write bits cleared by the template's read-only rule).
    assert stat.S_IMODE(os.lstat(t / "hooks" / "pre.sh").st_mode) == 0o555
    assert stat.S_IMODE(os.lstat(t / ".credentials.json").st_mode) == 0o400
    assert os.readlink(t / "agents") == "skills"
    assert not (t / "projects").exists()
    assert _scratch_left(run_dir) == []
    leerie._rmtree_owned(t)   # the template is read-only


def test_a_build_that_fails_removes_its_scratch(leerie, home, tmp_path,
                                                monkeypatch):
    """A copy that fails mid-build (here a file's bytes) raises, and its
    scratch, holding the credentials it copied, is gone at once — not at
    the process's exit."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    real = shutil.copyfile

    def fail_on_skill(src, dst, *a, **k):
        if os.path.basename(src) == "SKILL.md":
            raise OSError(errno.EIO, "Input/output error")
        return real(src, dst, *a, **k)
    monkeypatch.setattr(shutil, "copyfile", fail_on_skill)
    with pytest.raises(OSError, match="Input/output error"):
        leerie._claude_config_template(run_dir)
    assert sorted(p.name for p in run_dir.iterdir()) == []


def test_scratch_beside_removes_only_on_failure(leerie, tmp_path):
    dest = tmp_path / "d"
    with pytest.raises(RuntimeError):
        with leerie._scratch_beside(dest) as tmp:
            (tmp / "a").mkdir(parents=True)
            raise RuntimeError("build failed")
    assert list(tmp_path.iterdir()) == []
    with leerie._scratch_beside(dest) as tmp:
        tmp.write_text("x")
        os.replace(tmp, dest)
    assert [p.name for p in tmp_path.iterdir()] == ["d"]


def test_no_copy_in_leerie_carries_a_sources_metadata():
    """`shutil.copy2`, `shutil.copytree` (which runs `copystat` on every
    directory whatever its `copy_function`) and `shutil.copystat` carry the
    times, flags and extended attributes nothing leerie runs reads."""
    hits = [
        (n.lineno, n.func.attr) for n in ast.walk(ast.parse(
            LEERIE_PY.read_text()))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name) and n.func.value.id == "shutil"
        and n.func.attr in ("copy2", "copytree", "copystat")]
    assert hits == []


def test_a_group_whose_worker_failed_says_so(leerie, tmp_path, monkeypatch):
    """The issue's re-drive shape: the implementer never runs (the
    configuration it needs could not be made). The group hands its round
    back, and the log names the failure, never "attempted none of the
    targets", which reads as the worker's choice."""
    w = _world(leerie, tmp_path, monkeypatch, where="src/elsewhere.ts:3",
               file="src/elsewhere.ts")
    inner = leerie.claude_p

    async def cp(**kw):
        if kw.get("schema_key") == "implementer":
            raise shutil.Error([("docx", "docx", "[Errno 1] Operation "
                                 "not permitted: 'docx'")])
        return await inner(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    lines: list[str] = []
    real_log = leerie.log
    monkeypatch.setattr(leerie, "log",
                        lambda m, *a, **k: (lines.append(str(m)),
                                            real_log(m, *a, **k))[1])
    w.edits = [None, None]
    w.run()
    g0 = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert "Operation not permitted" in g0["implementer"]["error"]
    assert g0["attempted_nothing"] is True
    refunds = [m for m in lines if "(delivery re-drive r1g0)" in m
               and "charge" in m]
    assert refunds, lines
    assert all("failed to run its worker: Error: " in m
               and "Operation not permitted" in m for m in refunds), refunds
    assert not any("attempted none of the targets" in m for m in refunds)
