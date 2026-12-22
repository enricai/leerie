"""A test whose imports reach no production file is coupled to every change,
whatever its text names, and never narrowed by name (DESIGN §9 *A command the
task forbids*, §8 *A change's reach is never guessed*; #605).

Barnacle #920 (run b13-891): the task forbade `npm test`, so the scoped
replacement ran the tests of what changed. The run added a bare request to a
source file. The repository's redirect guard walks `src/`, imports nothing of
the product, and keeps an allowlist naming the production files it exempts,
none of them changed. Two rules dropped it:

- the coupling read the allowlist as the files the guard reads, so a change to
  any other file coupled it to nothing;
- the name narrowing read the guard's `out.push(...)` as a reference to a
  production definition named `push`, and dropped it even when coupled.

These run the real `_coupled_test_files`, `_name_coupled_tests`,
`_change_reach` and `_measure_axes` (only the command run itself stubbed) over
a real git tree shaped like that one.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_out as _git
from tests.test_forbidden_commands import SUITE, _measure_st, _stub_measure

CHANGED = "src/scraper/request-step.ts"
GUARD = "src/scraper/redirect-follow.guard.test.ts"


def _guard(allowlisted: str) -> str:
    """A tree-scanning guard: imports nothing of the product, walks `src`,
    exempts the files its allowlist names, and holds `push` (`out.push`)."""
    return (
        'import { readdirSync, readFileSync, statSync } from "node:fs";\n'
        'import { join } from "node:path";\n'
        'import { expect, it } from "vitest";\n'
        "const ALLOWLIST: Record<string, string> = {\n"
        f'  "{allowlisted}": "installs the dispatcher; not a request site",\n'
        "};\n"
        "function walk(dir: string, out: string[] = []): string[] {\n"
        "  for (const name of readdirSync(dir)) {\n"
        "    const p = join(dir, name);\n"
        "    if (statSync(p).isDirectory()) walk(p, out);\n"
        "    else if (!name.endsWith('.test.ts')) out.push(p);\n"
        "  }\n"
        "  return out;\n"
        "}\n"
        'it("no bare request outside the allowlist", () => {\n'
        '  const bad = walk("src").filter((f) => !(f in ALLOWLIST))\n'
        "    .filter((f) => /\\bfetch\\(/.test(readFileSync(f, 'utf8')));\n"
        "  expect(bad).toEqual([]);\n"
        "});\n")


def _repo(tmp_path, allowlisted: str):
    root = tmp_path / "repo"
    files = {
        ".leerie/config.toml": 'test = "pnpm run test"\n',
        "vitest.config.ts": "export default {};\n",
        "package.json": '{"scripts": {"test": "vitest run"}}\n',
        "src/lib/http.ts": "export const dispatcher = 1;\n",
        # A production definition sharing the guard's word `push`.
        "src/lib/queue.ts": ("export function push(q: number[], v: number) "
                             "{\n  q.unshift(v);\n}\n"),
        "src/lib/queue.test.ts": 'import { push } from "./queue";\n',
        CHANGED: "export function requestStep() {\n  return 1;\n}\n",
        "src/scraper/request-step.test.ts":
            'import { requestStep } from "./request-step";\n',
        GUARD: _guard(allowlisted),
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "base")
    base = _git(root, "rev-parse", "HEAD")
    # The run's change: a bare request in a file the allowlist does not name.
    (root / CHANGED).write_text(
        "export function requestStep() {\n"
        '  return fetch("https://example.com/x");\n}\n')
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam",
         "change")
    return root, base, _git(root, "rev-parse", "HEAD")


def test_a_guard_naming_other_files_is_coupled_to_the_change(leerie,
                                                              tmp_path):
    """Its allowlist names `src/lib/http.ts`; the change is elsewhere."""
    root, _b, head = _repo(tmp_path, "src/lib/http.ts")
    leerie._SOURCE_GRAPHS.clear()
    got = leerie._coupled_test_files(root, head, [CHANGED])
    assert got == {GUARD: [CHANGED],
                   "src/scraper/request-step.test.ts": [CHANGED]}


def test_a_guard_naming_other_files_is_reached_by_the_change(leerie,
                                                             tmp_path):
    """The ledger never carries the guard's pass past the change."""
    root, _b, head = _repo(tmp_path, "src/lib/http.ts")
    leerie._SOURCE_GRAPHS.clear()
    assert leerie._change_reach(root, head, [CHANGED]) == (
        {GUARD, "src/scraper/request-step.test.ts"}, [])


def test_the_scoped_replacement_runs_the_guard(leerie, tmp_path, monkeypatch):
    """The consumer: a forbidden suite's replacement measures the guard, and
    still leaves out the test no change reaches."""
    root, base, _h = _repo(tmp_path, "src/lib/http.ts")
    leerie._SOURCE_GRAPHS.clear()
    ran = _stub_measure(leerie, monkeypatch)
    st = _measure_st(leerie, root, base, {"process_constraints": {
        "entries": SUITE}})
    res = asyncio.run(leerie._measure_axes(
        str(root), {"tests": "pnpm run test"}, st,
        dict(leerie.DEFAULT_CAPS), log_path=tmp_path / "l.log",
        verbosity="quiet", memo=False))
    (cmd,) = ran
    words = cmd.split()
    assert GUARD in words
    assert "src/scraper/request-step.test.ts" in words
    assert "src/lib/queue.test.ts" not in words
    rep = res["tests"]["scoped_replacement"]
    assert rep["files"] == [GUARD, "src/scraper/request-step.test.ts"]
    assert rep["coupled"][GUARD] == [CHANGED]


@pytest.mark.skipif(not HAS_TREESITTER,
                    reason="the name narrowing reads definitions with "
                           "tree-sitter")
def test_a_word_the_guard_shares_with_the_product_never_narrows_it(
        leerie, tmp_path):
    """Its allowlist names the changed file, so it is coupled either way;
    its `out.push` matches the production definition `push`, which the
    change does not touch. Importing nothing of the product, it references
    none of it: it stays coupled."""
    root, base, head = _repo(tmp_path, CHANGED)
    leerie._SOURCE_GRAPHS.clear()
    # The premise: the guard's words do include a product definition.
    g = leerie._js_source_graph(root, head)
    assert "push" in (leerie._code_identifiers(GUARD, g["src"][GUARD])
                      & leerie._product_definitions([g], None))
    got = leerie._name_coupled_tests(root, base, head, [CHANGED])
    assert got[GUARD] == [CHANGED]
    assert "src/lib/queue.test.ts" not in got
