"""A merge check runs under its CI job's toolchain (DESIGN §6½ *A merge check
runs under its CI job's toolchain*, #1353).

The worker's toolchain entries are held to what code reads itself
(`_ci_toolchain_problems`); a refused entry is asked again, and only refused
tools are taken from the new answer (`_ci_toolchain_settle`); every confirmed
version is installed at provision (`_ci_toolchain_provision`) and put on the
check's `PATH` just ahead of mise's shims (`_ci_run`); every other tool runs
from the run's tools file, as before, and the PR names it. Tools, versions,
labels and URLs are synthetic placeholders."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.conftest import _run, measured_tmp_files
from tests.test_ci_parity import WORKFLOW, _baseline, _commit
from tests.test_ci_parity import _check as _parity_check
from tests.test_ci_parity import env  # noqa: F401

WF = """\
name: ci
on: [pull_request]
jobs:
  lintjob:
    runs-on: runner-9.9
    steps:
      - uses: example/setup-rt@v1
        with:
          rt-version:   '4.2'
      - run: lintx src
"""
LABELS = """\
# Labels

| Image | Label | Software |
| --- | --- | --- |
| Box 9.9 | `runner-9.9` | [box99][box99] |
| Box 8.8 | `runner-8.8` | [box88](https://lists.example/box88-list.md) |

[box99]: https://lists.example/images/box99-list.md
"""
SOFT99 = """\
# Box 9.9
- Rtx 4.2.7
-   lintx   1.4.2
- pkgy 0.9.0-1
"""
SOFT88 = "# Box 8.8\n- lintx 1.1.0\n"
LURL = "https://lists.example/labels.md"
U99 = "https://lists.example/images/box99-list.md"
U88 = "https://lists.example/box88-list.md"
DOCS = {LURL: LABELS, U99: SOFT99, U88: SOFT88,
        "https://lists.example/page.html": "<!DOCTYPE html><html>" + SOFT99}


def _tree(tmp_path: Path, wf: str = WF) -> Path:
    t = tmp_path / "tree"
    (t / ".github" / "workflows").mkdir(parents=True)
    (t / ".github" / "workflows" / "ci.yml").write_text(wf)
    (t / ".tool-pin").write_text("lintx 1.4.2\n")
    return t


def _img(tool, version, quote, url=U99, label_quote="| Box 9.9 | `runner-9.9` | [box99][box99] |"):
    return {"tool": tool, "version": version, "source": "runner_image",
            "file": ".github/workflows/ci.yml", "quote": quote, "url": url,
            "label_url": LURL, "label_quote": label_quote}


def _step(tool, version, quote, source="setup_step",
          file=".github/workflows/ci.yml"):
    return {"tool": tool, "version": version, "source": source,
            "file": file, "quote": quote, "url": "", "label_url": "",
            "label_quote": ""}


def _check(cid, toolchain, command="lintx src"):
    return {"id": cid, "command": command, "argv": command.split(),
            "source": {"file": ".github/workflows/ci.yml", "job": "lintjob",
                       "step": "s"},
            "toolchain": toolchain}


EXACT = {("lintx", "1.4.2"): "1.4.2", ("lintx", "1.4"): "1.4.2",
         ("rt", "4.2"): "4.2.7", ("lintx", "1.1.0"): "1.1.0"}


# --- the evidence rule ----------------------------------------------------

def test_each_entry_is_held_to_what_its_source_says(leerie, tmp_path):
    tree = _tree(tmp_path)
    ok = _check("ok", [
        # A setup step's line, its padding re-rendered (whitespace runs
        # collapsed), a prefix as written.
        _step("rt", "4.2", "rt-version: '4.2'"),
        # A version file's line.
        _step("lintx", "1.4.2", "lintx 1.4.2", "version_file", ".tool-pin"),
    ])
    assert leerie._ci_toolchain_problems(ok, tree, DOCS, EXACT) == {}
    img = _check("img", [_img("lintx", "1.4.2", "- lintx 1.4.2")])
    assert leerie._ci_toolchain_problems(img, tree, DOCS, EXACT) == {}
    # A `none` entry states nothing to hold.
    none = _check("none", [{**_step("gox", "", ""), "source": "none"}])
    assert leerie._ci_toolchain_problems(none, tree, DOCS, EXACT) == {}


def test_a_wrong_image_a_page_or_an_unlinked_list_is_refused(leerie, tmp_path):
    tree = _tree(tmp_path)
    p = leerie._ci_toolchain_problems
    # A: a true line of the label list naming another label (the image an
    # older label meant), with its own true software line.
    wrong = _check("w", [_img(
        "lintx", "1.1.0", "lintx 1.1.0", url=U88,
        label_quote="| Box 8.8 | `runner-8.8` | [box88](https://lists.example/box88-list.md) |")])
    assert "runner labels" in p(wrong, tree, DOCS, EXACT)["lintx"]
    # D: a software list the quoted label line does not link.
    unlinked = _check("u", [_img(
        "lintx", "1.1.0", "lintx 1.1.0", url=U88)])
    assert "does not link" in p(unlinked, tree, DOCS, EXACT)["lintx"]
    # D: an HTML page holding the right line.
    page = _check("h", [_img("lintx", "1.4.2", "lintx 1.4.2",
                             url="https://lists.example/page.html")])
    assert "HTML" in p(page, tree, DOCS, EXACT)["lintx"]
    # B: a quote that is in no line of what code read.
    made_up = _check("m", [_img("lintx", "1.4.2", "lintx 1.4.3")])
    assert "not within one line" in p(made_up, tree, DOCS, EXACT)["lintx"]


def test_a_version_must_be_written_in_the_quote_and_resolve(leerie, tmp_path):
    tree = _tree(tmp_path)
    p = leerie._ci_toolchain_problems
    suffixed = _check("s", [_img("pkgy", "0.9.0-1", "pkgy 0.9.0-1")])
    assert "no packaging suffix" in p(suffixed, tree, DOCS,
                                      {("pkgy", "0.9.0-1"): "0.9.0"})["pkgy"]
    upstream = _check("u", [_img("pkgy", "0.9.0", "pkgy 0.9.0-1")])
    assert p(upstream, tree, DOCS, {("pkgy", "0.9.0"): "0.9.0"}) == {}
    assert "mise resolves no version" in p(upstream, tree, DOCS, {})["pkgy"]
    other = _check("o", [_step("rt", "4.3", "rt-version: '4.2'")])
    assert "not a version written" in p(other, tree, DOCS, EXACT)["rt"]


def test_the_job_labels_are_its_own_blocks_words(leerie, tmp_path):
    tree = _tree(tmp_path)
    got = leerie._ci_job_labels(tree, _check("x", []))
    assert "runner-9.9" in got and "runner-8.8" not in got
    # A file that is no YAML job holds no label: its image entry is refused.
    c = _check("x", [_img("lintx", "1.4.2", "lintx 1.4.2")])
    c["source"]["job"] = "nosuchjob"
    assert leerie._ci_job_labels(tree, c) is None
    assert "cannot be read" in leerie._ci_toolchain_problems(
        c, tree, DOCS, EXACT)["lintx"]


# A second job on another runner: its label is in the file, not in lintjob.
WF_TWO_JOBS = WF + """\
  otherjob:
    runs-on: runner-8.8
    steps:
      - run: lintx other
"""
L88 = ("| Box 8.8 | `runner-8.8` | "
       "[box88](https://lists.example/box88-list.md) |")


def test_a_label_is_named_as_a_whole_word(leerie, tmp_path):
    # A job on `runner-9` is not on `runner-9.9`, though the one label is a
    # prefix of the other: the line naming `runner-9.9` names no label of it.
    tree = _tree(tmp_path, WF.replace("runs-on: runner-9.9",
                                      "runs-on: runner-9"))
    c = _check("w", [_img("lintx", "1.4.2", "lintx 1.4.2")])
    assert leerie._ci_job_labels(tree, c) == ["example/setup-rt@v1",
                                              "runner-9"]
    assert "runner labels" in leerie._ci_toolchain_problems(
        c, tree, DOCS, EXACT)["lintx"]


def test_a_jobs_labels_are_its_own_never_another_jobs(leerie, tmp_path):
    tree = _tree(tmp_path, WF_TWO_JOBS)
    p = leerie._ci_toolchain_problems
    mine = _check("m", [_img("lintx", "1.1.0", "lintx 1.1.0", url=U88,
                             label_quote=L88)])
    got = leerie._ci_job_labels(tree, mine)
    assert "runner-9.9" in got and "runner-8.8" not in got
    # The other job's runner, with its own true lines, is not lintjob's.
    assert "runner labels" in p(mine, tree, DOCS, EXACT)["lintx"]
    # The same entry on the job that runs on it holds, its label line linking
    # its software list inline.
    theirs = _check("t", [_img("lintx", "1.1.0", "lintx 1.1.0", url=U88,
                               label_quote=L88)], "lintx other")
    theirs["source"]["job"] = "otherjob"
    assert leerie._ci_job_labels(tree, theirs) == ["runner-8.8"]
    assert p(theirs, tree, DOCS, EXACT) == {}


def test_a_quote_is_matched_within_one_line_never_across_two(leerie, tmp_path):
    # Two adjacent lines of the CI file, joined, are in no one line of it.
    tree = _tree(tmp_path)
    c = _check("s", [_step("rt", "4.2", "rt-version: '4.2' - run: lintx src")])
    assert "not within one line" in leerie._ci_toolchain_problems(
        c, tree, DOCS, EXACT)["rt"]


def test_a_version_is_a_dotted_prefix_never_a_digit_prefix(leerie, tmp_path):
    # `1.4` is not a version of `1.41.0`, though mise resolves `1.4`.
    tree = _tree(tmp_path)
    (tree / ".pin41").write_text("lintx 1.41.0\n")
    c = _check("v", [_step("lintx", "1.4", "lintx 1.41.0", "version_file",
                           ".pin41")])
    assert "not a version written" in leerie._ci_toolchain_problems(
        c, tree, DOCS, EXACT)["lintx"]
    ok = _check("v", [_step("lintx", "1.41", "lintx 1.41.0", "version_file",
                            ".pin41")])
    assert leerie._ci_toolchain_problems(
        ok, tree, DOCS, {("lintx", "1.41"): "1.41.0"}) == {}


def test_an_html_label_list_is_refused(leerie, tmp_path):
    # A page holding the label list's whole text (a rendered file view) is
    # not the list's raw text, whatever its lines say.
    tree = _tree(tmp_path)
    page = "https://lists.example/labels.html"
    docs = {**DOCS, page: "<!DOCTYPE html><html>\n" + LABELS}
    c = _check("h", [{**_img("lintx", "1.4.2", "lintx 1.4.2"),
                      "label_url": page}])
    assert "HTML" in leerie._ci_toolchain_problems(c, tree, docs,
                                                   EXACT)["lintx"]
    # The same entry, the label list its raw text, holds.
    raw = _check("r", [_img("lintx", "1.4.2", "lintx 1.4.2")])
    assert leerie._ci_toolchain_problems(raw, tree, docs, EXACT) == {}


def test_a_list_is_fetched_confined_and_only_over_https(
        leerie, env, tmp_path, monkeypatch):  # noqa: F811
    calls: list[tuple[list[str], str]] = []
    rc = [0]

    async def capture(argv, *, grants, **kw):
        calls.append((list(argv), kw.get("label", "")))
        return subprocess.CompletedProcess(argv, rc[0], "the list\n", "")
    kinds: list[str] = []
    real = leerie._measurement_grants

    def grants(st, tree, kind=leerie.MEASURE_KIND):
        kinds.append(kind)
        return real(st, tree, kind)
    monkeypatch.setattr(leerie, "_run_confined_capture", capture)
    monkeypatch.setattr(leerie, "_measurement_grants", grants)
    plan = tmp_path / "plan"
    plan.mkdir()
    monkeypatch.setattr(leerie, "_judgment_cwd", lambda st: str(plan))
    # A URL the worker gave that is not https is never fetched.
    for url in ("http://lists.example/a.md", "file:///etc/passwd",
                "--output=/x"):
        assert _run(leerie._ci_fetch_text(env["st"], url)) == ""
    assert calls == []
    got = _run(leerie._ci_fetch_text(env["st"], U99))
    assert got == "the list\n"
    argv = calls[0][0]
    assert argv[0] == "curl" and argv[-1] == U99
    assert argv[argv.index("--proto") + 1] == "=https"
    assert argv[argv.index("--proto-redir") + 1] == "=https"
    assert kinds == [leerie.TOOLCHAIN_KIND]
    # A fetch that failed reads as no document.
    rc[0] = 22
    assert _run(leerie._ci_fetch_text(env["st"], U99)) == ""


# --- the re-ask -----------------------------------------------------------

def _stub_evidence(leerie, monkeypatch, exact=EXACT):
    fetched: list[str] = []

    async def fetch(st, url):
        fetched.append(url)
        return DOCS.get(url, "")

    async def latest(st, tool, version):
        return exact.get((tool, version), ""), ""
    monkeypatch.setattr(leerie, "_ci_fetch_text", fetch)
    monkeypatch.setattr(leerie, "_mise_latest", latest)
    return fetched


def test_a_reask_takes_only_refused_tools_and_never_changes_the_checks(
        leerie, tmp_path, monkeypatch):
    tree = _tree(tmp_path)
    _stub_evidence(leerie, monkeypatch)
    good_rt = _step("rt", "4.2", "rt-version: '4.2'")
    res = {"checks": [
        _check("a", [good_rt, _img("lintx", "1.1.0", "lintx 1.1.0", url=U88)]),
        _check("b", [_img("lintx", "1.4.2", "lintx 1.4.2")], "lintx other"),
    ]}
    asked: list[list[str]] = []

    async def once(feedback):
        asked.append(feedback)
        # The new answer fixes the refused tool, changes an accepted one,
        # and drops check b.
        return {"checks": [_check("a", [
            _step("rt", "4.2", "nothing like it"),
            _img("lintx", "1.4.2", "lintx 1.4.2")])]}
    caps = {"judgment_check_rounds": 3}
    _run(leerie._ci_toolchain_settle(object(), caps, res, tree, once))
    assert len(asked) == 1 and "TOOLCHAIN: check 'a' tool 'lintx'" in \
        asked[0][0]
    a, b = res["checks"]
    assert [c["id"] for c in res["checks"]] == ["a", "b"]
    assert a["toolchain"][0] == {**good_rt, "exact": "4.2.7"}
    assert a["toolchain"][1]["url"] == U99
    assert a["toolchain"][1]["exact"] == "1.4.2"
    assert "toolchain_refused" not in a
    assert b["toolchain"][0]["exact"] == "1.4.2"


def test_a_tool_still_refused_after_its_rounds_falls_back_alone(
        leerie, tmp_path, monkeypatch):
    tree = _tree(tmp_path)
    _stub_evidence(leerie, monkeypatch)
    bad = _img("lintx", "1.1.0", "lintx 1.1.0", url=U88)
    res = {"checks": [_check("a", [_step("rt", "4.2", "rt-version: '4.2'"),
                                   bad])]}
    asked: list[list[str]] = []

    async def once(feedback):
        asked.append(feedback)
        return {"checks": [_check("a", [
            _img("lintx", "1.1.0", f"lintx 1.1.0 {len(asked)}", url=U88)])]}
    _run(leerie._ci_toolchain_settle(object(), {"judgment_check_rounds": 3},
                                     res, tree, once))
    assert len(asked) == 2
    a = res["checks"][0]
    assert [x["tool"] for x in a["toolchain_refused"]] == ["lintx"]
    assert a["toolchain"][0]["exact"] == "4.2.7"
    assert "exact" not in a["toolchain"][1]
    assert leerie._ci_toolchain_wanted(a)["rt"] == ("4.2.7", "")
    assert leerie._ci_toolchain_wanted(a)["lintx"][0] is None


def test_an_answer_leaving_a_refused_tool_out_keeps_it_refused(
        leerie, tmp_path, monkeypatch):
    # A tool left out of the new answer is still a tool the check runs: it
    # stays listed, refused, and the PR can name it.
    tree = _tree(tmp_path)
    _stub_evidence(leerie, monkeypatch)
    bad = _img("lintx", "1.1.0", "lintx 1.1.0", url=U88)
    res = {"checks": [_check("a", [bad])]}

    async def once(feedback):
        return {"checks": [_check("a", [])]}
    _run(leerie._ci_toolchain_settle(object(), {"judgment_check_rounds": 3},
                                     res, tree, once))
    a = res["checks"][0]
    assert a["toolchain"] == [bad]
    assert [x["tool"] for x in a["toolchain_refused"]] == ["lintx"]


def test_a_failed_reask_keeps_what_stands(leerie, tmp_path, monkeypatch):
    tree = _tree(tmp_path)
    _stub_evidence(leerie, monkeypatch)
    res = {"checks": [_check("a", [
        _step("rt", "4.2", "rt-version: '4.2'"),
        _img("lintx", "1.1.0", "lintx 1.1.0", url=U88)])]}

    async def once(feedback):
        raise leerie.WorkerError("worker died")
    _run(leerie._ci_toolchain_settle(object(), {"judgment_check_rounds": 3},
                                     res, tree, once))
    a = res["checks"][0]
    assert a["toolchain"][0]["exact"] == "4.2.7"
    assert [x["tool"] for x in a["toolchain_refused"]] == ["lintx"]


# The CI file of `test_ci_parity`'s harness, its job stating a runtime
# version, and a check that passes only where an `rt` program is on PATH.
SETUP_RT = ("      - uses: example/setup-rt@v1\n        with:\n"
            "          rt-version: '4.2'\n")
NEEDS_RT = ("import os, sys\n"
            "sys.exit(0 if any(os.path.isfile(os.path.join(p, 'rt'))\n"
            "                  for p in os.environ['PATH'].split(':'))\n"
            "         else 3)\n")
RT_ENTRY = {"tool": "rt", "version": "4.2", "source": "setup_step",
            "file": ".github/workflows/ci.yml", "quote": "rt-version: '4.2'",
            "url": "", "label_url": "", "label_quote": ""}


def _mise_boundary(leerie, monkeypatch, tmp_path):
    """mise as the process boundary, everything else confined for real:
    `mise latest` resolves rt@4.2 to 4.2.7, `install` makes its `bin/rt`,
    `where` / `bin-paths` answer for what exists."""
    real = leerie._run_confined_capture
    seen: list[list[str]] = []

    async def capture(argv, **kw):
        if argv[0] != "mise":
            return await real(argv, **kw)
        seen.append(list(argv))
        d = tmp_path / "installs" / argv[-1].replace("@", "-")
        if argv[1] == "install":
            (d / "bin").mkdir(parents=True, exist_ok=True)
            (d / "bin" / "rt").write_text("#!/bin/sh\n")
            return subprocess.CompletedProcess(argv, 0, "", "")
        if not d.is_dir():
            return subprocess.CompletedProcess(argv, 1, "", "")
        out = str(d if argv[1] == "where" else d / "bin") + "\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    async def latest(st, tool, version):
        return {("rt", "4.2"): "4.2.7"}.get((tool, version), ""), ""
    monkeypatch.setattr(leerie, "_run_confined_capture", capture)
    monkeypatch.setattr(leerie, "_mise_latest", latest)
    return seen


def test_discovery_holds_each_toolchain_and_asks_again_about_a_refused_one(
        env, monkeypatch, tmp_path):  # noqa: F811
    # Through the real `_ci_discover`: only the worker and mise are stubbed.
    leerie = env["leerie"]
    _commit(env, {".github/workflows/ci.yml": WORKFLOW.replace(
        "    steps:\n", "    steps:\n" + SETUP_RT, 1)})
    _mise_boundary(leerie, monkeypatch, tmp_path)
    made_up = {**RT_ENTRY, "tool": "lintx", "version": "9.9",
               "quote": "lintx 9.9"}
    prompts: list[str] = []

    async def worker(**kw):
        prompts.append(kw["user_prompt"])
        c = _parity_check("lint", ["python3", "lint.py", "src"])
        c["toolchain"] = [dict(RT_ENTRY), dict(made_up)]
        return {"checks": [c], "excluded": []}
    monkeypatch.setattr(leerie, "claude_p", worker)
    out = _run(leerie._ci_discover(env["staging"], env["st"], env["caps"],
                                   {"ci_checks": "sonnet"},
                                   {"ci_checks": "medium"}))
    rounds = env["caps"]["judgment_check_rounds"]
    assert len(prompts) == rounds
    assert ["TOOLCHAIN: check 'lint' tool 'lintx'" in x for x in prompts] == \
        [False] + [True] * (rounds - 1)
    c = out["checks"][0]
    assert c["toolchain"][0]["exact"] == "4.2.7"
    assert "exact" not in c["toolchain"][1]
    assert [x["tool"] for x in c["toolchain_refused"]] == ["lintx"]
    assert "not within one line" in c["toolchain_refused"][0]["why"]


# --- provision and the check's PATH ---------------------------------------

def _ent(tool, exact, source="runner_image"):
    return {"tool": tool, "version": exact or "", "source": source,
            "file": "f", "quote": exact or "", "url": "", "label_url": "",
            "label_quote": "", **({"exact": exact} if exact else {})}


def _rec(cid, toolchain, **kw):
    return {"id": cid, "selected": True, "cwd": ".", "toolchain": toolchain,
            **kw}


def _stub_mise(leerie, monkeypatch, tmp_path, *, missing=(),
               where_fails=(), bin_fails=(), install_fails=()):
    """mise as a process boundary: `install` makes the version's directory
    unless `missing`; `where` / `bin-paths` answer for one that exists."""
    seen: list[list[str]] = []

    async def capture(argv, **kw):
        seen.append(list(argv))
        spec = argv[-1]
        d = tmp_path / "installs" / spec.replace("@", "-")
        out, rc = "", 0
        if argv[1] == "install":
            if spec not in missing:
                (d / "bin").mkdir(parents=True, exist_ok=True)
            rc = 1 if spec in install_fails else 0
        elif argv[1] in ("where", "bin-paths"):
            if (not d.is_dir()
                    or (argv[1] == "where" and spec in where_fails)
                    or (argv[1] == "bin-paths" and spec in bin_fails)):
                rc = 1
            else:
                out = str(d if argv[1] == "where" else d / "bin") + "\n"
        return subprocess.CompletedProcess(argv, rc, out, "")
    monkeypatch.setattr(leerie, "_run_confined_capture", capture)
    plan = tmp_path / "plan"
    plan.mkdir(exist_ok=True)
    monkeypatch.setattr(leerie, "_judgment_cwd", lambda st: str(plan))
    return seen


def _path_seen_by(leerie, env, rec, label):  # noqa: F811
    st = env["st"]
    out = _run(leerie._ci_run(
        ["sh", "-c", f'printf %s "$PATH" > "$TMPDIR/{label}"'],
        tree=env["staging"], rec=rec, st=st, caps=env["caps"], label=label))
    got = measured_tmp_files(st.run_dir, label)
    return out, (got[0].read_text() if got else None)


def test_an_installed_version_leads_path_and_a_fallback_runs_as_today(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    # Each confirmation fails alone in one case: an install that left no
    # directory, one that exited nonzero, a `where` that does not know the
    # version, a version with no bin directory.
    seen = _stub_mise(leerie, monkeypatch, tmp_path,
                      missing={"lintx@2.0.9"},
                      install_fails={"lintx@5.0.9"},
                      where_fails={"lintx@6.0.9"},
                      bin_fails={"lintx@7.0.9"})
    recs = [
        _rec("pinned", [_ent("lintx", "1.4.9")]),
        _rec("not-installed", [_ent("lintx", "2.0.9")]),
        _rec("refused", [_ent("lintx", "")],
             toolchain_refused=[{"tool": "lintx", "why": "no"}]),
        _rec("matrix", [_ent("rt", "3.1.9", "setup_step"),
                        _ent("rt", "3.2.9", "setup_step")]),
        _rec("none", [_ent("lintx", "", "none")]),
        _rec("install-failed", [_ent("lintx", "5.0.9")]),
        _rec("where-failed", [_ent("lintx", "6.0.9")]),
        _rec("no-bin", [_ent("lintx", "7.0.9")]),
    ]
    _run(leerie._ci_toolchain_provision(env["st"], recs))
    by = {r["id"]: r for r in recs}
    want = str(tmp_path / "installs" / "lintx-1.4.9" / "bin")
    assert by["pinned"]["toolchain_path"] == [want]
    assert by["pinned"]["toolchain_state"]["lintx"]["state"] == "installed"
    fallbacks = ("not-installed", "refused", "matrix", "none",
                 "install-failed", "where-failed", "no-bin")
    for cid in fallbacks:
        assert "toolchain_path" not in by[cid], cid
        assert all(s["state"] == "fallback"
                   for s in by[cid]["toolchain_state"].values()), cid
    assert "more than one" in by["matrix"]["toolchain_state"]["rt"]["why"]
    assert "did not hold" in by["refused"]["toolchain_state"]["lintx"]["why"]
    # Provision only ever installs under its own grant, each version once.
    assert {a[1] for a in seen} <= {"install", "where", "bin-paths"}
    assert sum(a[1] == "install" for a in seen) == 5
    out, path = _path_seen_by(leerie, env, by["pinned"], "P1")
    shims = str(leerie._mise_data_dir() / "shims")
    lead = path.split(":")
    assert out["rc"] == 0 and want in lead
    assert lead.index(want) == (lead.index(shims) - 1 if shims in lead
                                else 0)
    assert lead.count(want) == 1
    for cid in fallbacks:
        out, path = _path_seen_by(leerie, env, by[cid], f"P-{cid}")
        assert out["rc"] == 0, cid
        assert "installs" not in path, cid


def test_the_baseline_runs_a_check_under_its_ci_jobs_version(
        env, monkeypatch, tmp_path):  # noqa: F811
    # Through the real baseline (discovery, selection, provision, the run):
    # a check that fails without its job's `rt` passes on the base, because
    # the version its job states was settled, installed and put on its PATH.
    leerie = env["leerie"]
    _commit(env, {".github/workflows/ci.yml": WORKFLOW.replace(
        "    steps:\n",
        "    steps:\n" + SETUP_RT + "      - run: python3 needs_rt.py\n", 1),
        "needs_rt.py": NEEDS_RT})
    seen = _mise_boundary(leerie, monkeypatch, tmp_path)
    c = _parity_check("rtcheck", ["python3", "needs_rt.py"])
    c["toolchain"] = [dict(RT_ENTRY)]
    env["checks"][:] = [c]
    rec = _baseline(env)["rtcheck"]
    want = str(tmp_path / "installs" / "rt-4.2.7" / "bin")
    assert rec["toolchain_path"] == [want]
    assert rec["toolchain_state"]["rt"] == {"state": "installed",
                                            "exact": "4.2.7", "bin": [want]}
    assert (rec["gate"], rec["base"]["rc"]) == ("plain", 0)
    assert [a[1] for a in seen] == ["install", "where", "bin-paths"]


def test_ci_run_keeps_what_leads_path_ahead_of_the_toolchain(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    # What leads PATH ahead of mise's shims (leerie's own CLI) still leads
    # the command's PATH; the toolchain sits between it and the shims.
    lead = tmp_path / "leerie-cli"
    lead.mkdir()
    shims = str(leerie._mise_data_dir() / "shims")
    monkeypatch.setenv("PATH", f"{lead}:{shims}:{os.environ['PATH']}")
    tc = str(tmp_path / "tc" / "bin")
    rec = {"cwd": ".", "toolchain_path": [tc]}
    out, path = _path_seen_by(leerie, env, rec, "P-lead")
    assert out["rc"] == 0
    assert path.split(":")[:3] == [str(lead), tc, shims]


def test_path_prepend_is_ordered_and_deduplicated(leerie, monkeypatch):
    # Where mise exec puts them: just ahead of mise's own shims, so what
    # leads PATH before them (leerie's vendored CLI) still leads.
    monkeypatch.setenv("MISE_DATA_DIR", "/m")
    assert leerie._ci_toolchain_path("/v:/m/shims:/b:/c", ["/b", "/x"]) == \
        "/v:/b:/x:/m/shims:/c"
    assert leerie._ci_toolchain_path("/a:/b:/c", ["/b", "/x"]) == "/b:/x:/a:/c"
    assert leerie._ci_toolchain_path("", ["/x"]) == "/x"


def test_a_record_without_a_toolchain_is_unchanged(leerie, env):  # noqa: F811
    out, path = _path_seen_by(leerie, env, {"cwd": "."}, "P0")
    assert out["rc"] == 0 and path is not None
    assert not any("installs" in p for p in path.split(":"))


def test_selection_keeps_the_toolchain(leerie, env):  # noqa: F811
    c = {"id": "x", "kind": "lint", "command": "python3 lint.py src",
         "argv": ["python3", "lint.py", "src"],
         "shell": ["bash", "-e", "{0}"], "cwd": ".", "env": [],
         "prerequisites": [], "trigger": ["pull_request"],
         "path_filters": [], "requires": [], "strict_argv": [],
         "strict_command": "",
         "source": {"file": ".github/workflows/ci.yml", "job": "checks",
                    "step": "s"},
         "coverage": {"summary_path": "", "config_file": "", "thresholds": []},
         "notes": "", "toolchain": [_ent("lintx", "1.4.9")],
         "toolchain_refused": [{"tool": "rt", "why": "no"}]}
    rec = leerie._ci_select([c], env["staging"])[0]
    assert rec["selected"], rec.get("reason")
    assert rec["toolchain"] == c["toolchain"]
    assert rec["toolchain_refused"] == c["toolchain_refused"]


def test_a_failing_toolchain_install_leaves_every_check_on_todays_tools(
        leerie, env, monkeypatch):  # noqa: F811
    async def boom(st, recs, want):
        raise RuntimeError("registry down")
    monkeypatch.setattr(leerie, "_ci_toolchain_install", boom)
    recs = [_rec("pinned", [_ent("lintx", "1.4.9")])]
    _run(leerie._ci_toolchain_provision(env["st"], recs))
    assert "toolchain_path" not in recs[0]
    assert recs[0]["toolchain_state"]["lintx"]["state"] == "fallback"
    assert "registry down" in recs[0]["toolchain_state"]["lintx"]["why"]


def test_nothing_installable_asks_nothing(leerie, monkeypatch):
    asked = []

    async def install(st, recs, want):
        asked.append(recs)
    monkeypatch.setattr(leerie, "_ci_toolchain_install", install)
    recs = [{"id": "a", "selected": True},
            {"id": "b", "selected": True,
             "toolchain": [_ent("x", "", "none")]}]
    _run(leerie._ci_toolchain_provision(object(), recs))
    assert asked == []
    assert "toolchain_state" not in recs[0]
    assert recs[1]["toolchain_state"]["x"]["state"] == "fallback"


def test_an_entry_that_continues_a_run_installs_the_ci_versions_again(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    # The host's toolchain cache is not run state: a resume installs and
    # confirms again what the finished baseline's checks run under, through
    # the entry's own toolchain step.
    seen = _stub_mise(leerie, monkeypatch, tmp_path)
    st = env["st"]
    gone = str(tmp_path / "old-cache" / "lintx" / "bin")
    st.data["ci_parity"] = {"baseline_done": True, "checks": [
        _rec("pinned", [_ent("lintx", "1.4.9")], gate="plain",
             toolchain_path=[gone],
             toolchain_state={"lintx": {"state": "installed",
                                        "exact": "1.4.9", "bin": [gone]}}),
        _rec("unselected", [_ent("rt", "3.1.9")], selected=False)]}
    st.save()
    _run(leerie._ensure_toolchain_installed(st))
    assert [a for a in seen if a[1] == "install"] == [
        ["mise", "install", "lintx@1.4.9"]]
    want = str(tmp_path / "installs" / "lintx-1.4.9" / "bin")
    rec = st.data["ci_parity"]["checks"][0]
    assert rec["toolchain_path"] == [want]
    saved = leerie.json.loads((st.run_dir / "state.json").read_text())
    assert saved["ci_parity"]["checks"][0]["toolchain_path"] == [want]
    # A baseline not yet finished provisions its own checks when it runs.
    seen.clear()
    st.data["ci_parity"]["baseline_done"] = False
    _run(leerie._ensure_toolchain_installed(st))
    assert seen == []


def test_a_resume_whose_version_no_longer_confirms_drops_its_old_path(
        leerie, env, monkeypatch, tmp_path):  # noqa: F811
    # A version a resume can no longer confirm is a fallback: the directory
    # the earlier entry confirmed is off the check's PATH, as its state says.
    _stub_mise(leerie, monkeypatch, tmp_path, where_fails={"lintx@1.4.9"})
    st = env["st"]
    old = tmp_path / "old-cache" / "lintx" / "bin"
    old.mkdir(parents=True)
    st.data["ci_parity"] = {"baseline_done": True, "checks": [
        _rec("pinned", [_ent("lintx", "1.4.9")], gate="plain",
             toolchain_path=[str(old)],
             toolchain_state={"lintx": {"state": "installed",
                                        "exact": "1.4.9",
                                        "bin": [str(old)]}})]}
    st.save()
    _run(leerie._ensure_toolchain_installed(st))
    rec = st.data["ci_parity"]["checks"][0]
    assert "toolchain_path" not in rec
    assert rec["toolchain_state"]["lintx"] == {
        "state": "fallback", "why": "lintx@1.4.9 is not installed"}
    saved = leerie.json.loads((st.run_dir / "state.json").read_text())
    assert "toolchain_path" not in saved["ci_parity"]["checks"][0]
    out, path = _path_seen_by(leerie, env, rec, "P-stale")
    assert out["rc"] == 0 and str(old) not in path.split(":")


# --- the PR ---------------------------------------------------------------

def test_the_pr_names_a_gating_check_that_ran_a_fallback(leerie):
    def rec(cid, state, **kw):
        return {"id": cid, "selected": True, "toolchain_state": state, **kw}
    state = {"ci_parity": {"checks": [
        rec("lintjob", {"lintx": {"state": "fallback",
                                  "why": "its CI job states no version"},
                        "rt": {"state": "installed", "exact": "4.2.7",
                               "bin": ["/b"]}}, gate="plain"),
        rec("allgood", {"rt": {"state": "installed", "exact": "4.2.7",
                               "bin": ["/b"]}}, gate="plain"),
        rec("nogate", {"lintx": {"state": "fallback", "why": "w"}}),
    ]}}
    lines = leerie._ci_toolchain_fallback_lines(state)
    assert len(lines) == 1
    assert "lintjob" in lines[0] and "lintx" in lines[0]
    assert "its CI job states no version" in lines[0]
    assert "rt" not in lines[0].replace("from the run", "")
    groups = leerie._pr_not_verified(state, lambda sid: True)
    assert lines[0] in groups["Regression checks the run could not settle"]
