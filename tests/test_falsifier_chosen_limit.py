"""A limit the item does not state is the falsifier's reading, and clearing it
by moving a number is no fix (issue #1506; DESIGN §8 *A limit the item does
not state is the falsifier's reading, and clearing it by moving a number is
no fix*).

Measured: an item asked that a wait "finish within seconds"; the falsifier's
probe asserted under 30 000 ms and said only in its prose that the number was
its own reading. One re-drive commit both changed what the bound measures and
moved the production constant from 30_000 to 26_000 to clear the probe; the
tuned value shipped. So:

- the falsifier types `chosen_limits[]`, checked in code
  (`_falsifier_chosen_limits`): a limit the item states — verbatim, or in
  words that hold a number — is never one, and stays a hard target;
- the fixer is shown each such limit, never its stricter value;
- the re-check (`_redrive_recheck_items`) reads such a probe's pass as the
  item met unless the pass rests on moved numbers
  (`_numeric_literal_moves`, by the parse tree, any language) AND the
  probe fails a stricter reading of the same words AND the commit with the
  moved numbers put back measures fail — then the item stays unmet.

The re-check tests drive the real `_redrive_recheck_items`,
`_chosen_limit_crossing`, `_numeric_literal_moves`, `_commit_blobs`,
`_falsifier_stricter_probe`, `_stricter_quote` and `_saved_probe_rerun_verdict`
over a real git repository. Only the held-out runner (`_evaluate_acceptance_sets`) is a
stand-in: it "runs" the probe by reading the committed source at the asked
commit and the probe's limit from the probe file it is handed, so each
verdict follows from the bytes actually measured. Synthetic code throughout.
"""
from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.conftest import HAS_TREESITTER, run_git_out

needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser")

ITEM = ("the wait has its own bound, so verification finishes within "
        "seconds instead of sitting silent to the attempt budget")
PROBE_REL = "src/bound.test.ts"
LINE = "  expect(measure()).toBeLessThan(30000);"
PROBE = ('import { measure } from "./bound";\n'
         'test("the wait finishes within seconds", () => {\n'
         f"{LINE}\n"
         "});\n").encode()
CASE = f"{PROBE_REL} :: the wait finishes within seconds"
LIMIT = {"line_quote": LINE, "limit_quote": "30000",
         "stricter_limit": "20000", "item_quote": "within seconds"}

# The production file at the commit the probe was confirmed on: a quiet page
# is not counted against the bound, so the wait runs 60 s past it.
BASE_SRC = """export const BUDGET_MS = 40_000;
export const RETRIES = 3;
export const BOUND_MS = 30_000;
export const COUNTS_QUIET = false;
"""


# --- the falsifier's typed limits are checked ------------------------------

def test_a_chosen_limit_that_checks_is_kept(leerie):
    assert leerie._falsifier_chosen_limits([LIMIT], ITEM, PROBE) == [LIMIT]


@pytest.mark.parametrize("change", [
    {"line_quote": "  expect(measure()).toBeLessThan(99);"},  # not in probe
    {"limit_quote": "45000"},                                 # not in line
    {"limit_quote": "0"},                                     # thrice in line
    {"stricter_limit": "30000"},                              # no stricter
    {"stricter_limit": " "},
    {"item_quote": "within minutes"},                         # not the item's
    {"item_quote": ""},
])
def test_a_chosen_limit_that_does_not_check_is_dropped(leerie, change):
    assert leerie._falsifier_chosen_limits(
        [{**LIMIT, **change}], ITEM, PROBE) == []


def test_a_limit_the_item_states_is_never_a_chosen_one(leerie):
    """A limit the item states stays a hard target, in whatever unit and
    whatever span the falsifier quotes: an item that writes a number keeps
    every limit of its probe a hard target."""
    for stated, quote in [
            ("the wait finishes within 30000 ms of the click", "within"),
            ("the wait finishes within 30 seconds of the click", "within"),
            ("the wait finishes within 30 seconds of the click",
             "within 30 seconds"),
            ("the wait finishes within seconds, never 300000 ms",
             "within seconds")]:
        assert leerie._falsifier_chosen_limits(
            [{**LIMIT, "item_quote": quote}], stated, PROBE) == [], stated


def test_a_line_is_one_limit_and_non_lists_are_none(leerie):
    assert leerie._falsifier_chosen_limits([LIMIT, LIMIT], ITEM,
                                           PROBE) == [LIMIT]
    assert leerie._falsifier_chosen_limits(None, ITEM, PROBE) == []
    assert leerie._falsifier_chosen_limits(["x", 3], ITEM, PROBE) == []


def test_the_sample_reads_its_limits_from_the_saved_probe(leerie, tmp_path):
    store = tmp_path / "i0-store"
    (store / "src").mkdir(parents=True)
    (store / PROBE_REL).write_bytes(PROBE)
    item = {"item": ITEM}
    saved = {"dir": str(store), "file": PROBE_REL}
    assert leerie._falsifier_saved_limits(
        saved, {"chosen_limits": [LIMIT]}, item) == [LIMIT]
    assert leerie._falsifier_saved_limits(
        {"dir": str(store), "file": "gone.ts"},
        {"chosen_limits": [LIMIT]}, item) == []


def test_the_schema_requires_the_field(leerie):
    s = leerie.SCHEMAS["falsifier"]
    assert "chosen_limits" in s["required"]
    entry = s["properties"]["chosen_limits"]["items"]
    assert entry["required"] == ["line_quote", "limit_quote",
                                 "stricter_limit", "item_quote"]


# --- the fixer is shown the limit, never the stricter value ----------------

def _row(store: Path, **extra) -> dict:
    return {"item_index": 0, "falsifier": {"samples": [{
        "confirmed": True, "lead_sets": [],
        "probe_saved": {"dir": str(store), "file": PROBE_REL},
        "case_id": CASE, "case_name": "the wait finishes within seconds",
        "assertion_quote": LINE, "reason": "74 s on a quiet page",
        "item_span_quote": "within seconds", **extra}]}}


def test_the_shown_probe_and_the_note_name_the_limit_not_the_stricter_value(
        leerie, tmp_path):
    store = tmp_path / "i0-store"
    (store / "src").mkdir(parents=True)
    (store / PROBE_REL).write_bytes(PROBE)
    p_ = leerie._falsifier_shown_probe(
        _row(store, chosen_limits=[LIMIT], limits_on="c0"), [])
    assert p_["chosen_limits"] == [{"line_quote": LINE,
                                    "limit_quote": "30000",
                                    "item_quote": "within seconds"}]
    plain = leerie._falsifier_shown_probe(_row(store), [])
    assert "chosen_limits" not in plain
    note = leerie._redrive_note(
        [{"kind": "unmet_item", "key": "item-0", "item_index": 0,
          "item": ITEM, "evidence": "fails", "by": ["falsifier"],
          "evidence_keys": [], "probe": p_}],
        rnd=1, merged=[], held_names=[], defect_shape="", selfcheck=None)
    assert '"limits_the_item_does_not_state"' in note
    assert '"falsifier_reading_of": "within seconds"' in note
    assert "LIMITS THE ITEM DOES NOT STATE" in note
    assert "20000" not in note
    plain_note = leerie._redrive_note(
        [{"kind": "unmet_item", "key": "item-0", "item_index": 0,
          "item": ITEM, "evidence": "fails", "by": ["falsifier"],
          "evidence_keys": [], "probe": plain}],
        rnd=1, merged=[], held_names=[], defect_shape="", selfcheck=None)
    assert "LIMITS THE ITEM DOES NOT STATE" not in plain_note


def test_the_stricter_probe_is_a_store_of_its_own(leerie, tmp_path):
    store = tmp_path / "probes" / "i0-abc"
    (store / "src").mkdir(parents=True)
    (store / PROBE_REL).write_bytes(PROBE)

    class _St:
        run_dir = tmp_path
    got = leerie._falsifier_stricter_probe(
        _St(), {"dir": str(store), "file": PROBE_REL}, [LIMIT], LINE)
    body = (Path(got["dir"]) / PROBE_REL).read_bytes()
    assert body == PROBE.replace(b"toBeLessThan(30000)",
                                 b"toBeLessThan(20000)")
    assert Path(got["dir"]).parent == store.parent
    assert (store / PROBE_REL).read_bytes() == PROBE
    # The quote names the stricter line, as the one verdict matches it.
    assert got["quote"] == "expect(measure()).toBeLessThan(20000);"


@pytest.mark.parametrize("quote,want", [
    (LINE, "expect(measure()).toBeLessThan(20000);"),       # the line
    (f"test(...)\n{LINE}\n}}",                               # line inside
     "test(...) expect(measure()).toBeLessThan(20000); }"),
    ("toBeLessThan(30000)", "toBeLessThan(20000)"),         # limit inside
    ("expect(measure())", "expect(measure())"),             # limit outside
    ("expect(other()).toBe(1)", "expect(other()).toBe(1)"),  # another line
    ("(30000);", "(20000);"),
    ("toBeLessThan(300", None),                             # straddles
])
def test_the_stricter_quote_names_what_the_stricter_probe_says(
        leerie, quote, want):
    assert leerie._stricter_quote(quote, LIMIT) == want


# --- moved numbers, by the parse tree --------------------------------------

@needs_parser
def test_a_moved_number_beside_structural_edits_is_put_back(leerie):
    """The measured shape: one commit changes what the bound measures and
    moves the constant; only the constant is put back."""
    after = BASE_SRC.replace("BOUND_MS = 30_000", "BOUND_MS = 26_000") \
                    .replace("COUNTS_QUIET = false", "COUNTS_QUIET = true")
    after += "export function quiet(n: number) { return n > 1; }\n"
    got = leerie._numeric_put_back("src/bound.ts", [BASE_SRC.encode()],
                                   after.encode())
    assert got is not None
    put_back, moved = got
    assert moved == [{"from": "30_000", "to": "26_000", "line": 3}]
    assert put_back.decode() == after.replace("26_000", "30_000")


@needs_parser
def test_python_numbers_are_numbers_too(leerie):
    before = b"LIMIT = 30\n\ndef f(x):\n    return x * 2.5\n\nY = f\n"
    after = (b"LIMIT = 26\n\ndef g(x):\n    return x\n\n"
             b"def f(x):\n    return x * .5\n\nY = f\n")
    put_back, moved = leerie._numeric_put_back("m.py", [before], after)
    assert [(m["from"], m["to"], m["line"]) for m in moved] == [
        ("30", "26", 1), ("2.5", ".5", 7)]
    assert put_back == after.replace(b"26", b"30").replace(b".5", b"2.5")


@needs_parser
def test_no_moved_number_is_none(leerie):
    after = BASE_SRC.replace("BOUND_MS = 30_000", "BOUND_MS = BUDGET_MS / 2")
    assert leerie._numeric_put_back("src/bound.ts", [BASE_SRC.encode()],
                                    after.encode()) is None
    # A renamed identifier is no number.
    renamed = BASE_SRC.replace("RETRIES", "ATTEMPTS")
    assert leerie._numeric_put_back("src/bound.ts", [BASE_SRC.encode()],
                                    renamed.encode()) is None


@needs_parser
def test_a_number_an_edit_put_beside_is_not_a_moved_one(leerie):
    """`30` replaced by an expression ending in a number is a structural
    edit: the old number never lines up with the new one."""
    for after in (b"x = y / 2;\n", b"x = f(2);\n", b"x = 2 * y;\n",
                  b"x = -(2);\n"):
        assert leerie._numeric_put_back("a.ts", [b"x = 30;\n"],
                                        after) is None, after


@needs_parser
def test_a_number_one_round_wrote_and_a_later_one_moved_is_found(
        leerie, tmp_path):
    """The measured history: the constant does not exist where the probe
    was confirmed; a kept round writes it as 30_000 and a later commit
    moves it to 26_000 beside structural edits. Against the confirmed
    commit alone 26_000 is new text; against the file's history it moved,
    and goes back to the first value it was written as."""
    repo = tmp_path / "r"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q")
    c0 = _write_commit(repo, "export const BUDGET_MS = 40_000;\n", "base")
    _write_commit(repo, "export const BUDGET_MS = 40_000;\n"
                  "export const BOUND_MS = 30_000;\n", "round 1")
    head = _write_commit(repo, "export const BUDGET_MS = 40_000;\n"
                         "export const BOUND_MS = 26_000;\n"
                         "export const COUNTS_QUIET = true;\n", "round 2")
    moves = leerie._numeric_literal_moves(repo, c0, head)
    assert list(moves) == ["src/bound.ts"]
    assert moves["src/bound.ts"]["moved"] == [
        {"from": "30_000", "to": "26_000", "line": 2}]
    assert moves["src/bound.ts"]["bytes"] == (
        b"export const BUDGET_MS = 40_000;\n"
        b"export const BOUND_MS = 30_000;\n"
        b"export const COUNTS_QUIET = true;\n")
    # The oldest value wins where several earlier forms differ.
    assert leerie._numeric_put_back(
        "a.ts", [b"x = 300;\n", b"x = 30;\n"], b"x = 26;\n")[1] == [
        {"from": "300", "to": "26", "line": 1}]
    # No git: no finding.
    assert leerie._numeric_literal_moves(repo, "0" * 40, head) == {}


def test_a_file_no_grammar_reads_has_no_moved_number(leerie):
    assert leerie._numeric_put_back("notes.zzz-unknown", [b"a = 30\n"],
                                    b"a = 26\n") is None


@pytest.mark.parametrize("text,numeric", [
    (b"30_000", True), (b"0x1E", True), (b".5", True), (b"2.5e3", True),
    (b"30s", True), (b"BOUND", False), (b"_30", False), (b".", False),
    (b"", False), (b"x30", False)])
def test_what_a_number_is(leerie, text, numeric):
    assert leerie._numeric_token(text) is numeric


# --- the re-check, on the real path -----------------------------------------

_git = functools.partial(run_git_out, config=(
    "user.email=t@example.invalid", "user.name=t"))


def _write_commit(repo: Path, src: str, msg: str) -> str:
    (repo / "src" / "bound.ts").write_text(src)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


def _measured(src: str) -> int:
    """What the probe observes on a tree: the bound, plus 60 s when quiet
    polls are not counted, plus a 1 s settle."""
    vals = {k: re.sub(r"(?<=\d)_(?=\d)", "", v) for k, v in
            re.findall(r"export const (\w+) = ([^;]+);", src)}
    env = {"BUDGET_MS": int(vals["BUDGET_MS"])}
    bound = int(eval(vals["BOUND_MS"], {}, env))
    quiet = vals["COUNTS_QUIET"].strip() == "true"
    return bound + (0 if quiet else 60_000) + 1_000


class _St:
    def __init__(self, run_dir: Path, repo: Path, row: dict):
        self.run_dir = run_dir
        self.repo_root = str(repo)
        self.data = {
            "required_items": [{"item": ITEM, "span": "S1",
                                "verifiability": "execution"}],
            "delivery_gate": {
                "items": [row],
                "unmet_final": [{"item_index": 0, "item": ITEM,
                                 "by": ["falsifier"],
                                 "evidence": "74 s on a quiet page",
                                 "evidence_by": {
                                     "falsifier": "74 s on a quiet page"}}]}}

    def save(self) -> None:
        pass


@pytest.fixture
def recheck(leerie, tmp_path, monkeypatch):
    """`setup(base)` commits `base`, the commit the probe was confirmed on,
    and gives `(run, runs, met, repo)`: `run(*srcs, limits=True,
    unmeasured_sides=())` commits each of `srcs` in turn and runs the real
    re-check of item 0; `runs` lists each probe measurement as `(label, rev,
    limit, passed)`; `met` the items left met for the fresh falsifier."""
    repo = tmp_path / "staging"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q")
    store = tmp_path / "run" / "acceptance" / "probes" / "i0-abc"
    (store / "src").mkdir(parents=True)
    (store / PROBE_REL).write_bytes(PROBE)
    runs: list[tuple] = []
    unmeasured: set[str] = set()
    # label suffix -> the red result that side's run returns in place of a
    # plain failing file: the runner's report as `_evaluate_acceptance_sets`
    # gives it (`caseless_failing_files`, `failing_run_messages`).
    red_as: dict[str, dict] = {}

    async def fake_eval(st, caps, tree, sets, label, *, rev="HEAD", **_kw):
        sha = _git(Path(tree), "rev-parse", rev)
        src = _git(Path(tree), "show", f"{sha}:src/bound.ts")
        out = []
        for s_ in sets:
            rel = s_["defect_files"][0]
            probe = (Path(s_["dir"]) / rel).read_text()
            limit = int(re.search(r"toBeLessThan\((\d+)\)", probe).group(1))
            passed = _measured(src) < limit
            runs.append((label, sha, limit, passed))
            if any(label.endswith(u) for u in unmeasured):
                out.append({"index": s_["index"], "passed": False,
                            "unmeasured": True, "failing_files": []})
                continue
            shape = next((v for k, v in red_as.items()
                          if label.endswith(k)), None)
            if shape is not None:
                out.append({"index": s_["index"], "passed": False,
                            "failing_files": [rel], **shape(rel)})
                continue
            out.append({"index": s_["index"], "passed": passed,
                        "failing_files": [] if passed else [rel]})
        return out
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", fake_eval)

    async def facts(st, tree, src, rel, case):
        # The probe's assertions are its `expect(` lines, as its framework's
        # are; read from the placed probe's own source.
        text = Path(src).read_text()
        return {"asserts": [{"start": n, "end": n} for n, ln in
                            enumerate(text.splitlines(), 1)
                            if "expect(" in ln], "steps": []}
    monkeypatch.setattr(leerie, "_probe_case_facts_placed", facts)
    met_refalsified: list[list[int]] = []

    async def no_fresh(st, caps, models, efforts, staging, out):
        met_refalsified.append(sorted(i for i, v in out.items()
                                      if not v.get("unmet")))
    monkeypatch.setattr(leerie, "_redrive_falsify_met", no_fresh)

    def run(*srcs: str, limits: bool = True,
            unmeasured_sides: tuple = (),
            red_sides: dict | None = None) -> tuple[dict, "_St"]:
        c0 = _git(repo, "rev-parse", "HEAD")
        unmeasured.clear()
        unmeasured.update(unmeasured_sides)
        red_as.clear()
        red_as.update(red_sides or {})
        for n, src in enumerate(srcs):
            _write_commit(repo, src, f"round {n + 1}")
        extra = ({"chosen_limits": [LIMIT], "limits_on": c0}
                 if limits else {})
        st = _St(tmp_path / "run", repo, _row(store, **extra))
        out = asyncio.run(leerie._redrive_recheck_items(
            tmp_path / "run", st, {}, {}, {}, repo, [0]))
        return out[0], st

    def setup(base: str = BASE_SRC) -> tuple:
        """Commit `base` — the commit the probe was confirmed on."""
        _write_commit(repo, base, "base")
        return run, runs, met_refalsified, repo
    return setup


TUNED = (BASE_SRC.replace("COUNTS_QUIET = false", "COUNTS_QUIET = true")
         .replace("BOUND_MS = 30_000", "BOUND_MS = 26_000"))


@needs_parser
def test_a_pass_that_rests_on_a_moved_number_is_no_fix(recheck):
    """Guard 1: the measured case. The commit counts quiet polls (structural)
    AND moves the bound from 30_000 to 26_000; it passes the falsifier's
    30000, fails its stricter 20000, and with 26_000 put back fails 30000.
    The item stays unmet, typed, and its evidence names the moved number
    and the limit as the falsifier's reading."""
    run, runs, met, repo = recheck()
    got, _st = run(TUNED)
    assert got["unmet"] is True
    assert got["by"] == ["falsifier"]
    assert "probe_pass" not in got
    c = got["limit_crossing"]
    assert c["moved"] == [{"path": "src/bound.ts", "from": "30_000",
                           "to": "26_000", "line": 3}]
    assert c["limits"] == [{"line_quote": LINE, "limit_quote": "30000",
                            "item_quote": "within seconds"}]
    assert ("it fails a stricter reading of the same words"
            in got["evidence"])
    assert _git(repo, "show", f"{c['put_back_sha']}:src/bound.ts") == \
        TUNED.replace("26_000", "30_000").rstrip("\n")
    head = _git(repo, "rev-parse", "HEAD")
    assert [(lbl.rsplit("-", 1)[-1], sha == head, lim, ok)
            for lbl, sha, lim, ok in runs] == [
        ("i0", True, 30000, True),        # the probe passes on HEAD
        ("stricter", True, 20000, False),  # not under the stricter reading
        ("back", False, 30000, False)]    # nor with 26_000 put back
    assert got["evidence_by"]["falsifier"].startswith(
        "its probe passes here only because number(s) moved across a limit")
    assert "src/bound.ts:3 30_000 -> 26_000" in got["evidence"]
    assert "20000" not in got["evidence"]
    # HEAD and the working tree are untouched by the put-back commit.
    assert _git(repo, "status", "--porcelain") == ""
    assert met == [[]]


@needs_parser
def test_a_number_written_earlier_and_moved_now_is_no_fix_either(recheck):
    """The measured history on the real path: the probe's commit has no
    bound; one round writes it as 30_000 (the probe still fails, a quiet
    page uncounted), the next counts quiet polls and moves it to 26_000.
    The pass rests on the moved number: unmet, 30_000 put back."""
    no_bound = BASE_SRC.replace("export const BOUND_MS = 30_000;\n", "")
    run, runs, _met, repo = recheck(no_bound.replace(
        "export const COUNTS_QUIET", "export const BOUND_MS = BUDGET_MS * 2;"
        "\nexport const COUNTS_QUIET"))
    got, _st = run(BASE_SRC, TUNED)
    assert got["unmet"] is True
    assert got["limit_crossing"]["moved"] == [
        {"path": "src/bound.ts", "from": "30_000", "to": "26_000",
         "line": 3}]
    assert [(lbl.rsplit("-", 1)[-1], ok) for lbl, _s, _l, ok in runs] == [
        ("i0", True), ("stricter", False), ("back", False)]


@needs_parser
def test_a_structural_fix_settles_with_no_extra_measurement(recheck):
    """Guard 2: the bound derived from the stated budget, no number moved:
    the pass stands and nothing else is measured."""
    run, runs, met, _repo = recheck()
    got, _st = run(BASE_SRC.replace("COUNTS_QUIET = false",
                                    "COUNTS_QUIET = true")
                   .replace("BOUND_MS = 30_000", "BOUND_MS = BUDGET_MS / 2"))
    assert got["unmet"] is False and "limit_crossing" not in got
    assert got["probe_pass"]["case_id"] == CASE
    assert [lbl for lbl, *_ in runs] == ["redrive-probe-i0"]
    assert met == [[0]]


@needs_parser
def test_a_structural_fix_beside_an_unrelated_moved_number_settles(recheck):
    """A number moved that the pass does not rest on: put back, the probe
    still passes, so the structural fix settles the item."""
    run, runs, _met, _repo = recheck()
    got, _st = run(BASE_SRC.replace("COUNTS_QUIET = false",
                                    "COUNTS_QUIET = true")
                   .replace("BOUND_MS = 30_000", "BOUND_MS = BUDGET_MS / 2")
                   .replace("RETRIES = 3", "RETRIES = 5"))
    assert got["unmet"] is False and "limit_crossing" not in got
    assert [(lbl.rsplit("-", 1)[-1], ok) for lbl, _s, _l, ok in runs] == [
        ("i0", True), ("stricter", False), ("back", True)]


@needs_parser
def test_a_moved_number_with_margin_passes_the_stricter_reading(recheck):
    """A moved number that removes the deviation with margin passes the
    stricter reading: it settles, and no put-back commit is measured."""
    run, runs, _met, _repo = recheck()
    got, _st = run(BASE_SRC.replace("COUNTS_QUIET = false",
                                    "COUNTS_QUIET = true")
                   .replace("BOUND_MS = 30_000", "BOUND_MS = 5_000"))
    assert got["unmet"] is False and "limit_crossing" not in got
    assert [(lbl.rsplit("-", 1)[-1], ok) for lbl, _s, _l, ok in runs] == [
        ("i0", True), ("stricter", True)]


@needs_parser
def test_a_probe_with_no_chosen_limit_is_read_as_before(recheck):
    """Guard 3: a limit the item states (no `chosen_limits`) is a hard
    target, cleared as before — the same tuned commit settles it."""
    run, runs, _met, _repo = recheck()
    got, _st = run(TUNED, limits=False)
    assert got["unmet"] is False and "limit_crossing" not in got
    assert [lbl for lbl, *_ in runs] == ["redrive-probe-i0"]


@needs_parser
def test_a_put_back_side_with_no_verdict_decides_nothing(recheck):
    run, _runs, _met, _repo = recheck()
    got, _st = run(TUNED, unmeasured_sides=("put-back",))
    assert got["unmet"] is False and "limit_crossing" not in got


@needs_parser
def test_a_failing_probe_is_unmet_without_asking_about_limits(recheck):
    """The rule only reads a pass: a probe still failing is unmet as before,
    and no stricter or put-back run is made (no new unmet path)."""
    run, runs, _met, _repo = recheck()
    got, _st = run(BASE_SRC.replace("BOUND_MS = 30_000", "BOUND_MS = 26_000"))
    assert got["unmet"] is True and "limit_crossing" not in got
    assert got["evidence"] == "74 s on a quiet page"
    assert [lbl for lbl, *_ in runs] == ["redrive-probe-i0"]


@needs_parser
def test_a_stricter_side_with_no_verdict_decides_nothing(recheck):
    """A stricter run that gives no verdict is never read as failing (§9):
    the pass stands and no put-back is measured."""
    run, runs, met, _repo = recheck()
    got, _st = run(TUNED, unmeasured_sides=("stricter",))
    assert got["unmet"] is False and "limit_crossing" not in got
    assert [lbl.rsplit("-", 1)[-1] for lbl, *_ in runs] == [
        "i0", "stricter"]
    assert met == [[0]]


@needs_parser
def test_a_stricter_probe_that_cannot_be_written_decides_nothing(
        recheck, leerie, monkeypatch):
    """No stricter probe, no verdict: the pass stands, nothing more runs."""
    monkeypatch.setattr(leerie, "_falsifier_stricter_probe",
                        lambda *_a, **_k: None)
    run, runs, met, _repo = recheck()
    got, _st = run(TUNED)
    assert got["unmet"] is False and "limit_crossing" not in got
    assert [lbl.rsplit("-", 1)[-1] for lbl, *_ in runs] == ["i0"]
    assert met == [[0]]


# --- every run the rule reads has the one verdict ---------------------------
# The stricter-reading run is read as every saved probe's re-run is
# (`_saved_probe_rerun_verdict`): only a fail at the quoted assertion is a
# fail. Reproduced on PR #1514's review: the falsifier typed a stricter value
# its language does not compile ("20s" in `toBeLessThan(30000)`); the
# stricter run went red with no case recorded and was read as a measured
# fail, so a correct fix came back unmet with `limit_crossing` every round.

def _caseless(rel: str) -> dict:
    """A file that fails on an error no case owns (a compile error)."""
    return {"caseless_failing_files": [rel], "failing_run_messages": {}}


def _at_line(n: int, value: str) -> Callable[[str], dict]:
    def shape(rel: str) -> dict:
        return {"failing_run_messages": {rel: {CASE: [
            f"Expected < {value}\n    at Object.<anonymous> ({rel}:{n}:24)"
        ]}}}
    return shape


@needs_parser
def test_a_stricter_run_that_fails_with_no_case_decides_nothing(recheck):
    """A stricter probe that does not compile fails with no case recorded:
    no verdict, the pass stands, and no put-back run is made."""
    run, runs, met, _repo = recheck()
    got, _st = run(TUNED, red_sides={"stricter": _caseless})
    assert got["unmet"] is False and "limit_crossing" not in got
    assert got["probe_pass"]["case_id"] == CASE
    assert [lbl.rsplit("-", 1)[-1] for lbl, *_ in runs] == [
        "i0", "stricter"]
    assert met == [[0]]


@needs_parser
def test_a_stricter_run_that_fails_outside_its_assertion_decides_nothing(
        recheck):
    """A stricter run whose case fails at its import line, not the quoted
    assertion, is no verdict: the pass stands."""
    run, runs, _met, _repo = recheck()
    got, _st = run(TUNED, red_sides={"stricter": _at_line(1, "20s")})
    assert got["unmet"] is False and "limit_crossing" not in got
    assert [lbl.rsplit("-", 1)[-1] for lbl, *_ in runs] == [
        "i0", "stricter"]


@needs_parser
def test_a_stricter_run_that_fails_at_its_assertion_is_a_fail(recheck):
    """A fail at the stricter probe's own assertion line — the quoted
    assertion with the stricter value in it — is a measured fail, and a
    put-back that fails at the quoted assertion too makes the crossing."""
    run, runs, _met, _repo = recheck()
    got, _st = run(TUNED, red_sides={"stricter": _at_line(3, "20000"),
                                     "back": _at_line(3, "30000")})
    assert got["unmet"] is True
    assert got["limit_crossing"]["moved"] == [
        {"path": "src/bound.ts", "from": "30_000", "to": "26_000",
         "line": 3}]
    assert [lbl.rsplit("-", 1)[-1] for lbl, *_ in runs] == [
        "i0", "stricter", "back"]


@needs_parser
def test_a_put_back_run_that_fails_outside_its_assertion_decides_nothing(
        recheck):
    run, _runs, _met, _repo = recheck()
    got, _st = run(TUNED, red_sides={"stricter": _at_line(3, "20000"),
                                     "back": _caseless})
    assert got["unmet"] is False and "limit_crossing" not in got
