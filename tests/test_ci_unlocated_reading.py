"""A reading that cannot explain its check's red is not whole (DESIGN §9 *A
check's diagnostics are compared only from a whole reading*, #1440).

A lint gate green on the base went red on a tree. Its capped run printed
only the base's warnings; its uncapped strict run printed the new error as a
file-level line with no position, which no reader located; and the gate's
own "not shown" line was never learned, because the gate passed at the
baseline. So the tree's reading equalled the base's: the ratchet said "no
new diagnostics" and leerie could name no fault.

Driven on the real path with `tests/test_ci_parity.py`'s fixture (real git,
real child processes; only the worker `claude_p`, the broker and the
host-pressure gate stubbed). `fmtlint.py` prints each `WARN` line of the
`.txt` files under its directory as a positioned warning, a `LONG` line as a
file-level `<path> format ━━━` error, and a `CONFIG` file in the tree as an
error naming no file; errors print after warnings. The plain run prints the
first two and `Diagnostics not shown: N.`, and fails only on an error;
`--strict` fails on warnings too and `--max-diagnostics=none` prints all.
"""
from __future__ import annotations


from tests.test_ci_parity import (  # noqa: F401
    _baseline, _commit, _final, _git, env)
from tests.test_ci_parity import _check
from tests.conftest import _run

FMTLINT = r'''
import pathlib, sys
args = sys.argv[1:]
strict = "--strict" in args
lim = None if "--max-diagnostics=none" in args else 2
warns, errors = [], []
for p in sorted(pathlib.Path(args[0]).rglob("*.txt")):
    for n, line in enumerate(p.read_text().splitlines(), 1):
        if "WARN" in line:
            warns.append(f"{p}:{n}:3 lint/style {line.strip()} ━━━━━━")
        if "LONG" in line:
            errors.append(f"{p} format ━━━━━━━━━━━━━━")
if pathlib.Path("GONE").exists():
    sys.exit(127)
if pathlib.Path("CONFIG").exists():
    errors.append("configuration error: the formatter cannot start")
out = warns + errors
shown = out if lim is None else out[:lim]
for x in shown:
    print(x)
if len(shown) < len(out):
    print(f"Diagnostics not shown: {len(out) - len(shown)}.")
sys.exit(1 if errors or (strict and warns) else 0)
'''
PLAIN = ["python3", "fmtlint.py", "src"]
WHOLE = [*PLAIN, "--strict", "--max-diagnostics=none"]
BASE_GATE = {"src/a.txt\tlint/style WARN a1": 1,
             "src/a.txt\tlint/style WARN a2": 1}


def _repo(env) -> None:
    """A lint gate green at the base whose plain run caps its print, with
    an uncapped strict form red on the base's warnings."""
    s = env["staging"]
    (s / "fmtlint.py").write_text(FMTLINT)
    (s / "src" / "a.txt").write_text("WARN a1\nWARN a2\n")
    (s / "src" / "b.txt").write_text("WARN b1\n")
    wf = s / ".github" / "workflows" / "ci.yml"
    wf.write_text(wf.read_text() + "      - run: python3 fmtlint.py src\n")
    _git(s, "add", "-A")
    _git(s, "commit", "-qm", "capped formatter")


def _worker(leerie, env, monkeypatch) -> list[dict]:
    """Discovery types lint with its uncapped strict form; `ci_reading`
    quotes the output's own "not shown" line word for word. Returns every
    call's kwargs."""
    calls: list[dict] = []
    env["checks"][:] = [_check("lint", PLAIN, strict=WHOLE)]

    async def fake_claude_p(**kw):
        calls.append(kw)
        if kw["sid"].startswith("ci-reading"):
            out = kw["user_prompt"].split("printed:\n", 1)[1]
            said = next((ln for ln in out.splitlines()
                         if ln.startswith("Diagnostics not shown")), "")
            return {"omitted_line": said, "strict_argv": []}
        return {"checks": env["checks"], "excluded": []}
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    return calls


def _measured(env, leerie) -> dict:
    """The final tree's kept raw result of the lint gate."""
    st = env["st"]
    head = _git(env["staging"], "rev-parse", "HEAD").strip()
    tree = _run(leerie._ci_tree(st, head))
    return st.data["ci_parity"]["measured"][tree]["results"]["lint"]


def test_a_file_level_diagnostic_with_no_position_is_located(
        leerie, tmp_path):
    """A line that begins with a file of the tree is that file's
    diagnostic — the shape a real formatter prints (biome 2.5.2's
    `src/zz.ts format ━━━`), recorded from a capped run over warnings."""
    for f in ("a.ts", "zz.ts"):
        (tmp_path / "src").mkdir(exist_ok=True)
        (tmp_path / "src" / f).write_text("x\n")
    out = "\n".join([
        "src/a.ts:2:11 lint/style/noNonNullAssertion  FIXABLE  ━━━━━━━━━━",
        "",
        "  ! Forbidden non-null assertion.",
        "",
        "src/zz.ts format ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        "",
        "  × Formatter would have printed the following content:",
        "",
        "    2   │ - ··if·(x.a·!==·undefined·&&·x.b·!==·undefined)·return·1;",
        "",
        "src/zz.ts",
        "Diagnostics not shown: 11.",
        "Checked 31 files in 4ms. No fixes applied.",
        "Found 1 error.",
    ])
    assert leerie._ci_diagnostic_keys(out, tmp_path, ".") == {
        "src/a.ts\tlint/style/noNonNullAssertion FIXABLE": 1,
        "src/zz.ts\tformat": 1,
    }
    # A position-less line's numbers are what an edit moves: masked.
    assert leerie._ci_diagnostic_keys(
        "src/a.ts ..F.  [ 50%]\n", tmp_path, ".") == {
        "src/a.ts\t..F. [ #%]": 1}


def test_a_red_reading_that_explains_nothing_is_not_whole(leerie):
    lr = leerie
    base = {"f\tw1": 1, "f\tw2": 1}
    # Red, and every key it locates the passing base located too.
    assert lr._ci_reading_partial(1, "", dict(base), "", base) == (
        "exit 1, and its output locates no diagnostic the base's reading "
        "did not")
    # One more of a key the base had is a diagnostic the base did not have.
    assert lr._ci_reading_partial(1, "", {"f\tw1": 2}, "", base) is None
    assert lr._ci_reading_partial(1, "", {"g\tnew": 1}, "", base) is None
    # Green explains itself; with no base reading it is red-and-locates-none.
    assert lr._ci_reading_partial(0, "", dict(base), "", base) is None
    assert lr._ci_reading_partial(1, "", {}, "") == (
        "exit 1, and its output locates no diagnostic")
    assert lr._ci_reading_partial(1, "", {"f\tw1": 1}, "") is None


def test_the_trace_names_the_formatter_error_and_reads_no_gate_whole(
        leerie, env, monkeypatch):
    """#1440's shape: the gate is green at the base, its capped red run
    prints only the base's warnings, its strict run prints the new error
    with no position."""
    _repo(env)
    calls = _worker(leerie, env, monkeypatch)
    rec = _baseline(env)["lint"]
    assert (rec["gate"], rec["ratchet"]) == ("plain", "diagnostic")
    # The plain run passed at the baseline: its reading is the base's.
    assert rec["base"]["gate_diagnostics"] == BASE_GATE
    assert "omitted" not in rec
    _commit(env, {"src/b.txt": "WARN b1\nLONG line\n"})
    unmet = _final(env)
    got = {(u["id"], u["why"]): u for u in unmet}
    # The strict reading locates the new error: never "no new diagnostics".
    assert got[("lint", "new_diagnostics")]["diagnostics"] == [
        "src/b.txt\tformat"]
    # The capped gate's reading holds only what the base printed: not
    # whole, so it is no list of faults.
    res = _measured(env, leerie)
    assert res["gate_diagnostics"] == BASE_GATE
    assert res["gate_partial"] == (
        "exit 1, and its output locates no diagnostic the base's reading "
        "did not")
    # Its "not shown" line was learned from that first red run, once.
    assert rec["omitted"] == r"^Diagnostics\ not\ shown:\ \d+\.$"
    assert [c["sid"] for c in calls].count("ci-reading-lint-gate") == 1


def test_a_red_strict_reading_that_explains_nothing_is_no_verdict(
        leerie, env, monkeypatch):
    """The error names no file at all: the strict reading equals the
    base's while the gate is red — unmeasured, never "no new
    diagnostics"."""
    _repo(env)
    _worker(leerie, env, monkeypatch)
    _baseline(env)
    _commit(env, {"CONFIG": ""})
    _final(env)
    fin = env["st"].data["ci_parity"]["final"]
    why = ("exit 1, and its output locates no diagnostic the base's reading "
           "did not")
    assert fin["results"]["lint"]["new_diagnostics"] == []
    assert fin["results"]["lint"]["partial"] == why
    assert {"id": "lint", "why": why} in fin["unmeasured"]


def test_a_gate_green_at_the_baseline_learns_its_omission_line(
        leerie, env, monkeypatch):
    """A capped red run that does print a new warning, displacing a base
    one, says it left some out: read partial, from the line its first red
    run taught; a later measurement asks no reader again."""
    _repo(env)
    calls = _worker(leerie, env, monkeypatch)
    _baseline(env)
    _commit(env, {"src/0.txt": "WARN z0\nLONG line\n"})
    _final(env)
    res = _measured(env, leerie)
    assert res["gate_diagnostics"] == {
        "src/0.txt\tlint/style WARN z0": 1, "src/a.txt\tlint/style WARN a1": 1}
    assert res["gate_partial"] == (
        "its output says diagnostics were left out: "
        "Diagnostics not shown: 4.")
    _commit(env, {"src/0.txt": "WARN z0\nWARN z1\nLONG line\n"})
    _final(env)
    assert _measured(env, leerie)["gate_partial"] == (
        "its output says diagnostics were left out: "
        "Diagnostics not shown: 5.")
    assert [c["sid"] for c in calls].count("ci-reading-lint-gate") == 1


def test_a_red_run_that_measured_nothing_is_not_read(
        leerie, env, monkeypatch):
    """A gate run that gives no measurement (exit 127: the command could
    not run) is no output to read: the check's one read waits for its
    first measured red run."""
    _repo(env)
    calls = _worker(leerie, env, monkeypatch)
    _baseline(env)
    _commit(env, {"GONE": ""})
    _final(env)
    rec = {c["id"]: c for c in env["st"].data["ci_parity"]["checks"]}["lint"]
    assert [c["sid"] for c in calls].count("ci-reading-lint-gate") == 0
    assert "omitted_read" not in rec and "omitted" not in rec
    _git(env["staging"], "rm", "-q", "GONE")
    _commit(env, {"src/b.txt": "WARN b1\nLONG line\n"})
    _final(env)
    assert [c["sid"] for c in calls].count("ci-reading-lint-gate") == 1
    assert rec["omitted_read"] is True
    assert rec["omitted"] == r"^Diagnostics\ not\ shown:\ \d+\.$"
