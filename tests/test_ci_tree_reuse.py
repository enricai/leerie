"""CI parity's trees — the baseline's, a round's commit and start, the final
pass's and a B* confirm's base — are trees of the run's measurement pool
(DESIGN §8 *Leerie's measurement trees are keyed by what they hold, not by
who asks*; #1107): each use takes a free pool tree (`measure-<n>`), moved to
its commit with its install reused when the install key there is unchanged,
and gives it back, kept, when done (DESIGN §9 *The merge checks' trees are
kept too*). The uses still go by their callers' names (`ci-base`,
`ci-round`, `ci-round-pre`, `ci-final`, `ci-confirm-base`) here, recorded by
a spy on `_ci_worktree`, but those name no tree.

Driven through the real `_capture_ci_parity_baseline`, `_ci_round_regressions`
and `_run_ci_parity_final` over the real run repository and real child
processes, with `tests/test_ci_parity.py`'s stubs only (the `ci_checks`
worker, the broker, the host-pressure gate). The install is real and
incremental, as a package manager's is: it counts its runs under its own
output. The merge check is a function of the tree it runs in — green only when
the install is in place (dep == manifest) — and it reports whether anything an
earlier run of it left (an ignored `stale/` report, a tool cache under
`node_modules`) is there, leaving both behind. So each test pins the verdict
(outcome-identity), the saving (the same install, its count incremental), and
that the first check run in every use of a kept tree sees none of what the
previous use left.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_ci_parity import PY, _check, _commit, _git, _run, env  # noqa: E402,F401
from tests.conftest import ci_parity_baseline_to_end  # noqa: E402

pytestmark = pytest.mark.real_planning_worktree

INSTALL = (
    "import pathlib\n"
    "c = pathlib.Path('node_modules/.count')\n"
    "c.parent.mkdir(exist_ok=True)\n"
    "c.write_text(str(int(c.read_text()) + 1 if c.exists() else 1))\n"
    "want = open('package.json').read()\n"
    "p = pathlib.Path('node_modules/dep/index.js')\n"
    "if not p.exists() or p.read_text() != want:\n"
    "    p.parent.mkdir(parents=True, exist_ok=True)\n"
    "    p.write_text(want)\n")

# Green only with its install in place; `src/BROKEN` (tracked, beside no
# file the install reads, so its install key is unchanged) turns it red. It
# prints what it found — `leak=1` when a report or tool cache an earlier run
# left is there — and leaves both behind, as a real build or linter does: the
# first run in each use of a tree must print `leak=0`.
CHECK = r'''
import pathlib, sys
t = pathlib.Path(".")
dep = t / "node_modules" / "dep" / "index.js"
ok = dep.exists() and dep.read_text() == (t / "package.json").read_text()
leak = (t / "stale").exists() or (t / "node_modules" / ".cache").exists()
print(f"OBS ok={int(ok)} leak={int(leak)} broken={int((t / 'src' / 'BROKEN').exists())}")
(t / "stale").mkdir(exist_ok=True)
(t / "stale" / "report.txt").write_text("x")
(t / "node_modules" / ".cache").mkdir(parents=True, exist_ok=True)
(t / "node_modules" / ".cache" / "m").write_text("x")
if (t / "src" / "MUTATE").exists():
    # A check that rewrites a file the install made (same bytes, a new
    # change time), as a code generator writing into a package does.
    dep.write_text(dep.read_text())
sys.exit(0 if ok and not (t / "src" / "BROKEN").exists() else 1)
'''

# A strict variant red at the baseline: a diagnostic ratchet, so a round
# whose start was never measured measures it in `ci-round-pre`.
LINT = r'''
import pathlib, sys
dep = pathlib.Path("node_modules/dep/index.js")
ok = dep.exists() and dep.read_text() == pathlib.Path("package.json").read_text()
leak = pathlib.Path("stale").exists() or pathlib.Path("node_modules/.cache").exists()
print(f"OBS ok={int(ok)} leak={int(leak)} broken=0")
pathlib.Path("stale").mkdir(exist_ok=True)
pathlib.Path("node_modules/.cache").mkdir(parents=True, exist_ok=True)
rc = 0 if ok else 1
if "--strict" in sys.argv:
    for p in sorted(pathlib.Path(sys.argv[1]).rglob("*.txt")):
        for n, line in enumerate(p.read_text().splitlines(), 1):
            if "WARN" in line:
                print(f"{p}:{n}:3 lint/style {line.strip()}"); rc = 1
sys.exit(rc)
'''


def _count(tree: Path) -> int:
    return int((tree / "node_modules" / ".count").read_text())


def _dep(tree: Path) -> Path:
    return tree / "node_modules" / "dep" / "index.js"


def _obs(env, label: str) -> list[str]:
    """The OBS line(s) the check run logged as `label` printed."""
    p = env["run_dir"] / "logs" / "ci" / f"{label}.log"
    return [ln.strip() for ln in p.read_text(errors="replace").splitlines()
            if ln.startswith("OBS ")]


def _head(env) -> str:
    return _git(env["staging"], "rev-parse", "HEAD")


def _wt(env, use: str, i: int = -1) -> Path:
    """The pool tree CI parity's `i`th `use` (its caller's name) took."""
    return env["taken"][use][i]


def _entry(leerie, wt: Path) -> dict:
    """`wt`'s entry in the run's measurement pool."""
    [e] = [e for pool in leerie._MEASURE_POOLS.values() for e in pool
           if e["path"] == wt]
    return e


def _given_back(leerie, env) -> None:
    """Every pool tree CI parity took is given back, kept on disk — never
    torn down per use, never left held (#1107)."""
    for trees in env["taken"].values():
        for wt in trees:
            assert wt.is_dir(), wt
            assert _entry(leerie, wt)["lessees"] == 0, wt


@pytest.fixture
def ci(leerie, env, monkeypatch):
    """A repository whose one merge check gates (green at the baseline) and,
    with `lint`, a diagnostic ratchet (the scripts sit at the workflow's own
    names, so their provenance holds); the provision recipe's install is the
    counting one. Returns the env after the baseline, with `taken`: every
    pool tree `_ci_worktree` handed out, by its caller's name, in order."""
    st = env["st"]
    taken: dict[str, list[Path]] = {}
    real_wt = leerie._ci_worktree

    async def spy_wt(st_, name, sha):
        lease = await real_wt(st_, name, sha)
        if lease is not None:
            taken.setdefault(name, []).append(lease["path"])
        return lease
    monkeypatch.setattr(leerie, "_ci_worktree", spy_wt)
    env["taken"] = taken
    _commit(env, {"build.py": CHECK, "lint.py": LINT,
                  "package.json": '{"name": "x"}\n',
                  ".gitignore": ".leerie/\n.flaky_ran\nnode_modules/\n"
                                "stale/\n"})
    st.data["provision"] = {"recipe": [
        {"kind": "install", "command": [sys.executable, "-c", INSTALL],
         "working_dir": "."}]}
    st.save()
    env["checks"][:] = [
        _check("check", [PY, "build.py"], kind="build"),
        _check("lint", [PY, "lint.py", "src"],
               strict=[PY, "lint.py", "src", "--strict"])]
    env["caps"]["confirm_pairs"] = 1
    env["caps"]["confirm_pairs_escalated"] = 1
    _run(ci_parity_baseline_to_end(
        leerie, env["run_dir"], st, env["caps"], {"ci_checks": "sonnet"},
        {"ci_checks": "medium"}))
    recs = {c["id"]: c for c in st.data["ci_parity"]["checks"]}
    assert recs["check"].get("gate") == "plain", recs["check"]
    assert recs["lint"].get("ratchet") == "diagnostic", recs["lint"]
    yield env
    for d in (leerie._VIEWS, leerie._VIEW_INSTALLS, leerie._KEPT_TREES,
              leerie._KEPT_INSTALLS, leerie._DEPS_KEPT,
              leerie._DEPS_REUSED,
              leerie._INSTALL_OUTPUTS, leerie._DEPS_FAILED,
              leerie._MEASURE_POOLS):
        d.clear()
    leerie._DEPS_INSTALLED.clear()


def _round(leerie, env, pre: str, post: str, label: str) -> dict:
    return _run(leerie._ci_round_regressions(
        env["st"], env["caps"], env["staging"], pre, post, label=label))


def test_ci_base_is_a_pool_tree_given_back(leerie, ci):
    """The baseline's tree is the pool's first tree, `measure-1`, given back
    once it ran and kept on disk with its install recorded for the next
    measurement — no longer a disposable `ci-base` torn down per use
    (#1107: one use per caller became one tree per commit for the run)."""
    [wt] = ci["taken"]["ci-base"]
    assert wt == leerie._helper_worktree_path(ci["st"], "measure-1")
    assert _git(wt, "rev-parse", "HEAD") == _head(ci)
    _given_back(leerie, ci)
    assert os.path.realpath(wt) in leerie._KEPT_TREES


def _installs(pin, leerie, env) -> dict[Path, dict]:
    """Every installed pool tree's install as it stands now: a pin on the
    file it made, its install count and the commit the tree is at. Taken
    before a use, so the use's tree — whichever the pool hands it — can be
    checked against what it held."""
    out: dict[Path, dict] = {}
    for pool in leerie._MEASURE_POOLS.values():
        for e in pool:
            if _dep(e["path"]).exists():
                out[e["path"]] = {"same": pin(_dep(e["path"])),
                                  "count": _count(e["path"]),
                                  "tip": e["tip"]}
    return out


def _kept_install(was: dict, wt: Path, sha: str) -> None:
    """`wt` was an installed pool tree before this use and was moved to
    `sha` with that install kept: the same install, run incrementally once
    by the move (not at all at the commit it was already at), never cold."""
    assert wt in was, (wt, sorted(was))     # a kept tree, not a new one
    assert was[wt]["same"]()               # the same install
    assert _count(wt) == was[wt]["count"] + (was[wt]["tip"] != sha)
    assert _git(wt, "rev-parse", "HEAD") == sha


def test_rounds_keep_the_ci_round_install(pin, leerie, ci):
    """Two kept rounds whose commits change code, not the install's inputs:
    the second round's tree is a pool tree already installed, reused in
    place (same dep, the count incremental, never reset) — no new tree, no
    install from nothing — and each round's check saw a pristine tree with
    its install: no report or cache an earlier use left, and the same
    verdict (nothing broke). (Which pool tree it is follows the pool's
    order, DESIGN §8: a free tree at the commit, else the one taken
    longest ago — not, as before #1107, one named `ci-round`.)"""
    base = _head(ci)
    _commit(ci, {"src/b.txt": "fine\n"})
    c1 = _head(ci)
    out1 = _round(leerie, ci, base, c1, "r1")
    assert out1["broke"] == [], out1
    _given_back(leerie, ci)                         # kept, not torn down
    was = _installs(pin, leerie, ci)

    _commit(ci, {"src/c.txt": "fine\n"})
    c2 = _head(ci)
    out2 = _round(leerie, ci, c1, c2, "r2")
    assert out2["broke"] == out1["broke"] == []     # outcome-identity
    _kept_install(was, _wt(ci, "ci-round"), c2)
    assert len(_installs(pin, leerie, ci)) == len(was)   # no new tree
    _given_back(leerie, ci)
    assert _obs(ci, "r2-post-check") == ["OBS ok=1 leak=0 broken=0"]


def test_a_round_whose_manifest_changed_reinstalls(pin, leerie, ci):
    """The install-key guard: a round commit that changed what the install
    read is a different key, so the kept pool tree the round takes is
    remade and the deps installed afresh — never a stale install for changed
    inputs."""
    base = _head(ci)
    _commit(ci, {"src/b.txt": "fine\n"})
    c1 = _head(ci)
    _round(leerie, ci, base, c1, "r1")
    was = _installs(pin, leerie, ci)

    _commit(ci, {"package.json": '{"name": "y"}\n'})
    c2 = _head(ci)
    out = _round(leerie, ci, c1, c2, "r2")
    assert out["broke"] == [], out
    wt = _wt(ci, "ci-round")
    assert wt in was                                # a kept pool tree
    assert not was[wt]["same"]()                    # a fresh install
    assert _count(wt) == 1                          # cold: the count reset
    assert _dep(wt).read_text() == '{"name": "y"}\n'


def test_a_red_round_confirms_on_a_kept_base(pin, leerie, ci):
    """A gate red on a round's commit is confirmed under B* against its start
    in a base tree of the pool; a second round's confirm finds that same
    tree still at the base — the round's new commit took the tree whose
    commit was asked for longest ago (the first round's), not the base the
    confirm returns to — and runs no install there, reaching the same
    verdict; its base reruns see a pristine checkout, so the reports and
    caches the first confirm's runs left are gone."""
    base = _head(ci)
    _commit(ci, {"src/BROKEN": "1\n"})
    bad1 = _head(ci)
    out1 = _round(leerie, ci, base, bad1, "r1")
    assert [b["id"] for b in out1["broke"]] == ["check"], out1
    cb1 = _wt(ci, "ci-confirm-base")
    assert _git(cb1, "rev-parse", "HEAD") == base
    _given_back(leerie, ci)                         # kept
    was = _installs(pin, leerie, ci)

    _commit(ci, {"src/BROKEN": "2\n"})
    bad2 = _head(ci)
    out2 = _round(leerie, ci, base, bad2, "r2")
    assert [b["id"] for b in out2["broke"]] == ["check"], out2
    assert out2["pre_existing"] == out1["pre_existing"] == []
    cb2 = _wt(ci, "ci-confirm-base")
    assert cb2 == cb1                               # the base kept its tree
    _kept_install(was, cb2, base)                   # same base: not run again
    assert _count(cb2) == was[cb2]["count"]
    assert len(_installs(pin, leerie, ci)) == len(was)   # no new tree
    # The base tree's first check run in this confirm (its set-up) found
    # nothing the first confirm's runs left; its reruns passed (no BROKEN).
    assert _obs(ci, "r2-confirm-base-setup-check") == [
        "OBS ok=1 leak=0 broken=0"]
    _given_back(leerie, ci)


def test_round_starts_never_measured_keep_ci_round_pre(pin, leerie, ci):
    """A round whose start no kept round measured measures its ratchets in a
    pool tree of the start; a second such round's start takes a kept pool
    tree and reuses its install."""
    base = _head(ci)
    _commit(ci, {"src/b.txt": "fine\n"})
    c1 = _head(ci)
    _round(leerie, ci, base, c1, "r1")
    pre1 = _wt(ci, "ci-round-pre")                  # measured there
    assert _git(pre1, "rev-parse", "HEAD") == base
    _given_back(leerie, ci)                         # kept
    was = _installs(pin, leerie, ci)

    _commit(ci, {"src/c.txt": "fine\n"})
    c2 = _head(ci)
    _commit(ci, {"src/d.txt": "fine\n"})
    c3 = _head(ci)
    out = _round(leerie, ci, c2, c3, "r2")          # c2: never measured
    assert out["broke"] == [] and "ratchets_unmeasured" not in out, out
    _kept_install(was, _wt(ci, "ci-round-pre"), c2)
    assert len(_installs(pin, leerie, ci)) == len(was)   # no new tree
    assert _obs(ci, "r2-pre-lint") == ["OBS ok=1 leak=0 broken=0"]
    _given_back(leerie, ci)


def test_final_passes_keep_ci_final(pin, leerie, ci):
    """Two final passes at different commits (the pass reruns after a later
    commit) share one install: the second takes a kept pool tree, its
    install kept, with the same verdict."""
    _commit(ci, {"src/b.txt": "fine\n"})
    assert _run(leerie._run_ci_parity_final(
        ci["run_dir"], ci["st"], ci["caps"])) == []
    _given_back(leerie, ci)                         # kept
    was = _installs(pin, leerie, ci)

    _commit(ci, {"src/c.txt": "fine\n"})
    assert _run(leerie._run_ci_parity_final(
        ci["run_dir"], ci["st"], ci["caps"])) == []
    _kept_install(was, _wt(ci, "ci-final"), _head(ci))
    assert len(_installs(pin, leerie, ci)) == len(was)   # no new tree
    assert _obs(ci, "final-check") == ["OBS ok=1 leak=0 broken=0"]
    _given_back(leerie, ci)


def test_a_check_that_changed_the_install_makes_the_next_use_reinstall(
        pin, leerie, ci):
    """A check that rewrote a file the install made leaves a tree no use may
    trust: the next use of that pool tree refuses it on the move
    (`_install_intact`) and installs afresh, with the same verdict. (The
    round after the mutating one takes the tree taken longest ago — the
    other kept tree — so a third round is the mutated tree's next use.)"""
    base = _head(ci)
    _commit(ci, {"src/MUTATE": "1\n"})
    c1 = _head(ci)
    out1 = _round(leerie, ci, base, c1, "r1")
    wt = _wt(ci, "ci-round")
    same = pin(_dep(wt))

    _git(ci["staging"], "rm", "-q", "src/MUTATE")
    _git(ci["staging"], "commit", "-qm", "no mutate")
    c2 = _head(ci)
    out2 = _round(leerie, ci, c1, c2, "r2")
    _commit(ci, {"src/c.txt": "fine\n"})
    c3 = _head(ci)
    out3 = _round(leerie, ci, c2, c3, "r3")
    assert out3["broke"] == out2["broke"] == out1["broke"] == []
    assert wt in ci["taken"]["ci-round"][1:]        # the mutated tree's next use
    assert not same()          # not the changed install
    assert _count(wt) == 1                          # cold: installed afresh
    label = f"r{ci['taken']['ci-round'].index(wt, 1) + 1}-post-check"
    assert _obs(ci, label) == ["OBS ok=1 leak=0 broken=0"]


# Each bounded git step a kept tree's reuse runs: the move's checkout and
# clean, the tip's listing for its install key, and the install's read
# watch's and ignored-output listings.
_STEPS = {"checkout": ("checkout", "--detach", "--force"),
          "clean": ("clean", "-ffdqx"), "key": ("ls-tree", "-t"),
          "watch": ("ls-tree", "-d"),
          "outputs": ("ls-files", "--ignored", "--directory")}


@pytest.mark.parametrize("step", sorted(_STEPS))
def test_a_move_that_times_out_remakes_the_tree(pin, leerie, ci, monkeypatch,
                                                step):
    """The move's git commands are bounded (`git clean` in `_move_view`, the
    tip's listing in `_install_key`): one that times out is a difference
    like any other — the tree is remade and installed afresh and the commit
    measured, never skipped (a skipped final pass would be read as no red
    check on that commit for good), and never an exception out of the
    measurement (the install's own key read and read watch list the tip
    too: a key that cannot be read is no reuse)."""
    import subprocess
    base = _head(ci)
    _commit(ci, {"src/b.txt": "fine\n"})
    c1 = _head(ci)
    _round(leerie, ci, base, c1, "r1")
    _commit(ci, {"src/x.txt": "fine\n"})       # a final no round measured
    _run(leerie._run_ci_parity_final(ci["run_dir"], ci["st"], ci["caps"]))
    was = _installs(pin, leerie, ci)

    real = subprocess.run

    def _slow(argv, *a, **k):
        if all(w in argv for w in _STEPS[step]):
            raise subprocess.TimeoutExpired(argv, k.get("timeout") or 1)
        return real(argv, *a, **k)
    monkeypatch.setattr(leerie.subprocess, "run", _slow)
    _commit(ci, {"src/BROKEN": "1\n"})            # key unchanged: a reuse
    assert [u["id"] for u in _run(leerie._run_ci_parity_final(
        ci["run_dir"], ci["st"], ci["caps"]))] == ["check"]
    final = ci["st"].data["ci_parity"]["final"]
    assert final["sha"] == _head(ci) and "skipped" not in final
    wt = _wt(ci, "ci-final")
    assert wt in was                                # a kept pool tree
    if step in ("watch", "outputs"):
        # The move needs no listing of its own: the tree is reused, and
        # with its reads or outputs unknown nothing is recorded, so the next
        # use remakes it rather than trust an install it could not see.
        assert was[wt]["same"]()
        assert os.path.realpath(wt) not in leerie._KEPT_INSTALLS
    else:
        assert not was[wt]["same"]()      # remade, installed afresh
        assert _count(wt) == 1
