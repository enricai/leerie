"""A probe that reads what the code under test wrote by listing the directory
it wrote into is observing behaviour, not coupled (DESIGN §8 *Delivery
detection*, the paragraph on a read through a directory listing; #1568).

A run fixing a code generator had 14 samples over three items, each failing
3 of 3 under B* with every gate but `not_coupled` passed, discarded as
`R1 readFileSync()`: each probe ran the generator into a per-process
directory and read every file it emitted through a recursive `readdirSync`
walk, so the read had no path literal and was not inside a `mkdtemp`
directory. Covered here, on the real code path:

- the real facts script (in a held-out sandbox, as a run reads a probe)
  gives a read or a computed module load through a listing `listed`, the
  listed directory's path pattern, and gives none to a fixed file's read;
- the real policy (`_falsifier_coupling`) over a real repository: a listing
  of a directory holding only what the confirm runs wrote is not coupled,
  whatever the directory's name, read or loaded; a
  listing with nothing written, of a directory holding a file the runs did
  not write, of a tracked directory, or from a probe that writes a non-JSON
  file still is, and a fixed pre-existing file's read still is;
- `_falsifier_gates`, run for real on a probe confirmed under B* whose
  confirm runs really write the listed directory, confirms it (the item is
  shown unmet), and does not for a tracked directory.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.test_delivery_detection import (  # noqa: F401  (fixtures)
    GEN_FILE, _gen_gates, _held, _all_grants, _placed_facts, _quiet_host,
    _ts_dir, gen_env)
from tests.test_falsifier_generated_module_load import _gen_repo

needs_ts = pytest.mark.skipif(
    _ts_dir() is None, reason="node or the typescript package unavailable")

PROBE = """\
import { execSync } from 'node:child_process';
import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

const ROOT = join(__dirname, '..');
const SRC = join(ROOT, 'src');
function walk(d: string): string[] {
  return readdirSync(d).flatMap((n) => {
    const p = join(d, n);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

describe('gen', () => {
  it('walks what the generator wrote', () => {
    const out = join(ROOT, 'gen-out', `run-${process.pid}`);
    mkdirSync(out, { recursive: true });
    writeFileSync(join(out, 'input.json'), '{}');
    execSync(`node cli.js ${out}`);
    const code = walk(out).filter((f) => f.endsWith('.ts'))
      .map((f) => readFileSync(f, 'utf8')).join('\\n');
    expect(code).toContain('note?: string');
  });
  it('lists the generated files flat', () => {
    const flat = join(ROOT, 'gen-out', 'flat');
    execSync(`node cli.js ${flat}`);
    const code = readdirSync(flat).map((n) => readFileSync(join(flat, n), 'utf8'));
    expect(code.join('')).toContain('note?: string');
  });
  it('lists a dotted output directory', () => {
    const dotted = join(ROOT, 'gen-out', 'v1.d');
    execSync(`node cli.js ${dotted}`);
    const code = readdirSync(dotted).map((n) => readFileSync(join(dotted, n), 'utf8'));
    expect(code.join('')).toContain('note?: string');
  });
  it('loads each generated module', async () => {
    const mods = join(ROOT, 'gen-out', 'mods');
    execSync(`node cli.js ${mods}`);
    for (const n of readdirSync(mods)) {
      const mod = await import(join(mods, n));
      expect(mod.body.note).toBeUndefined();
    }
  });
  it('lists the source directory', () => {
    const code = readdirSync(SRC).map((n) => readFileSync(join(SRC, n), 'utf8'));
    expect(code.join('')).toContain('scrape');
  });
  it('reads a fixed source file', () => {
    expect(readFileSync(join(SRC, 'scrape.ts'), 'utf8')).toContain('scrape');
  });
});
"""
# The same probe, one more case of which writes a source-like file: a
# listing reaches any file, so what is there may be the probe's own text.
PROBE_TS_WRITE = PROBE.replace(
    "describe('gen', () => {",
    "describe('gen', () => {\n"
    "  it('plants a module', () => {\n"
    "    writeFileSync(join(ROOT, 'gen-out', 'x.ts'), 'export const a = 1;');\n"
    "    expect(1).toBe(1);\n"
    "  });")

# Each case: (its read's `listed`, its read's `lits`).
READS = {
    "walks what the generator wrote": (["${}/../gen-out/run-${}"], []),
    "lists the generated files flat": (["${}/../gen-out/flat"],
                                       ["..", "gen-out", "flat"]),
    "lists a dotted output directory": (["${}/../gen-out/v1.d"],
                                        ["..", "gen-out", "v1.d"]),
    "lists the source directory": (["${}/../src"], ["..", "src"]),
    "reads a fixed source file": (None, ["..", "src", "scrape.ts"]),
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


def _coupling(leerie, facts: dict, repo: Path, sha: str,
              written: set[str]) -> dict:
    return _held(leerie, leerie._falsifier_coupling, facts, "probe/x.test.ts",
                 repo, sha, "the generated schema marks the note optional",
                 base=None, tree=repo, grants=_all_grants(leerie),
                 written=frozenset(written))


@needs_ts
@pytest.mark.parametrize("case", sorted(READS))
def test_a_read_through_a_listing_carries_the_listed_directory(
        leerie, tmp_path, monkeypatch, case):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, case)
    listed, lits = READS[case]
    assert [(r.get("listed"), r["lits"], r["fresh"])
            for r in facts["reads"]] == [(listed, lits, False)]


@needs_ts
def test_a_load_through_a_listing_carries_the_listed_directory(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, "loads each generated module")
    assert facts["reads"] == []
    assert facts["loads"] == [
        {"fn": "import", "lits": ["..", "gen-out", "mods"], "fresh": False,
         "listed": ["${}/../gen-out/mods"]}]


# What the confirm runs wrote: the generator's module and the probe's own
# JSON input, in the per-process directory, and the generator's module in
# each other output directory.
GENERATED = {"gen-out/run-4242/client.ts", "gen-out/run-4242/input.json",
             "gen-out/flat/client.ts", "gen-out/v1.d/client.ts",
             "gen-out/mods/client.ts"}
R1 = ["R1 readFileSync()"]


@needs_ts
@pytest.mark.parametrize("case,written,reasons", [
    # The issue's probe: the directory the generator wrote is its output.
    ("walks what the generator wrote", GENERATED, []),
    ("lists the generated files flat", GENERATED, []),
    # The directory's own name is pathy: the listing, not a file, judges it.
    ("lists a dotted output directory", GENERATED, []),
    # A module load through a listing is judged as a read is (R2).
    ("loads each generated module", GENERATED, []),
    ("loads each generated module", set(),
     ["R2 dynamic_import_nonliteral"]),
    # Nothing written: the listing may reach anything.
    ("walks what the generator wrote", set(), R1),
    # The commit's own directory: its tracked file was not written.
    ("lists the source directory", GENERATED | {"src/new.ts"},
     ["R1 readFileSync(..,src)"]),
    # A fixed pre-existing file is still the tree's text.
    ("reads a fixed source file", GENERATED,
     ["R1 readFileSync(..,src,scrape.ts)"]),
])
def test_a_listing_is_judged_by_what_the_directory_held(
        leerie, tmp_path, monkeypatch, case, written, reasons):
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, case)
    repo, sha = _gen_repo(tmp_path)
    assert _coupling(leerie, facts, repo, sha, written) == {
        "coupled": bool(reasons), "reasons": reasons}


@needs_ts
def test_a_listed_directory_holding_a_file_from_before_the_run_counts(
        leerie, tmp_path, monkeypatch):
    """The runs wrote `client.ts` into a directory the checkout already had a
    file in that they did not write: what the walk reads may be that file."""
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, "walks what the generator wrote")
    repo, sha = _gen_repo(tmp_path)
    stale = repo / "gen-out" / "run-4242" / "stale.ts"
    stale.parent.mkdir(parents=True)
    stale.write_text("export const old = 1;\n")
    assert _coupling(leerie, facts, repo, sha, GENERATED) == {
        "coupled": True, "reasons": R1}
    # The same file rewritten by the runs is theirs.
    assert _coupling(leerie, facts, repo, sha,
                     GENERATED | {"gen-out/run-4242/stale.ts"}) == {
        "coupled": False, "reasons": []}


@needs_ts
def test_a_listing_from_a_probe_that_writes_a_source_file_counts(
        leerie, tmp_path, monkeypatch):
    """Another case of the probe's file writes a `.ts` file: a listing
    reaches any file, so what it read may be the probe's own text."""
    monkeypatch.setattr(leerie, "BUNDLED_TYPESCRIPT", Path(_ts_dir()))
    facts = _facts(leerie, tmp_path, "walks what the generator wrote",
                   PROBE_TS_WRITE)
    repo, sha = _gen_repo(tmp_path)
    assert _coupling(leerie, facts, repo, sha, GENERATED) == {
        "coupled": True, "reasons": R1}


# === _falsifier_gates, the probe confirmed under B* for real ===============
# The delivery tests' generator repository: the probe's confirm runs really
# write `out/schema.ts`; its TS facts read through a listing of `out`.

def test_a_probe_listing_what_its_runs_wrote_is_confirmed(
        leerie, gen_env, monkeypatch):
    out = _gen_gates(leerie, gen_env, monkeypatch, reads=[
        {"fn": "readFileSync", "lits": [], "fresh": False,
         "listed": ["${}/out"]}], **GEN_FILE)
    assert out["gates"]["fails_under_bstar"] is True, out
    assert out["coupling"] == {"coupled": False, "reasons": []}
    assert out["gates"]["not_coupled"] is True
    assert out["confirmed"] is True


def test_a_probe_listing_a_tracked_directory_is_not_confirmed(
        leerie, gen_env, monkeypatch):
    """The same confirm runs wrote `out/schema.ts`, but this listing is of
    `data`, whose tracked file they did not write."""
    out = _gen_gates(leerie, gen_env, monkeypatch, reads=[
        {"fn": "readFileSync", "lits": [], "fresh": False,
         "listed": ["${}/data"]}], **GEN_FILE)
    assert out["gates"]["fails_under_bstar"] is True, out
    assert out["coupling"] == {"coupled": True, "reasons": R1}
    assert out["confirmed"] is False
