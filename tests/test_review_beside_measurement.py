"""A step waits only for what it reads (DESIGN §14; #1325): the whole-PR
review runs beside the measurement of the tree it reviews, and the
measurement starts once the review's prompt is built.

Real path: `_redecide_final_defects` / `_redecide_every_repository` with
`_run_shipping_pr_review`, and `_run_pr_review` beside
`_run_final_conformance`, on the real git, State and run repository of
tests/test_defect_standing_from_shipped_tree.py's world; only the workers
(`claude_p`) are stubbed, and the measurement is wrapped to time it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable

import pytest

from tests.test_bound_repo import two_repos  # noqa: F401 — pytest fixture
from tests.test_defect_standing_from_shipped_tree import (
    DRAFT, EMPTY, FIXED_BOTH, LATE, NEW, Workers, _commit, _finalize_tail,
    _honest, _restamp, _run)
from tests.model_time import HANG_SEC
from tests.test_delivery_redrive import World
from tests.test_run_phases_finalize_tail import _seeded
from tests.test_resume_planning_reentry import (
    EFFORTS, MODELS, _args, _caps, _make_state, _stub_common,
    run_dirs,  # noqa: F401 — pytest fixture
)

class Died(BaseException):
    """A process death between awaits, which no handler catches."""


async def _meet(ev: asyncio.Event) -> None:
    """Waits for `ev`, as two steps side by side meet; on code that runs
    them one after the other it never comes, and the step goes on."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(ev.wait(), HANG_SEC)


def _traced(leerie, monkeypatch, label: str, *, meet: bool = False,
            outlasts: bool = False, raises: BaseException | None = None,
            write_ledger: bool = False
            ) -> tuple[list[str], Callable[[str], asyncio.Event]]:
    """Wraps `_measure_axes` for `label_prefix == label` and the reviewer's
    `claude_p`, each adding `<what>+` to `order` as it starts and `<what>-`
    as it ends. `meet`: each waits for the other to have started, so two
    side by side both start before either ends. `outlasts`: the review
    also waits for the measurement to end. `write_ledger`: the
    measurement enters a passed `src/b.ts` for the tree it measures as it
    starts, as a measured `tests` run does."""
    order: list[str] = []
    ev: dict[tuple[asyncio.AbstractEventLoop, str], asyncio.Event] = {}
    real_axes, real_cp = leerie._measure_axes, leerie.claude_p

    def event(name: str) -> asyncio.Event:
        # One per event loop (`asyncio.run` makes a new one for each step),
        # keyed by the loop itself so no later loop takes its place.
        return ev.setdefault((asyncio.get_running_loop(), name),
                             asyncio.Event())

    async def axes(tree, *a, **k):
        if k.get("label_prefix") != label:
            return await real_axes(tree, *a, **k)
        order.append("measure+")
        if write_ledger:
            sha = leerie._git_sync(["-C", tree, "rev-parse",
                                    "HEAD^{tree}"]).stdout.strip()
            a[1].data.setdefault("test_ledger", {})[sha] = {
                "src/b.ts": True}
        event("measure").set()
        event("go").set()
        if meet:
            await _meet(event("review"))
        if raises is not None:
            raise raises
        got = await real_axes(tree, *a, **k)
        order.append("measure-")
        event("measured").set()
        return got
    monkeypatch.setattr(leerie, "_measure_axes", axes)

    async def cp(**kw):
        if kw.get("schema_key") != "pr_reviewer":
            return await real_cp(**kw)
        order.append("review+")
        event("review").set()
        if meet:
            await _meet(event("measure"))
        if outlasts:
            await _meet(event("measured"))
        got = await real_cp(**kw)
        order.append("review-")
        return got
    monkeypatch.setattr(leerie, "claude_p", cp)

    real_flight = leerie._ReviewFlight

    class Read(asyncio.Event):
        async def wait(self):
            event("go").set()
            return await super().wait()
    monkeypatch.setattr(leerie, "_ReviewFlight",
                        lambda read, done: real_flight(Read(), done))
    return order, event


def _side_by_side(order: list[str], a: str, b: str) -> bool:
    return (order.index(f"{a}+") < order.index(f"{b}-")
            and order.index(f"{b}+") < order.index(f"{a}-"))


def _slow_prompt(leerie, monkeypatch, event: Callable[[str], asyncio.Event],
                 order: list[str]) -> None:
    """The reviewer is granted the test runner, so its prompt reads the
    test ledger; the prompt is built only once the step beside it either
    waits for the review's read or has started measuring, whichever comes
    first: were the measurement not waiting, its result would be in the
    ledger the prompt reads."""
    real_tools, real_files = (leerie._change_review_tools,
                              leerie._change_review_test_files)

    def tools(*a, **k):
        t, prefixes, line, _runners = real_tools(*a, **k)
        return t, prefixes, line, [None]
    monkeypatch.setattr(leerie, "_change_review_tools", tools)

    async def files(*a, **k):
        await _meet(event("go"))
        got = await real_files(*a, **k)
        order.append("prompt")
        return got
    monkeypatch.setattr(leerie, "_change_review_test_files", files)


def _forced(leerie, tmp_path, monkeypatch):
    """The tree that ships moved after the pass and a standing defect was
    handed: the re-decision is decided before the review starts."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch, lines=FIXED_BOTH,
                       move=True, claims=(LATE,))
    wk.rejudge = _honest
    return w, wk, m, e


def test_a_forced_redecision_measures_the_shipped_tree_beside_its_review(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _forced(leerie, tmp_path, monkeypatch)
    order, _ev = _traced(leerie, monkeypatch, "final-shipped", meet=True)
    out, reasons, _calls = _finalize_tail(leerie, w, wk, m, e)
    # Side by side: both started before either ended.
    assert _side_by_side(order, "review", "measure"), order
    # The decision is the one the review and the measurement make in turn.
    assert (out, reasons) == ("done", [])
    assert len(wk.of("final-conformer-shipped")) == 1
    rec = w.st.data["conformance"]["_shipped"]
    assert rec["why"] == "moved" and "error" not in rec
    assert "error" not in w.st.data["pr_review_shipped"]


def test_the_measurement_starts_only_once_the_review_has_read_the_ledger(
        leerie, tmp_path, monkeypatch):
    """The review's prompt reads leerie's own test results, which the
    measurement writes: it is built from the ledger as it stood before the
    measurement, so the review reads what it would have read alone."""
    w, wk, m, e = _forced(leerie, tmp_path, monkeypatch)
    order, event = _traced(leerie, monkeypatch, "final-shipped",
                           write_ledger=True)
    _slow_prompt(leerie, monkeypatch, event, order)
    _finalize_tail(leerie, w, wk, m, e)
    shipped = [c for c in wk.calls if c["schema_key"] == "pr_reviewer"][-1]
    section = shipped["prompt"].split("LEERIE'S OWN TEST RESULTS", 1)[1]
    assert "on this commit" not in section.split("\n\n", 1)[0], section
    assert order.index("prompt") < order.index("measure+"), order
    # The measurement's result is in the ledger afterwards, as before.
    tree = leerie._shipping_tree(w.st)
    assert leerie._test_ledger(w.st)[tree]["src/b.ts"] is True


def test_a_redecision_only_new_findings_call_for_measures_after_its_review(
        leerie, tmp_path, monkeypatch):
    """Nothing standing moved or was handed: only the review can call for a
    round, so measuring before it ends would measure on a chance."""
    w, wk, m, e = _run(leerie, tmp_path, monkeypatch,
                       lines=[*FIXED_BOTH, NEW["quote"]], claims=(),
                       shipped_review=[dict(NEW)])
    wk.rejudge = _honest
    order, _ev = _traced(leerie, monkeypatch, "final-shipped")
    _finalize_tail(leerie, w, wk, m, e)
    assert order == ["review+", "review-", "measure+", "measure-"], order
    assert w.st.data["conformance"]["_shipped"]["why"] == "new_findings"


def test_a_measurement_that_fails_is_the_rounds_and_the_review_finishes(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _forced(leerie, tmp_path, monkeypatch)
    order, _ev = _traced(leerie, monkeypatch, "final-shipped",
                         raises=leerie.WorkerError("measurement crashed"))
    _finalize_tail(leerie, w, wk, m, e)
    assert "review-" in order
    assert "error" not in w.st.data["pr_review_shipped"]
    shipped = w.st.data["conformance"]["_shipped"]
    assert "measurement crashed" in shipped["error"]
    assert not wk.of("final-conformer-shipped")


def test_a_step_that_raises_lets_the_review_beside_it_finish_first(
        leerie, tmp_path, monkeypatch):
    """A failure no round records (not a worker's) leaves the re-decision:
    it is raised once the review beside it has ended, so the review is
    saved, never cut short to be made again."""
    w, wk, m, e = _forced(leerie, tmp_path, monkeypatch)
    order, _ev = _traced(leerie, monkeypatch, "final-shipped",
                         raises=RuntimeError("measurement glue broke"))
    with pytest.raises(RuntimeError, match="measurement glue broke"):
        asyncio.run(leerie._redecide_final_defects(w.dir, w.st, w.caps, m,
                                                   e))
    assert order.count("review-") == 1
    saved = json.loads(w.st.path.read_text())
    assert "error" not in saved["pr_review_shipped"]
    assert not wk.of("final-conformer-shipped")


def test_a_review_that_fails_leaves_the_round_to_judge_without_it(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _forced(leerie, tmp_path, monkeypatch)
    order, _ev = _traced(leerie, monkeypatch, "final-shipped")
    real = leerie.claude_p

    async def cp(**kw):
        if kw.get("schema_key") == "pr_reviewer":
            raise leerie.WorkerError("reviewer crashed")
        return await real(**kw)
    monkeypatch.setattr(leerie, "claude_p", cp)
    out, _reasons, _calls = _finalize_tail(leerie, w, wk, m, e)
    assert "reviewer crashed" in w.st.data["pr_review_shipped"]["error"]
    assert order.count("measure-") == 1
    assert len(wk.of("final-conformer-shipped")) == 1
    assert out == "done"


@pytest.mark.parametrize("dies", ["review", "measure"])
def test_a_death_beside_the_review_is_raised_and_a_resume_decides_the_same(
        leerie, tmp_path, monkeypatch, dies):
    w, wk, m, e = _forced(leerie, tmp_path, monkeypatch)
    left = list(wk.reviews)
    workers, axes, flight = (leerie.claude_p, leerie._measure_axes,
                             leerie._ReviewFlight)
    if dies == "measure":
        order, _ev = _traced(leerie, monkeypatch, "final-shipped",
                             raises=Died())
    else:
        async def cp(**kw):
            if kw.get("schema_key") == "pr_reviewer":
                raise Died()
            return await workers(**kw)
        monkeypatch.setattr(leerie, "claude_p", cp)
    with pytest.raises(Died):
        _finalize_tail(leerie, w, wk, m, e)
    # Raised at once: the side still running stopped with it, and the round
    # never ran.
    assert "pr_review_shipped" not in json.loads(w.st.path.read_text())
    if dies == "measure":
        assert "review-" not in order
    assert not wk.of("final-conformer-shipped")
    # A resume reads what the death left on disk.
    w.st.data = json.loads(w.st.path.read_text())
    wk.reviews[:] = left
    monkeypatch.setattr(leerie, "claude_p", workers)
    monkeypatch.setattr(leerie, "_measure_axes", axes)
    monkeypatch.setattr(leerie, "_ReviewFlight", flight)
    again, _ev = _traced(leerie, monkeypatch, "final-shipped")
    out, reasons, _calls = _finalize_tail(leerie, w, wk, m, e)
    assert (out, reasons) == ("done", [])
    assert len(wk.of("final-conformer-shipped")) == 1
    assert again.count("review-") == 1


# --- the final pass: its first measurement beside the first review --------

def _before_the_pass(leerie, tmp_path, monkeypatch):
    """The world `_run` builds, stopped where `_run_phases` reaches the
    review and the final pass: the review has not run."""
    w = World(leerie, tmp_path, n_sets=0)
    w.st.data["task"] = "make b handle late and empty results"
    w.st.data["answers"] = {"source_of_truth": "codebase"}
    w.st.save()
    w.install(monkeypatch)
    wk = Workers(leerie, monkeypatch)
    _commit(w, "src/b.ts", f"{LATE['quote']} {DRAFT}\n"
            f"{EMPTY['quote']} {DRAFT}\n", "s2: b")
    _restamp(w)
    wk.reviews.append([dict(LATE), dict(EMPTY)])
    wk.pass_reports = [LATE, EMPTY]
    models = {t: "sonnet" for t in leerie.WORKER_TYPES}
    efforts = {t: None for t in leerie.WORKER_TYPES}
    return w, wk, models, efforts


def _pass_beside_review(leerie, w, m, e) -> None:
    """What phase 5 runs: the first review beside every final pass."""
    async def passes(flight):
        await leerie._run_final_conformance(w.dir, w.st, w.caps, m, e,
                                            unmet_required_items=[],
                                            beside=flight)
    asyncio.run(leerie._beside_review(
        lambda read: leerie._run_pr_review(w.dir, w.st, w.caps, m, e, read),
        "pr review", passes))


def test_the_final_pass_measures_beside_the_first_review_and_reads_it_after(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _before_the_pass(leerie, tmp_path, monkeypatch)
    order, _ev = _traced(leerie, monkeypatch, "final-pre", meet=True,
                         outlasts=True)

    async def ci(*a, **k):
        order.append("merge checks")
        return []
    monkeypatch.setattr(leerie, "_run_ci_parity_final", ci)
    _pass_beside_review(leerie, w, m, e)
    assert _side_by_side(order, "review", "measure"), order
    # The merge checks (whose new failures B* confirms) and the findings
    # wait for the review's end, and the round was shown its findings.
    assert order.index("review-") < order.index("merge checks"), order
    assert w.st.data["pr_review"]["n_verified"] == 2
    r0 = next(c for c in wk.calls if c["schema_key"] == "conformer")
    assert "ADVISORY WHOLE-PR REVIEW" in r0["prompt"]
    assert len(w.st.data["conformance"]["_final"]["residual_defects"]) == 2


def test_the_final_pass_measures_only_once_the_first_review_has_read(
        leerie, tmp_path, monkeypatch):
    w, wk, m, e = _before_the_pass(leerie, tmp_path, monkeypatch)
    order, event = _traced(leerie, monkeypatch, "final-pre",
                           write_ledger=True)
    _slow_prompt(leerie, monkeypatch, event, order)
    _pass_beside_review(leerie, w, m, e)
    [first] = [c for c in wk.calls if c["schema_key"] == "pr_reviewer"]
    section = first["prompt"].split("LEERIE'S OWN TEST RESULTS", 1)[1]
    assert "on this commit" not in section.split("\n\n", 1)[0]
    assert order.index("prompt") < order.index("measure+"), order
    tree = leerie._git_sync(["-C", str(w.staging), "rev-parse",
                             "HEAD^{tree}"]).stdout.strip()
    assert leerie._test_ledger(w.st)[tree]["src/b.ts"] is True


def test_run_phases_runs_the_first_review_beside_the_final_pass(
        leerie, monkeypatch, run_dirs):  # noqa: F811
    """The wiring in `_run_phases`: the pass starts while the review runs,
    is handed the review's flight, and measures only after its read."""
    calls: dict = {}
    _stub_common(leerie, monkeypatch, calls)
    order: list[str] = []
    met: dict[str, asyncio.Event] = {}

    async def execute(*a, **kw):
        return None
    monkeypatch.setattr(leerie, "phase_execute", execute)

    async def review(*a):
        read = a[5]
        order.append("review+")
        met["pass"] = met.get("pass") or asyncio.Event()
        await _meet(met["pass"])
        order.append("read")
        read.set()
        order.append("review-")
    monkeypatch.setattr(leerie, "_run_pr_review", review)

    async def final(*a, beside=None, **kw):
        order.append("pass+")
        met["pass"] = met.get("pass") or asyncio.Event()
        met["pass"].set()
        await beside.read.wait()
        order.append("pass measures")
        await beside.done.wait()
        order.append("pass-")
    monkeypatch.setattr(leerie, "_run_final_conformance", final)

    async def finalize(*a, **k):
        return None
    monkeypatch.setattr(leerie, "phase_finalize", finalize)
    st = _make_state(leerie, run_dirs, _seeded())
    asyncio.run(leerie._run_phases(
        _args(no_push=True, no_verify=True, pr_template="tmpl"),
        _caps(leerie), run_dirs[2], st, "codebase", "normal", MODELS,
        EFFORTS))
    assert order == ["review+", "pass+", "read", "review-", "pass measures",
                     "pass-"], order


def test_several_repositories_share_one_unbound_review_beside_each(
        leerie, tmp_path, monkeypatch, two_repos):  # noqa: F811
    st = leerie.State(tmp_path / "state", "r1", repo_root=tmp_path)
    order: list[str] = []
    met: dict[str, asyncio.Event] = {}
    flights: list = []

    async def review(leerie_dir, st_, caps, models, efforts, read=None):
        order.append(f"review+ bound={leerie._BOUND_REPO.get()}")
        read.set()
        met["first"] = met.get("first") or asyncio.Event()
        await _meet(met["first"])
        order.append("review-")
    monkeypatch.setattr(leerie, "_run_shipping_pr_review", review)

    async def redecide(leerie_dir, st_, caps, models, efforts, flight=None):
        order.append(f"redecide {leerie._repo_alias()}")
        flights.append(flight)
        met["first"] = met.get("first") or asyncio.Event()
        met["first"].set()
        await flight.done.wait()
    monkeypatch.setattr(leerie, "_redecide_final_defects", redecide)
    try:
        asyncio.run(leerie._redecide_every_repository(
            tmp_path, st, {}, {}, {}))
    finally:
        st.release_lock()
    assert order == ["review+ bound=None", "redecide svc-a", "review-",
                     "redecide svc-b"], order
    assert flights[0] is flights[1] and flights[0] is not None
