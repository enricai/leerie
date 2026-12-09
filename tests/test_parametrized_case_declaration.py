"""A parametrized case is located by its declaration (DESIGN §8 *Citations*,
#967).

A runner that substitutes a parametrized case's parameters into its title
reports `… (reject)` for a title written `… (%s)`. Every trailing part of
that name ends in the substituted value, so no line held one: the case was
declared nowhere, a delivery judge's citation of it read `test_outside_case`
(in no case), its part was typed not inspected, every re-ask failed the
same way, and an item whose deliverable is such a test read `unknown` on
every tree.

The delivery tests drive the real `_verify_delivery_cite` over a real git
repository; only the base measurement's product (`base_status`, each case's
status on the base for the blob HEAD has) is given, as
`_run_written_case_base_status` records it.
"""
from __future__ import annotations

import sys as _sys0
from pathlib import Path as _P0
_sys0.path.insert(0, str(_P0(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import types
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git

REL = "src/flags.test.ts"
SRC = ('import { describe, expect, it } from "vitest";\n'           # 1
       "\n"                                                         # 2
       'describe("flags", () => {\n'                                # 3
       '  it("saves a toggle", () => {\n'                           # 4
       "    expect(save(true)).toBe(true);\n"                       # 5
       "  });\n"                                                    # 6
       "\n"                                                         # 7
       '  it.each([["reject"], ["throw"]])(\n'                      # 8
       '    "failed toggle leaves the flag unchanged (%s)",\n'      # 9
       "    async (mode) => {\n"                                    # 10
       "      await toggle(mode);\n"                                # 11
       "      expect(flag()).toBe(false);\n"                        # 12
       "    },\n"                                                   # 13
       "  );\n"                                                     # 14
       "});\n")                                                     # 15
NAME = "flags failed toggle leaves the flag unchanged"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    (repo / REL).write_text(SRC)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "run")
    return repo


def _record(tree: Path, instances: str,
            plain: str = "passes") -> types.SimpleNamespace:
    return types.SimpleNamespace(own="", own_start=None, base_status={REL: {
        "blob": _git(tree, "rev-parse", f"HEAD:{REL}"),
        "cases": {f"{REL} :: flags saves a toggle": plain,
                  f"{REL} :: {NAME} (reject)": instances,
                  f"{REL} :: {NAME} (throw)": instances}}})


def _cite(ls: int, le: int, quote: str) -> dict:
    return {"path": REL, "line_start": ls, "line_end": le, "quote": quote}


TITLE = _cite(9, 9, '"failed toggle leaves the flag unchanged (%s)",')
ASSERT = _cite(12, 12, "expect(flag()).toBe(false);")


def test_a_cite_of_a_base_failing_parametrized_case_is_evidence(tree):
    """Both instances fail on the base: the title line and the assertion in
    its body are evidence. On origin/main neither line declared it, so both
    read as the plain case above (`test_passes_on_base`), and with no case
    above, `test_outside_case`."""
    record = _record(tree, "fails")
    assert leerie._verify_delivery_cite(TITLE, tree, record, {}) == "ok"
    assert leerie._verify_delivery_cite(ASSERT, tree, record, {}) == "ok"


def test_a_parametrized_case_passing_on_the_base_reads_its_own_status(tree):
    """Located, the case's own base status decides — not the status of
    whichever case is declared above it (here one that fails on the base)."""
    record = _record(tree, "passes", plain="fails")
    assert leerie._verify_delivery_cite(
        ASSERT, tree, record, {}) == "test_passes_on_base"
    # The plain case beside it is unchanged by the rule.
    assert leerie._verify_delivery_cite(
        _cite(5, 5, "expect(save(true)).toBe(true);"), tree,
        record, {}) == "ok"


def test_every_instance_is_declared_on_its_title_line(tree):
    lines = SRC.split("\n")
    decl = leerie._case_declarations(
        {f"{REL} :: flags saves a toggle": "passes",
         f"{REL} :: {NAME} (reject)": "fails",
         f"{REL} :: {NAME} (throw)": "flaky"}, lines)
    # Line 8 is the title (0-based); the parameter table above it declares
    # nothing.
    assert decl == {3: ["passes"], 8: ["fails", "flaky"]}
    assert leerie._case_base_status_at(decl, 11) == "flaky"


@pytest.mark.parametrize("line,name", [
    ('  @ParameterizedTest(name = "adds {0} and {1}")', "Calc adds 1 and 2"),
    ('  it.each(t)("adds $a and returns $expected", f)',
     "adds 1 and returns 3"),
    ('  test.each(t)("%i + %i equals %i", f)', "1 + 2 equals 3"),
    ('  it "handles input of kind #{kind}" do',
     "parser handles input of kind empty"),
    ("  Scenario: 'toggles off <flag>'", "toggles off dark mode"),
])
def test_placeholder_forms_of_other_runners_declare_their_case(line, name):
    """Each name ends in a substituted value, so no trailing part of it is
    on the line as written."""
    assert leerie._case_declarations({f"f :: {name}": "fails"},
                                     ["", line]) == {1: ["fails"]}


@pytest.mark.parametrize("line,name", [
    # Different fixed text is another case.
    ('  it.each(t)("toasts an error (%s)", f)', "toasts a warning (reject)"),
    # A lone symbol is no placeholder.
    ('  it("ends with error: ok", f)', "ends with errorxyz ok"),
])
def test_a_title_whose_fixed_text_differs_declares_nothing(line, name):
    assert leerie._case_declarations({f"f :: {name}": "fails"},
                                     [line]) == {}


def test_a_parameter_value_in_the_table_does_not_take_the_titles_place():
    """`toggles reject`'s short part `reject` stands in the table line; the
    title, a longer part in its declaration form, declares the case."""
    lines = ['  it.each([["reject"]])(', '    "toggles %s",', "    f);"]
    assert leerie._case_declarations({"f :: toggles reject": "fails"},
                                     lines) == {1: ["fails"]}


def test_an_unchanged_parametrized_case_is_pre_existing():
    """The case the run left as it was is located in both versions by its
    declaration, so it counts as an existing test does; one whose body the
    run edited does not."""
    base = SRC.split("\n")
    head = (SRC + "\n// appended\n").split("\n")
    ids = [f"{REL} :: {NAME} (reject)", f"{REL} :: {NAME} (throw)"]
    assert leerie._unchanged_case_ids(ids, base, head) == set(ids)
    edited = SRC.replace("toBe(false)", "toBe(true)").split("\n")
    assert leerie._unchanged_case_ids(ids, base, edited) == set()


def test_an_enclosing_parametrized_title_takes_no_cases_place():
    """A suite whose own title is parametrized (`flags %s`) reads as every
    case name in it; each case is still declared on its own line — a plain
    one by its part found as written, a parametrized one by its own title,
    which spells out more of the name than the suite's."""
    lines = ['describe.each(t)("flags %s", (kind) => {',          # 0
             '  it("saves a toggle", () => {',                     # 1
             "    expect(save()).toBe(true);",                     # 2
             "  });",                                              # 3
             '  it.each(m)("failed toggle leaves it unchanged (%s)",',  # 4
             "    (mode) => {",                                    # 5
             "      expect(flag()).toBe(false);",                  # 6
             "    });",                                            # 7
             "});"]
    decl = leerie._case_declarations(
        {"f :: flags dark saves a toggle": "passes",
         "f :: flags dark failed toggle leaves it unchanged (reject)": "fails",
         "f :: flags dark failed toggle leaves it unchanged (throw)": "fails"},
        lines)
    assert decl == {1: ["passes"], 4: ["fails", "fails"]}
    assert leerie._case_base_status_at(decl, 2) == "passes"
    assert leerie._case_base_status_at(decl, 6) == "fails"
