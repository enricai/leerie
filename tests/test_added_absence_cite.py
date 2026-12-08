"""An absence claim about the run's own lines is checked over the lines the
run added (DESIGN §8 *Delivery detection*; #833).

#833 (leerie 0.113.118 → 0.113.129): required item 0 was a constraint over the
run's change — "the fix, its tests, comments and fixtures must not name
anything the report names". Every one of 30 judge calls found it met and
cited the absence of those names as `ABSENT:<dir>/`, the only absence form
there was. `git grep -E` over HEAD's whole files matched text already on the
run's base (fixtures and comments from earlier work), so each met was
rejected `absent_found`; two of three samples were unmet votes with no unmet
part, the re-drive recorded `no_code_target`, and the run ended unconverged
on an item none of the run's 791 added lines broke.

`ABSENT_ADDED[:<pathspec>]` is the claim the judges were checking: no line
the run added since its own start matches. These run the real
`_delivery_record`, `_verify_delivery_cite`, `_delivery_screen_sample` and
`_delivery_judge_unmet` over a real git tree; only `claude_p` is stubbed.
"""
from __future__ import annotations

import asyncio
import functools
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from stub_helpers import _delivery_tree  # noqa: E402
from tests.conftest import run_git_out  # noqa: E402

_git = functools.partial(run_git_out, config=("user.email=t@t", "user.name=t"))

ITEM = ("The fix, its tests, comments and fixtures name nothing the report "
        "names; made-up examples only.")
NAMES = "[Zz]ephyrcorp|zephyr-jobs"


def _added(regex: str = NAMES, spec: str = "") -> dict:
    return {"path": "ABSENT_ADDED" + (f":{spec}" if spec else ""),
            "line_start": 0, "line_end": 0, "quote": regex}


def _whole(regex: str = NAMES, spec: str = "") -> dict:
    return {"path": "ABSENT" + (f":{spec}" if spec else ""),
            "line_start": 0, "line_end": 0, "quote": regex}


def _staging(leerie, tmp_path,
             run_files: dict[str, str | bytes] | None = None,
             moves: tuple[tuple[str, str], ...] = (),
             base_files: dict[str, str | bytes] | None = None):
    """A staging tree whose own start already names the report's names in
    a fixture and a comment (earlier work), and the run's change on top:
    `run_files` written, `moves` renamed — by default clean lines only;
    `base_files` are on the own start too."""
    st = leerie.State(tmp_path / "state", "r833")
    staging = _delivery_tree(leerie._staging_path(st.run_dir))
    (staging / "fx").mkdir(exist_ok=True)
    (staging / "fx/legacy.json").write_text('{"site": "zephyrcorp"}\n')
    (staging / "src").mkdir(exist_ok=True)
    (staging / "src/handler.py").write_text(
        "# seen first on Zephyrcorp's form\ndef handle(x):\n    return x\n")
    (staging / "src/moved.py").write_text(
        "# zephyr-jobs once\nA = 1\nB = 2\nC = 3\nD = 4\n")
    _write(staging, base_files or {})
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "own start")
    own_start = _git(staging, "rev-parse", "HEAD")
    files = {"src/handler.py": ("# seen first on Zephyrcorp's form\n"
                                "def handle(x):\n"
                                "    return x.strip() or 'example-site'\n"),
             "tests/test_handler.py": ("def test_blank():\n"
                                       "    assert handle(' ') == "
                                       "'example-site'\n")}
    files.update(run_files or {})
    _write(staging, files)
    for old, new in moves:
        _git(staging, "mv", old, new)
    _git(staging, "add", "-A")
    _git(staging, "commit", "-qm", "the run's change")
    st.data = {"task": "handle a blank value", "worker_count": 0,
               "required_items": [{"item": ITEM}],
               "repo_state_before_planning": {"head": own_start}}
    return st, staging


def _write(root, files: dict[str, str | bytes]) -> None:
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            (root / rel).write_bytes(body)
        else:
            (root / rel).write_text(body)


def _status(leerie, st, staging, cite: dict, record=None) -> str:
    if record is None:
        record = leerie._delivery_record(st.run_dir, st, None)
    return leerie._verify_delivery_cite(cite, staging, record, {})


def test_base_text_never_refutes_a_claim_about_the_run_s_lines(leerie,
                                                               tmp_path):
    """The #833 tree: the names are on the base, the run added none. The
    whole-tree claim is refuted by the base; the claim about the run's own
    lines holds — the same regex, the same pathspec."""
    st, staging = _staging(leerie, tmp_path)
    record = leerie._delivery_record(st.run_dir, st, None)
    assert record.own_start == st.data["repo_state_before_planning"]["head"]
    assert _status(leerie, st, staging, _whole(), record) == "absent_found"
    assert _status(leerie, st, staging, _added(), record) == "absent_ok"
    assert _status(leerie, st, staging, _whole(spec="src/"),
                   record) == "absent_found"
    assert _status(leerie, st, staging, _added(spec="src/"),
                   record) == "absent_ok"
    assert "absent_ok" in leerie._DELIVERY_CITE_OK


def test_a_line_the_run_added_refutes_it(leerie, tmp_path):
    """Each way the run can write a matching line: a new file, a new line
    in a base file, a base line the run edited that still carries the name,
    and a line the run added to a file it renamed."""
    cases = {
        "new file": {"tests/fixtures/site.json": '{"s": "zephyr-jobs"}\n'},
        "added line": {"src/handler.py": (
            "# seen first on Zephyrcorp's form\ndef handle(x):\n"
            "    return x or 'zephyrcorp'\n")},
        "edited base line": {"src/handler.py": (
            "# seen first on Zephyrcorp's own form\ndef handle(x):\n"
            "    return x\n")},
    }
    for n, (why, files) in enumerate(cases.items()):
        st, staging = _staging(leerie, tmp_path / str(n), files)
        assert _status(leerie, st, staging, _added()) == "absent_found", why
    st, staging = _staging(
        leerie, tmp_path / "mv",
        {"src/moved.py": "# zephyr-jobs once\nA = 1\nB = 2\nC = 3\nD = 4\n"
                         "E = 'zephyrcorp'\n"},
        moves=(("src/moved.py", "src/renamed.py"),))
    assert _status(leerie, st, staging, _added()) == "absent_found"


def test_a_renamed_base_file_is_not_the_run_s_lines(leerie, tmp_path):
    """A file the run only moved keeps the base's lines: its matches are
    base text (renames followed), and a pathspec outside every added match
    holds."""
    st, staging = _staging(leerie, tmp_path,
                           moves=(("src/moved.py", "src/renamed.py"),))
    assert _status(leerie, st, staging, _added()) == "absent_ok"
    st, staging = _staging(
        leerie, tmp_path / "scoped",
        {"tests/fixtures/site.json": '{"s": "zephyr-jobs"}\n'})
    assert _status(leerie, st, staging, _added(spec="src/")) == "absent_ok"
    assert _status(leerie, st, staging, _added(spec="tests/")) == \
        "absent_found"


# A binary fixture: git reads it as binary (NUL bytes), not as text.
BLOB_WITH_NAME = b"\x89IMG\x00\x01 zephyrcorp \x00\x02\n"
BLOB_CLEAN = b"\x89IMG\x00\x01 example \x00\x02\n"


def test_a_binary_file_s_lines_are_read_not_skipped(leerie, tmp_path):
    """A binary file the run added, or edited to carry the name, is the
    run's text like any other; one only on the base is not."""
    st, staging = _staging(leerie, tmp_path / "add",
                           {"tests/fixtures/shot.bin": BLOB_WITH_NAME})
    assert _status(leerie, st, staging, _added()) == "absent_found"
    st, staging = _staging(leerie, tmp_path / "edit",
                           {"fx/shot.bin": BLOB_WITH_NAME},
                           base_files={"fx/shot.bin": BLOB_CLEAN})
    assert _status(leerie, st, staging, _added()) == "absent_found"
    st, staging = _staging(leerie, tmp_path / "base",
                           base_files={"fx/shot.bin": BLOB_WITH_NAME})
    assert _status(leerie, st, staging, _added(spec="fx/")) == "absent_ok"
    assert _status(leerie, st, staging,
                   _whole(spec="fx/*.bin")) == "absent_found"


def test_what_shows_nothing(leerie, tmp_path):
    """No own start to diff from, a regex `git grep -E` cannot read, or an
    empty one: no check ran, so the claim is neither shown nor refuted."""
    st, staging = _staging(leerie, tmp_path)
    assert _status(leerie, st, staging, _added(), "") == "added_unmeasured"
    assert _status(leerie, st, staging,
                   _added("(?i)zephyrcorp")) == "bad_regex"
    assert _status(leerie, st, staging, _added("")) == "bad_regex"
    assert "added_unmeasured" in leerie._DELIVERY_CITE_SHOWS_NOTHING
    assert "added_unmeasured" not in leerie._DELIVERY_CITE_OK


def test_the_screen_keeps_the_met_and_a_real_refutation_stands(leerie,
                                                               tmp_path):
    st, staging = _staging(leerie, tmp_path)
    record = leerie._delivery_record(st.run_dir, st, None)

    def screened(cite: dict, rec=record) -> dict:
        return leerie._delivery_screen_sample({"verdicts": [{
            "item_index": 0, "met": True, "evidence": "no names added",
            "parts": [{"requirement": ITEM, "kind": "static",
                       "status": "met", "cites": [cite]}]}]},
            staging, rec, {})
    v = screened(_added())["verdicts"][0]
    assert (v["met"], v.get("rejected"), v["parts"][0]["status"]) == \
        (True, None, "met")
    # No own start: not inspected — re-asked, never an unmet vote.
    scr = screened(_added(), "")
    v = scr["verdicts"][0]
    assert v["parts"][0]["status"] == "not_inspected"
    assert v.get("rejected") != "part_uncited"
    assert leerie._delivery_uninspected(scr, [0]) == [0]
    # The run's own matching line is a refutation.
    st2, staging2 = _staging(
        leerie, tmp_path / "bad",
        {"tests/fixtures/site.json": '{"s": "zephyr-jobs"}\n'})
    v = leerie._delivery_screen_sample({"verdicts": [{
        "item_index": 0, "met": True, "evidence": "no names added",
        "parts": [{"requirement": ITEM, "kind": "static", "status": "met",
                   "cites": [_added()]}]}]}, staging2,
        leerie._delivery_record(st2.run_dir, st2, None), {})["verdicts"][0]
    assert v["met"] is False and v.get("rejected")


def _judge(leerie, tmp_path, monkeypatch, cite: dict,
           run_files: dict[str, str] | None = None):
    st, staging = _staging(leerie, tmp_path, run_files)
    calls: list[str] = []

    async def fake(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        calls.append(kw["sid"])
        return {"verdicts": [{
            "item_index": 0, "met": True,
            "evidence": "grep of the run's added lines finds no name",
            "parts": [{"requirement": ITEM, "kind": "static",
                       "checklist_index": 0, "status": "met",
                       "cites": [cite]}]}]}
    monkeypatch.setattr(leerie, "claude_p", fake)
    details: dict = {}
    routing: dict = {}
    record = leerie._delivery_record(st.run_dir, st, None)
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        st.data["task"], st.data["required_items"], staging, st,
        {**leerie.DEFAULT_CAPS}, {}, {}, "final", exec_digest=record,
        item_details=details, routing=routing))
    return unmet, details, calls


def test_the_833_item_is_met(leerie, tmp_path, monkeypatch):
    """Before the fix the #833 judges could cite only `ABSENT:<dir>/`, which
    the base refutes: every sample's met was an unmet vote and the item was
    confirmed unmet with no unmet part. Cited over the run's own lines, the
    item is met on the first sample."""
    unmet, details, calls = _judge(leerie, tmp_path, monkeypatch,
                                   _added(spec="src/"))
    assert unmet == []
    d = details[0]
    assert (d["samples"], d["unmet_votes"], d["rejected"]) == (1, 0, 0)
    assert len(calls) == 1


def test_the_whole_tree_claim_is_still_refuted_by_the_base(leerie, tmp_path,
                                                           monkeypatch):
    """The control: the same item cited as a whole-tree absence is still
    refuted by the base — `ABSENT` keeps its meaning ("remove Y" is a claim
    about the tree)."""
    unmet, details, _c = _judge(leerie, tmp_path / "w", monkeypatch,
                                _whole(spec="src/"))
    assert [u["item_index"] for u in unmet] == [0]
    assert details[0]["unmet_votes"] == details[0]["rejected"] > 0


def test_a_name_the_run_added_keeps_the_item_unmet(leerie, tmp_path,
                                                   monkeypatch):
    unmet, details, _c = _judge(
        leerie, tmp_path, monkeypatch, _added(),
        {"tests/fixtures/site.json": '{"s": "zephyr-jobs"}\n'})
    assert [u["item_index"] for u in unmet] == [0]
    assert details[0]["unmet_votes"] == details[0]["rejected"] > 0
