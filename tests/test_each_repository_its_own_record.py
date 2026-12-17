"""What merged beside stage 3, read per repository at several (IMPLEMENTATION
§0.5 *Stage 3*; DESIGN §6 *The workspace*): the base's merge checks running
beside the waves (#830) — one baseline per repository, each awaited and each
cancelled; a settlement in code (#827) — the base and commit a path-unchanged
reading compared, every repository's; and the task's limit on which tests run
(#826) — each command record held against its own repository's touched test
files; and a merge check that gave no measurement (#815) — each repository's
"Not verified" entry its own; and a commit's kept merge-check results
(#828) and a rolled-back keep-both round's evidence about a case (#839) —
the bound repository's record; and a finished read of an item (#823) and
a finished whole-PR review (#856), each kept for the whole change's commits
or trees it was made on; and which step moved a repository's branch before
its re-decision (#882), read from its own entry of the re-drive's epochs;
and the merge check an axis is (#870), and the recorded check a
prerequisite is the step of (#893), each among the bound repository's; and
a merge check's strict form respelled by the worker (#931) and the held-out
sets already settled (#916), each the bound repository's; and every step's
log, in the bound repository's log directory (#900, #901, #817); and a
re-drive group in flight when leerie's own account pause stopped it
(#884), in its own repository's re-drive record.

Two real repositories, each with its own run repository and staging on the
run branch (`tests/test_workspace_checkout.py`'s `ws`); only the checks'
process (`_run_ci_parity_baseline`, `_ci_run`), the install and discovery
are stubbed.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import json

from tests.conftest import run_git_cwd_first_stdout, source_segments
from tests.test_workspace_checkout import (ALIASES, _base,  # noqa: F401
                                           _tip, ws)


def _capture_both(leerie, ws, monkeypatch, run) -> None:
    """Each repository's baseline captured bound, as `phase_execute` does."""
    async def discover(leerie_dir, st, *a, **k):
        leerie._repo_record(st.data)["ci_parity"] = {
            "discovery": {"checks": []}}
    monkeypatch.setattr(leerie, "_discover_ci_checks", discover)
    monkeypatch.setattr(leerie, "_run_ci_parity_baseline", run)


def _caps(leerie) -> dict:
    return dict(leerie.DEFAULT_CAPS)


def test_the_waves_end_waits_for_every_repositorys_base_checks(
        leerie, ws, monkeypatch):
    done: list[str] = []

    async def run(st, caps, ci, *_args):
        alias = leerie._repo_alias()
        # alpha's checks take longer than beta's: a reader that waits for
        # one repository's only returns before alpha's end.
        await asyncio.sleep(0.3 if alias == "alpha" else 0)
        done.append(alias)
    _capture_both(leerie, ws, monkeypatch, run)

    async def drive() -> list[str]:
        for a in ALIASES:
            with leerie._bound_repo(a):
                await leerie._capture_ci_parity_baseline(
                    ws.run_dir, ws, _caps(leerie), {}, {})
        await leerie._await_ci_parity_baseline(ws)
        return list(done)
    assert sorted(asyncio.run(drive())) == sorted(ALIASES)
    assert leerie._ci_parity_baseline_keys(ws) == []


def test_leaving_the_waves_cancels_every_repositorys_base_checks(
        leerie, ws, monkeypatch):
    torn: list[str] = []

    async def run(st, caps, ci, *_args):
        alias = leerie._repo_alias()
        try:
            await asyncio.Event().wait()
        finally:
            torn.append(alias)
    _capture_both(leerie, ws, monkeypatch, run)

    async def drive() -> list[str]:
        for a in ALIASES:
            with leerie._bound_repo(a):
                await leerie._capture_ci_parity_baseline(
                    ws.run_dir, ws, _caps(leerie), {}, {})
        await asyncio.sleep(0)
        await leerie._cancel_ci_parity_baseline(ws)
        return list(torn)
    assert sorted(asyncio.run(drive())) == sorted(ALIASES)
    assert leerie._ci_parity_baseline_keys(ws) == []


def test_a_path_unchanged_settlement_names_every_repositorys_base(leerie,
                                                                  ws):
    for a in ALIASES:
        with leerie._bound_repo(a):
            leerie._repo_record(ws.data)["repo_state_before_planning"] = {
                "head": _base(leerie, ws, a)}
    paths = [{"repo": "alpha", "path": "alpha.py"},
             {"repo": "beta", "path": "shared.py"}]
    v = leerie._untouched_verdict(ws, ws.run_dir, paths)
    bases = {a: _base(leerie, ws, a) for a in ALIASES}
    # The run added alpha.py in alpha; beta's shared.py is as it was.
    assert v == {"met": False,
                 "files": [leerie._repo_path_label("alpha", "alpha.py")],
                 "base": bases}
    epoch = {a: _tip(leerie, ws, a) for a in ALIASES}
    rec = leerie._untouched_settlement(epoch, v["base"], paths, v)
    assert rec == {
        "settled_by": "untouched_paths", "met": False, "commit": epoch,
        "base": bases,
        "paths": [leerie._repo_path_label("alpha", "alpha.py"),
                  leerie._repo_path_label("beta", "shared.py")],
        "files": [leerie._repo_path_label("alpha", "alpha.py")]}


def test_a_test_run_is_held_to_its_own_repositorys_touched_tests(leerie,
                                                                 ws):
    ws.data["process_constraints"] = {"test_selection_limit": {
        "limit": "touched_only", "evidence_quote": "only touched tests"}}
    for a in ALIASES:
        with leerie._bound_repo(a):
            leerie._repo_record(ws.data)["conformance"] = {
                "_baseline": {"sha": _base(leerie, ws, a)}}
    # The run touches one test file, in alpha only.
    alpha = leerie._staging_path(ws.run_dir, "alpha")
    (alpha / "test_touched.py").write_text("def test_x():\n    pass\n")
    run_git_cwd_first_stdout(alpha, "add", "-A")
    run_git_cwd_first_stdout(alpha, "commit", "-qm", "a test")
    beta = leerie._staging_path(ws.run_dir, "beta")
    records = [
        # alpha's run of the test alpha's run touched: inside the limit.
        {"argv": ["pytest", "test_touched.py"], "cwd": str(alpha),
         "test_files": ["test_touched.py"]},
        # beta's run of a file of that name: beta's run touched no test.
        {"argv": ["pytest", "-q", "test_touched.py"], "cwd": str(beta),
         "test_files": ["test_touched.py"]},
    ]
    (ws.run_dir / leerie.COMMANDS_RECORD_NAME).write_text(
        "".join(json.dumps(r) + "\n" for r in records))
    got = asyncio.run(leerie._test_selection_limit_check(ws, None))
    assert got == {"limit": "touched_only", "checked": 2,
                   "violations": [{"argv": "pytest -q test_touched.py",
                                   "outside": ["test_touched.py"]}]}


def test_one_repositorys_merge_checks_never_clear_anothers_gap(leerie, ws):
    """A diagnostic ratchet that read nothing on alpha's final tree (#815)
    stays listed when beta's final pass, which read everything, runs
    after it: each repository's entry is its own."""
    ws.data["needs_human_verification"] = []
    with leerie._bound_repo("alpha"):
        leerie._set_ci_unmeasured_gap(
            ws, [{"id": "lint", "why": "exit 127"}])
    with leerie._bound_repo("beta"):
        leerie._set_ci_unmeasured_gap(ws, [])
    got = [e for e in ws.data["needs_human_verification"]
           if e.get("source") == leerie.CI_UNMEASURED_GAP_SOURCE]
    assert [(e["repo"], e["detail"].endswith("lint (exit 127)"))
            for e in got] == [("alpha", True)]


def test_a_commits_merge_check_results_are_its_repositorys_own(leerie, ws):
    """A check's measurement on a commit is kept in one record every reader
    takes it from (#828): at several repositories, that record is the bound
    repository's. alpha's kept result is read in alpha, never in beta, and
    beta's measurement of the same check id never replaces it."""
    sha = _tip(leerie, ws, "alpha")
    for a in ALIASES:
        with leerie._bound_repo(a):
            leerie._repo_record(ws.data)["ci_parity"] = {"checks": []}
    with leerie._bound_repo("alpha"):
        leerie._ci_remember(ws, sha, {"lint": {"rc": 0, "passed": True}},
                            "the final pass")
    with leerie._bound_repo("beta"):
        assert leerie._ci_recorded_results(ws, sha) == {}
        leerie._ci_remember(ws, sha, {"lint": {"rc": 1, "passed": False}},
                            "item-commands")
    with leerie._bound_repo("alpha"):
        assert leerie._ci_recorded_results(ws, sha) == {
            "lint": {"rc": 0, "passed": True, "by": "the final pass"}}
    with leerie._bound_repo("beta"):
        assert leerie._ci_recorded_results(ws, sha) == {
            "lint": {"rc": 1, "passed": False, "by": "item-commands"}}


def test_a_keep_both_rounds_evidence_is_its_repositorys_redrive(leerie, ws):
    """A rolled-back keep-both round is evidence about the case it held
    (#839): at several repositories the re-drive keeps its attempts in the
    bound repository's record, so the case's evidence is read there — and
    another repository's attempts are never this case's."""
    attempt = {"outcome": "rolled_back", "round": 2, "group": 1,
               "model": "opus", "held": ["t.py::test_case"],
               "unmet": [{"item_index": 0, "parts": ["p"]}]}
    with leerie._bound_repo("alpha"):
        leerie._repo_record(ws.data)["delivery_redrive"] = {
            "base_form_driven": {"t.py": {"attempts": [attempt]}}}
    with leerie._bound_repo("alpha"):
        assert leerie._task_contradiction_evidence(
            ws, "t.py::test_case") == [
                {"round": 2, "group": 1, "model": "opus",
                 "items": [{"item_index": 0, "parts": ["p"]}]}]
    with leerie._bound_repo("beta"):
        assert leerie._task_contradiction_evidence(
            ws, "t.py::test_case") == []


def test_a_finished_read_is_kept_for_the_workspace_epoch_it_read(leerie,
                                                                  ws):
    """A finished read of an item is reused on the commit it was made on
    (#823): at several repositories that is the workspace epoch, every
    repository's tip. A read kept for it is taken there and put back on the
    gate's row; on an epoch where one repository's tip differs it is not."""
    epoch = leerie._epoch_store({a: _tip(leerie, ws, a) for a in ALIASES})
    met = {"item_index": 0, "verdict": "met"}
    ws.data["delivery_gate"] = {"items": [dict(met)], "unmet_final": []}
    leerie._record_item_reads(ws, epoch, [0])
    assert leerie._item_reads_on(ws, epoch) == {0: {"row": met,
                                                    "unmet": None}}
    moved = {**epoch, "alpha": _base(leerie, ws, "alpha")}
    assert moved != epoch
    assert leerie._item_reads_on(ws, moved) == {}
    # A later draw on the same epoch read it unmet: the kept read stands.
    ws.data["delivery_gate"]["items"] = [{"item_index": 0,
                                          "verdict": "unmet"}]
    assert leerie._reuse_item_reads(ws, epoch, [0, 1]) == [1]
    assert ws.data["delivery_gate"]["items"] == [met]


def test_a_finished_review_is_kept_with_the_whole_changes_trees(leerie,
                                                                 ws):
    """A finished judgment of a tree is kept with that tree (#856): the
    whole-PR review of the tree that ships is of the whole change, so at
    several repositories its tree is every repository's. A review displaced
    by one of other trees is kept under its trees and put back when the run
    branch returns to them."""
    first = {"alpha": "a1" * 20, "beta": "b1" * 20}
    other = {"alpha": "a2" * 20, "beta": "b1" * 20}
    holder = {"pr_review_shipped": {"head": "h1", "n_findings": 1}}
    leerie._keep_displaced_judgment(holder, "pr_review_shipped",
                                    "pr_review_shipped_earlier", first)
    holder["pr_review_shipped"] = {"head": "h2", "n_findings": 0}
    got = leerie._reinstate_judgment(holder, "pr_review_shipped",
                                     "pr_review_shipped_earlier", first,
                                     other)
    assert got == {"head": "h1", "n_findings": 1}
    assert holder["pr_review_shipped"] == got
    assert holder["pr_review_shipped_earlier"] == {
        f"alpha@{'a2' * 20},beta@{'b1' * 20}": {"head": "h2",
                                                "n_findings": 0}}


def test_which_step_moved_a_repositorys_branch_reads_its_epoch_entry(
        leerie, ws):
    """What moved the run branch before a re-decision (#882) is read from
    the re-drive's record, which stamps the whole change: at several
    repositories the bound repository's commit is compared with its own
    entry of the epoch."""
    start = {"alpha": "a1" * 20, "beta": "b1" * 20}
    final = {"alpha": "a2" * 20, "beta": "b1" * 20}
    rd = {"start_sha": start, "final_sha": final, "done": True}
    with leerie._bound_repo("alpha"):
        assert [leerie._redecision_moved_by(rd, c) for c in (
            "a1" * 20, "a2" * 20, "a3" * 20)] == [
                "a step before the delivery re-drive",
                "the delivery re-drive",
                "a step after the delivery re-drive"]
    with leerie._bound_repo("beta"):
        assert leerie._redecision_moved_by(rd, "b1" * 20) == (
            "a step before the delivery re-drive")


def test_an_axis_is_its_own_repositorys_merge_check(leerie, ws):
    """An axis whose command is a gate's command is that check, in the same
    record (#870): at several repositories the checks are the bound
    repository's — alpha's axis is alpha's gate; beta, with no such gate,
    has none."""
    from tests.test_axis_is_its_merge_check import (BUILD_CMD, INLINE_SAME,
                                                    _check)
    rec = {**_check("build", BUILD_CMD.split(), "build"), "selected": True,
           "gate": "plain"}
    with leerie._bound_repo("alpha"):
        leerie._repo_record(ws.data)["ci_parity"] = {
            "baseline_done": True, "checks": [rec]}
        got = leerie._axis_ci_check(ws, INLINE_SAME,
                                    {"APP_MODE": "ci-config"})
        assert (got or {}).get("id") == "build"
    with leerie._bound_repo("beta"):
        leerie._repo_record(ws.data)["ci_parity"] = {
            "baseline_done": True, "checks": []}
        assert leerie._axis_ci_check(ws, INLINE_SAME,
                                     {"APP_MODE": "ci-config"}) is None


def test_a_prerequisite_is_the_step_its_own_repository_recorded(
        leerie, ws, monkeypatch):
    """A prerequisite that is a recorded check's step runs in that step's
    environment (#893): at several repositories the recorded checks are the
    bound repository's. alpha recorded the build step with `MODE=production`,
    so alpha's dependent check runs its build prerequisite in that mode;
    beta recorded no such step, so its run is in the dependent's own."""
    src = {"file": ".github/workflows/build.yml", "job": "build"}
    build = {"id": "ci-build", "argv": ["python3", "mkdist.py"], "cwd": ".",
             "env": [{"name": "MODE", "value": "production"}],
             "source": {**src, "step": "ci-build"}, "selected": True}
    verify = {"id": "ci-verify", "argv": ["python3", "verify.py"],
              "cwd": ".", "env": [], "source": {**src, "step": "ci-verify"},
              "prerequisites": [{"argv": ["python3", "mkdist.py"],
                                 "cwd": ".", "root": "none",
                                 "rootless_argv": []}]}
    ran: list[tuple[str, str]] = []

    async def deps(*a, **k):
        return True

    async def run(argv, *, rec, label, **kw):
        mode = {e["name"]: e["value"] for e in rec.get("env") or []}
        ran.append((leerie._repo_alias(), mode.get("MODE", "none")))
        return {"rc": 0, "passed": True}
    monkeypatch.setattr(leerie, "_ensure_worktree_deps", deps)
    monkeypatch.setattr(leerie, "_ci_run", run)
    with leerie._bound_repo("alpha"):
        leerie._repo_record(ws.data)["ci_parity"] = {"checks": [build]}
    with leerie._bound_repo("beta"):
        leerie._repo_record(ws.data)["ci_parity"] = {"checks": []}
    for a in ALIASES:
        with leerie._bound_repo(a):
            asyncio.run(leerie._ci_prepare(
                leerie._staging_path(ws.run_dir, a), [verify], ws,
                _caps(leerie), "alone"))
    assert ran == [("alpha", "production"), ("beta", "none")]


def test_a_strict_respelling_is_held_to_its_own_repository(
        leerie, ws, monkeypatch, tmp_path):
    """A strict form that could not launch is respelled by `ci_checks`
    (#931), whose answer at several repositories names the repository it
    is of, as discovery's does: bound to alpha, an answer naming beta is
    sent back with the mismatch, and only alpha's answer is taken."""
    import contextlib
    tree = tmp_path / "base"
    (tree / ".github" / "workflows").mkdir(parents=True)
    (tree / ".github" / "workflows" / "ci.yml").write_text(
        "run: ruff check --strict-from-alpha\n"
        "run: ruff check --strict-from-beta\n")
    rec = {"id": "lint", "kind": "lint", "argv": ["ruff", "check"],
           "cwd": ".", "env": [],
           "source": {"file": ".github/workflows/ci.yml", "job": "lint"},
           "strict_argv": ["ruff", "check", "--old"]}
    answers = [
        {"repo": "beta", "checks": [{"id": "lint", "strict_argv": [
            "ruff", "check", "--strict-from-beta"]}], "excluded": []},
        {"repo": "alpha", "checks": [{"id": "lint", "strict_argv": [
            "ruff", "check", "--strict-from-alpha"]}], "excluded": []}]
    prompts: list[str] = []

    async def fake(**kw):
        prompts.append(kw["user_prompt"])
        return answers[len(prompts) - 1]

    @contextlib.asynccontextmanager
    async def checkout(st, staging, name, **kw):
        yield tree
    monkeypatch.setattr(leerie, "claude_p", fake)
    monkeypatch.setattr(leerie, "_judge_checkout", checkout)
    with leerie._bound_repo("alpha"):
        new, _prints_all, probs = asyncio.run(leerie._ci_respell_strict(
            ws, _caps(leerie), {}, {}, tree, "a" * 40, rec,
            {"rc": 127, "log": ""}, tree))
    assert (new, probs) == (["ruff", "check", "--strict-from-alpha"], [])
    assert len(prompts) == 2
    assert "RESULT_REPO_MISMATCH" not in prompts[0]
    assert "RESULT_REPO_MISMATCH" in prompts[1]


def test_each_repositorys_written_sets_are_its_own(leerie, ws, monkeypatch):
    """The sets written so far are kept per repository (#916): each
    repository writes its own sets, numbered from 1, at its own base, so
    beta's writing never replaces alpha's record, and a resume of alpha
    writes none of the sets alpha already wrote."""
    written: list[tuple[str, int]] = []

    async def write(k, task, st, caps, models, efforts, base, **kw):
        written.append((leerie._repo_alias(), k))
        return {"index": k, "valid": True, "dir": f"/x/{k}"}
    monkeypatch.setattr(leerie, "_write_acceptance_set", write)
    bases = {a: _base(leerie, ws, a) for a in ALIASES}
    for a in ALIASES:
        with leerie._bound_repo(a):
            asyncio.run(leerie._acceptance_write_indices(
                "t", ws, _caps(leerie), {}, {}, bases[a], [1, 2]))
    assert written == [("alpha", 1), ("alpha", 2), ("beta", 1), ("beta", 2)]
    for a in ALIASES:
        with leerie._bound_repo(a):
            rec = leerie._repo_record(ws.data)["acceptance_written"]
            assert rec["base"] == bases[a]
            assert [r["index"] for r in rec["sets"]] == [1, 2]
    written.clear()
    with leerie._bound_repo("alpha"):
        sets, _u, _d = asyncio.run(leerie._acceptance_write_indices(
            "t", ws, _caps(leerie), {}, {}, bases["alpha"], [1, 2]))
    assert written == []
    assert [s_["index"] for s_ in sets] == [1, 2]


def test_no_step_log_is_built_from_the_run_level_logs_directory(leerie):
    """A step's log (`log_path=`) is the bound repository's (`_logs_dir`):
    one built as `<run>/logs/...` has two repositories' steps of one name
    write one file at N>1. Merges from main brought two such paths beside
    stage 3 — the re-drive's kept-case log (#912) and the judge checkout's
    install log (#817), then the re-drive's base-form checks' (#999, #1009)
    — so no `log_path=` names the run-level directory's
    literal; `tests/test_workspace_checkout.py`'s install-log assertion pins
    where `_logs_dir` puts one."""
    src = inspect.getsource(leerie)
    segment = source_segments(src)
    built = []
    for node in ast.walk(ast.parse(src)):
        if not isinstance(node, ast.Call):
            continue
        for kw in node.keywords:
            if kw.arg == "log_path" and any(
                    (isinstance(m, ast.Constant) and m.value == "logs")
                    or (isinstance(m, ast.Name) and m.id == "LOGS_DIRNAME")
                    for m in ast.walk(kw.value)):
                built.append(segment(kw.value))
    assert built == []


def test_a_pause_marks_every_repositorys_group_in_flight(leerie, ws,
                                                         monkeypatch):
    """Leerie's own account pause (#884) marks the group each repository's
    re-drive has in flight — its record is that repository's. Whether its
    ledger round continues on resume is decided where its drive or verdict
    record is written, whatever stops the run (#1174): the pause marks
    none."""
    continued: list[str] = []
    monkeypatch.setattr(leerie, "_round_continues",
                        lambda _st, rid: continued.append(rid))
    for a, (rnd, gi), drive in (("alpha", (1, 0), True),
                                ("beta", (2, 1), False)):
        flight = {"round": rnd, "group": gi, "drive": {"pre_sha": "x"}}
        if not drive:
            flight["verdict"] = {"head": "y"}
        ws.data["repos"][a]["delivery_redrive"] = {"in_flight": flight}

    leerie._mark_round_charges_paused(ws, "login")

    assert {a: ws.data["repos"][a]["delivery_redrive"]["in_flight"].get(
        "paused") for a in ALIASES} == {"alpha": "login", "beta": "login"}
    assert continued == []



def _keyed_access(node: ast.AST) -> tuple[ast.AST, str] | None:
    """`(target, key)` of `target[key]`, `target.get(key, ...)`,
    `target.setdefault(key, ...)` or `target.pop(key, ...)` with a literal
    string key; None for anything else."""
    if (isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)):
        return node.value, node.slice.value
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("get", "setdefault", "pop") and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)):
        return node.func.value, node.args[0].value
    return None


def test_no_per_repository_record_is_read_or_written_run_wide(leerie):
    """A record leerie keeps per repository (`_repo_record`) is never read
    or written as `st.data[<key>]`, which at N>1 is no repository's: a step
    that wrote it there would leave it where the resume, reading the
    repository's, never finds it. Main's work merged beside stage 3 did so
    — the resume of a paused re-drive group (#884) wrote
    `delivery_redrive`, a baseline cut short (#995) `ci_parity`, and the
    re-drive's defect claims (#979) and base-form files (#1000) read
    `delivery_redrive` and `existing_behaviour`. The keys are derived:
    every literal key the code reads or writes through `_repo_record(...)`."""
    src = inspect.getsource(leerie)
    segment = source_segments(src)
    per_repo: set[str] = set()
    run_wide: list[tuple[str, str]] = []
    for node in ast.walk(ast.parse(src)):
        got = _keyed_access(node)
        if got is None:
            continue
        target, key = got
        if (isinstance(target, ast.Call) and isinstance(target.func, ast.Name)
                and target.func.id == "_repo_record"):
            per_repo.add(key)
        elif (isinstance(target, ast.Attribute) and target.attr == "data"
              and isinstance(target.value, ast.Name)
              and target.value.id == "st"):
            run_wide.append((key, segment(node)))
    # Not vacuous: the records named above are among the derived keys.
    assert {"delivery_redrive", "ci_parity", "existing_behaviour",
            "acceptance"} <= per_repo
    assert [seg for key, seg in run_wide if key in per_repo] == []
