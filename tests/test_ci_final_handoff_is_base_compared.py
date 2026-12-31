"""Every hand-off of a red merge check is what its run printed and the base's
passing run did not, read whole (DESIGN §8 *The lines a check's fixer is
handed are the commit's own*; issue #1439).

On one run a linter that prints only its first 20 diagnostics passed on the
base with 85 warnings. A final-conformer round made one line too long, and
the check's formatter failed. The final pass recorded the red gate with every
diagnostic its capped run printed, which were the base's own 20 warnings, and
handed that list to two final-conformer rounds and three re-drive groups as
"red because of this run's changes". None of them fixed the error, which the
cap hid, and the run ended unconverged.

Here a real check script has that shape: warnings in a file, a formatting
error printed with no position when `src/a.ts` holds `BAD_FORMAT`, its plain
form capped, its strict form uncapped. It runs in a real git repository
through the real `_run_ci_parity_final` with real B* reruns; only the
workers, the broker cgroup and the host-pressure gate are stubbed. The last
test drives the real CI-parity baseline and `_run_final_conformance`, with
the build, lint and test axes' measurement and the conformer stubbed.
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_ci_parity import (PY, _baseline, _check, _commit,  # noqa: F401
                                  env)
from tests.test_delivery_redrive import World
from tests.test_final_conformance_merge_checks import _conformer_result
from tests.test_kept_rounds_keep_merge_checks_green import _quiet_ci

CAP = 3
LINT = r'''
import pathlib, sys
strict = "--strict" in sys.argv
text = pathlib.Path("src/a.ts").read_text()
diags = [f"src/b.ts:{i + 1}:1 lint/style/noNonNullAssertion ━━━━━━━━━━━━"
         for i in range(6)]
bad = "BAD_FORMAT" in text
if bad:
    diags.append("src/a.ts format ━━━━━━━━━━━━━━━━━━━━━━━━")
shown = diags if strict else diags[:%d]
for d in shown:
    print(d)
    print()
    if "format" in d:
        print("  × Formatter would have printed the following content:")
    else:
        print("  ! Forbidden non-null assertion.")
    print()
if len(shown) < len(diags):
    print("The number of diagnostics exceeds the limit allowed.")
    print(f"Diagnostics not shown: {len(diags) - len(shown)}.")
print(f"Checked 2 files in {1000 + len(text)}ms. No fixes applied.")
if bad:
    print("Found 1 error.")
print("Found 6 warnings.")
sys.exit(1 if bad or strict else 0)
''' % CAP

BASE_FILE = "src/b.ts"


def _world(leerie, tmp_path, monkeypatch, *, strict: bool) -> World:
    real_final = leerie._run_ci_parity_final
    w = World(leerie, tmp_path, n_sets=0)
    w.install(monkeypatch)
    # The real final pass, not World's stub.
    monkeypatch.setattr(leerie, "_run_ci_parity_final", real_final)
    _quiet_ci(leerie, monkeypatch, w.caps)
    script = tmp_path / "lint.py"
    script.write_text(LINT)
    rec = {"id": "lint", "kind": "lint", "cwd": ".", "env": [],
           "prerequisites": [], "requires": [],
           "argv": [sys.executable, str(script)], "strict_argv": [],
           "selected": True, "gate": "plain", "base": {"rc": 0},
           # As on the audited run, where the plain gate passed at the
           # baseline: the tool's omission line is known only without a
           # strict form here.
           "omitted": "" if strict else r"^Diagnostics not shown: \d+\.$"}
    if strict:
        # The baseline's reading of its uncapped form, red there on the
        # warnings: a diagnostic ratchet, its log and tree kept.
        bwt = tmp_path / "base-wt"
        _git(w.repo, "worktree", "add", "-q", "--detach", str(bwt), w.base)
        log = tmp_path / "base-lint-strict.log"
        with log.open("w") as f:
            rc = subprocess.run([sys.executable, str(script), "--strict"],
                                cwd=bwt, stdout=f, stderr=subprocess.STDOUT,
                                check=False).returncode
        rec.update({
            "strict_argv": [sys.executable, str(script), "--strict"],
            "ratchet": "diagnostic",
            "base": {"rc": 0, "strict_rc": rc, "strict_log": str(log),
                     "where": str(bwt),
                     "diagnostics": leerie._ci_diagnostic_keys(
                         log.read_text(), bwt, ".")}})
    w.st.data["ci_parity"] = {"baseline_done": True, "base_sha": w.base,
                              "checks": [rec]}
    w.st.save()
    return w


def _base_keys_named(text: str) -> bool:
    return BASE_FILE in text or "noNonNullAssertion" in text


def test_the_final_pass_hands_the_error_its_whole_reading_printed_not_the_bases_warnings(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, strict=True)
    w.write("export const a = 1; // BAD_FORMAT\n", "the run's change")
    new, u = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps))
    # The strict reading locates the position-less error as its file's
    # diagnostic, new against the base (#1440).
    assert (new["id"], new["why"], new["diagnostics"]) == (
        "lint", "new_diagnostics", ["src/a.ts\tformat"])
    assert (u["id"], u["why"], u["rc"]) == ("lint", "red", 1)
    # Its capped plain run printed only the base's warnings; its strict run,
    # read against the base's strict run, names the error, first.
    assert u["read_by"] == "strict"
    assert u["lines"][:3] == [
        "src/a.ts format ━━━━━━━━━━━━━━━━━━━━━━━━",
        "Found 1 error.",
        "  × Formatter would have printed the following content:"]
    assert u["located"] is True
    assert not any(_base_keys_named(ln) for ln in u["lines"])
    # No key the base locates too: only the error to route by.
    assert u["diagnostics"] == ["src/a.ts\tformat"]
    assert u["since"] == w.base
    note = leerie._format_ci_unmet_feedback([u])
    assert "    src/a.ts format ━━━━━━━━━━━━━━━━━━━━━━━━" in note
    assert not _base_keys_named(note)
    assert "Run the command" not in note and "run the command" not in note


def test_a_capped_reading_names_nothing_as_new_and_says_where_it_last_passed(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, strict=False)
    w.write("export const a = 1;\n", "a green change")
    assert asyncio.run(leerie._run_ci_parity_final(
        w.dir, w.st, w.caps)) == []
    green = _git(w.staging, "rev-parse", "HEAD")
    w.write("export const a = 1; // BAD_FORMAT\n", "the breaking change")
    (u,) = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps))
    assert (u["read_by"], u["lines"], u["located"], u["diagnostics"]) == (
        "gate", [], False, [])
    # The commit it last passed at, and the files changed since.
    assert (u["since"], u["changed"]) == (green, ["src/a.ts"])
    note = leerie._format_ci_unmet_feedback([u])
    assert not _base_keys_named(note)
    assert (f"(It passed at {green[:12]} and fails here" in note
            and "The files changed since: src/a.ts." in note)
    assert "run the command" not in note.lower()


def test_the_redrive_reads_a_red_gate_against_the_base_it_was_handed(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch, strict=True)
    w.write("export const a = 1; // BAD_FORMAT\n", "the run's change")
    _, u = asyncio.run(leerie._run_ci_parity_final(w.dir, w.st, w.caps))
    head = _git(w.staging, "rev-parse", "HEAD")
    tree = asyncio.run(leerie._ci_tree(w.st, head, w.staging))
    # The final pass kept its measurement of that tree: what a group starting
    # there reads.
    assert tree in w.st.data["ci_parity"]["measured"]
    note = {**u, "kind": "ci_check", "key": "ci-lint"}
    got = leerie._redrive_checks_read(w.st, w.caps, [note], tree, [])
    # Red, and the one key it locates that the base did not is the error:
    # never a base warning to settle or route by.
    assert got == {"ci-lint": {"green": False,
                               "diagnostics": ["src/a.ts\tformat"]}}


def test_a_rule_drawn_to_the_paths_width_is_the_same_line(leerie):
    assert (leerie._ci_line_key("biome.json:2:14 deserialize ━━━━━━━━━")
            == leerie._ci_line_key("biome.json:2:14 deserialize ━━━━━━━━━━"))
    assert (leerie._ci_line_key("a.ts format ━━━")
            != leerie._ci_line_key("b.ts format ━━━"))


def test_no_hand_off_tells_its_worker_to_run_the_whole_check(leerie):
    b = {"id": "lint", "why": "red", "argv": ["lint"], "cwd": ".",
         "lines": [], "located": False, "since": "a" * 40,
         "changed": ["src/a.ts"]}
    texts = [leerie._merge_check_reask_note({"pre_sha": "a" * 40,
                                             "broke": [b]}),
             leerie._redrive_merge_check_note(b)["detail"],
             leerie._format_ci_unmet_feedback([b])]
    for t in texts:
        assert "run the command" not in t.lower()
        assert "Run each command" not in t
        assert "src/a.ts" in t


# --- the final conformer converges on it ------------------------------------

# The toy linter of `tests/test_ci_parity.py`'s workflow (`python3 lint.py
# src`, `--strict`), capped: a warning per `WARN` line, then a position-less
# formatter error per `FORMAT` line; the plain form prints only the first and
# says how many it left out, exiting non-zero only on an error; the strict
# form prints every one and exits non-zero on any.
CAPPED_LINT = r'''
import pathlib, sys
strict = "--strict" in sys.argv
warns, errors = [], []
for p in sorted(pathlib.Path(sys.argv[1]).rglob("*.txt")):
    for n, line in enumerate(p.read_text().splitlines(), 1):
        if "WARN" in line:
            warns.append(f"{p}:{n}:3 lint/style {line.strip()} ━━━━")
        if "FORMAT" in line:
            errors.append(f"{p} format ━━━━━━━━")
diags = warns + errors
shown = diags if strict else diags[:1]
for d in shown:
    print(d)
    if "format" in d:
        print("  × Formatter would have printed the following content:")
if len(shown) < len(diags):
    print(f"Diagnostics not shown: {len(diags) - len(shown)}.")
sys.exit(1 if errors or (strict and diags) else 0)
'''


@pytest.fixture
def capped(leerie, monkeypatch, request):
    """A run whose base passes a capped linter with a warning, and whose
    integrated tree adds one formatting error the cap hides."""
    import tests.test_ci_parity as tcp
    monkeypatch.setattr(tcp, "LINT", CAPPED_LINT)
    env = request.getfixturevalue("env")
    env["checks"][:] = [_check("lint", [PY, "lint.py", "src"],
                               strict=[PY, "lint.py", "src", "--strict"])]
    recs = _baseline(env)
    assert (recs["lint"]["gate"], recs["lint"]["ratchet"]) == (
        "plain", "diagnostic")
    _commit(env, {"src/a.txt": "fine\nFORMAT bad\n"})
    st = env["st"]
    st.repo_set("base_sha", st.data["ci_parity"]["base_sha"])
    st.save()

    async def axes(tree, axes_map, st_, caps, **kw):
        return {a: {"ran": True, "measured": True, "passed": True,
                    "command": "x", "summary": ""}
                for a in ("build", "lint", "tests")}
    monkeypatch.setattr(leerie, "_measure_axes", axes)
    return env


def test_a_capped_linters_one_new_error_is_fixed_in_one_round(
        leerie, capped, monkeypatch):
    env = capped
    prompts: list[str] = []

    async def conformer(**kw):
        if kw.get("schema_key") == "ci_reading":
            # The red gate's first measured run, read for the tool's own
            # "not shown" line (#1440): it quotes it word for word.
            out = kw["user_prompt"].split("printed:\n", 1)[1]
            return {"omitted_line": next(
                ln for ln in out.splitlines()
                if ln.startswith("Diagnostics not shown")),
                "strict_argv": []}
        if kw.get("schema_key") == "check_narrowing":
            # The final tree's diff from the base is read for a change that
            # narrows a check (DESIGN §8 *A merge check's coverage on the
            # shipped tree is never narrower than on the base*): none here.
            return {"narrowing": []}
        # A fixer fixes what it is shown: the error, when it is named.
        prompts.append(kw["user_prompt"])
        if "src/a.txt format" in kw["user_prompt"]:
            _commit(env, {"src/a.txt": "fine\n"})
        return _conformer_result()
    monkeypatch.setattr(leerie, "claude_p", conformer)
    asyncio.run(leerie._run_final_conformance(
        env["run_dir"], env["st"], env["caps"],
        {w: "sonnet" for w in leerie.WORKER_TYPES},
        {w: None for w in leerie.WORKER_TYPES}))
    assert len(prompts) == 1
    # The quote checked out: the check reads its capped runs by it now.
    assert env["st"].data["ci_parity"]["checks"][0]["omitted"] == (
        r"^Diagnostics\ not\ shown:\ \d+\.$")
    assert "    src/a.txt format ━━━━━━━━" in prompts[0]
    # The base's warning, all the capped run printed, is not handed.
    assert "old.txt" not in prompts[0]
    assert env["st"].data["ci_parity"]["final"]["unmet"] == []
