"""A probe that loads, through a computed path, the module the code under
test generated is observing behaviour, not coupled (DESIGN §8 *Delivery
detection*, *Loading a module the exercised code wrote is behaviour*;
#997).

A run fixing a code generator had 11 samples, each failing 3 of 3 under B*
with every other gate passed, discarded as `R2 dynamic_import_nonliteral`:
each probe ran the generator's CLI, then loaded the module it wrote through
`` import(`…/<out>-${pid}/<module>.ts`) ``. The facts script put every
computed load in `evals`, its path dropped, and R2 coupled on any `evals`
entry. Covered here, on the real code path:

- the real facts script (in a held-out sandbox, as a run reads a probe)
  lists a computed `import()`/`require()` in `loads` with its literals and
  whether it is fresh, never in `evals`;
- the real policy (`_falsifier_coupling`) over a real repository judges a
  load as it judges a read: the run's output (written by the confirm runs,
  or inside a fresh directory) is not coupled, and a tracked source file
  reached through a template, a load with nothing written, or a path the
  probe's file writes itself still is;
- `_falsifier_gates`, run for real on a probe confirmed under B* whose
  confirm runs really write the loaded file, confirms it.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from tests.test_delivery_detection import (  # noqa: F401  (fixtures)
    GEN_ITEM, GEN_PROBE_REL, _all_grants, _claim, _facts_for, _git, _held,
    _placed, _placed_facts, _quiet_host, _ts_dir, gen_env)

needs_ts = pytest.mark.skipif(
    _ts_dir() is None, reason="node or the typescript package unavailable")

PROBE = """\
import { execSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

const OUT = 'gen-out';
const name = 'scrape';

describe('gen', () => {
  it('loads the module the generator wrote', async () => {
    execSync('node cli.js');
    const mod = await import(`./${OUT}-${process.pid}/client.ts`);
    expect(mod.body.items[0].field).toBe('caller value');
  });
  it('loads a source file through a template', async () => {
    const mod = await import(`../src/${name}.ts`);
    expect(mod.scrape).toBeDefined();
  });
  it('requires the module the generator wrote', () => {
    execSync('node cli.js');
    const mod = require(join(OUT, 'client.js'));
    expect(mod.body.items[0].field).toBe('caller value');
  });
  it('loads a module from a fresh directory', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'g-'));
    execSync(`node cli.js ${dir}`);
    const mod = await import(join(dir, 'client.mjs'));
    expect(mod.body.items[0].field).toBe('caller value');
  });
});
"""
# The same probe, one more case of which writes the generated path itself:
# the confirm runs run every case, so what is there may be the probe's.
PROBE_SELF_WRITE = PROBE.replace(
    "import { mkdtempSync } from 'node:fs';",
    "import { mkdtempSync, writeFileSync } from 'node:fs';").replace(
    "describe('gen', () => {",
    "describe('gen', () => {\n"
    "  it('plants the module', () => {\n"
    "    writeFileSync(`./${OUT}-1/client.ts`, 'export const body = 1;');\n"
    "    expect(1).toBe(1);\n"
    "  });")

# Each case: (its `loads`, as the real script reads them).
LOADS = {
    "loads the module the generator wrote": [
        {"fn": "import", "lits": ["./${}-${}/client.ts", "gen-out"],
         "fresh": False}],
    "loads a source file through a template": [
        {"fn": "import", "lits": ["../src/${}.ts", "scrape"],
         "fresh": False}],
    "requires the module the generator wrote": [
        {"fn": "require", "lits": ["gen-out", "client.js"], "fresh": False}],
    "loads a module from a fresh directory": [
        {"fn": "import", "lits": ["g-", "client.mjs"], "fresh": True}],
}


def _facts(leerie, tmp_path: Path, case: str, probe_src: str = PROBE
           ) -> dict:
    tree = tmp_path / "tree"
    (tree / "node_modules").mkdir(parents=True)
    os.symlink(_ts_dir(), tree / "node_modules" / "typescript")
    probe = tmp_path / "probe-src.test.ts"
    probe.write_text(probe_src)
    facts = _placed_facts(leerie, tmp_path, tree, probe, "probe/x.test.ts",
                          f"gen {case}")
    assert facts.get("title") == case, facts
    return facts


def _gen_repo(root: Path) -> tuple[Path, str]:
    """The generator's repository: its CLI and the source a probe must not
    load, and nothing under the per-process output directory."""
    repo = root / "w"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "scrape.ts").write_text("export const scrape = 1;\n")
    (repo / "cli.js").write_text("// writes gen-out-<pid>/client.ts\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    return repo, _git(repo, "rev-parse", "HEAD")


def _coupling(leerie, facts: dict, repo: Path, sha: str,
              written: set[str]) -> dict:
    return _held(leerie, leerie._falsifier_coupling, facts, "probe/x.test.ts",
                 repo, sha, "each declared field binds the body's paths",
                 base=None, tree=repo, grants=_all_grants(leerie),
                 written=frozenset(written))


@needs_ts
@pytest.mark.parametrize("case", sorted(LOADS))
def test_a_computed_load_is_listed_with_its_path(leerie, tmp_path,
                                                 monkeypatch, case):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, case)
    assert facts["evals"] == []
    assert facts["loads"] == LOADS[case]


GENERATED = {"gen-out-4242/client.ts", "gen-out/client.js"}


@needs_ts
@pytest.mark.parametrize("case,written,reasons", [
    # The issue's probe: the module the generator wrote to a per-process
    # directory is its output.
    ("loads the module the generator wrote", GENERATED, []),
    # Nothing written: the load may reach anything.
    ("loads the module the generator wrote", set(),
     ["R2 dynamic_import_nonliteral"]),
    # A tracked source file through a template: the tree's text.
    ("loads a source file through a template", GENERATED,
     ["R2 dynamic_import_nonliteral"]),
    ("requires the module the generator wrote", GENERATED, []),
    ("requires the module the generator wrote", set(),
     ["R2 require_nonliteral"]),
    # A fresh directory's file was made while the probe ran.
    ("loads a module from a fresh directory", set(), []),
])
def test_a_load_is_judged_by_where_it_leads(leerie, tmp_path, monkeypatch,
                                            case, written, reasons):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, case)
    repo, sha = _gen_repo(tmp_path)
    assert _coupling(leerie, facts, repo, sha, written) == {
        "coupled": bool(reasons), "reasons": reasons}


@needs_ts
def test_a_module_the_probe_itself_writes_is_still_coupled(
        leerie, tmp_path, monkeypatch):
    """Another case of the probe's file writes the loaded path: what the
    confirm runs left there may be the probe's own text, not the
    generator's."""
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, "loads the module the generator wrote",
                   PROBE_SELF_WRITE)
    assert facts["file_writes"] == [
        {"fn": "writeFileSync", "lits": ["./${}-1/client.ts", "gen-out"]}]
    repo, sha = _gen_repo(tmp_path)
    assert _coupling(leerie, facts, repo, sha, GENERATED) == {
        "coupled": True, "reasons": ["R2 dynamic_import_nonliteral"]}


# === _falsifier_gates, the probe confirmed under B* for real ===============
# The delivery tests' generator repository: the probe's confirm runs really
# write `out/schema.ts`; its TS facts load that path through a template.

def _gates(leerie, env, monkeypatch, loads: list[dict]) -> dict:
    monkeypatch.setattr(
        leerie, "_probe_case_facts_placed",
        _placed(lambda tree, probe, case, **_kw: {
            **_facts_for(Path(probe).read_text()), "loads": loads,
            "file_writes": [], "file_execs": []}))
    return asyncio.run(leerie._falsifier_gates(
        env.st, dict(leerie.DEFAULT_CAPS),
        res=_claim(probe_path=GEN_PROBE_REL,
                   case_name="test_schema_marks_note_optional",
                   assertion_quote="assert 'note?: string' in text",
                   item_span_quote="marks the note field optional"),
        lane=env.lane, confirm_tree=env.confirm, sha=env.head,
        item_text=GEN_ITEM, acc_paths=set(), label="t"))


def test_a_probe_loading_what_its_runs_wrote_is_confirmed(
        leerie, gen_env, monkeypatch):
    out = _gates(leerie, gen_env, monkeypatch, [
        {"fn": "import", "lits": ["${}/out/schema.ts"], "fresh": False}])
    assert out["gates"]["fails_under_bstar"] is True, out
    assert out["coupling"] == {"coupled": False, "reasons": []}
    assert out["gates"]["not_coupled"] is True
    assert out["confirmed"] is True


def test_a_probe_loading_the_trees_source_is_not_confirmed(
        leerie, gen_env, monkeypatch):
    """The same confirm runs wrote `out/schema.ts`, but this load names the
    tracked `gen.py`, which they did not write."""
    out = _gates(leerie, gen_env, monkeypatch, [
        {"fn": "import", "lits": ["${}/gen.py"], "fresh": False}])
    assert out["gates"]["fails_under_bstar"] is True, out
    assert out["coupling"] == {"coupled": True,
                               "reasons": ["R2 dynamic_import_nonliteral"]}
    assert out["confirmed"] is False
