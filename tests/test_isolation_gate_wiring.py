"""The rule for where a test of leerie's isolation runs (enricai/leerie#1199;
`tests/conftest.py`'s `needs_isolation`, `docs/TESTING.md` *Isolation's
refusing paths are executed*), executed on fake items so it can fail here:

- a `needs_isolation` test this host cannot run and no container can take
  is skipped naming why; one a container can take is routed there;
- the tests of one module this session selected run in ONE container, and
  each takes back its own verdict (pass, fail, skip with its reason; none,
  or a container that did not finish, is a failure);
- inside the container each report is written as one verdict line;
- no test module gates the isolation itself again (`isolation_error()`):
  that per-file gate (and its imports) is what let 64 tests in fourteen
  files skip on every restricted host.
"""
from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import tests.conftest as cf

TESTS = Path(__file__).resolve().parent


class _Item:
    """What the hooks read of a pytest item."""

    def __init__(self, nodeid: str, session, *marks: str) -> None:
        self.nodeid = nodeid
        self.session = session
        self.marks = set(marks)
        self.added: list = []

    def get_closest_marker(self, name: str):
        return object() if name in self.marks else None

    def add_marker(self, mark) -> None:
        self.added.append(mark)


@pytest.fixture
def host_cannot_isolate(monkeypatch):
    monkeypatch.setattr(cf, "ISOLATION_ERROR", "write setgroups: EACCES")
    monkeypatch.setattr(cf, "LANDLOCK_ABI", 8)
    monkeypatch.setattr(cf, "LANDLOCK_IMAGE", "leerie:test")


def _session(*specs):
    session = SimpleNamespace(items=[])
    session.items = [_Item(n, session, *m) for n, *m in specs]
    return session


def test_with_no_container_an_isolation_test_is_skipped_naming_why(
        host_cannot_isolate, monkeypatch):
    monkeypatch.setattr(cf, "CAN_RUN_IN_CONTAINER", False)
    s = _session(("tests/a.py::t_iso", "needs_isolation"), ("tests/a.py::t",))
    cf.pytest_collection_modifyitems(None, s.items)
    iso, plain = s.items
    (mark,) = iso.added
    assert mark.name == "skip"
    assert "write setgroups: EACCES" in mark.kwargs["reason"]
    assert "LEERIE_TEST_CONTAINER_IMAGE" in mark.kwargs["reason"]
    assert plain.added == [] and "setup" not in vars(plain)


def test_with_a_container_an_isolation_test_is_routed_there(
        host_cannot_isolate, monkeypatch):
    monkeypatch.setattr(cf, "CAN_RUN_IN_CONTAINER", True)
    s = _session(("tests/a.py::t_iso", "needs_isolation"), ("tests/a.py::t",))
    cf.pytest_collection_modifyitems(None, s.items)
    iso, plain = s.items
    assert iso.added == [] and callable(vars(iso).get("setup"))
    assert "setup" not in vars(plain)


def _container_said(monkeypatch, stdout: str = "", exc=None) -> list:
    calls: list = []

    def run(argv, **kw):
        calls.append(argv)
        if exc is not None:
            raise exc
        return subprocess.CompletedProcess(argv, 1, stdout, "")
    monkeypatch.setattr(cf.subprocess, "run", run)
    return calls


def _line(nodeid, when, outcome, text=""):
    return cf._VERDICT_PREFIX + json.dumps(
        {"nodeid": nodeid, "when": when, "outcome": outcome, "text": text})


def test_one_container_per_module_and_each_test_takes_its_own_verdict(
        host_cannot_isolate, monkeypatch):
    monkeypatch.setattr(cf, "CAN_RUN_IN_CONTAINER", True)
    s = _session(("tests/a.py::passes", "needs_isolation"),
                 ("tests/a.py::fails", "needs_isolation"),
                 ("tests/a.py::skips", "needs_isolation"),
                 ("tests/a.py::silent", "needs_isolation"),
                 ("tests/a.py::not_routed",),
                 ("tests/b.py::other_module", "needs_isolation"))
    calls = _container_said(monkeypatch, "\n".join([
        "noise",
        _line("tests/a.py::passes", "call", "passed"),
        _line("tests/a.py::fails", "call", "failed", "AssertionError: boom"),
        _line("tests/a.py::skips", "setup", "skipped", "no broker here"),
    ]))
    for item in s.items[:4]:
        cf._landlock_container_setup(item)()
    assert len(calls) == 1, "one container for the module"
    argv = calls[0]
    assert argv[-4:] == ["tests/a.py::passes", "tests/a.py::fails",
                         "tests/a.py::skips", "tests/a.py::silent"]
    state = argv[argv.index("-v", argv.index("-v") + 1) + 1].split(":")[0]
    assert not Path(state).exists(), "the host's state directory is removed"
    got = {i.nodeid.split("::")[1]: i._landlock_container for i in s.items[:4]}
    assert got["passes"] == ("passed", "")
    assert got["fails"][0] == "failed" and "boom" in got["fails"][1]
    assert got["skips"] == ("skipped", "no broker here")
    assert got["silent"][0] == "failed"
    assert "gave no verdict" in got["silent"][1]


def test_a_container_that_does_not_finish_fails_its_tests(
        host_cannot_isolate, monkeypatch):
    monkeypatch.setattr(cf, "CAN_RUN_IN_CONTAINER", True)
    s = _session(("tests/a.py::one", "needs_isolation"),
                 ("tests/a.py::two", "needs_isolation"))
    _container_said(monkeypatch, exc=subprocess.TimeoutExpired(
        ["nerdctl"], cf.LANDLOCK_CONTAINER_TIMEOUT_SEC))
    for item in s.items:
        cf._landlock_container_setup(item)()
        outcome, said = item._landlock_container
        assert outcome == "failed"
        assert (f"did not finish in {cf.LANDLOCK_CONTAINER_TIMEOUT_SEC} s"
                in said)


def test_inside_the_container_each_report_is_one_verdict_line(
        monkeypatch, tmp_path):
    out = tmp_path / "verdicts.jsonl"

    def report(when, outcome, longrepr=None):
        return SimpleNamespace(nodeid="tests/a.py::t", when=when,
                               outcome=outcome, longrepr=longrepr,
                               skipped=outcome == "skipped")
    monkeypatch.delenv(cf._VERDICTS_ENV, raising=False)
    cf.pytest_runtest_logreport(report("call", "passed"))
    assert not out.exists(), "outside the container nothing is written"
    monkeypatch.setenv(cf._VERDICTS_ENV, str(out))
    cf.pytest_runtest_logreport(report("setup", "passed"))
    cf.pytest_runtest_logreport(report("setup", "skipped",
                                       ("f.py", 3, "Skipped: why")))
    cf.pytest_runtest_logreport(report("call", "failed", "E   boom"))
    lines = [json.loads(x) for x in out.read_text().splitlines()]
    assert [(v["when"], v["outcome"], v["text"]) for v in lines] == [
        ("setup", "skipped", "Skipped: why"), ("call", "failed", "E   boom")]


def test_no_test_module_gates_the_isolation_itself():
    """The per-file `isolation_error()` gate is gone everywhere but the one
    rule in conftest; a module that brings it back fails here."""
    gated = []
    for path in sorted(TESTS.glob("*.py")):
        if path.name == "conftest.py":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "isolation_error"):
                gated.append(f"{path.name}:{node.lineno}")
    assert gated == [], ("mark the test `needs_isolation` instead of "
                         f"gating it on isolation_error(): {gated}")
