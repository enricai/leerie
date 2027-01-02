"""A citation is read where it stands and changed only when its code changed
(DESIGN §8 *A citation stands on the lines its quote starts on*, *A break is
blamed on what the commit changed*; #1586, following #1577 and #1483).

Two readings stood in for the citation itself:
- the quote locator fell back to the first of several places in the file when
  the quote was not in its cited lines, so an edit of a copy of the cited code
  elsewhere read as a change to it;
- `_cites_changed` read a change off the raw line diff, so a reformat of the
  cited line read as a change, and a keep-both swing whose only edit to its
  target was formatting was recorded as tried — kept, and its key spent, with
  no attempt at the change.

Now the quote stands within its cited lines, else at its one place, never the
first of several; a cited span changed only when its executable form did
(`_executable_tokens`: tokens with the grammar nodes enclosing them, the
parse the comment-only rule reads); and a swing told to change lines none of
whose code changed settles `no_change`, spending nothing.
"""
from __future__ import annotations

import pytest

from tests.conftest import HAS_TREESITTER
from tests.conftest import run_git_out as _git
from tests.test_keep_both_redrive import _inject_verdict
from tests.test_redrive_keep_both_attribution import (
    PART,
    UNGUARDED,
    _start_guarded,
)
from tests.test_shown_probe_contest import (  # noqa: F401  (fixture import)
    World,
    _groups,
    _quiet_host,
)

needs_parser = pytest.mark.skipif(
    not HAS_TREESITTER, reason="no working tree-sitter parser on this host")


def _repo(tmp_path, files: dict[str, str]):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@x")
    _git(repo, "config", "user.name", "t")
    for k, v in files.items():
        (repo / k).write_text(v)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "a")
    pre = _git(repo, "rev-parse", "HEAD")

    def after(files2: dict[str, str]) -> str:
        for k, v in files2.items():
            (repo / k).write_text(v)
        _git(repo, "commit", "-qam", "b")
        sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "reset", "-q", "--hard", pre)
        return sha
    return repo, pre, after


# --- the one quote locator --------------------------------------------------

def test_a_quote_outside_its_lines_stands_only_at_its_one_place(leerie):
    """Within the cited lines first; else at the quote's one place in the
    file; a quote at several places and not within them stands on no line —
    never the first of them."""
    lines = ["a", "x = 1", "b", "c", "x = 1", "d", "y = 2"]
    assert leerie._quote_span(lines, "x = 1", 4, 5) == (4, 5)
    assert leerie._quote_span(lines, "x = 1", 2, 3) is None
    assert leerie._quote_span(lines, "y = 2", 0, 1) == (6, 7)
    # `_quote_placed` reads the same rule: several, not the first.
    text = "\n".join(lines)
    assert leerie._quote_placed(text, "x = 1", 3, 3) == "several"
    assert leerie._quote_placed(text, "x = 1", 5, 5) == (5, 5)
    assert leerie._quote_placed(text, "y = 2") == (7, 7)


def test_a_finding_with_no_typed_lines_names_its_quotes_one_place(leerie):
    """A shown finding with no typed line places its quote only at its one
    place: a quote at two places names no code, never the first."""
    text = "alpha()\nbeta_call()\ngamma()\nbeta_call()\n"
    assert leerie._finding_code_text(
        {"quote": "beta_call()"}, "n.unknownext", text) is None
    assert leerie._finding_code_text(
        {"quote": "gamma()"}, "n.unknownext", text) == "gamma()"
    assert leerie._finding_code_text(
        {"quote": "beta_call()", "line": 4, "line_end": 4},
        "n.unknownext", text) == "beta_call()"


def test_a_drifted_citation_of_a_duplicated_quote_locates_no_line(
        leerie, tmp_path):
    """A citation whose quote is not at its cited lines but at two places
    of the file is `drift`, and its whole lines are none: the citation names
    neither copy. One copy: its lines, wherever it drifted."""
    pad = "".join(f"V{k} = {k}\n" for k in range(20))
    dup = ("def f():\n    return compute_one()\n\n\n"
           "def g():\n    return compute_one()\n" + pad)
    one = ("def f():\n    return compute_one()\n\n\n"
           "def g():\n    return compute_two()\n" + pad)
    repo, _pre, _after = _repo(tmp_path, {"dup.py": dup, "one.py": one})
    # Cited at line 20: more than the slack away from both copies.
    cite = {"path": "dup.py", "line_start": 20, "line_end": 20,
            "quote": "    return compute_one()"}
    assert leerie._delivery_cite_located(cite, repo, "")[0] == "drift"
    assert leerie._cite_whole_lines(cite, repo, "", {}) is None
    got = leerie._cite_whole_lines({**cite, "path": "one.py"}, repo, "", {})
    assert (got["first"], got["last"], got["text"]) == (
        2, 2, "    return compute_one()")


# --- changed means its executable form changed ------------------------------

JS = ("function add(a, b) {\n"
      "  if (a === b) {\n"
      "    return 0;\n"
      "  }\n"
      "  return a + b;\n"
      "}\n"
      "function twice(a, b) {\n"
      "  if (a === b) {\n"
      "    return 0;\n"
      "  }\n"
      "  return 2 * (a + b);\n"
      "}\n")
JS_CITE = {"path": "m.js", "line_start": 2, "line_end": 2,
           "quote": "  if (a === b) {"}


@needs_parser
def test_a_reformat_of_the_cited_line_is_no_change_a_rewrite_is(
        leerie, tmp_path):
    """Re-indenting and re-spacing the cited guard, or adding a comment to
    it, leaves its tokens and their nodes as they were: no change. Changing
    its condition, or removing it, is."""
    repo, pre, after = _repo(tmp_path, {"m.js": JS})
    g = leerie._git_at(repo)
    reformat = after({"m.js": JS.replace(
        "  if (a === b) {\n    return 0;\n  }\n  return a + b;",
        "      if (a  ===  b)   {  // same\n    return 0;\n  }\n"
        "  return a + b;", 1)})
    rewrite = after({"m.js": JS.replace("  if (a === b) {",
                                        "  if (a === -b) {", 1)})
    removed = after({"m.js": JS.replace(
        "  if (a === b) {\n    return 0;\n  }\n  return a + b;",
        "  return a + b;", 1)})
    assert leerie._cites_changed(g, pre, reformat, [JS_CITE]) is False
    assert leerie._cites_changed(g, pre, rewrite, [JS_CITE]) is True
    assert leerie._cites_changed(g, pre, removed, [JS_CITE]) is True


@needs_parser
def test_an_edit_of_a_copy_of_the_cited_code_elsewhere_is_no_change(
        leerie, tmp_path):
    """The quote stands twice. A citation at the second copy's line names
    it, and the commit rewrote the first: no change to the code it names.
    A citation whose number drifted off both (it says line 12) names
    neither, so no edit of either is a change to it — never the first
    copy's."""
    repo, pre, after = _repo(tmp_path, {"m.js": JS})
    g = leerie._git_at(repo)
    first = after({"m.js": JS.replace("  if (a === b) {",
                                      "  if (a !== b) {", 1)})
    second_cite = {**JS_CITE, "line_start": 8, "line_end": 8}
    drifted = {**JS_CITE, "line_start": 12, "line_end": 12}
    assert leerie._cites_changed(g, pre, first, [drifted]) is False
    assert leerie._cites_changed(g, pre, first, [second_cite]) is False
    assert leerie._cites_changed(g, pre, first, [JS_CITE]) is True


@needs_parser
def test_a_layout_that_is_structure_reads_as_a_change(leerie, tmp_path):
    """Moving a line out of its block by its indentation changes the nodes
    enclosing its tokens: a change, with no table of languages. Re-spacing
    within the line is none."""
    py = "def f(x):\n    if x:\n        y = 1\n        return y\n"
    repo, pre, after = _repo(tmp_path, {"f.py": py})
    g = leerie._git_at(repo)
    cite = {"path": "f.py", "line_start": 4, "line_end": 4,
            "quote": "        return y"}
    out = after({"f.py": py.replace("        return y", "    return y")})
    spaced = after({"f.py": py.replace("        y = 1\n        return y",
                                       "        y = 1\n        return  y")})
    assert leerie._cites_changed(g, pre, out, [cite]) is True
    assert leerie._cites_changed(g, pre, spaced, [cite]) is False


@needs_parser
@pytest.mark.parametrize("path,text,edited,spaced", [
    # Dart and TOML leave a string's contents to no token, between its
    # quote tokens; YAML a quoted value's.
    ("a.dart", 'var s = "prod";', 'var s = "dev";', 'var  s =  "prod" ;'),
    ("a.yaml", 'url: "http://x"', 'url: "http://y"',
     'url:   "http://x"  # same'),
    ("a.toml", 'version = "1.0"', 'version = "2.0"', 'version  =   "1.0"'),
])
def test_a_string_the_grammar_leaves_between_tokens_is_code(
        leerie, tmp_path, path, text, edited, spaced):
    """A stretch between two tokens holding more than whitespace and
    comments is code: an edit of a string's contents there is a change.
    Re-spacing and a comment around it, whitespace between tokens, are
    none."""
    repo, pre, after = _repo(tmp_path, {path: text + "\n"})
    g = leerie._git_at(repo)
    cite = {"path": path, "line_start": 1, "line_end": 1, "quote": text}
    # Every blob parses: the reading is the executable form's, not lines'.
    assert all(leerie._executable_tokens(path, (t + "\n").encode())
               for t in (text, edited, spaced))
    assert leerie._cites_changed(
        g, pre, after({path: edited + "\n"}), [cite]) is True
    assert leerie._cites_changed(
        g, pre, after({path: spaced + "\n"}), [cite]) is False


@needs_parser
def test_quote_marks_the_grammar_leaves_between_tokens_are_code(
        leerie, tmp_path):
    """Kotlin leaves a string's quote marks to no token: an escaped string
    made a raw one (its quotes tripled) keeps its content token `a\\b` and
    changes its value — `\\b` is an escape in one, two bytes in the other.
    Each gap holding a quote mark is an entry at its own offsets."""
    text = 'val s = "a\\b"'
    repo, pre, after = _repo(tmp_path, {"a.kt": text + "\n"})
    g = leerie._git_at(repo)
    cite = {"path": "a.kt", "line_start": 1, "line_end": 1, "quote": text}
    assert leerie._cites_changed(
        g, pre, after({"a.kt": 'val s = """a\\b"""\n'}), [cite]) is True
    toks = leerie._executable_tokens("a.kt", (text + "\n").encode())
    gaps = [(t[2], s_, e_) for t, s_, e_ in toks if t[1] is None]
    assert gaps == [(b' "', 7, 9), (b'"\n', 12, 14)]


def test_a_file_no_grammar_reads_is_read_by_its_lines(leerie, tmp_path):
    """Nothing says whitespace is not code in a file no parser reads: a
    re-spacing of its cited line is a change, as the diff says."""
    repo, pre, after = _repo(tmp_path, {"n.unknownext": "a b\nkeep\n"})
    g = leerie._git_at(repo)
    cite = {"path": "n.unknownext", "line_start": 1, "line_end": 1,
            "quote": "a b"}
    assert leerie._cites_changed(
        g, pre, after({"n.unknownext": "a  b\nkeep\n"}), [cite]) is True


def test_tokens_changed_reads_the_span_alone(leerie):
    """An aligned change outside the span is none; one inside it, or an
    insertion strictly between two of its tokens, is."""
    a = list("abcdefg")
    assert leerie._tokens_changed(a, list("abcdefX"), 2, 4) is False
    assert leerie._tokens_changed(a, list("abXdefg"), 2, 4) is True
    assert leerie._tokens_changed(a, list("abcXdefg"), 2, 4) is True
    assert leerie._tokens_changed(a, list("abXcdefg"), 2, 4) is False


# --- a swing that only reformats its target spends nothing ------------------

REFORMATTED = ("def add(a, b):\n    if a==b :\n        return 0\n"
               "    return a + b\n")


@needs_parser
def test_a_swing_that_only_reformats_its_target_spends_nothing(
        leerie, tmp_path, monkeypatch):
    """Round 1 removes the ruled guard and breaks the pinned case: a swing
    is told to change the guard's lines. Round 2's swing commits a re-spacing
    of the guard alone — the tree changed, the guard's code did not. It is
    no attempt: settled `no_change`, its set not spent, never kept; and the
    guard still stands."""
    w = World(leerie, tmp_path)
    _start_guarded(w)
    _inject_verdict(leerie, monkeypatch, "both_can_hold")
    w.edits = [lambda w: w.commit({"calc.py": UNGUARDED}),
               lambda w: w.commit({"calc.py": REFORMATTED})]
    rec = w.run(monkeypatch)
    g1 = _groups(rec)[0]
    assert g1["rolled_back"] is True
    assert g1["parts_changed"] == {"0": [PART]}
    [kb] = rec["keep_both_open"]
    assert kb["targets"] == {"probe": False, "parts": [PART]}
    g2 = _groups(rec)[1]
    assert g2.get("escalation_swing") is True
    assert not g2.get("no_change"), "the swing's commit changed the tree"
    assert not g2.get("rolled_back")
    d = rec["keep_both_driven"][kb["key"]]
    assert [a["outcome"] for a in d["attempts"]] == ["no_change"]
    assert leerie._redrive_keep_both_spent(rec, 0, kb["keep_pinned"]) is False
    assert g2.get("keep_both_changed", []) == []
    assert g2["keep_both_unchanged"] == [kb["key"]]
    assert leerie._redrive_keep_both_tried(kb, g2) is False
    assert leerie._redrive_keep_both_kept(kb, g2) is False
    assert "if a==b :" in (w.staging / "calc.py").read_text()


def test_a_probe_swing_that_changed_the_tree_tried(leerie):
    """No line says where a probe's fix goes: a swing told to make its probe
    pass tried whenever its group changed the tree; a parts-only swing tried
    only when one of its parts' code changed."""
    probe = {"key": "p", "targets": {"probe": True, "parts": [PART]}}
    parts = {"key": "q", "targets": {"probe": False, "parts": [PART]}}
    old = {"key": "o"}  # scheduled before targets: its probe
    ge = {"keep_both_unchanged": ["p", "q", "o"]}
    assert leerie._redrive_keep_both_tried(probe, ge) is True
    assert leerie._redrive_keep_both_tried(old, ge) is True
    assert leerie._redrive_keep_both_tried(parts, ge) is False
    assert leerie._redrive_keep_both_tried(parts, {}) is True
    assert leerie._redrive_keep_both_tried(probe, {"no_change": True}) is False
