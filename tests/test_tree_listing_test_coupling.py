"""A test that names a directory whole lists it, whatever it imports
(DESIGN §9 *A test that names a directory whole lists it*, §8 *A change's
reach is never guessed*; #670).

Funeralworks (leerie 0.113.76): the task forbade the test command, so the
scoped replacement ran the tests of what changed. The run added a component
file with a large heading lacking a required class. The repository's
typography guard imports two style helpers of the product (so its imports do
reach production code) and walks `src/app` and `src/components`. It was
neither import-coupled to the new file nor unreached, so the replacement left
it out, and the PR's CI failed on it.

These run the real `_measure_axes`, `_scoped_test_replacement`,
`_name_coupled_tests`, `_coupled_test_files` and `_change_reach` (only the
command run itself and the install stubbed) over a real git tree shaped like
that one.
"""
from __future__ import annotations

import asyncio

from tests.conftest import run_git_out as _git
from tests.test_forbidden_commands import SUITE, _measure_st, _stub_measure

NEW = "src/components/hero.tsx"
OLD = "src/components/card.tsx"
GUARD = "src/tests/typography-guard.test.ts"
GLOB_GUARD = "src/tests/heading-glob.test.ts"
FILE_READER = "src/tests/one-file.test.ts"
COMPUTED = "src/tests/computed.test.ts"
STYLE_TEST = "src/lib/style.test.ts"
CARD_TEST = "src/components/card.test.ts"

# Imports production code, then walks two directories it names whole.
GUARD_TEXT = (
    'import { readdirSync, readFileSync, statSync } from "node:fs";\n'
    'import { join } from "node:path";\n'
    'import { expect, it } from "vitest";\n'
    'import { badHeading } from "../lib/style";\n'
    "const ROOT = process.cwd();\n"
    'const SCAN_DIRS = [join(ROOT, "src/app"), join(ROOT, "src/components")];\n'
    "function walk(dir: string): string[] {\n"
    "  return readdirSync(dir).flatMap((n) => {\n"
    "    const p = join(dir, n);\n"
    "    return statSync(p).isDirectory() ? walk(p) : [p];\n"
    "  });\n"
    "}\n"
    'it("no bare large heading", () => {\n'
    "  const bad = SCAN_DIRS.flatMap(walk)\n"
    "    .filter((f) => badHeading(readFileSync(f, 'utf8')));\n"
    "  expect(bad).toEqual([]);\n"
    "});\n")

# Imports production code and globs the components.
GLOB_TEXT = (
    'import { globSync } from "node:fs";\n'
    'import { badHeading } from "../lib/style";\n'
    'const files = globSync("src/components/**/*.tsx");\n'
    "export const n = files.filter(badHeading).length;\n")

# Names `src/components` only as the start of a path to one other file.
FILE_READER_TEXT = (
    'import { readFileSync } from "node:fs";\n'
    'import { join } from "node:path";\n'
    'import { badHeading } from "../lib/style";\n'
    'const t = readFileSync(join(process.cwd(), "src", "components",\n'
    '                            "card.tsx"), "utf8");\n'
    "export const ok = !badHeading(t);\n")

# Computes a file name under `src/components`: it writes there, lists nothing.
COMPUTED_TEXT = (
    'import { join } from "node:path";\n'
    'import { badHeading } from "../lib/style";\n'
    "export const at = (id: string) =>\n"
    '  join(process.cwd(), "src", "components", id);\n'
    "export const b = badHeading;\n")


def _repo(tmp_path, change: dict[str, str]):
    root = tmp_path / "repo"
    files = {
        ".leerie/config.toml": 'test = "pnpm run test"\n',
        "vitest.config.ts": "export default {};\n",
        "package.json": '{"scripts": {"test": "vitest run"}}\n',
        "src/lib/style.ts": ("export function badHeading(t: string) {\n"
                             "  return /<h1 /.test(t);\n}\n"),
        STYLE_TEST: 'import { badHeading } from "./style";\n',
        OLD: "export function Card() {\n  return 1;\n}\n",
        CARD_TEST: 'import { Card } from "./card";\n',
        GUARD: GUARD_TEXT,
        GLOB_GUARD: GLOB_TEXT,
        FILE_READER: FILE_READER_TEXT,
        COMPUTED: COMPUTED_TEXT,
    }
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "base")
    base = _git(root, "rev-parse", "HEAD")
    for rel, text in change.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm",
         "change")
    return root, base, _git(root, "rev-parse", "HEAD")


HERO = ('export function Hero() {\n'
        '  return \'<h1 className="text-xl">\';\n}\n')


def test_the_scoped_replacement_runs_the_guards_listing_a_new_file(
        leerie, tmp_path, monkeypatch):
    """The consumer: a forbidden suite's replacement measures both guards
    listing `src/components` when the run adds a file there, and nothing
    that names the directory only on the way to another file or a computed
    name."""
    root, base, _h = _repo(tmp_path, {NEW: HERO})
    leerie._SOURCE_GRAPHS.clear()
    ran = _stub_measure(leerie, monkeypatch)
    st = _measure_st(leerie, root, base, {"process_constraints": {
        "entries": SUITE}})
    res = asyncio.run(leerie._measure_axes(
        str(root), {"tests": "pnpm run test"}, st,
        dict(leerie.DEFAULT_CAPS), log_path=tmp_path / "l.log",
        verbosity="quiet", memo=False))
    (cmd,) = ran
    words = set(cmd.split())
    assert {GUARD, GLOB_GUARD} <= words
    assert not {FILE_READER, COMPUTED, STYLE_TEST, CARD_TEST} & words
    rep = res["tests"]["scoped_replacement"]
    assert rep["files"] == [GLOB_GUARD, GUARD]
    assert rep["coupled"] == {GLOB_GUARD: [NEW], GUARD: [NEW]}


def test_a_guard_listing_a_changed_file_is_coupled_whatever_it_imports(
        leerie, tmp_path):
    """A changed component its own test imports: the coupled tests and the
    change's reach both hold the guards, beside that importer, and the
    path's reach stays known. (The reach also holds the test reading
    `card.tsx` by its file name, which the reach has always followed.)"""
    root, _b, head = _repo(tmp_path, {OLD: "export function Card() {\n"
                                           "  return 2;\n}\n"})
    leerie._SOURCE_GRAPHS.clear()
    assert leerie._coupled_test_files(root, head, [OLD]) == {
        CARD_TEST: [OLD], GLOB_GUARD: [OLD], GUARD: [OLD]}
    assert leerie._change_reach(root, head, [OLD]) == (
        {CARD_TEST, FILE_READER, GLOB_GUARD, GUARD}, [])


def test_an_added_file_reaches_its_listers_and_stays_unknown(leerie,
                                                            tmp_path):
    """No test imports the new file: its listers are reached, and listing
    makes no path's reach known."""
    root, _b, head = _repo(tmp_path, {NEW: HERO})
    leerie._SOURCE_GRAPHS.clear()
    assert leerie._change_reach(root, head, [NEW]) == (
        {GLOB_GUARD, GUARD}, [NEW])


def test_a_listing_outside_the_changed_directory_couples_nothing(leerie,
                                                                 tmp_path):
    """A change outside every listed directory and glob couples no lister."""
    root, _b, head = _repo(tmp_path, {"src/server/api.ts":
                                      "export const api = 1;\n"})
    leerie._SOURCE_GRAPHS.clear()
    g = leerie._js_source_graph(root, head)
    assert leerie._tree_listers(g, ["src/server/api.ts"], None) == {}
    assert leerie._tree_listers(g, ["src/app/page.tsx"], None) == {
        GUARD: {"src/app/page.tsx"}}


def test_what_a_test_names_whole(leerie):
    """The values: a directory named whole, a glob, a list of paths, a
    path relative to the test; never a path to a file's directory, a
    computed tail, or a bare wildcard."""
    lp = leerie._listed_paths
    t = "src/tests/x.test.ts"
    assert lp(t, 'join(ROOT, "src", "scripts", "gen.ts");') == {
        "src/scripts/gen.ts", "src/tests/src/scripts/gen.ts"}
    assert lp(t, 'join(R, "src", "sites", siteId);') == set()
    assert lp(t, "f(`${ROOT}/src/sites/${id}`);") == set()
    assert lp(t, 'const D = ["src/app", "src/components"];') >= {
        "src/app", "src/components"}
    # Above the root against the root itself: read against the test only.
    assert lp(t, 'readdirSync(join(__dirname, "../components"));') == {
        "src/components"}
    assert lp(t, 'globSync("src/**/*.tsx");') == {
        "src/**/*.tsx", "src/tests/src/**/*.tsx"}
    assert lp(t, 'x.split("*"); y.join("**/*");') == set()
    assert lp("tests/test_a.py", "for n in os.listdir('scripts'):\n"
              "    open(os.path.join('scripts', n))\n") == {
        "scripts", "tests/scripts"}
    assert lp("tests/test_a.py", "open('scripts/' + 'run.sh')") == {
        "scripts/run.sh", "tests/scripts/run.sh"}
    glob = leerie._path_glob_matches
    assert glob("src/**/*.tsx", "src/components/hero.tsx")
    assert glob("src/**/*.tsx", "src/hero.tsx")
    assert not glob("src/*.tsx", "src/components/hero.tsx")
    assert not glob("src/**/*.tsx", "src/components/hero.ts")
