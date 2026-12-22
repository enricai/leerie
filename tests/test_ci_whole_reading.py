"""A check's diagnostics are compared only from a whole reading (DESIGN §9
*A check's diagnostics are compared only from a whole reading*, #1337).

A linter that prints only part of the diagnostics it found, and says so in
a line of its own, made the diagnostic ratchet compare whatever subset it
chose to print: a new diagnostic outside the printed part went unseen (mode
1), and a printed part that shifted looked like new diagnostics (mode 2).

Driven on the real path with `tests/test_ci_parity.py`'s fixture (real git,
real child processes; only the worker `claude_p`, the broker and the
host-pressure gate stubbed). `caplint.py` prints the warnings of the biggest
files first and stops after two, then `Diagnostics not shown: N.`;
`--max-diagnostics=none` lifts the limit, `=0` prints none, `--quiet` hides
one file's, `--tty` prints a format no reader locates, and a `CAPPED` file
in the tree makes it ignore the flag.
"""
from __future__ import annotations

import json
import os
import stat

import pytest

from tests.test_ci_parity import (  # noqa: F401
    _baseline, _commit, _final, _git, env)
from tests.test_ci_parity import _check
from tests.conftest import _run

CAPLINT = r'''
import pathlib, sys
args = sys.argv[1:]
strict = "--strict" in args
lim = 2
for a in args:
    if a.startswith("--max-diagnostics="):
        v = a.split("=", 1)[1]
        lim = None if v == "none" else int(v)
if pathlib.Path("CAPPED").exists():
    lim = 2
diags = []
files = sorted(pathlib.Path(args[0]).rglob("*.txt"),
               key=lambda p: (-p.stat().st_size, str(p)))
for p in files:
    for n, line in enumerate(p.read_text().splitlines(), 1):
        if strict and "WARN" in line and not (
                "--quiet" in args and p.name == "c.txt"):
            diags.append((p, n, line.strip()))
shown = diags if lim is None else diags[:lim]
for p, n, t in shown:
    print(f"In {p} line {n}: {t}" if "--tty" in args
          else f"{p}:{n}:3 lint/style {t}")
if len(shown) < len(diags):
    print(f"Diagnostics not shown: {len(diags) - len(shown)}.")
sys.exit(1 if diags else 0)
'''
PLAIN = ["python3", "caplint.py", "src"]
STRICT = [*PLAIN, "--strict"]
WHOLE = [*STRICT, "--max-diagnostics=none"]
PAD = "fine\n" * 10


def _capped_repo(env) -> None:
    """A repository whose strict lint prints 2 of its 7 warnings."""
    s = env["staging"]
    (s / "caplint.py").write_text(CAPLINT)
    (s / "src" / "a.txt").write_text("WARN a1\n")
    (s / "src" / "b.txt").write_text("WARN b1\nWARN b2\n")
    (s / "src" / "c.txt").write_text("WARN c1\nWARN c2\nWARN c3\n" + PAD)
    wf = s / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + "      - run: python3 caplint.py src\n")
    _git(s, "add", "-A")
    _git(s, "commit", "-qm", "capped linter")


def _worker(leerie, env, monkeypatch, *, strict=STRICT,
            proposals=(WHOLE,), respelled=()) -> list[dict]:
    """Discovery types lint with `strict`; `ci_reading` quotes the output's
    own "not shown" line, word for word, and proposes `proposals` in turn;
    a respelling answers `respelled`. Returns every call's kwargs."""
    calls: list[dict] = []
    env["checks"][:] = [_check("lint", PLAIN, strict=strict)]
    reader = iter(proposals)
    respell = iter(respelled)

    async def fake_claude_p(**kw):
        calls.append(kw)
        if kw["sid"].startswith("ci-reading"):
            out = kw["user_prompt"].split("printed:\n", 1)[1]
            said = next((ln for ln in out.splitlines()
                         if ln.startswith("Diagnostics not shown")), "")
            return {"omitted_line": said,
                    "strict_argv": list(next(reader, [])) if said else []}
        if kw["sid"].startswith("ci-checks-strict"):
            return {"checks": [_check("lint", PLAIN,
                                      strict=next(respell, []))],
                    "excluded": []}
        return {"checks": env["checks"], "excluded": []}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    return calls


def _sids(calls: list[dict]) -> list[str]:
    return [c["sid"] for c in calls]


def test_a_capped_reading_is_made_whole_at_the_baseline(
        leerie, env, monkeypatch):
    _capped_repo(env)
    calls = _worker(leerie, env, monkeypatch)
    rec = _baseline(env)["lint"]
    assert _sids(calls) == ["ci-checks", "ci-reading-lint"]
    # The quote checked out: the pattern reads any count of the same line.
    assert rec["omitted"] == r"^Diagnostics\ not\ shown:\ \d+\.$"
    first = rec["base"]["reading_first"]
    assert (first["argv"], first["rc"], first["omitted_line"]) == (
        STRICT, 1, "Diagnostics not shown: 5.")
    assert first["why"] == ("its output says diagnostics were left out: "
                            "Diagnostics not shown: 5.")
    assert first["proposals"] == [{"argv": WHOLE, "why": None}]
    # The form that prints every one is the ratchet, on all 7 warnings.
    assert rec["strict_argv"] == WHOLE
    assert rec["ratchet"] == "diagnostic" and rec["gate"] == "plain"
    assert rec["base"]["diagnostics"] == {
        f"src/{f}.txt\tlint/style WARN {f}{n}": 1
        for f, k in (("a", 1), ("b", 2), ("c", 3)) for n in range(1, k + 1)
    } | {"src/old.txt\tlint/style WARN legacy": 1}


def test_a_shifted_printed_part_is_not_a_new_diagnostic(
        leerie, env, monkeypatch):
    """#1337 proof 1: the printed part shifts on a tree that adds nothing —
    the verdict is the same, measured twice: no new diagnostic."""
    _capped_repo(env)
    _worker(leerie, env, monkeypatch)
    _baseline(env)
    # a.txt grows past c.txt, so a capped print would show a1 first.
    _commit(env, {"src/a.txt": "WARN a1\n" + "fine\n" * 30})
    verdicts = []
    for _ in range(2):
        ci = env["st"].data["ci_parity"]
        ci.pop("final", None)
        ci.pop("measured", None)
        unmet = _final(env)
        verdicts.append((unmet, ci["final"]["unmeasured"],
                         ci["final"]["results"]["lint"]["new_diagnostics"]))
    assert verdicts == [([], [], [])] * 2


def test_a_new_diagnostic_outside_the_printed_part_is_caught(
        leerie, env, monkeypatch):
    """#1337 proof 2: a warning a capped print never shows is found."""
    _capped_repo(env)
    _worker(leerie, env, monkeypatch)
    _baseline(env)
    _commit(env, {"src/b.txt": "WARN b1\nWARN b2\nWARN b3\n"})
    unmet = _final(env)
    assert [(u["id"], u["why"], u["argv"], u["diagnostics"])
            for u in unmet] == [
        ("lint", "new_diagnostics", WHOLE, ["src/b.txt\tlint/style WARN b3"])]


def test_a_final_reading_not_whole_proves_presence_never_absence(
        leerie, env, monkeypatch):
    _capped_repo(env)
    _worker(leerie, env, monkeypatch)
    _baseline(env)
    # The tool goes back to capping on the final tree, adding nothing: no
    # pass — unmeasured, with why.
    _commit(env, {"CAPPED": "", "src/b.txt": "WARN b1\nWARN b2\n\n"})
    assert _final(env) == []
    fin = env["st"].data["ci_parity"]["final"]
    why = ("its output says diagnostics were left out: "
           "Diagnostics not shown: 5.")
    assert fin["unmeasured"] == [{"id": "lint", "why": why}]
    assert fin["results"]["lint"]["partial"] == why
    # A new warning it does print is new all the same.
    _commit(env, {"src/c.txt": "WARN c0\nWARN c1\nWARN c2\nWARN c3\n" + PAD})
    unmet = _final(env)
    assert [(u["why"], u["diagnostics"]) for u in unmet] == [
        ("new_diagnostics", ["src/c.txt\tlint/style WARN c0"])]


def test_the_redrive_never_clears_a_check_on_a_reading_not_whole(
        leerie, env, monkeypatch):
    _capped_repo(env)
    _worker(leerie, env, monkeypatch)
    _baseline(env)
    base = _git(env["staging"], "rev-parse", "HEAD").strip()
    _commit(env, {"CAPPED": "", "src/b.txt": "WARN b1\nWARN b2\n\n"})
    _final(env)
    head = _git(env["staging"], "rev-parse", "HEAD").strip()
    tree = _run(leerie._ci_tree(env["st"], head))
    touched = _run(leerie._ci_touched(env["staging"], base, head))
    note = {"kind": "ci_check", "key": "ci-lint", "id": "lint",
            "why": "new_diagnostics", "cwd": "."}
    args = (env["st"], env["caps"], [note], tree, touched)
    # Read as no measurement: not green, nothing located, so neither
    # cleared nor settled.
    assert leerie._redrive_checks_read(*args) == {
        "ci-lint": {"green": False, "diagnostics": []}}
    assert leerie._redrive_checks_cleared(*args) == set()


def test_a_proposal_that_reads_no_whole_set_is_sent_back_once(
        leerie, env, monkeypatch):
    _capped_repo(env)
    zero = [*STRICT, "--max-diagnostics=0"]
    calls = _worker(leerie, env, monkeypatch, proposals=(zero, WHOLE))
    rec = _baseline(env)["lint"]
    assert _sids(calls) == ["ci-checks", "ci-reading-lint",
                            "ci-reading-lint-2"]
    # `=0` prints none: red and locating nothing, it is no whole reading.
    refused = "exit 1, and its output locates no diagnostic"
    assert rec["base"]["reading_first"]["proposals"] == [
        {"argv": zero, "why": refused}, {"argv": WHOLE, "why": None}]
    again = calls[2]["user_prompt"]
    assert ("You proposed " + json.dumps(zero) + ". It was refused: "
            + refused) in again
    assert rec["strict_argv"] == WHOLE and rec["ratchet"] == "diagnostic"
    assert len(rec["base"]["diagnostics"]) == 7


def test_no_whole_form_drops_the_strict_form(leerie, env, monkeypatch):
    """A proposal that drops a word of the command is refused unrun; one
    that reads a file narrower than the first reading is refused after it
    runs; with no form left the strict form drops, never a ratchet on a
    partial base."""
    _capped_repo(env)
    dropped = ["python3", "caplint.py", "--strict", "--max-diagnostics=none"]
    narrower = [*WHOLE, "--quiet"]
    calls = _worker(leerie, env, monkeypatch, proposals=(dropped, narrower))
    rec = _baseline(env)["lint"]
    assert _sids(calls) == ["ci-checks", "ci-reading-lint",
                            "ci-reading-lint-2"]
    assert rec["base"]["reading_first"]["proposals"] == [
        {"argv": dropped,
         "why": "it drops a word of the command; only flags may change"},
        {"argv": narrower,
         "why": "it locates 0 diagnostic(s) in src/c.txt, where an earlier "
                "reading of the same tree located 2"}]
    why = ("gave no whole reading: its output says diagnostics were left "
           "out: Diagnostics not shown: 5.")
    assert rec["base"]["strict_unmeasured"] == why
    assert rec["strict_argv"] == STRICT
    assert "ratchet" not in rec and rec["gate"] == "plain"
    # The PR names every form tried, each once.
    [line] = leerie._ci_strict_dropped_lines(env["st"].data)
    assert line.endswith(
        "tried `python3 caplint.py src --strict`, `python3 caplint.py "
        "--strict --max-diagnostics=none`, `python3 caplint.py src --strict "
        "--max-diagnostics=none --quiet`")
    # The unrun proposal never ran; the narrower one did.
    logs = env["run_dir"] / "logs" / "ci"
    assert not (logs / "base-lint-whole-1.log").exists()
    assert (logs / "base-lint-whole-2.log").exists()


def test_a_red_reading_that_locates_nothing_is_respelled(
        leerie, env, monkeypatch):
    _capped_repo(env)
    tty = [*WHOLE, "--tty"]
    calls = _worker(leerie, env, monkeypatch, strict=tty,
                    respelled=(WHOLE,))
    rec = _baseline(env)["lint"]
    assert _sids(calls) == ["ci-checks", "ci-reading-lint",
                            "ci-checks-strict-lint"]
    why = "exit 1, and its output locates no diagnostic"
    ask = calls[2]["user_prompt"]
    assert ("strict form gave no reading of its diagnostics where its plain "
            "command runs") in ask
    assert "Why it gave no measurement: " + why + "\n" in ask
    first = rec["base"]["reading_first"]
    assert (first["argv"], first["why"], first["omitted_line"]) == (
        tty, why, "")
    assert rec["strict_argv"] == WHOLE and rec["ratchet"] == "diagnostic"
    assert len(rec["base"]["diagnostics"]) == 7
    assert "omitted" not in rec


def test_a_round_compares_only_from_whole_readings(leerie, env, monkeypatch):
    _capped_repo(env)
    _worker(leerie, env, monkeypatch)
    _baseline(env)
    staging = env["staging"]

    def head() -> str:
        return _git(staging, "rev-parse", "HEAD").strip()

    def round_(pre: str, post: str, label: str) -> dict:
        return _run(leerie._ci_round_regressions(
            env["st"], env["caps"], staging, pre, post, label=label))

    start = head()
    # The commit's reading is not whole and locates nothing new: no break,
    # and no "held" either.
    _commit(env, {"CAPPED": "", "src/b.txt": "WARN b1\nWARN b2\n\n"})
    capped = head()
    out = round_(start, capped, "r1")
    assert (out["broke"], out.get("ratchets_unmeasured")) == ([], ["lint"])
    # A new warning it prints is a break all the same, against a whole
    # start.
    _commit(env, {"src/c.txt": "WARN c0\nWARN c1\nWARN c2\nWARN c3\n" + PAD})
    out = round_(start, head(), "r2")
    assert [(b["why"], b["diagnostics"]) for b in out["broke"]] == [
        ("new_diagnostics", ["src/c.txt\tlint/style WARN c0"])]
    # A start that is not whole is no reference to compare with, though the
    # commit's reading is whole and holds a new warning.
    _git(staging, "rm", "-q", "CAPPED")
    _commit(env, {"src/a.txt": "WARN a1\nWARN a2\n"})
    out = round_(capped, head(), "r3")
    assert (out["broke"], out.get("ratchets_unmeasured")) == ([], ["lint"])


# ---- the quote, checked by code -----------------------------------------

OUT = ("src/c.txt:1:3 lint/style WARN c1\n"
       "\x1b[1mDiagnostics not shown: 5.\x1b[0m\n")


@pytest.mark.parametrize("quote", [
    "Diagnostics hidden: 5.",                 # not a line of the output
    "src/c.txt:1:3 lint/style WARN c1",       # a located diagnostic
    "",
])
def test_a_quote_that_is_not_the_tools_line_is_no_pattern(leerie, quote):
    assert leerie._ci_omitted_pattern_from(quote, OUT) == ""


def test_a_quoted_line_reads_any_count(leerie):
    pat = leerie._ci_omitted_pattern_from("Diagnostics not shown: 5.", OUT)
    assert leerie._ci_omitted_line(
        "a:1:1 x\nDiagnostics not shown: 1234.\n", pat) == (
        "Diagnostics not shown: 1234.")
    assert leerie._ci_omitted_line("Diagnostics not shown: many.\n",
                                   pat) == ""
    assert leerie._ci_reading_partial(
        0, "a:1:1 x\n", {"a\tx": 1}, pat) is None


# ---- every diagnostic is handed -----------------------------------------

def test_the_note_shows_the_first_diagnostics_and_files_them_all(
        leerie, tmp_path):
    limit = leerie._CI_DIAG_LIMIT
    diags = [f"src/f{i:03}.txt\tlint/style WARN {i}" for i in range(limit + 5)]
    few = {"kind": "ci_check", "key": "ci-few", "id": "few",
           "why": "new_diagnostics", "command": "lint",
           "diagnostics": diags[:limit]}
    many = {**few, "key": "ci-many", "id": "many", "diagnostics": diags}
    run_dir = tmp_path / "run"
    notes_dir = run_dir / "notes" / "s1"
    files = leerie._redrive_ci_diag_files([few, many], run_dir, notes_dir)
    path = notes_dir / "ci-many-diagnostics.txt"
    assert files == {"ci-many": str(path)}
    assert path.read_text().splitlines() == [
        d.replace("\t", ": ") for d in diags]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    many["diagnostics_file"] = files["ci-many"]
    note = leerie._redrive_note([few, many], rnd=1, merged=[],
                                held_names=[], defect_shape="",
                                selfcheck=None)
    # The entries are one JSON list in the note.
    entries, _ = json.JSONDecoder().raw_decode(
        note[note.index("\n[") + 1:])
    shown = [e for e in entries if e.get("kind") == "ci_check"]
    by = {e["check"]: e for e in shown}
    assert by["few"]["diagnostics"] == diags[:limit]
    assert "all_diagnostics_file" not in by["few"]
    assert by["many"]["diagnostics"] == diags[:limit]
    assert (by["many"]["diagnostics_total"],
            by["many"]["all_diagnostics_file"]) == (limit + 5, str(path))
    rec: dict = {}
    leerie._redrive_ci_record_handed(rec, [many])
    assert rec["ci_handed"]["many"] == sorted(diags)


def test_the_final_conformer_is_shown_the_first_diagnostics(leerie):
    limit = leerie._CI_DIAG_LIMIT
    diags = [f"src/f{i:03}.txt\tlint/style WARN {i}" for i in range(limit + 3)]
    text = leerie._format_ci_unmet_feedback([
        {"id": "lint", "why": "new_diagnostics", "argv": ["lint"],
         "cwd": ".", "diagnostics": diags}])
    shown = [ln.strip() for ln in text.splitlines()
             if ln.startswith("    src/")]
    assert shown == [d.replace("\t", ": ") for d in diags[:limit]]
    # The rest by file, never "run the command": the conformer is denied a
    # whole run of the check.
    assert text.splitlines()[-1] == (
        f"    ... and 3 more, in: src/f{limit:03}.txt (1), "
        f"src/f{limit + 1:03}.txt (1), src/f{limit + 2:03}.txt (1)")


@pytest.mark.parametrize(("new", "kept"), [
    (["pnpm", "run", "lint", "--", "src", "--max-diagnostics=none"], True),
    (["pnpm", "run", "lint", "--", "--max-diagnostics=none"], False),
])
def test_the_word_after_a_bare_separator_is_kept(leerie, new, kept):
    assert leerie._ci_keeps_words(["pnpm", "run", "lint", "--", "src"],
                                  new) is kept
