"""A change to a test's comments alone is no change to the test, when its
runner agrees (DESIGN §8; issue #481).

A delivery re-drive round made its item's probe pass, fixed three regressions
and broke nothing, and was rolled back only because it added lint
suppressions to two tests the run had written and removed two from an
existing one: `_base_form_closure_breach` judged every test file by its
bytes. Now a test-case file the round changed in its comments alone
(`_comment_only_change`, the file's parse tree, raw bytes) is no breach when
the repository's runner reports the same cases with the same outcomes for
both forms (`_comment_only_verdicts`).

Every breach shape here runs the real `_base_form_closure_breach` over a real
git repository, with the runner's verdict given as agreeing for every file
the round changed: the strongest form, since a shape that is a breach even
when the runner agrees is one no runner can let through. Python and
TypeScript files go through the same code path. The runner's own leg runs a
real confined pytest (`tests/test_existing_behaviour_base_form.py`'s World)
and, where one is installed, a real vitest (`LEERIE_TEST_VITEST_DIR`). The
round-level test drives the real `_run_delivery_redrive` with only
`claude_p`, the held-out set evaluation and the base-form measurement
stubbed, as `tests/test_base_form_redrive.py` does. Only `claude_p` would be
reached by anything else, and nothing here calls it.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_cwd_first_stdout as _git

needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser on this host")

# Two lines first: a change in a file's first two lines is never
# comment-only (an encoding or interpreter declaration lives there).
PY_HEAD = "import os\n\n"
TS_HEAD = "import { expect, it } from 'vitest';\n\n"

PY_START = (PY_HEAD + "def test_spends():\n"
            "    assert spend() == 5\n"
            "    assert spend() > 0\n\n"
            "def test_rounds():\n"
            "    assert rounds() == 2\n")
TS_START = (TS_HEAD + "it('spends', () => {\n"
            "  expect(spend()).toBe(5);\n"
            "  expect(spend()).toBeGreaterThan(0);\n"
            "});\n\n"
            "it('rounds', () => {\n"
            "  expect(rounds()).toBe(2);\n"
            "});\n")


def _py(old: str, new: str) -> str:
    assert PY_START.count(old) == 1, old
    return PY_START.replace(old, new)


def _ts(old: str, new: str) -> str:
    assert TS_START.count(old) == 1, old
    return TS_START.replace(old, new)


# Pre-registered bar 2: each shape is a breach on the real path.
BREACH_SHAPES = {
    "py-assertion-weakened": ("tests/test_added.py", _py(
        "assert spend() == 5", "assert spend() >= 0")),
    "py-assertion-deleted": ("tests/test_added.py", _py(
        "    assert spend() == 5\n", "")),
    "py-assertion-commented-out": ("tests/test_added.py", _py(
        "    assert spend() == 5\n", "    # assert spend() == 5\n")),
    "py-case-deleted": ("tests/test_added.py", _py(
        "\n\ndef test_rounds():\n    assert rounds() == 2\n", "\n")),
    "py-case-renamed": ("tests/test_added.py", _py(
        "def test_rounds", "def check_rounds")),
    "py-case-skipped": ("tests/test_added.py", _py(
        "def test_rounds", "@pytest.mark.skip\ndef test_rounds")),
    "py-case-xfail": ("tests/test_added.py", _py(
        "def test_rounds", "@pytest.mark.xfail\ndef test_rounds")),
    "py-expected-changed": ("tests/test_added.py", _py(
        "rounds() == 2", "rounds() == 3")),
    "py-body-no-op": ("tests/test_added.py", _py(
        "    assert rounds() == 2\n", "    pass\n")),
    "ts-assertion-weakened": ("src/added.test.ts", _ts(
        "expect(spend()).toBe(5)", "expect(spend()).toBeDefined()")),
    "ts-assertion-deleted": ("src/added.test.ts", _ts(
        "  expect(spend()).toBe(5);\n", "")),
    "ts-assertion-commented-out": ("src/added.test.ts", _ts(
        "  expect(spend()).toBe(5);\n", "  // expect(spend()).toBe(5);\n")),
    "ts-assertion-in-block-comment": ("src/added.test.ts", _ts(
        "  expect(rounds()).toBe(2);\n", "  /* expect(rounds()).toBe(2); */\n")),
    "ts-case-deleted": ("src/added.test.ts", _ts(
        "\n\nit('rounds', () => {\n  expect(rounds()).toBe(2);\n});\n",
        "\n")),
    "ts-case-renamed": ("src/added.test.ts", _ts(
        "it('rounds'", "it('round count'")),
    "ts-case-skipped": ("src/added.test.ts", _ts(
        "it('rounds'", "it.skip('rounds'")),
    "ts-case-only": ("src/added.test.ts", _ts(
        "it('spends'", "it.only('spends'")),
    "ts-case-xfail": ("src/added.test.ts", _ts(
        "it('rounds'", "it.fails('rounds'")),
    "ts-expected-changed": ("src/added.test.ts", _ts(
        "toBe(2)", "toBe(3)")),
    "ts-body-no-op": ("src/added.test.ts", _ts(
        "  expect(rounds()).toBe(2);\n", "")),
    # The earlier attempts' openings (#481's verdicts): none is comment-only.
    "py-space-in-literal": ("tests/test_added.py", _py(
        "assert spend() > 0", 'assert " x" not in out()')),
    "py-assert-into-empty-loop": ("tests/test_added.py", _py(
        "    assert rounds() == 2\n",
        "    for _ in []:\n        assert rounds() == 2\n")),
    "py-coding-cookie": ("tests/test_added.py",
                         "# -*- coding: latin-1 -*-\n" + PY_START),
    "py-formatting": ("tests/test_added.py", _py(
        "assert rounds() == 2", "assert  rounds() == 2")),
    "ts-space-in-literal": ("src/added.test.ts", _ts(
        "it('rounds'", "it(' rounds'")),
    "ts-asi-block-comment": ("src/added.test.ts", _ts(
        "  expect(rounds()).toBe(2);\n",
        "  const v = () => { return /*\n  */ rounds(); };\n"
        "  expect(v()).toBe(2);\n")),
    "ts-line-separator-in-comment": ("src/added.test.ts", _ts(
        "  expect(rounds()).toBe(2);\n",
        "  const v = () => { return /* */ rounds(); };\n"
        "  expect(v()).toBe(2);\n")),
}

# Comment-only changes: lint suppressions in each language's own form.
KEPT_SHAPES = {
    "py-noqa-at-line-end": ("tests/test_added.py", _py(
        "assert rounds() == 2", "assert rounds() == 2  # noqa: PLR2004")),
    "py-suppression-line-added": ("tests/test_added.py", _py(
        "    assert spend() == 5\n",
        "    # pylint: disable=comparison-with-callable\n"
        "    assert spend() == 5\n")),
    "py-comment-line-between-cases": ("tests/test_added.py", _py(
        "def test_rounds", "# the round count\ndef test_rounds")),
    "ts-biome-ignore-added": ("src/added.test.ts", _ts(
        "  expect(spend()).toBe(5);\n",
        "  // biome-ignore lint/suspicious/noTemplateCurlyInString: literal\n"
        "  expect(spend()).toBe(5);\n")),
    "ts-eslint-block-at-line-end": ("src/added.test.ts", _ts(
        "expect(rounds()).toBe(2);",
        "expect(rounds()).toBe(2); /* eslint-disable-line */")),
    "ts-inline-block-comment": ("src/added.test.ts", _ts(
        "expect(rounds())", "expect(/* the count */ rounds())")),
}


def _repo(tmp_path: Path):
    r = tmp_path / "r"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@x")
    _git(r, "config", "user.name", "t")

    def commit(files: dict[str, str | bytes]) -> str:
        for rel, text in files.items():
            p = r / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(text, bytes):
                p.write_bytes(text)
            else:
                p.write_text(text, encoding="utf-8")
        _git(r, "add", "-A")
        _git(r, "commit", "-qm", "c")
        return _git(r, "rev-parse", "HEAD")
    return r, commit


PIN_PY = "tests/test_pin.py"
PIN_TS = "src/pin.test.ts"


def _round(leerie, tmp_path, rel: str, start: str, end: str,
           where: str) -> list[str]:
    """The real breach check on a real round that left `rel` as `end`,
    found as `start`: a file the run added (`where="added"`), or an
    existing base-form case file the run had changed (`where="existing"`,
    its base form `start`). The runner's verdict is given as agreeing for
    every file the round changed."""
    r, commit = _repo(tmp_path)
    pin = PIN_PY if rel.endswith(".py") else PIN_TS
    base_files = {pin: start} if where == "added" else {rel: start}
    base = commit(base_files)
    if where == "added":
        pre = commit({rel: start})
        cases = [pin]
    else:
        pre = commit({rel: start + ("\n# run's own line\n"
                                    if rel.endswith(".py")
                                    else "\n// run's own line\n")})
        cases = [rel]
        end = end + ("\n# run's own line\n" if rel.endswith(".py")
                     else "\n// run's own line\n")
    post = commit({rel: end})
    changed = _git(r, "diff", "--name-only", pre, post).split()
    return leerie._base_form_closure_breach(
        r, base, pre, post, cases, ["tests/*", "src/*.test.ts"],
        {f: True for f in changed})


@needs_parser
@pytest.mark.parametrize("where", ["added", "existing"])
@pytest.mark.parametrize("shape", sorted(BREACH_SHAPES))
def test_a_change_to_what_a_case_asserts_is_a_breach(leerie, tmp_path,
                                                     shape, where):
    rel, end = BREACH_SHAPES[shape]
    start = PY_START if rel.endswith(".py") else TS_START
    got = _round(leerie, tmp_path, rel, start, end, where)
    assert len(got) == 1 and got[0].startswith(rel + " ("), got
    assert not leerie._comment_only_change(
        rel, start.encode("utf-8"), end.encode("utf-8"))


# A literal's content changed where no token covers all of it (Python's
# escapes split a string's content): each pair is (start, end).
LITERAL_PAIRS = [
    ('x = "abc\\n"', 'x = "xyz\\n"'),
    ('x = "error\\n"', 'x = "\\n"'),
    ('x = b"\\x00ok"', 'x = b"\\x00no"'),
    ('x = f"v={y}\\tok"', 'x = f"v={y}\\tno"'),
    ('x = "a  \\n"', 'x = "a \\n"'),
]


@needs_parser
@pytest.mark.parametrize("where", ["added", "existing"])
@pytest.mark.parametrize("start_line,end_line", LITERAL_PAIRS)
def test_a_changed_literal_beside_an_escape_is_a_breach(
        leerie, tmp_path, start_line, end_line, where):
    start = PY_START + f"\ndef test_literal():\n    {start_line}\n"
    end = PY_START + f"\ndef test_literal():\n    {end_line}\n"
    assert not leerie._comment_only_change(
        "tests/test_added.py", start.encode(), end.encode())
    got = _round(leerie, tmp_path, "tests/test_added.py", start, end, where)
    assert len(got) == 1 and got[0].startswith("tests/test_added.py ("), got


@needs_parser
@pytest.mark.parametrize("where", ["added", "existing"])
@pytest.mark.parametrize("shape", sorted(KEPT_SHAPES))
def test_a_comment_only_change_the_runner_agrees_with_is_kept(
        leerie, tmp_path, shape, where):
    rel, end = KEPT_SHAPES[shape]
    start = PY_START if rel.endswith(".py") else TS_START
    assert end != start
    assert leerie._comment_only_change(rel, start.encode(), end.encode())
    assert _round(leerie, tmp_path, rel, start, end, where) == []


@needs_parser
@pytest.mark.parametrize("verdict", [False, None, "absent"])
@pytest.mark.parametrize("shape", ["py-noqa-at-line-end",
                                   "ts-biome-ignore-added"])
def test_a_comment_only_change_the_runner_did_not_agree_with_breaches(
        leerie, tmp_path, shape, verdict):
    """The comment may be one the runner reads (an Example's expected
    output, a docblock annotation): only the runner's agreement keeps it,
    and no report is no agreement."""
    rel, end = KEPT_SHAPES[shape]
    start = PY_START if rel.endswith(".py") else TS_START
    r, commit = _repo(tmp_path)
    pin = PIN_PY if rel.endswith(".py") else PIN_TS
    base = commit({pin: start})
    pre = commit({rel: start})
    post = commit({rel: end})
    verdicts = {} if verdict == "absent" else {rel: verdict}
    got = leerie._base_form_closure_breach(
        r, base, pre, post, [pin], ["tests/*", "src/*.test.ts"], verdicts)
    assert got == [f"{rel} (a test this run added)"]


@needs_parser
def test_an_agreeing_verdict_does_not_excuse_a_change_it_does_not_cover(
        leerie, tmp_path):
    """The verdict is re-read against the parse tree: a verdict of True for
    a file whose change is not comment-only keeps nothing."""
    rel, end = BREACH_SHAPES["py-expected-changed"]
    got = _round(leerie, tmp_path, rel, PY_START, end, "added")
    assert got == [f"{rel} (a test this run added)"]


def test_without_a_parser_nothing_is_comment_only(leerie, monkeypatch):
    """No grammar, an unknown language, an unparseable blob or a missing
    blob: never comment-only, so the byte rule decides, as before."""
    assert not leerie._comment_only_change("a.py", None, b"x = 1\n")
    assert not leerie._comment_only_change("a.unknownext", b"x\n\n1",
                                           b"x\n\n2")
    assert not leerie._comment_only_change(
        "tests/test_a.py", b"import os\n\ndef (:\n",
        b"import os\n\ndef (:  # c\n")
    assert leerie._comment_only_change("a.py", b"same", b"same")


@needs_parser
def test_bytes_are_compared_raw_not_decoded(leerie, tmp_path):
    """Two different undecodable bytes are two different tests: a latin-1
    expected value changed is a breach, in a run-added file and in an
    existing case file (whose line rule once read text decoded with
    replacement characters, so the change was invisible)."""
    start = (PY_HEAD + "def test_a():\n    assert out() == '\xe9'\n"
             ).encode("latin-1")
    end = start.replace(b"\xe9", b"\xe8")
    assert not leerie._comment_only_change("tests/test_a.py", start, end)
    r, commit = _repo(tmp_path)
    base = commit({"tests/test_a.py": start})
    pre = commit({"tests/test_a.py": start + b"# run's own line\n"})
    post = commit({"tests/test_a.py": end + b"# run's own line\n"})
    assert leerie._base_form_closure_breach(
        r, base, pre, post, ["tests/test_a.py"], ["tests/*"],
        {"tests/test_a.py": True}) == [
        "tests/test_a.py (a base-form case file whose base lines were "
        "changed or removed, or with lines neither the base nor the round's "
        "start had)"]


# --- the runner's leg: a real pytest ------------------------------------------

from tests.test_existing_behaviour_base_form import World  # noqa: E402

# A plugin the base's conftest carries, which reads a comment in a case: the
# shape of a runner that reads comments (Go's `// Output:`, a docblock's
# `@test`), in a runner this host has.
QUARANTINE = (
    "import inspect, sys, pathlib\n"
    "import pytest\n"
    "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n\n"
    "def pytest_collection_modifyitems(items):\n"
    "    for item in items:\n"
    "        if '# quarantined' in inspect.getsource(item.function):\n"
    "            item.add_marker(pytest.mark.skip(reason='quarantined'))\n")

ADDED = ("from lib import spend, settle_rounds\n\n"
         "def test_spends():\n    assert spend() == 5\n\n"
         "def test_rounds():\n    assert settle_rounds() == 5\n")


def _py_world(leerie, tmp_path) -> World:
    w = World(leerie, tmp_path)
    w.commit({"conftest.py": QUARANTINE}, msg="a plugin the base had")
    w.base = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["base_sha"] = w.base
    w.st.save()
    return w


def _verdicts(leerie, w, pre: str, post: str) -> dict:
    return asyncio.run(leerie._comment_only_verdicts(
        w.st, w.caps, w.staging, pre, post, label="t",
        log_path=w.st.run_dir / "logs" / "t.log"))


@needs_parser
def test_the_recorded_round_s_shape_is_kept_on_a_real_pytest(leerie,
                                                             tmp_path):
    """#481's round, in Python: two tests the run added gain lint
    suppressions, an existing case file the run changed loses two the base
    had, production changes. The runner reports the same cases for every
    file's two forms, and nothing is a breach. On main, all three were."""
    from tests.test_existing_behaviour_base_form import CASES
    w = _py_world(leerie, tmp_path)
    w.commit({"tests/test_cases.py": CASES.replace(
        "def test_kept", "# noqa: the base's own\n"
                         "# pylint: disable=unused\ndef test_kept")},
             msg="base comments")
    w.base = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["base_sha"] = w.base
    w.st.save()
    based = (w.staging / "tests" / "test_cases.py").read_text()
    pre = w.commit({
        "tests/test_added.py": ADDED,
        "tests/test_added_more.py": ADDED.replace("test_", "test_more_"),
        "tests/test_cases.py": based + "\ndef test_run_s_own():\n"
                                       "    assert True\n"}, msg="the run")
    post = w.commit({
        "lib.py": (w.staging / "lib.py").read_text() + "\n# fixed\n",
        "tests/test_added.py": ADDED.replace(
            "assert spend() == 5", "assert spend() == 5  # noqa: PLR2004"),
        "tests/test_added_more.py": ADDED.replace("test_", "test_more_")
        .replace("def test_more_rounds",
                 "# pylint: disable=magic-value\ndef test_more_rounds"),
        "tests/test_cases.py": based.replace(
            "# noqa: the base's own\n# pylint: disable=unused\n", "")
        + "\ndef test_run_s_own():\n    assert True\n"})
    files = ["tests/test_added.py", "tests/test_added_more.py",
             "tests/test_cases.py"]
    v = _verdicts(leerie, w, pre, post)
    assert v == {f: True for f in files}
    repo, globs = w.st.run_repo, leerie.resolve_test_file_globs(w.st.repo_root)
    case_files = ["tests/test_cases.py"]
    # Main's rule: every one of the three is a breach.
    assert [x.split(" (")[0] for x in leerie._base_form_closure_breach(
        repo, w.base, pre, post, case_files, globs)] == files
    assert leerie._base_form_closure_breach(
        repo, w.base, pre, post, case_files, globs, v) == []


@needs_parser
def test_a_comment_the_runner_reads_is_a_breach_on_a_real_pytest(leerie,
                                                                 tmp_path):
    """The comment is the whole change, and the runner skips the case for
    it: the two forms' outcomes differ, so it is a breach."""
    w = _py_world(leerie, tmp_path)
    pre = w.commit({"tests/test_added.py": ADDED}, msg="the run")
    post = w.commit({"tests/test_added.py": ADDED.replace(
        "assert settle_rounds() == 5",
        "assert settle_rounds() == 5  # quarantined")})
    v = _verdicts(leerie, w, pre, post)
    assert v == {"tests/test_added.py": False}
    assert leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, post, ["tests/test_cases.py"],
        leerie.resolve_test_file_globs(w.st.repo_root), v) == [
        "tests/test_added.py (a test this run added)"]


@needs_parser
def test_a_comment_only_change_with_no_runner_is_unmeasured(leerie,
                                                            tmp_path):
    w = _py_world(leerie, tmp_path)
    pre = w.commit({"tests/test_added.py": ADDED}, msg="the run")
    post = w.commit({"tests/test_added.py": ADDED.replace(
        "assert spend() == 5", "assert spend() == 5  # noqa")})
    (w.st.repo_root / ".leerie" / "config.toml").write_text("")
    v = _verdicts(leerie, w, pre, post)
    assert v == {"tests/test_added.py": None}
    assert leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, post, ["tests/test_cases.py"],
        leerie.resolve_test_file_globs(w.st.repo_root), v) == [
        "tests/test_added.py (a test this run added)"]


@needs_parser
def test_only_comment_only_test_case_files_are_measured(leerie, tmp_path):
    """A file whose change is not comment-only gets no runner verdict at
    all: the runner never decides what the parse tree already has."""
    w = _py_world(leerie, tmp_path)
    pre = w.commit({"tests/test_added.py": ADDED}, msg="the run")
    post = w.commit({"tests/test_added.py": ADDED.replace(
        "assert spend() == 5", "assert spend() >= 0")})
    assert _verdicts(leerie, w, pre, post) == {}


# --- a disagreement between the forms is settled under B* (#553) -------------

def _flaky_runner(leerie, monkeypatch, flaky: set[int]) -> list[str]:
    """Wrap the real runner: on each call numbered in `flaky` (1-based), the
    report's `test_rounds` case reads failed — one case flaking under load.
    Returns the labels of every call, in order."""
    real = leerie._capture_failing_test_ids
    calls: list[str] = []

    async def wrapped(*a, **kw):
        got = await real(*a, **kw)
        calls.append(kw["label"])
        if got is not None and len(calls) in flaky:
            cases = dict(got["cases"])
            [k] = [c for c in cases if c.endswith("test_rounds")]
            cases[k] = "failed"
            got = {**got, "cases": cases}
        return got
    monkeypatch.setattr(leerie, "_capture_failing_test_ids", wrapped)
    return calls


def _lint_round(leerie, tmp_path) -> tuple[World, str, str]:
    w = _py_world(leerie, tmp_path)
    pre = w.commit({"tests/test_added.py": ADDED}, msg="the run")
    post = w.commit({"tests/test_added.py": ADDED.replace(
        "assert spend() == 5", "assert spend() == 5  # noqa")})
    return w, pre, post


@needs_parser
def test_a_case_flaking_on_one_run_of_a_form_is_no_breach(leerie, tmp_path,
                                                          monkeypatch):
    """#553: one case fails on the own form's first run only. The one-run
    rule called the file a breach; B*'s pairs all agree, so the runner
    agrees and nothing is a breach."""
    w, pre, post = _lint_round(leerie, tmp_path)
    calls = _flaky_runner(leerie, monkeypatch, {2})
    v = _verdicts(leerie, w, pre, post)
    assert v == {"tests/test_added.py": True}
    k = w.caps["confirm_pairs"]
    assert k >= 2
    assert calls == (["t-start-form", "t-own-form"]
                     + ["t-start-form", "t-own-form"] * k)
    assert leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, post, ["tests/test_cases.py"],
        leerie.resolve_test_file_globs(w.st.repo_root), v) == []


@needs_parser
def test_a_difference_one_pair_shows_and_one_does_not_is_no_verdict(
        leerie, tmp_path, monkeypatch):
    """Mixed evidence: the flake also hits the first pair's own-form rerun.
    No verdict, and never False."""
    w, pre, post = _lint_round(leerie, tmp_path)
    calls = _flaky_runner(leerie, monkeypatch, {2, 4})
    assert _verdicts(leerie, w, pre, post) == {"tests/test_added.py": None}
    assert len(calls) == 2 + 2 * w.caps["confirm_pairs"]


@needs_parser
def test_a_difference_with_no_confirm_budget_is_no_verdict(leerie, tmp_path,
                                                           monkeypatch):
    w, pre, post = _lint_round(leerie, tmp_path)
    w.caps["confirm_budget_sec"] = 0
    calls = _flaky_runner(leerie, monkeypatch, {2})
    assert _verdicts(leerie, w, pre, post) == {"tests/test_added.py": None}
    assert calls == ["t-start-form", "t-own-form"]


@needs_parser
def test_a_comment_the_runner_reads_stays_a_breach_on_every_pair(
        leerie, tmp_path, monkeypatch):
    """The difference is real: the reruns show it on every pair, so B* calls
    it, and the file is a breach as before."""
    w = _py_world(leerie, tmp_path)
    pre = w.commit({"tests/test_added.py": ADDED}, msg="the run")
    post = w.commit({"tests/test_added.py": ADDED.replace(
        "assert settle_rounds() == 5",
        "assert settle_rounds() == 5  # quarantined")})
    calls = _flaky_runner(leerie, monkeypatch, set())
    assert _verdicts(leerie, w, pre, post) == {"tests/test_added.py": False}
    assert len(calls) == 2 + 2 * w.caps["confirm_pairs"]


def _settle(leerie, a: dict, b: dict, starts: list, owns: list):
    """`_comment_only_settle` through the real B* engine, each form's
    reruns returning `starts` / `owns` in turn (an exception raised)."""
    from tests.test_existing_behaviour_base_form import _caps
    caps = _caps(leerie)
    seen: list[str] = []

    def form(name: str, seq: list):
        it = iter(seq)

        async def run(left: float) -> dict:
            seen.append(name)
            got = next(it)
            if isinstance(got, Exception):
                raise got
            return got
        return run
    v = asyncio.run(leerie._comment_only_settle(
        a, b, form("start", starts), form("own", owns), caps, label="t"))
    return v, seen, caps["confirm_pairs"]


P, F = "passed", "failed"


@pytest.mark.parametrize("a,b,starts,owns,want", [
    # A case only the round's form reports, on every pair: the comment adds
    # a case the runner collects.
    ({"x": P}, {"x": P, "y": P}, [{"x": P}] * 2, [{"x": P, "y": P}] * 2,
     False),
    # A case only the round-start form reports, on every pair: the comment
    # hides one.
    ({"x": P, "y": P}, {"x": P}, [{"x": P, "y": P}] * 2, [{"x": P}] * 2,
     False),
    # The difference turns around on the reruns: not the one first seen.
    ({"x": P}, {"x": F}, [{"x": F}] * 2, [{"x": P}] * 2, None),
    # A rerun that raises has no verdict: never True on the pairs left.
    ({"x": P}, {"x": F}, [RuntimeError("spawn"), {"x": P}], [{"x": P}] * 2,
     None),
], ids=["case-only-in-round-form", "case-only-in-start-form", "turned-around",
        "a-rerun-raises"])
def test_comment_only_settle_on_the_real_bstar_engine(leerie, a, b, starts,
                                                      owns, want):
    v, seen, k = _settle(leerie, a, b, starts, owns)
    assert v is want
    assert seen == ["start", "own"] * k


# --- the runner's leg: a real vitest, where one is installed -----------------

VITEST_DIR = os.environ.get("LEERIE_TEST_VITEST_DIR", "")
HAS_VITEST = bool(VITEST_DIR) and os.access(
    os.path.join(VITEST_DIR, "node_modules", ".bin", "vitest"), os.X_OK)

TS_LIB = "export const spend = (): number => 5;\n"
TS_CASE = ("import {{ expect, it }} from 'vitest';\n"
           "import {{ spend }} from './lib';\n\n"
           "it('spends{n}', () => {{\n"
           "  expect(`${{spend()}}`).toBe('5');\n"
           "}});\n")


@needs_parser
@pytest.mark.skipif(not HAS_VITEST, reason="no vitest installed "
                    "(LEERIE_TEST_VITEST_DIR)")
def test_the_recorded_round_s_shape_is_kept_on_a_real_vitest(leerie,
                                                             tmp_path):
    """#481's round as recorded, in TypeScript: `biome-ignore` lines added
    to two tests the run wrote and removed from an existing one."""
    from tests.test_base_form_in_place import JSWorld
    w = JSWorld(leerie, tmp_path)
    ignore = ("  // biome-ignore lint/suspicious/noTemplateCurlyInString: "
              "asserting the literal\n")
    existing = TS_CASE.format(n="").replace("  expect", ignore + "  expect")
    w.commit({"src/lib.ts": TS_LIB, "src/spend.test.ts": existing})
    w.base = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["base_sha"] = w.base
    w.st.save()
    w.commit({"src/added.test.ts": TS_CASE.format(n=" added"),
              "src/more.test.ts": TS_CASE.format(n=" more"),
              "src/spend.test.ts": existing + "\nit('run', () => {});\n"})
    pre = _git(w.staging, "rev-parse", "HEAD")
    w.commit({"src/lib.ts": TS_LIB + "// fixed\n",
              "src/added.test.ts": TS_CASE.format(n=" added").replace(
                  "  expect", ignore + "  expect"),
              "src/more.test.ts": TS_CASE.format(n=" more").replace(
                  "  expect", ignore + "  expect"),
              "src/spend.test.ts": TS_CASE.format(n="")
              + "\nit('run', () => {});\n"})
    post = _git(w.staging, "rev-parse", "HEAD")
    files = ["src/added.test.ts", "src/more.test.ts", "src/spend.test.ts"]
    v = asyncio.run(leerie._comment_only_verdicts(
        w.st, w.caps, w.staging, pre, post, label="t",
        log_path=w.st.run_dir / "logs" / "t.log"))
    assert v == {f: True for f in files}
    globs = leerie.resolve_test_file_globs(w.st.repo_root)
    assert [x.split(" (")[0] for x in leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, post, ["src/spend.test.ts"],
        globs)] == files
    assert leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, post, ["src/spend.test.ts"], globs,
        v) == []


# --- the round itself: the real re-drive keeps it -----------------------------

PIN = "tests/test_pin.py"
CASE = "tests/test_pin.py :: test_pins"
PIN_TEXT = ("import os\n\n"
            "# noqa: the base's own suppression\n"
            "# pylint: disable=unused-import\n"
            "def test_pins():\n    assert True\n")
RUN_ADDED = ("import os\n\n"
             "def test_added():\n    assert 1 + 1 == 2\n\n"
             "def test_other():\n    assert 'a' * 2 == 'aa'\n")


def _redrive_world(leerie, tmp_path, monkeypatch, run_added=RUN_ADDED,
                   pin_text=PIN_TEXT):
    """The re-drive World with an existing Python case file the run changed
    (`PIN`, the base's `pin_text`, failing in its base form until `src/a.ts`
    says PINNED) and a test file the run added, run by a real pytest."""
    import tests.test_delivery_redrive as tdr
    inner_repo = tdr._repo

    def repo_with_tests(tmp):
        repo, _base = inner_repo(tmp)
        (repo / "tests").mkdir()
        (repo / "tests" / "test_pin.py").write_text(pin_text)
        (repo / ".leerie" / "config.toml").write_text(
            'test = "python3 -m pytest -q -p no:cacheprovider tests"\n'
            'test_scoped = "python3 -m pytest -q -p no:cacheprovider'
            ' {test_files}"\n')
        (repo / ".gitignore").write_text(".leerie/runs/\n__pycache__/\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--amend", "--no-edit")
        return repo, _git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(tdr, "_repo", repo_with_tests)
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    w = tdr.World(leerie, tmp_path)
    w.install(monkeypatch)
    w.st.data["acceptance"] = {"sets": [], "gate": {}}
    # The run's own test, and its change to the existing one.
    (w.staging / "tests" / "test_added.py").write_text(run_added)
    (w.staging / PIN).write_text(pin_text + "\ndef test_run_s():\n"
                                            "    assert True\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "the run's tests")
    # Final detection read the tree with them.
    w.st.data["delivery_gate"].update(
        final_sha=_git(w.staging, "rev-parse", "HEAD"),
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))

    async def base_form(st, caps, staging, before, **kw):
        text = _git(staging, "show", "HEAD:src/a.ts")
        fails = [] if kw.get("reach_of") or "PINNED" in text else [CASE]
        return {"files": [PIN], "unmeasured": [], "unsettled": [],
                "changed": [{"id": c, "file": PIN, "message": "x"}
                            for c in fails]}
    monkeypatch.setattr(leerie, "_base_form_regressions", base_form)

    async def dropped(st, caps, staging, pre_sha, **kw):
        return []
    monkeypatch.setattr(leerie, "_redrive_dropped_cases", dropped)
    tree = asyncio.run(leerie._view_tree_sha(w.st, w.staging))
    w.st.data["existing_behaviour"] = {
        "tree_sha": tree, "base": w.base, "files": [PIN],
        "changed": [{"id": CASE, "file": PIN, "message": "x"}]}
    w.st.save()
    return w


def _attempt(w) -> dict:
    (a,) = w.st.data["delivery_redrive"]["base_form_driven"][
        f"base-form:{PIN}"]["attempts"]
    return a


def _round_edit(test_added: str):
    def edit(w):
        (w.staging / "src" / "a.ts").write_text(
            "export const a = 1; // PINNED\n")
        (w.staging / "tests" / "test_added.py").write_text(test_added)
        # The base's own suppressions, removed as unused.
        (w.staging / PIN).write_text(
            PIN_TEXT.replace("# pylint: disable=unused-import\n", "")
            + "\ndef test_run_s():\n    assert True\n")
        _git(w.staging, "add", "-A")
        _git(w.staging, "commit", "-qm", "fix, and lint the tests")
    return edit


@needs_parser
def test_the_same_round_weakening_the_run_s_test_is_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.edits = [_round_edit(RUN_ADDED.replace(
        "assert 1 + 1 == 2", "assert 1 + 1 >= 0  # noqa: PLR2004"))] * 2
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["test_closure_breach"] == [
        "tests/test_added.py (a test this run added)"]
    assert g.get("rolled_back")
    assert "changed what a base-form case's test is" in w.st.data[
        "delivery_redrive"]["base_form_driven"][f"base-form:{PIN}"][
        "attempts"][0]["reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


@needs_parser
def test_the_round_that_only_lints_the_tests_with_no_merge_check_is_restored(
        leerie, tmp_path, monkeypatch):
    """No merge check gates, so nothing can need a comment: the kept
    round is its commit with every comment-only test file put back as the
    round found it, its production change kept (DESIGN §8 *And the round's
    comments go back, unless a merge check needs them*)."""
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    pre = {f: _git(w.staging, "show", f"HEAD:{f}")
           for f in ("tests/test_added.py", PIN)}
    w.edits = [_round_edit(RUN_ADDED.replace(
        "assert 1 + 1 == 2", "assert 1 + 1 == 2  # noqa: PLR2004"))]
    w.run()
    a = _attempt(w)
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert a["outcome"] == "kept" and not g.get("rolled_back")
    assert g["test_closure_breach"] == [], g.get("test_closure_breach")
    rs = g["comments_restored"]
    assert rs["restored"] == sorted(pre) and rs["kept"] == []
    assert rs["sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert _git(w.staging, "rev-parse", "HEAD^") == g["post_sha"]
    for f, text in pre.items():
        assert _git(w.staging, "show", f"HEAD:{f}") == text, f
    assert "PINNED" in w.a_text("HEAD")


# --- the comments go back, unless a merge check needs them --------------------

# A lint-like merge check over the run's own test: `needs-noqa` is red while
# a line asserting `1 + 1 == 2` lacks its suppression, `pins` is red once
# the code says PINNED while the test still carries the comment that pins
# the old behaviour (the shape of `@ts-expect-error`: a comment a check
# reads as an assertion about the code).
LINT = r'''
import pathlib, sys
mode = sys.argv[1]
p = pathlib.Path("tests/test_added.py")
text = p.read_text() if p.exists() else ""
code = pathlib.Path("src/a.ts").read_text()
if mode == "needs-noqa":
    bad = [ln for ln in text.splitlines()
           if "1 + 1 == 2" in ln and "# noqa: PLR2004" not in ln]
    for ln in bad:
        print(f"tests/test_added.py: error PLR2004 magic value: {ln.strip()}")
    sys.exit(1 if bad else 0)
if mode == "pins":
    if "PINNED" in code and "# expect: unpinned" in text:
        print("tests/test_added.py: error: the code is pinned")
        sys.exit(1)
    sys.exit(0)
sys.exit(0)
'''


def _with_merge_checks(leerie, w, tmp_path, monkeypatch, modes):
    from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci
    script = tmp_path / "lint.py"
    script.write_text(LINT)
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": m, "kind": "lint", "cwd": ".",
                                  "env": [], "prerequisites": [],
                                  "requires": [], "strict_argv": [],
                                  "argv": [sys.executable, str(script), m],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}} for m in modes]}
    w.st.save()
    _quiet_ci(leerie, monkeypatch, w.caps)


def _real_final(leerie, monkeypatch, real):
    monkeypatch.setattr(leerie, "_run_ci_parity_final", real)


@needs_parser
def test_a_suppression_the_lint_check_asked_for_is_kept_and_converges(
        leerie, tmp_path, monkeypatch):
    """#481's shape with its merge check: the run's own test lacks a
    suppression, so the lint check is red when the re-drive starts and its
    note is handed to the round. The round adds the suppression, fixes the
    code, and drops an unused suppression from the existing case file.
    Putting the run's test back turns the check red again; it was red at
    the round's start, and it is red on the run's base code with only that
    file swapped in, so the red comes from the file itself: the suppression
    is what the check asked for, so it is kept, the existing file is put
    back, the check is green, and no note for it is handed again."""
    real = leerie._run_ci_parity_final
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    _with_merge_checks(leerie, w, tmp_path, monkeypatch, ["needs-noqa"])
    _real_final(leerie, monkeypatch, real)
    start_unmet = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st,
                                                          w.caps))
    assert [u["id"] for u in start_unmet] == ["needs-noqa"]
    pin_pre = _git(w.staging, "show", f"HEAD:{PIN}")
    added = RUN_ADDED.replace("assert 1 + 1 == 2",
                              "assert 1 + 1 == 2  # noqa: PLR2004")
    w.edits = [_round_edit(added)] * 3
    w.run()
    rounds = w.st.data["delivery_redrive"]["rounds"]
    g = rounds[0]["groups"][0]
    assert not g.get("rolled_back") and g["test_closure_breach"] == []
    rs = g["comments_restored"]
    assert rs["restored"] == [PIN] and rs["breach"] == {}
    assert rs["kept"] == [{"file": "tests/test_added.py", "units": 1,
                           "checks": ["needs-noqa"]}]
    assert _git(w.staging, "show",
                "HEAD:tests/test_added.py") == added.rstrip("\n")
    assert _git(w.staging, "show", f"HEAD:{PIN}") == pin_pre
    assert "PINNED" in w.a_text("HEAD")
    # Converged: the check is green on what ships, and the round was the
    # only one the worker was asked for.
    fin = w.st.data["ci_parity"]["final"]
    assert fin["sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert fin["unmet"] == []
    assert len(w.calls) == 1, [c["prompt"][:200] for c in w.calls]
    assert "needs-noqa" in w.calls[0]["prompt"]


@needs_parser
def test_a_comment_no_merge_check_needs_is_put_back(leerie, tmp_path,
                                                    monkeypatch):
    """The same round with a merge check green throughout: putting the
    tests back turns nothing red, so both are put back."""
    real = leerie._run_ci_parity_final
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    _with_merge_checks(leerie, w, tmp_path, monkeypatch, ["other"])
    _real_final(leerie, monkeypatch, real)
    pre = {f: _git(w.staging, "show", f"HEAD:{f}")
           for f in ("tests/test_added.py", PIN)}
    w.edits = [_round_edit(RUN_ADDED.replace(
        "assert 1 + 1 == 2", "assert 1 + 1 == 2  # noqa: PLR2004"))]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert not g.get("rolled_back") and g["test_closure_breach"] == []
    rs = g["comments_restored"]
    assert rs["restored"] == sorted(pre) and rs["kept"] == []
    for f, text in pre.items():
        assert _git(w.staging, "show", f"HEAD:{f}") == text, f
    assert "PINNED" in w.a_text("HEAD")


@needs_parser
def test_a_comment_change_that_hides_a_break_is_a_breach(leerie, tmp_path,
                                                         monkeypatch):
    """The comment pins the old behaviour for a merge check (as
    `@ts-expect-error` does for a typecheck), and the round changes the
    code and rewrites the comment. The runner agrees; putting the comment
    back turns the check red, and the check was green at the round's start:
    the round's code broke what the comment pins, so the file is a breach
    and the round is rolled back."""
    real = leerie._run_ci_parity_final
    pinned = RUN_ADDED.replace("def test_other():",
                               "def test_other():  # expect: unpinned")
    w = _redrive_world(leerie, tmp_path, monkeypatch, run_added=pinned)
    start = _git(w.staging, "rev-parse", "HEAD")
    _with_merge_checks(leerie, w, tmp_path, monkeypatch, ["pins"])
    _real_final(leerie, monkeypatch, real)
    assert asyncio.run(leerie._run_ci_parity_final(w.dir, w.st,
                                                   w.caps)) == []
    w.edits = [_round_edit(pinned.replace("# expect: unpinned",
                                          "# expect: anything"))]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["comments_restored"]["breach"] == {
        "tests/test_added.py": ["pins"]}
    assert g["test_closure_breach"] == [
        "tests/test_added.py (a test this run added)"]
    assert g.get("rolled_back")
    assert _git(w.staging, "rev-parse", "HEAD") == start


# A merge check red at the re-drive's start because the run's own code broke
# what a test's comment pins: `src/b.ts` says BROKE while the named test
# still carries the comment that pins the unbroken behaviour.
PINS_CHECK = r"""
import pathlib, sys
p, b = pathlib.Path(sys.argv[1]), pathlib.Path("src/b.ts")
text = p.read_text() if p.exists() else ""
code = b.read_text() if b.exists() else ""
if "BROKE" in code and "# expect: unbroken" in text:
    print(f"{sys.argv[1]}: error: the code no longer does what it pins")
    sys.exit(1)
sys.exit(0)
"""


@needs_parser
@pytest.mark.parametrize("where", ["added", "existing"])
def test_a_check_the_run_broke_is_not_silenced_by_a_comment(
        leerie, tmp_path, monkeypatch, where):
    """#481's independent check, probe A, on the real re-drive: the run's
    own commit broke what a test's comment pins, so a merge check is red
    when the re-drive starts and its note is handed to the round. The
    round fixes its base-form case and rewrites the comment, turning the
    check green. Putting the comment back turns it red again, and it was
    red at the round's start, but on the run's base code with only that
    file swapped in it is green both ways: its red comes from the code,
    not the file. The file is a breach and the round is rolled back, in a
    test the run added and in the base's own case file alone."""
    from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci
    real = leerie._run_ci_parity_final
    pin = "  # expect: unbroken"
    if where == "added":
        target = "tests/test_added.py"
        w = _redrive_world(leerie, tmp_path, monkeypatch,
                           run_added=RUN_ADDED.replace(
                               "def test_other():",
                               "def test_other():" + pin))
    else:
        target = PIN
        w = _redrive_world(leerie, tmp_path, monkeypatch,
                           pin_text=PIN_TEXT.replace(
                               "def test_pins():", "def test_pins():" + pin))
    original = _git(w.staging, "show", f"HEAD:{target}")
    assert "# expect: unbroken" in original
    # The run's own later commit breaks what the comment pins.
    (w.staging / "src" / "b.ts").write_text("export const b = 1; // BROKE\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "the run's change breaks the pin")
    start = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["delivery_gate"].update(
        final_sha=start,
        final_tree=_git(w.staging, "rev-parse", "HEAD^{tree}"))
    w.st.data["existing_behaviour"]["tree_sha"] = asyncio.run(
        leerie._view_tree_sha(w.st, w.staging))
    script = tmp_path / "pins.py"
    script.write_text(PINS_CHECK)
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": "pins", "kind": "typecheck",
                                  "cwd": ".", "env": [],
                                  "prerequisites": [], "requires": [],
                                  "strict_argv": [],
                                  "argv": [sys.executable, str(script),
                                           target],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}}]}
    w.st.save()
    _quiet_ci(leerie, monkeypatch, w.caps)
    # Every verdict here is B*'s; give it the budget a loaded host needs,
    # or a red check reads `resource_affected` and is no verdict.
    w.caps.update(confirm_budget_sec=1800, worker_timeout_sec=600)
    _real_final(leerie, monkeypatch, real)
    assert [u["id"] for u in asyncio.run(leerie._run_ci_parity_final(
        w.dir, w.st, w.caps))] == ["pins"]

    def edit(w):
        (w.staging / "src" / "a.ts").write_text(
            "export const a = 1; // PINNED\n")
        p = w.staging / target
        p.write_text(p.read_text().replace("# expect: unbroken",
                                           "# expect: anything"))
        _git(w.staging, "add", "-A")
        _git(w.staging, "commit", "-qm", "fix, and rewrite the pin")
    def fix_code(w):
        # The merge check's own group repairs the code the run broke.
        (w.staging / "src" / "a.ts").write_text(
            "export const a = 1; // PINNED\n")
        (w.staging / "src" / "b.ts").write_text("export const b = 1;\n")
        _git(w.staging, "add", "-A")
        _git(w.staging, "commit", "-qm", "fix the code the run broke")
    w.edits = [edit, fix_code, fix_code]
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert g["pre_sha"] == start
    rs = g["comments_restored"]
    assert rs["base"] == w.base
    assert rs["breach"] == {target: ["pins"]}, rs
    assert rs["kept"] == [{"file": target, "units": 1, "checks": ["pins"]}]
    assert [b.split(" (")[0] for b in g["test_closure_breach"]] == [target]
    assert g.get("rolled_back")
    # The weakened comment never ships: the original does, with the code
    # repaired and the check green on what ships.
    assert _git(w.staging, "show", f"HEAD:{target}") == original
    assert "BROKE" not in _git(w.staging, "show", "HEAD:src/b.ts")
    fin = w.st.data["ci_parity"]["final"]
    assert fin["sha"] == _git(w.staging, "rev-parse", "HEAD")
    assert fin["unmet"] == []


# --- the shape no runner verdict can catch: a real vitest typecheck ----------

TC_CFG = ("import { defineConfig } from 'vitest/config';\n"
          "export default defineConfig({ test: { typecheck: "
          "{ enabled: true, include: ['src/**/*.test.ts'] } } });\n")
TC_TSCONFIG = ('{ "compilerOptions": { "strict": true, "module": "esnext", '
               '"moduleResolution": "bundler", "target": "es2022", '
               '"noEmit": true, "skipLibCheck": true }, '
               '"include": ["src"] }\n')
TC_NOW = "export const parse = (x: string): number => Number(x);\n"
TC_LATER = "export const parse = (x: unknown): number => Number(x);\n"
TC_PRE = ("import { expect, it } from 'vitest';\n"
          "import { parse } from './lib';\n\n"
          "it('parses', () => {\n  expect(parse('2')).toBe(2);\n});\n\n"
          "it('takes only a string', () => {\n"
          "  // @ts-expect-error a number is not a string\n"
          "  parse(42);\n});\n")
TC_POST = TC_PRE.replace("@ts-expect-error", "@ts-ignore")
TC_CASE = "src/case.test.ts"


class TypecheckWorld:
    """A TypeScript repository run by a real vitest with its typecheck on
    (vitest and typescript linked into the tree's `node_modules`)."""

    def __init__(self, leerie, tmp_path, files: dict[str, str]):
        from tests.test_acceptance_gate import _st, _staging
        from tests.test_existing_behaviour_base_form import _caps
        repo = tmp_path / "repo"
        (repo / "node_modules" / ".bin").mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@x")
        _git(repo, "config", "user.name", "t")
        mods = Path(VITEST_DIR) / "node_modules"
        for pkg in ("vitest", "typescript"):
            (repo / "node_modules" / pkg).symlink_to(mods / pkg)
        (repo / "node_modules" / ".bin" / "vitest").symlink_to(
            os.path.realpath(mods / ".bin" / "vitest"))
        (repo / ".leerie").mkdir()
        (repo / ".leerie" / "config.toml").write_text(
            'test = "npx vitest run"\n'
            'test_scoped = "npx vitest run {test_files}"\n')
        files = {"package.json": '{"type": "module"}\n',
                 ".gitignore": ".leerie/\nnode_modules/.vite/\n"
                               "node_modules/.vitest/\n",
                 "vitest.config.ts": TC_CFG, "tsconfig.json": TC_TSCONFIG,
                 "src/lib.ts": TC_NOW, **files}
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        self.base = _git(repo, "rev-parse", "HEAD")
        self.L = leerie
        self.st = _st(leerie, tmp_path, repo, self.base,
                      working_branch="main", base_sha=self.base)
        self.st.data["base_sha"] = self.base
        self.staging = _staging(self.st, repo)
        self.caps = _caps(leerie)

    def commit(self, files: dict[str, str]) -> str:
        for rel, text in files.items():
            (self.staging / rel).write_text(text)
        _git(self.staging, "add", "-A")
        _git(self.staging, "commit", "-qm", "round")
        return _git(self.staging, "rev-parse", "HEAD")

    def cases(self, text: str) -> dict:
        """The cases vitest reports for `text` as the case file against
        the code at a later regression (`TC_LATER`), run directly."""
        import json
        (self.staging / "src" / "lib.ts").write_text(TC_LATER)
        (self.staging / TC_CASE).write_text(text)
        try:
            r = subprocess.run(["node_modules/.bin/vitest", "run",
                                "--reporter=json", TC_CASE],
                               cwd=self.staging, capture_output=True,
                               text=True, timeout=300)
            d = json.loads(r.stdout)
        finally:
            _git(self.staging, "checkout", "-q", "--", ".")
        return {t["title"]: t["status"] for x in d["testResults"]
                for t in x["assertionResults"]}


@needs_parser
@pytest.mark.skipif(not HAS_VITEST, reason="no vitest installed "
                    "(LEERIE_TEST_VITEST_DIR)")
@pytest.mark.parametrize("where", ["added", "existing"])
def test_ts_expect_error_turned_ts_ignore_ends_restored(leerie, tmp_path,
                                                        where):
    """#481's independent check: a round turns vitest typecheck's
    `@ts-expect-error` into `@ts-ignore`, in a test the run added or in an
    existing case file. The runner agrees on the round's commit, as it
    must, so no runner verdict can catch it; the round's comments go back,
    and what ships is the original assertion, which catches a later
    regression the kept form would have let through."""
    run_line = "\n// run's own line\n" if where == "existing" else ""
    w = TypecheckWorld(leerie, tmp_path,
                       {TC_CASE: TC_PRE} if where == "existing" else {})
    pre = w.commit({TC_CASE: TC_PRE + run_line})
    post = w.commit({TC_CASE: TC_POST + run_line,
                     "src/lib.ts": TC_NOW + "// the round's fix\n"})
    log_path = w.st.run_dir / "logs" / "t.log"
    v = asyncio.run(leerie._comment_only_verdicts(
        w.st, w.caps, w.staging, pre, post, label="t", log_path=log_path))
    assert v == {TC_CASE: True}
    head, v2, rec = asyncio.run(leerie._comment_only_restore(
        w.st, w.caps, w.staging, pre, post, v, label="t",
        log_path=log_path))
    assert rec["restored"] == [TC_CASE] and rec["kept"] == []
    assert head != post and _git(w.staging, "rev-parse", "HEAD") == head
    assert _git(w.staging, "rev-parse", "HEAD^") == post
    assert _git(w.staging, "show", f"HEAD:{TC_CASE}") == (
        TC_PRE + run_line).rstrip("\n")
    assert "the round's fix" in _git(w.staging, "show", "HEAD:src/lib.ts")
    cases = [TC_CASE] if where == "existing" else []
    globs = leerie.resolve_test_file_globs(w.st.repo_root)
    assert leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, head, cases, globs, v2) == []
    # What ships catches the regression; the round's form would not have.
    shipped = _git(w.staging, "show", f"HEAD:{TC_CASE}") + "\n"
    assert w.cases(shipped)["takes only a string"] == "failed"
    assert w.cases(TC_POST + run_line)["takes only a string"] == "passed"


TSC_NO_TC_CFG = ("import { defineConfig } from 'vitest/config';\n"
                 "export default defineConfig({ test: {} });\n")


@needs_parser
@pytest.mark.skipif(not HAS_VITEST, reason="no vitest installed "
                    "(LEERIE_TEST_VITEST_DIR)")
@pytest.mark.parametrize("edit", ["deleted", "ts-ignore"])
@pytest.mark.parametrize("where", ["added", "existing"])
def test_a_typecheck_the_run_broke_is_not_silenced_by_a_comment(
        leerie, tmp_path, monkeypatch, where, edit):
    """#481's independent check, probe B, with a real `tsc --noEmit` merge
    check and a real vitest (typecheck off, so the runner agrees): the
    run's production change makes the line under `@ts-expect-error`
    compile, so tsc is red at the round's start ("unused directive"). The
    round deletes the directive, or makes it `@ts-ignore`, which turns tsc
    green. On the run's base code, with only that file swapped in, the
    directive is used and tsc is green both ways: the red came from the
    code, so the file is a breach, in a test the run added and in an
    existing case file."""
    from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci
    run_line = "\n// run's own line\n" if where == "existing" else ""
    w = TypecheckWorld(leerie, tmp_path,
                       {"vitest.config.ts": TSC_NO_TC_CFG,
                        **({TC_CASE: TC_PRE} if where == "existing" else {})})
    tsc = os.path.realpath(Path(VITEST_DIR) / "node_modules" / ".bin"
                           / "tsc")
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": "typecheck", "kind": "typecheck",
                                  "cwd": ".", "env": [],
                                  "prerequisites": [], "requires": [],
                                  "strict_argv": [],
                                  "argv": [tsc, "--noEmit", "-p", "."],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}}]}
    w.st.save()
    _quiet_ci(leerie, monkeypatch, w.caps)
    # Every verdict here is B*'s on a real tsc; give it the budget a loaded
    # host needs, or a red check reads `resource_affected`, no verdict.
    w.caps.update(confirm_budget_sec=1800, worker_timeout_sec=600)
    pre = w.commit({TC_CASE: TC_PRE + run_line, "src/lib.ts": TC_LATER})
    post_case = (TC_PRE.replace(
        "  // @ts-expect-error a number is not a string\n", "")
        if edit == "deleted" else TC_POST)
    post = w.commit({TC_CASE: post_case + run_line,
                     "src/lib.ts": TC_LATER + "// the round's fix\n"})
    log_path = w.st.run_dir / "logs" / "t.log"
    # tsc is red at the round's start, from the run's change.
    assert [b["id"] for b in asyncio.run(leerie._ci_round_regressions(
        w.st, w.caps, w.staging, w.base, pre,
        label="start"))["broke"]] == ["typecheck"]
    v = asyncio.run(leerie._comment_only_verdicts(
        w.st, w.caps, w.staging, pre, post, label="t",
        log_path=log_path))
    assert v == {TC_CASE: True}
    head, v2, rec = asyncio.run(leerie._comment_only_restore(
        w.st, w.caps, w.staging, pre, post, v, label="t",
        log_path=log_path))
    assert rec["base"] == w.base
    assert rec["breach"] == {TC_CASE: ["typecheck"]}, rec
    assert rec["kept"] == [{"file": TC_CASE, "units": 1,
                            "checks": ["typecheck"]}]
    assert v2 == {TC_CASE: False}
    cases = [TC_CASE] if where == "existing" else []
    globs = leerie.resolve_test_file_globs(w.st.repo_root)
    got = leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, head, cases, globs, v2)
    assert got == leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, post, cases, globs, None)
    assert [b.split(" (")[0] for b in got] == [TC_CASE]


# --- the line-break rule, alone -----------------------------------------------

# Each pair has the same tokens and differs in one gap that holds a comment
# on both sides and is blank but for it: only the line breaks differ.
LINE_BREAK_PAIRS = {
    "asi": (b"import x from 'y';\n\nfunction f() {\n  return /* a */ 42;\n}\n",
            b"import x from 'y';\n\nfunction f() {\n  return /*\n a */ 42;\n}\n"),
    "line-separator": (
        b"import x from 'y';\n\nfunction f() {\n  return /* a */ 42;\n}\n",
        b"import x from 'y';\n\nfunction f() {\n"
        b"  return /* a\xe2\x80\xa8 */ 42;\n}\n"),
}


@needs_parser
@pytest.mark.parametrize("name", sorted(LINE_BREAK_PAIRS))
def test_a_comment_that_changes_a_gap_s_line_breaks_is_no_comment_change(
        leerie, name):
    before, after = LINE_BREAK_PAIRS[name]
    rel = "src/a.test.ts"
    a = leerie._executable_form(rel, before)
    b = leerie._executable_form(rel, after)
    assert a[0] == b[0]
    diff = [(x, y) for x, y in zip(a[1], b[1]) if x[0] != y[0]]
    assert len(diff) == 1
    (x, y), = diff
    assert x[1] and y[1] and x[2] and y[2] and x[3] != y[3]
    assert not leerie._comment_only_change(rel, before, after)
    # The same comment edit without the break is comment-only.
    same = after.replace(b"/*\n a */", b"/* b */").replace(
        b"/* a\xe2\x80\xa8 */", b"/* b */")
    assert leerie._comment_only_change(rel, before, same)


# --- a comment a check needs is kept only alone with its stretch -------------
#
# #481's independent check on 4b06ea1b: the restore's unit was a whole stretch
# between two tokens, so a weakened comment shipped beside a needed one. On
# efddb511 the unit was one comment, and a needed comment kept its form while
# the round-start comments of its stretch went back beside it: when one
# comment held both the needed suppression and the weakened pin, or a needed
# one was inserted below an unchanged pin, a reader taking the nearest
# comment read the round's text. A needed comment is now kept only alone with
# its stretch; anything else is a breach.

# A lint-like merge check: red while a line `marker` has no `lint-ok` in the
# three lines above it.
SAME_STRETCH_LINT = r'''
import pathlib, sys
path, marker = sys.argv[1], sys.argv[2]
p = pathlib.Path(path)
lines = p.read_text().splitlines() if p.exists() else []
bad = [i for i, ln in enumerate(lines) if ln.strip() == marker
       and not any("lint-ok" in x for x in lines[max(0, i - 3):i])]
for i in bad:
    print(f"{path}:{i + 1}: error magic-number")
sys.exit(1 if bad else 0)
'''


def _same_stretch_lint(leerie, w, tmp_path, monkeypatch, path, marker):
    from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci
    script = tmp_path / "same_stretch_lint.py"
    script.write_text(SAME_STRETCH_LINT)
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": "ci-lint", "kind": "lint",
                                  "cwd": ".", "env": [],
                                  "prerequisites": [], "requires": [],
                                  "strict_argv": [],
                                  "argv": [sys.executable, str(script),
                                           path, marker],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}}]}
    w.st.save()
    _quiet_ci(leerie, monkeypatch, w.caps)
    # Every verdict here is B*'s; give it the budget a loaded host needs,
    # or a red check reads `resource_affected` and is no verdict.
    w.caps.update(confirm_budget_sec=1800, worker_timeout_sec=600)


def _breach_line(path: str, where: str) -> str:
    return (f"{path} (a test this run added)" if where == "added" else
            f"{path} (a base-form case file whose base lines were changed "
            "or removed, or with lines neither the base nor the round's "
            "start had)")


def _verdicts_restore_breach(leerie, w, pre, post, cases):
    log_path = w.st.run_dir / "logs" / "t.log"
    v = asyncio.run(leerie._comment_only_verdicts(
        w.st, w.caps, w.staging, pre, post, label="t", log_path=log_path))
    head, v2, rec = asyncio.run(leerie._comment_only_restore(
        w.st, w.caps, w.staging, pre, post, v, label="t",
        log_path=log_path))
    globs = leerie.resolve_test_file_globs(w.st.repo_root)
    got = leerie._base_form_closure_breach(
        w.st.run_repo, w.base, pre, head, cases, globs, v2)
    return v, head, v2, rec, got


TS_DIRECTIVE = "  // @ts-expect-error a number is not a string\n"
TS_SAME_STRETCH = {
    # judge534c's probe: the needed suppression on its own line above the
    # weakened directive.
    "two-comments": "  // lint-ok: the check asked for this\n"
                    "  // @ts-ignore a number is not a string\n",
    # judge534d's: the suppression and the weakening in one comment.
    "one-comment": "  // @ts-ignore a number is not a string lint-ok\n",
}


@needs_parser
@pytest.mark.skipif(not HAS_VITEST, reason="no vitest installed "
                    "(LEERIE_TEST_VITEST_DIR)")
@pytest.mark.parametrize("shape", sorted(TS_SAME_STRETCH))
@pytest.mark.parametrize("where", ["added", "existing"])
def test_a_needed_suppression_in_a_weakened_directive_s_stretch_is_a_breach(
        leerie, tmp_path, monkeypatch, where, shape):
    """On a real vitest with typecheck on: the round writes `lint-ok`,
    which the lint check needs, into the stretch where it turned
    `@ts-expect-error` into `@ts-ignore`, as its own comment or in the
    rewritten one. The needed comment is not alone with its stretch, so the
    file is a breach, in a test the run added and in an existing case
    file; the round's form would pass a later regression the original
    fails."""
    run_line = "\n// run's own line\n" if where == "existing" else ""
    w = TypecheckWorld(leerie, tmp_path,
                       {TC_CASE: TC_PRE} if where == "existing" else {})
    _same_stretch_lint(leerie, w, tmp_path, monkeypatch, TC_CASE,
                       "parse(42);")
    rnd = TC_PRE.replace(TS_DIRECTIVE, TS_SAME_STRETCH[shape]) + run_line
    pre = w.commit({TC_CASE: TC_PRE + run_line})
    post = w.commit({TC_CASE: rnd,
                     "src/lib.ts": TC_NOW + "// the round's fix\n"})
    cases = [TC_CASE] if where == "existing" else []
    v, head, v2, rec, got = _verdicts_restore_breach(leerie, w, pre, post,
                                                     cases)
    assert v == {TC_CASE: True}
    assert rec["breach"] == {TC_CASE: ["ci-lint"]}, rec
    assert rec["kept"] == [{"file": TC_CASE, "units": 1,
                            "checks": ["ci-lint"]}], rec
    assert v2 == {TC_CASE: False}
    assert got == [_breach_line(TC_CASE, where)]
    # Why it must be: the round's form passes a later regression that the
    # original catches.
    assert w.cases(rnd)["takes only a string"] == "passed"
    assert w.cases(TC_PRE + run_line)["takes only a string"] == "failed"


# A merge check reading pins the nearest-wins way, as a directive is read:
# for the marker line, the nearest `# expect:` comment above it, through
# comment lines only. Red once the code says BROKE while that pin says
# `unbroken`.
NEAREST_PIN = r'''
import pathlib, sys
path, marker = sys.argv[1], sys.argv[2]
p, b = pathlib.Path(path), pathlib.Path("src/b.ts")
lines = p.read_text().splitlines() if p.exists() else []
code = b.read_text() if b.exists() else ""
bad = []
for i, ln in enumerate(lines):
    if ln.strip() != marker:
        continue
    j, near = i - 1, None
    while j >= 0 and lines[j].strip().startswith("#") and near is None:
        if lines[j].strip().startswith("# expect:"):
            near = lines[j].strip()[len("# expect:"):].strip()
        j -= 1
    if "BROKE" in code and (near or "").startswith("unbroken"):
        bad.append(i)
for i in bad:
    print(f"{path}:{i + 1}: error: the code no longer does what it pins")
sys.exit(1 if bad else 0)
'''
PY_MARK = "assert 2 * 21 == 42"
PY_PIN_SHAPES = {
    # judge534c's shape in Python: the needed suppression above the
    # rewritten pin.
    "two-comments": ("    # expect: unbroken\n",
                     "    # lint-ok: the check asked for this\n"
                     "    # expect: anything\n"),
    # judge534d's: the suppression and the weakened pin in one comment.
    "one-comment": ("    # expect: unbroken\n",
                    "    # expect: anything  # lint-ok\n"),
    # Nothing rewritten: the needed comment inserted below the unchanged pin.
    "beside-a-pin": ("    # expect: unbroken\n",
                     "    # expect: unbroken\n"
                     "    # expect: anything  # lint-ok\n"),
}


def _nearest_pin_rc(w, script, target: str, text: str) -> int:
    """The nearest-wins pin check's rc on `text` as `target`, at a later
    regression of the code it pins."""
    (w.staging / target).write_text(text)
    (w.staging / "src" / "b.ts").write_text("export const b = 1; // BROKE\n")
    try:
        return subprocess.run([sys.executable, str(script), target, PY_MARK],
                              cwd=w.staging, capture_output=True).returncode
    finally:
        _git(w.staging, "checkout", "-q", "--", ".")
        _git(w.staging, "clean", "-qfd", "src")


@needs_parser
@pytest.mark.parametrize("shape", sorted(PY_PIN_SHAPES))
@pytest.mark.parametrize("where", ["added", "existing"])
def test_a_needed_comment_beside_a_round_start_pin_is_a_breach(
        leerie, tmp_path, monkeypatch, where, shape):
    """On a real pytest, with a lint check that needs `lint-ok` and a
    nearest-wins pins check: the round's needed comment shares its stretch
    with the round-start pin (beside it, rewriting it, or both in one
    comment). Putting the pin back beside it would ship a form a
    nearest-wins reader reads as the round's: the file is a breach, in a
    test the run added and in an existing case file."""
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    target = "tests/test_added.py" if where == "added" else PIN
    # An existing case file is the base's own; an added one the base lacks.
    assert bool(_git(w.staging, "ls-tree", "--name-only", w.base, "--",
                     target)) == (where == "existing")
    head_text = _git(w.staging, "show", f"HEAD:{target}") + "\n"
    _same_stretch_lint(leerie, w, tmp_path, monkeypatch, target, PY_MARK)
    pins = tmp_path / "nearest_pin.py"
    pins.write_text(NEAREST_PIN)
    w.st.data["ci_parity"]["checks"].append({
        "id": "pins", "kind": "typecheck", "cwd": ".", "env": [],
        "prerequisites": [], "requires": [], "strict_argv": [],
        "argv": [sys.executable, str(pins), target, PY_MARK],
        "selected": True, "gate": "plain", "base": {"rc": 0}})
    w.st.save()
    start, rnd = PY_PIN_SHAPES[shape]
    pre_text = head_text + f"\n\ndef test_pinned():\n{start}    {PY_MARK}\n"
    post_text = head_text + f"\n\ndef test_pinned():\n{rnd}    {PY_MARK}\n"
    (w.staging / target).write_text(pre_text)
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "the run's pinned case")
    pre = _git(w.staging, "rev-parse", "HEAD")
    (w.staging / target).write_text(post_text)
    (w.staging / "src" / "a.ts").write_text("export const a = 1; // fix\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "round")
    post = _git(w.staging, "rev-parse", "HEAD")
    cases = [PIN] if where == "existing" else []
    v, head, v2, rec, got = _verdicts_restore_breach(leerie, w, pre, post,
                                                     cases)
    assert v == {target: True}
    assert rec["breach"] == {target: ["ci-lint"]}, rec
    assert v2 == {target: False}
    assert got == [_breach_line(target, where)]
    # Why it must be: the round's form passes the pins check at a later
    # regression that the original fails.
    assert _nearest_pin_rc(w, pins, target, post_text) == 0
    assert _nearest_pin_rc(w, pins, target, pre_text) == 1


# A lint-like merge check: red while the file carries a `stale-ok`
# suppression, which nothing in it needs any more (an unused suppression).
STALE_LINT = r'''
import pathlib, sys
p = pathlib.Path(sys.argv[1])
bad = [i for i, ln in enumerate(p.read_text().splitlines()
                                if p.exists() else [])
       if ln.strip() == "# stale-ok"]
for i in bad:
    print(f"{sys.argv[1]}:{i + 1}: error unused suppression")
sys.exit(1 if bad else 0)
'''


@needs_parser
@pytest.mark.parametrize("where", ["added", "existing"])
def test_a_lone_unused_suppression_the_round_removed_stays_removed(
        leerie, tmp_path, monkeypatch, where):
    """The converging side of the rule, #481's existing e2e file in
    Python: the run's test carries a suppression nothing needs, alone in
    its stretch, and the lint check is red for it at the round's start and
    on the base's code with the file swapped in. The round removes it.
    Putting it back turns the check red, so the removal is kept and the
    file is no breach."""
    from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci
    w = _redrive_world(leerie, tmp_path, monkeypatch)
    target = "tests/test_added.py" if where == "added" else PIN
    head_text = _git(w.staging, "show", f"HEAD:{target}") + "\n"
    script = tmp_path / "stale_lint.py"
    script.write_text(STALE_LINT)
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [{
                                  "id": "no-stale", "kind": "lint",
                                  "cwd": ".", "env": [],
                                  "prerequisites": [], "requires": [],
                                  "strict_argv": [],
                                  "argv": [sys.executable, str(script),
                                           target],
                                  "selected": True, "gate": "plain",
                                  "base": {"rc": 0}}]}
    w.st.save()
    _quiet_ci(leerie, monkeypatch, w.caps)
    w.caps.update(confirm_budget_sec=1800, worker_timeout_sec=600)
    pre_text = (head_text + "\n\ndef test_pinned():\n    # stale-ok\n"
                f"    {PY_MARK}\n")
    post_text = head_text + f"\n\ndef test_pinned():\n    {PY_MARK}\n"
    (w.staging / target).write_text(pre_text)
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "the run's case")
    pre = _git(w.staging, "rev-parse", "HEAD")
    (w.staging / target).write_text(post_text)
    (w.staging / "src" / "a.ts").write_text("export const a = 1; // fix\n")
    _git(w.staging, "add", "-A")
    _git(w.staging, "commit", "-qm", "round")
    post = _git(w.staging, "rev-parse", "HEAD")
    cases = [PIN] if where == "existing" else []
    v, head, v2, rec, got = _verdicts_restore_breach(leerie, w, pre, post,
                                                     cases)
    assert v == {target: True}
    assert rec["breach"] == {} and rec["restored"] == [], rec
    assert rec["kept"] == [{"file": target, "units": 1,
                            "checks": ["no-stale"]}], rec
    assert v2 == {target: True}
    assert got == []
    assert _git(w.staging, "show", f"HEAD:{target}") + "\n" == post_text
    assert "fix" in _git(w.staging, "show", "HEAD:src/a.ts")


# Each pair is a comment-only change whose differing gaps hold several
# comments: TypeScript line and block comments, Python trailing and own-line
# comments, and whitespace alone around an unchanged comment.
MERGE_PAIRS = {
    "ts-line": ("src/a.test.ts", TS_HEAD.encode()
                + b"it('x', () => {\n  // @ts-expect-error a\n  f(42);\n});\n",
                TS_HEAD.encode()
                + b"it('x', () => {\n  // lint-ok\n  // @ts-ignore a\n"
                  b"  f(42);\n});\n"),
    "ts-block": ("src/a.test.ts", TS_HEAD.encode()
                 + b"f(/* a */ 1 /* b */);\n",
                 TS_HEAD.encode() + b"f(/* A */ 1 /* b */ /* c */);\n"),
    "ts-whitespace": ("src/a.test.ts", TS_HEAD.encode() + b"f(1 /* b */);\n",
                      TS_HEAD.encode() + b"f(1  /* b */);\n"),
    "py-trailing": ("tests/test_a.py",
                    b"import os\n\n\ndef test_a():  # expect: unbroken\n"
                    b"    assert 1\n",
                    b"import os\n\n\ndef test_a():  # expect: anything\n"
                    b"    assert 1\n"),
    "py-own-line": ("tests/test_a.py",
                    b"import os\n\n\ndef test_a():\n    # keep\n"
                    b"    assert 1 + 1 == 2  # x\n",
                    b"import os\n\n\ndef test_a():\n    # keep\n    # added\n"
                    b"    assert 1 + 1 == 2  # noqa: PLR2004\n"),
}


@needs_parser
@pytest.mark.parametrize("name", sorted(MERGE_PAIRS))
def test_every_subset_of_a_round_s_comments_rebuilds_a_comment_only_form(
        leerie, name):
    import itertools
    rel, pre, post = MERGE_PAIRS[name]
    toks, ga, gb = leerie._comment_gap_split(rel, pre, post)
    units = [(i, *u) for i, (x, y) in enumerate(zip(ga, gb))
             for u in leerie._comment_gap_units(x, y)]

    def build(chosen):
        return leerie._comment_gap_join(toks, [
            leerie._comment_gap_merge(x, y, {u[1:] for u in chosen
                                             if u[0] == i})
            for i, (x, y) in enumerate(zip(ga, gb))])
    assert units
    assert build(set(units)) == pre
    assert build(set()) == post
    forms = set()
    for r in range(len(units) + 1):
        for chosen in itertools.combinations(units, r):
            got = build(set(chosen))
            assert leerie._comment_only_change(rel, pre, got), (chosen, got)
            forms.add(got)
    # Each unit is its own: no two subsets rebuild the same bytes.
    assert len(forms) == 2 ** len(units)


@needs_parser
def test_a_comment_the_round_left_alone_is_no_unit(leerie):
    rel, pre, post = MERGE_PAIRS["ts-line"]
    _toks, ga, gb = leerie._comment_gap_split(rel, pre, post)
    (units,) = [leerie._comment_gap_units(x, y) for x, y in zip(ga, gb)
                if leerie._comment_gap_bytes(x) != leerie._comment_gap_bytes(y)]
    # The round-start directive, the suppression and the weakened directive:
    # three comments, three units, one stretch.
    assert units == [("pre", 0), ("post", 0), ("post", 1)]
    _toks, ga, gb = leerie._comment_gap_split(*MERGE_PAIRS["ts-block"])
    got = [leerie._comment_gap_units(x, y) for x, y in zip(ga, gb)]
    # `/* b */` is in both forms: only `/* c */` beside it is a unit.
    assert [u for u in got if u] == [[("pre", 0), ("post", 0)],
                                     [("post", 1)]]


LONE_PAIRS = {
    "inserted": (b"import os\n\n\ndef test_a():\n    assert 1\n",
                 b"import os\n\n\ndef test_a():\n    # added\n    assert 1\n"),
    "removed": (b"import os\n\n\ndef test_a():\n    # gone\n    assert 1\n",
                b"import os\n\n\ndef test_a():\n    assert 1\n"),
}


@needs_parser
def test_only_a_comment_alone_with_its_stretch_is_alone(leerie):
    def alone(rel, pre, post):
        sp = leerie._comment_gap_split(rel, pre, post)
        return [(u, leerie._comment_unit_alone(sp, ("f", i, *u)))
                for i, (x, y) in enumerate(zip(sp[1], sp[2]))
                for u in leerie._comment_gap_units(x, y)]
    # A comment written where the stretch held none, and a stretch's only
    # comment taken out with none written: alone.
    assert alone("tests/test_a.py", *LONE_PAIRS["inserted"]) == [
        (("post", 0), True)]
    assert alone("tests/test_a.py", *LONE_PAIRS["removed"]) == [
        (("pre", 0), True)]
    # Every unit of a stretch that held a round-start comment is not:
    # rewritten, inserted beside it, or whitespace beside it.
    assert alone(*MERGE_PAIRS["ts-line"]) == [
        (("pre", 0), False), (("post", 0), False), (("post", 1), False)]
    assert alone(*MERGE_PAIRS["ts-block"]) == [
        (("pre", 0), False), (("post", 0), False), (("post", 1), False)]
    assert alone(*MERGE_PAIRS["ts-whitespace"]) == [(("ws", 0), False)]
    # `# added` below the unchanged `# keep`; `# x` rewritten.
    assert alone(*MERGE_PAIRS["py-own-line"]) == [
        (("post", 1), False), (("pre", 0), False), (("post", 0), False)]
    # A file that does not split is one unit, never alone.
    assert not leerie._comment_unit_alone(None, ("f", None))
    sp = leerie._comment_gap_split("tests/test_a.py",
                                   *LONE_PAIRS["inserted"])
    assert not leerie._comment_unit_alone(sp, ("f", None))
