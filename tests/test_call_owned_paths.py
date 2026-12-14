"""A path a call makes is the call's own (DESIGN §6 *A path a call makes is
the call's own*; #1186).

The orchestrator is process 1 in its container and runs blocking work on
threads, so a scratch named by the process alone (`.claude-config.tmp-1`)
was every concurrent builder's: after a resume the workers that start
together each rebuilt the template into it, and a judge died twice with
`[Errno 17] File exists`. Real `_claude_config_template` / `_worker_dirs`
driven from several threads at once against a fixture configuration."""
from __future__ import annotations

import ast
import threading

import pytest

from tests.conftest import REPO_ROOT

THREADS = 8
TRIALS = 5


@pytest.fixture()
def src(tmp_path, monkeypatch):
    """A configuration big enough that a copy takes long enough to overlap."""
    c = tmp_path / "claude"
    (c / "skills" / "s").mkdir(parents=True)
    for i in range(200):
        (c / "skills" / "s" / f"f{i}.md").write_text("x" * 1000)
    (c / "settings.json").write_text('{"model": "fixture"}')
    (c / ".credentials.json").write_text('{"k": 1}')
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(c))
    return c


@pytest.fixture()
def runs(tmp_path, leerie):
    r = tmp_path / "runs"
    r.mkdir()
    yield r
    leerie._rmtree_owned(r)   # the template is read-only


def _storm(fn) -> tuple[list, list[str]]:
    """`fn()` from THREADS threads released together: (results, errors)."""
    gate = threading.Barrier(THREADS)
    got, errs, lock = [], [], threading.Lock()

    def one():
        gate.wait()
        try:
            r = fn()
            with lock:
                got.append(r)
        except BaseException as e:   # noqa: BLE001 - the test's finding
            with lock:
                errs.append(repr(e))

    ts = [threading.Thread(target=one) for _ in range(THREADS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    return got, errs


def test_threads_building_the_template_at_once_all_get_it(leerie, src, runs):
    for trial in range(TRIALS):
        run_dir = runs / f"run{trial}"
        run_dir.mkdir()
        got, errs = _storm(lambda: leerie._claude_config_template(run_dir))
        assert errs == []
        t = run_dir / leerie.CLAUDE_CONFIG_TEMPLATE
        assert got == [t] * THREADS
        assert (t / leerie._CLAUDE_CONFIG_TEMPLATE_MARK).is_file()
        assert (t / "settings.json").read_text() == '{"model": "fixture"}'
        assert len(list((t / "skills" / "s").iterdir())) == 200
        # Every later builder removed its own copy; only the template is left.
        assert sorted(p.name for p in run_dir.iterdir()) == [
            leerie.CLAUDE_CONFIG_TEMPLATE]


def test_workers_starting_together_on_a_resume_all_get_a_configuration(
        leerie, src, runs):
    """The issue's shape: no template yet (a resume removed it), and every
    worker that starts at once builds it on its way to its own
    configuration."""
    for trial in range(TRIALS):
        run_dir = runs / f"run{trial}"
        run_dir.mkdir()
        ids = iter(range(THREADS))
        lock = threading.Lock()

        def one():
            with lock:
                sid = f"judge-s{next(ids)}"
            return leerie._worker_dirs(run_dir, sid, None,
                                       private_tmp=False)[0]

        got, errs = _storm(one)
        assert errs == []
        assert sorted(got) == [run_dir / leerie.WORKERS_DIR / f"judge-s{k}"
                               / "config" for k in range(THREADS)]
        for config in got:
            assert (config / "settings.json").read_text() == (
                '{"model": "fixture"}')
            assert (config / "skills").resolve() == (
                run_dir / leerie.CLAUDE_CONFIG_TEMPLATE / "skills")
        assert sorted(p.name for p in run_dir.iterdir()) == sorted(
            [leerie.CLAUDE_CONFIG_TEMPLATE, leerie.WORKERS_DIR])


def test_publish_keeps_what_another_call_published(leerie, tmp_path):
    dest, scratch = tmp_path / "d", tmp_path / ".d.tmp-x"
    dest.mkdir()
    (dest / "a").write_text("first")
    scratch.mkdir()
    (scratch / "a").write_text("second")
    leerie._publish_dir(scratch, dest)
    assert (dest / "a").read_text() == "first"
    assert not scratch.exists()


def test_scratch_names_never_repeat_in_one_process(leerie, tmp_path):
    dest = tmp_path / "claude-config"
    names = set()
    for _ in range(100):
        with leerie._scratch_beside(dest) as tmp:
            names.add(tmp.name)
    assert len(names) == 100
    assert all(n.startswith(".claude-config.tmp-") for n in names)


def test_a_stopped_builders_template_scratch_goes_with_the_template(
        leerie, src, runs):
    run_dir = runs / "run"
    run_dir.mkdir()
    leerie._claude_config_template(run_dir)
    left = run_dir / ".claude-config.tmp-1-7"
    (left / "x").mkdir(parents=True)
    (left / ".credentials.json").write_text('{"k": 1}')
    assert leerie._remove_worker_dirs(run_dir) is True
    assert list(run_dir.iterdir()) == []


def test_no_name_interpolates_the_process_id_but_call_name():
    """A name of the process alone is every concurrent call's name: the one
    place a name takes `os.getpid()` is `_call_name`, which adds the call's
    own number."""
    tree = ast.parse((REPO_ROOT / "orchestrator" / "leerie.py").read_text())
    owner: dict[int, str] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for n in ast.walk(fn):
                owner.setdefault(id(n), fn.name)
    offenders = [
        f"{owner.get(id(n), '<module>')}:{n.lineno}"
        for n in ast.walk(tree)
        if isinstance(n, ast.JoinedStr)
        and any(isinstance(c, ast.Call)
                and ast.unparse(c.func) == "os.getpid"
                for c in ast.walk(n))
        and owner.get(id(n)) != "_call_name"]
    assert offenders == []
