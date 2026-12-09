"""A probe written with the repository's own test harness is not coupled
(DESIGN §8 *Delivery detection*, *Code decides whether a falsifier
demonstrated anything*; #929).

The code under test hands script text to an external driver's evaluate
call; the repository's tests fake that driver by running the string with
`vm`, through a shared test double whose name is not harness-shaped. A
probe in that idiom that fails 3 of 3 under B* was discarded as
`R2 runInNewContext; R2 vm; R3 makeFake<X> from <x>-fake.ts`, so its item
shipped `met`. Covered here, on the real code path:

- the real facts script (`scripts/test-case-facts.cjs`, in a held-out
  sandbox, as a run reads a probe) tells an evaluation of what the code
  handed a fake (`runtime_evals`) from one of the tree's text (`evals`);
- the real policy (`_falsifier_coupling`) over a real repository reads the
  base's harness modules from its import graph (`_coupling_base_harness`),
  whatever their names, and never a module the run added;
- `_falsifier_gates`, run for real on a probe confirmed under B*, passes
  the run's base, so such a probe is confirmed.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.test_delivery_detection import (ITEM, PROBE_REL, PROBE_SRC,
                                           _all_grants, _checkout, _claim,
                                           _facts_for, _git, _held,
                                           _placed, _placed_facts, _repo,
                                           _st, _ts_dir)

needs_ts = pytest.mark.skipif(
    _ts_dir() is None, reason="node or the typescript package unavailable")

# The base: production code that hands script text to a driver, a production
# importer of it, a shared test double named `page-fake.ts` (no harness path
# shape) imported by two existing tests, a helper only that double imports,
# and a production module whose test-only export a probe must not assert on.
BASE_FILES = {
    "src/scrape.ts": (
        "export async function scrape(page: { evaluate(s: string): unknown }) {\n"
        "  return page.evaluate('document.title');\n}\n"),
    "src/app.ts": "import { scrape } from './scrape';\nexport const run = scrape;\n",
    "src/page-fake.ts": (
        "import { tag } from './page-fake-tag';\n"
        "export function makeFakePage<T>(driver: T): T { return tag(driver); }\n"),
    "src/page-fake-tag.ts": "export function tag<T>(x: T): T { return x; }\n",
    "src/lib.ts": ("export function publicFn() { return 1; }\n"
                   "export function internalHelper() { return 2; }\n"),
    "src/use.ts": "import { publicFn } from './lib';\nexport const v = publicFn();\n",
    "src/a.test.ts": ("import { makeFakePage } from './page-fake';\n"
                      "import { scrape } from './scrape';\n"
                      "import { internalHelper } from './lib';\n"),
    "src/b.test.ts": "import { makeFakePage } from './page-fake';\n",
}
# Added by the run, after the base: a double only the run's new test imports.
RUN_FILES = {
    "src/late-fake.ts": "export function makeLate<T>(d: T): T { return d; }\n",
    "src/late.test.ts": "import { makeLate } from './late-fake';\n",
}


def _ts_repo(root: Path) -> tuple[Path, str, str]:
    """A repository with BASE_FILES at its base commit and RUN_FILES on top:
    (repo, base sha, final sha)."""
    repo = root / "r"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    for files in (BASE_FILES, RUN_FILES):
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c")
        if files is BASE_FILES:
            base = _git(repo, "rev-parse", "HEAD")
    return repo, base, _git(repo, "rev-parse", "HEAD")


def test_the_base_harness_is_read_from_imports_not_names(leerie, tmp_path):
    """Test files import it and nothing else but such a module does: the
    double and the helper only it imports, never a module production code
    imports, and never one the run added."""
    repo, base, final = _ts_repo(tmp_path)
    assert leerie._coupling_base_harness(repo, base) == {
        "src/page-fake.ts", "src/page-fake-tag.ts"}
    # At the final commit the run's own double would be one; the base rule
    # never reads the final commit's tests.
    assert "src/late-fake.ts" in leerie._coupling_base_harness(repo, final)
    assert leerie._coupling_base_harness(repo, None) == frozenset()


# The issue's idiom, and the shapes around it. Each case: (`evals`,
# `runtime_evals`) the facts script reports.
PROBE = """\
import vm from 'node:vm';
import { readFileSync } from 'node:fs';
import { makeFakePage } from '../src/page-fake';
import { scrape } from '../src/scrape';

const doc = { title: 'Home' };
const driver = {
  evaluate: async (script: string) => vm.runInNewContext(script, { document: doc }),
};
const serialising = {
  evaluate: (fn: string | Function, ...args: unknown[]) => {
    const src = typeof fn === 'string' ? fn : `(${fn.toString()})(...${JSON.stringify(args)})`;
    return vm.runInNewContext(src, { document: doc });
  },
};
class FakePage { evaluate(s: string) { return new vm.Script(s).runInNewContext({ document: doc }); } }
const SRC = 'document.title';
function evalIt(s: string) { return vm.runInNewContext(s, {}); }
const own = { evaluate: (s: string) => vm.runInNewContext(s, {}) };

describe('scrape', () => {
  it('reads the title through the shared double', async () => {
    expect(await scrape(makeFakePage(driver))).toBe('Welcome');
  });
  it('reads the title through a serialising fake', async () => {
    expect(await scrape(serialising)).toBe('Welcome');
  });
  it('reads the title through a fake class', async () => {
    expect(await scrape(new FakePage())).toBe('Welcome');
  });
  it('reads the title through a mock wrapper', async () => {
    const evaluate = vi.fn((s: string) => vm.runInNewContext(s, { document: doc }));
    expect(await scrape({ evaluate })).toBe('Welcome');
  });
  it('runs its own driver', async () => {
    await scrape(own);
    expect(own.evaluate(SRC)).toBe('Welcome');
  });
  it('evaluates through a helper it calls', () => {
    expect(evalIt(SRC)).toBe('Welcome');
  });
  it('evaluates a source file', () => {
    expect(vm.runInNewContext(readFileSync('src/scrape.ts', 'utf8'))).toBe('Welcome');
  });
  it('evaluates a literal', () => {
    expect(new vm.Script('1 + 1').runInThisContext()).toBe(2);
  });
  it('hands vm itself over', async () => {
    expect(await scrape({ evaluate: vm } as never)).toBe('Welcome');
  });
  it('joins a probe constant to the script', async () => {
    const page = { evaluate: (s: string) => vm.runInNewContext(s + SRC, {}) };
    expect(await scrape(page)).toBe('Welcome');
  });
  it('builds a fake no code receives', () => {
    const page = { evaluate: (s: string) => vm.runInNewContext(s, {}) };
    expect(page).toBeTruthy();
  });
});
"""
FACTS_CASES = {
    "reads the title through the shared double": ([], ["runInNewContext"]),
    "reads the title through a serialising fake": ([], ["runInNewContext"]),
    "reads the title through a fake class": ([], ["Script"]),
    "reads the title through a mock wrapper": ([], ["runInNewContext"]),
    "runs its own driver": (["runInNewContext"], []),
    "evaluates through a helper it calls": (["runInNewContext"], []),
    "evaluates a source file": (["runInNewContext"], []),
    "evaluates a literal": (["Script"], []),
    "hands vm itself over": (["vm"], []),
    "joins a probe constant to the script": (["runInNewContext"], []),
    "builds a fake no code receives": (["runInNewContext"], []),
}


def _facts(leerie, tmp_path: Path, case: str) -> dict:
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)
    os.symlink(_ts_dir(), tree / "node_modules" / "typescript")
    probe = tmp_path / "probe-src.test.ts"
    probe.write_text(PROBE)
    facts = _placed_facts(leerie, tmp_path, tree, probe, "probe/x.test.ts",
                          f"scrape {case}")
    assert facts.get("title") == case, facts
    return facts


@needs_ts
@pytest.mark.parametrize("case", sorted(FACTS_CASES))
def test_an_evaluation_of_what_the_code_handed_over_is_behaviour(
        leerie, tmp_path, case):
    facts = _facts(leerie, tmp_path, case)
    evals, runtime = FACTS_CASES[case]
    assert (facts["evals"], facts["runtime_evals"]) == (evals, runtime)
    assert "vm_import" not in facts


def _coupling(leerie, facts: dict, repo: Path, sha: str, base: str | None):
    return _held(leerie, leerie._falsifier_coupling, facts, "probe/x.test.ts",
                 repo, sha, "the page title reads Welcome", base=base,
                 tree=repo, grants=_all_grants(leerie))


@needs_ts
def test_the_issues_probe_is_not_coupled(leerie, tmp_path, monkeypatch):
    """The issue's probe, its facts read by the real script, judged by the
    real policy over a repository whose base holds the double: clean. The
    same facts without the base (before any run branch is cut) still read
    the double's symbol as test-only — the base's graph is what decides."""
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path,
                   "reads the title through the shared double")
    repo, base, final = _ts_repo(tmp_path / "w")
    assert _coupling(leerie, facts, repo, final, base) == {
        "coupled": False, "reasons": []}
    assert _coupling(leerie, facts, repo, final, None) == {
        "coupled": True,
        "reasons": ["R3 makeFakePage from src/page-fake.ts"]}


@needs_ts
def test_a_source_file_evaluation_is_still_coupled(leerie, tmp_path,
                                                   monkeypatch):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, "evaluates a source file")
    repo, base, final = _ts_repo(tmp_path / "w")
    r = _coupling(leerie, facts, repo, final, base)
    assert r["coupled"] is True
    assert r["reasons"] == ["R1 readFileSync(src/scrape.ts)",
                            "R2 runInNewContext"]


@needs_ts
@pytest.mark.parametrize("spec,name,reasons", [
    # A production module's test-only export, though an existing test
    # imports it: still the subject only tests use.
    ("../src/lib", "internalHelper", ["R3 internalHelper from src/lib.ts"]),
    # A double the run added: only its new test imports it, and the base
    # had none, so its symbol reads as test-only.
    ("../src/late-fake", "makeLate", ["R3 makeLate from src/late-fake.ts"]),
    # The base's double and the helper only it imports. (`tag` is also
    # referenced in `page-fake.ts`, which `_coupling_referenced_elsewhere`
    # counts as a use, so this case pins the value and passes without the
    # base rule too; `makeFakePage` is the one it decides.)
    ("../src/page-fake", "makeFakePage", []),
    ("../src/page-fake-tag", "tag", []),
])
def test_r3_reads_harness_from_the_base(leerie, tmp_path, monkeypatch, spec,
                                        name, reasons):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    repo, base, final = _ts_repo(tmp_path)
    facts = {"reach_src": [], "reads": [], "execs": [], "evals": [],
             "imports": [{"spec": spec, "imported": name, "typeOnly": False}]}
    assert _coupling(leerie, facts, repo, final, base) == {
        "coupled": bool(reasons), "reasons": reasons}


# === _falsifier_gates, the probe confirmed under B* for real ===============

def _gate_env(leerie, tmp_path: Path):
    """The delivery tests' pytest repository with the TS base above at its
    base commit, the run's double on top: the probe (pytest) is confirmed
    under B* for real; its TS facts are the issue's, stubbed."""
    repo, _ = _repo(tmp_path)
    for files in (BASE_FILES, RUN_FILES):
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "c")
        if files is BASE_FILES:
            base = _git(repo, "rev-parse", "HEAD")
    head = _git(repo, "rev-parse", "HEAD")
    st = _st(leerie, tmp_path, repo, base)
    lane = _checkout(leerie, st, "falsifier-lane0", head, writer="falsifier")
    confirm = _checkout(leerie, st, "falsifier-confirm", head, writer=None)
    p = lane / PROBE_REL
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(PROBE_SRC)
    return st, lane, confirm, head


@needs_ts
@pytest.mark.parametrize("module,name,confirmed", [
    ("page-fake", "makeFakePage", True),
    ("late-fake", "makeLate", False),
])
def test_a_probe_driving_through_the_bases_double_is_confirmed(
        leerie, tmp_path, monkeypatch, module, name, confirmed):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    st, lane, confirm, head = _gate_env(leerie, tmp_path)
    monkeypatch.setattr(
        leerie, "_probe_case_facts_placed",
        _placed(lambda tree, probe, case, **_kw: {
            **_facts_for(Path(probe).read_text()),
            "runtime_evals": ["runInNewContext"],
            "imports": [{"spec": f"../src/{module}", "imported": name,
                         "typeOnly": False}]}))
    out = asyncio.run(leerie._falsifier_gates(
        st, dict(leerie.DEFAULT_CAPS), res=_claim(), lane=lane,
        confirm_tree=confirm, sha=head, item_text=ITEM, acc_paths=set(),
        label="t"))
    assert out["gates"].get("fails_under_bstar") is True, out
    assert out["gates"]["not_coupled"] is confirmed, out
    assert out["confirmed"] is confirmed, out
    if not confirmed:
        assert out["coupling"]["reasons"] == [
            f"R3 {name} from src/{module}.ts"]
