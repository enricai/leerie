"""Tests for the off-repo contract (DESIGN §6 *The workspace*, §12): a
path outside its subtask's repository is a gating `OFF_REPO_PATH` issue that
goes back to the producing worker and, left unanswered, stops the run;
`_filter_offtree_subtasks()` soft-drops only subtasks that touch a
reference-only inspect dir.

Tests use real `tmp_path` directories so symlink resolution and
`.resolve().is_relative_to(...)` behave like the production code.
"""
from __future__ import annotations

import asyncio
import inspect as inspect_mod

import pytest

from tests.source_calls import call_at


def _roots(leerie, repo_root):
    return {leerie._repo_alias(): repo_root}


def _capture_logs(leerie, monkeypatch):
    lines: list[str] = []
    monkeypatch.setattr(leerie, "log", lambda msg: lines.append(msg))
    return lines


def _make_state(leerie, tmp_path):
    """Build a minimal State instance with a writable state.json."""
    leerie_root = tmp_path / ".leerie"
    st = leerie.State(leerie_root=leerie_root, run_id="run-id")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {}
    return st


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-planner-to-keep-files-likely-touched")
def test_happy_path_no_drop(leerie, tmp_path, monkeypatch):
    """All files resolve under repo_root → no drop, st.data unchanged."""
    lines = _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    (repo_root / "src").mkdir()

    plans = [{"domain": "feat", "subtasks": [
        {"id": "feat-001", "files_likely_touched": ["src/a.py"]},
        {"id": "feat-002", "files_likely_touched": ["src/b.py"]},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [], st)

    assert [s["id"] for s in plans[0]["subtasks"]] == ["feat-001", "feat-002"]
    assert "dropped_subtasks" not in st.data
    assert lines == []


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-planner-to-keep-files-likely-touched")
def test_inspect_dir_leak_drops_subtask(leerie, tmp_path, monkeypatch):
    """A file under an inspect-dir is read-only; drop with the specific
    'resolves under inspect-dir' reason."""
    lines = _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    inspect = tmp_path / "inspect" / "api"
    inspect.mkdir(parents=True)

    plans = [{"domain": "bugfix", "subtasks": [
        {"id": "bugfix-005",
         "files_likely_touched": [str(inspect / "src/controllers/contacts.ts")]},
        {"id": "bugfix-006",
         "files_likely_touched": ["src/lib/messages.ts"]},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [str(inspect)], st)

    assert [s["id"] for s in plans[0]["subtasks"]] == ["bugfix-006"]
    assert "bugfix-005" in st.data["dropped_subtasks"]
    reasons = st.data["dropped_subtasks"]["bugfix-005"]["reasons"]
    assert any("resolves under inspect-dir" in r for r in reasons)
    assert any("_filter_offtree_subtasks: dropped 1 subtask(s)" in l for l in lines)


def test_generic_offtree_path_is_not_dropped(leerie, tmp_path, monkeypatch):
    """A path under neither the repository nor an inspect dir is the hard
    check's: the filter leaves its subtask in the plan."""
    _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    inspect = tmp_path / "inspect"
    inspect.mkdir()
    plans = [{"domain": "feat", "subtasks": [
        {"id": "feat-001",
         "files_likely_touched": ["/etc/passwd", "../other/x.py"]},
    ]}]

    leerie._filter_offtree_subtasks(
        plans, _roots(leerie, repo_root), [str(inspect)], st)

    assert [s["id"] for s in plans[0]["subtasks"]] == ["feat-001"]
    assert "dropped_subtasks" not in st.data


def test_empty_files_likely_touched_is_ok(leerie, tmp_path, monkeypatch):
    """A subtask with no files_likely_touched survives untouched (the field
    is allowed to be omitted)."""
    lines = _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()

    plans = [{"domain": "config", "subtasks": [
        {"id": "config-001"},
        {"id": "config-002", "files_likely_touched": []},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [], st)

    assert [s["id"] for s in plans[0]["subtasks"]] == ["config-001", "config-002"]
    assert "dropped_subtasks" not in st.data
    assert lines == []


def test_mixed_plans_filter_independently(leerie, tmp_path, monkeypatch):
    """Each plan's subtasks list is filtered independently; survivors stay
    in their original plan."""
    _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    inspect = tmp_path / "inspect" / "api"
    inspect.mkdir(parents=True)

    plans = [
        {"domain": "feat", "subtasks": [
            {"id": "feat-001", "files_likely_touched": ["src/a.py"]},
            {"id": "feat-002",
             "files_likely_touched": [str(inspect / "src/x.py")]},
        ]},
        {"domain": "bugfix", "subtasks": [
            {"id": "bugfix-001",
             "files_likely_touched": [str(inspect / "src/y.py")]},
            {"id": "bugfix-002", "files_likely_touched": ["src/b.py"]},
        ]},
    ]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [str(inspect)], st)

    assert [s["id"] for s in plans[0]["subtasks"]] == ["feat-001"]
    assert [s["id"] for s in plans[1]["subtasks"]] == ["bugfix-002"]
    assert set(st.data["dropped_subtasks"].keys()) == {"feat-002", "bugfix-001"}


def test_schedule_after_filter_has_no_dropped_sid(leerie, tmp_path, monkeypatch):
    """Integration with _schedule(): after filter drops a sid, the _schedule
    waves do not reference it. This is the load-bearing spot-check from
    the plan."""
    _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    inspect = tmp_path / "inspect"
    inspect.mkdir()

    plans = [{"domain": "feat", "subtasks": [
        {"id": "feat-001", "files_likely_touched": ["src/a.py"],
         "depends_on": [], "requires": [], "provides": []},
        {"id": "feat-002",
         "files_likely_touched": [str(inspect / "src/x.py")],
         "depends_on": [], "requires": [], "provides": []},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [str(inspect)], st)
    subtasks, waves = leerie._schedule(plans)

    assert "feat-002" not in subtasks
    flat = [sid for w in waves for sid in w]
    assert "feat-002" not in flat
    assert "feat-001" in flat


def test_dropped_subtask_provides_tag_survivor_requires(leerie, tmp_path, monkeypatch):
    """Cross-subtask interaction: when a dropped subtask provides a tag a
    survivor requires, the drop must prune that inbound `requires` (the tag
    channel), so the survivor does NOT dangle and _validate_plan survives.

    Previously this die()d with 'requires X but nothing provides it' — the
    id channel was pruned but the tag channel was not (DESIGN §5 *Id-vanishing
    operations*, the drop half). The tag prune closes that gap: a tag whose
    only provider was dropped is removed from every survivor's `requires`."""
    _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    inspect = tmp_path / "inspect"
    inspect.mkdir()

    plans = [{"domain": "feat", "subtasks": [
        {"id": "feat-001",
         "files_likely_touched": [str(inspect / "x.py")],
         "depends_on": [], "requires": [],
         "provides": ["api-shim-extracted"],
         "success_criteria_seed": "tag is produced",
         "size": "small"},
        {"id": "feat-002",
         "files_likely_touched": ["src/b.py"],
         "depends_on": [],
         "requires": [{"tag": "api-shim-extracted", "extent": "in_plan"}],
         "provides": [],
         "success_criteria_seed": "uses the shim",
         "size": "small"},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [str(inspect)], st)
    # the orphaned requires-tag is pruned from the survivor
    surv = {s["id"]: s for s in plans[0]["subtasks"]}
    assert surv["feat-002"]["requires"] == []
    subtasks, _ = leerie._schedule(plans)
    leerie._validate_plan(subtasks)   # must NOT die() now


# ---------------------------------------------------------------------------
# dropped ids must not leave dangling depends_on
# (DESIGN §5 *Id-vanishing operations*)
# ---------------------------------------------------------------------------

def test_dropped_subtask_dep_is_pruned(leerie, tmp_path, monkeypatch):
    """A dropped id can no longer satisfy any dependent, so inbound
    `depends_on` references to it must be pruned — otherwise _schedule()
    drops the edge silently and _validate_plan die()s the run."""
    _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)
    inspect = tmp_path / "inspect"
    inspect.mkdir()

    plans = [{"domain": "feat", "subtasks": [
        {"id": "feat-001", "files_likely_touched": [str(inspect / "x.py")],
         "depends_on": []},
        {"id": "feat-002", "files_likely_touched": ["src/b.py"],
         "depends_on": ["feat-001"]},
        {"id": "feat-003", "files_likely_touched": ["src/c.py"],
         "depends_on": ["feat-001", "feat-002"]},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [str(inspect)], st)

    surv = plans[0]["subtasks"]
    ids = {s["id"] for s in surv}
    assert ids == {"feat-002", "feat-003"}

    by_id = {s["id"]: s for s in surv}
    assert by_id["feat-002"]["depends_on"] == []
    assert by_id["feat-003"]["depends_on"] == ["feat-002"]
    assert not [d for s in surv
                for d in (s.get("depends_on") or []) if d not in ids]


def test_no_drop_leaves_deps_untouched(leerie, tmp_path, monkeypatch):
    """Nothing dropped → no mapping → depends_on byte-identical."""
    _capture_logs(leerie, monkeypatch)
    st = _make_state(leerie, tmp_path)
    repo_root = tmp_path / "repo"
    (repo_root / "src").mkdir(parents=True)

    plans = [{"domain": "feat", "subtasks": [
        {"id": "feat-001", "files_likely_touched": ["src/a.py"],
         "depends_on": []},
        {"id": "feat-002", "files_likely_touched": ["src/b.py"],
         "depends_on": ["feat-001"]},
    ]}]

    leerie._filter_offtree_subtasks(plans, _roots(leerie, repo_root), [], st)

    surv = plans[0]["subtasks"]
    assert [s["id"] for s in surv] == ["feat-001", "feat-002"]
    assert surv[1]["depends_on"] == ["feat-001"]


# ---------------------------------------------------------------------------
# the hard off-repo check
# ---------------------------------------------------------------------------

@pytest.fixture
def workspace(leerie, tmp_path, monkeypatch):
    """Two repositories and a reference-only inspect dir."""
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")
    roots = {}
    for alias in ("svc-a", "svc-b"):
        (tmp_path / alias / "src").mkdir(parents=True)
        roots[alias] = str(tmp_path / alias)
    (tmp_path / "ref").mkdir()
    return roots, [str(tmp_path / "ref")], tmp_path


def _sub(sid, path, repo="svc-a"):
    return {"id": sid, "repo": repo, "title": sid,
            "success_criteria_seed": "done", "files_likely_touched": [path],
            "depends_on": [], "requires": [], "provides": []}


def _escapes(tmp_path):
    return [str(tmp_path / "svc-b" / "src" / "x.py"),
            str(tmp_path / "svc-a" / "src" / "x.py"),
            "../svc-b/src/x.py", "svc-b:src/x.py", "svc-a:src/x.py"]


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-planner-to-keep-files-likely-touched")
def test_every_check_reports_every_escape(leerie, workspace):
    roots, inspect_dirs, tmp_path = workspace
    for path in _escapes(tmp_path):
        s = _sub("feat-001", path)
        for issues in (
                leerie.check_planner_output(
                    {"subtasks": [s]}, tmp_path / "svc-a", "new-features",
                    roots, inspect_dirs),
                leerie.check_reconciler_output(
                    {"added_subtasks": [s]}, [], roots=roots,
                    inspect_dirs=inspect_dirs),
                leerie.check_splitter_output(
                    {"children": [s]}, _sub("feat-009", "src/a.py"),
                    roots=roots, inspect_dirs=inspect_dirs)):
            hits = [i for i in issues if i.startswith("OFF_REPO_PATH: feat-001")]
            assert len(hits) == 1, (path, issues)
            assert leerie._partition_issues_by_severity(hits)[0] == hits


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-planner-to-keep-files-likely-touched")
def test_inside_and_inspect_paths_are_not_hard_issues(leerie, workspace):
    roots, inspect_dirs, tmp_path = workspace
    paths = ["src/a.py", "new/dir/b.py", str(tmp_path / "ref" / "x.py"),
             "../ref/x.py"]
    assert leerie._off_repo_paths("svc-a", paths, roots, inspect_dirs) == []
    assert leerie._inspect_dir_of(
        "svc-a", "src/a.py", roots, [str(tmp_path)]) is None


def test_inspect_dir_containing_the_repos_excuses_no_peer(leerie, workspace):
    roots, _, tmp_path = workspace
    peer = "../svc-b/src/x.py"
    assert leerie._off_repo_paths(
        "svc-a", [peer], roots, [str(tmp_path)]) == [peer]


def test_one_repo_accepts_absolute_path_under_its_root(leerie, tmp_path):
    roots = _roots(leerie, tmp_path)
    inside = str(tmp_path / "a.py")
    assert leerie._off_repo_paths(
        leerie._repo_alias(), [inside, "../x.py"], roots, []) == ["../x.py"]


def test_residual_issue_stops_the_run(leerie):
    leerie._die_on_off_repo(["PHANTOM_PATH: x — y"], "here")
    with pytest.raises(SystemExit):
        leerie._die_on_off_repo(["OFF_REPO_PATH: feat-001 — x"], "here")


def test_sample_without_an_escape_outranks_one_with(leerie, tmp_path):
    bad = {"subtasks": [_sub("feat-001", "../x.py"),
                        _sub("feat-002", "b.py")]}
    good = {"subtasks": [{**_sub("feat-001", "a.py"), "size": "large"}]}
    assert leerie._select_best_planner_sample(
        [bad, good], tmp_path, "new-features") is good


def test_run_phases_gates_before_the_soft_drops(leerie):
    src = inspect_mod.getsource(leerie._run_phases)
    gate = src.index('"before scheduling")')
    assert gate < src.index('if "plans_after_filters" not in st.data:')
    assert gate < call_at(src, "_filter_offtree_subtasks")


# ---------------------------------------------------------------------------
# the stops once a worker's rounds are spent
# ---------------------------------------------------------------------------

def _phase_state(leerie, tmp_path):
    root = tmp_path / ".leerie"
    st = leerie.State(root, "run-offrepo")
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {"task": "t", "worker_count": 0,
               "categories": ["feature-implementation"],
               "answers": {"source_of_truth": "codebase"},
               "skip_repo_map": True, "skip_coverage_check": True}
    st.save()
    return st


def _models(leerie):
    return ({k: leerie.MODEL_DEFAULT for k in leerie.WORKER_TYPES},
            {k: None for k in leerie.WORKER_TYPES})


def test_phase_plan_stops_on_a_planner_residual_before_decomposing(
        leerie, tmp_path, monkeypatch, capsys):
    st = _phase_state(leerie, tmp_path)
    decomposed = []

    async def fake_claude_p(*args, **kw):
        return {"domain": "feature-implementation", "status": "ready", "subtasks": [
            {"id": "feat-001", "title": "x", "success_criteria_seed": "done",
             "size": "small", "files_likely_touched": ["../x.py"]}]}

    async def fake_decompose(subtask, *args, **kw):
        decomposed.append(subtask["id"])
        return [subtask]

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_recursive_decompose", fake_decompose)
    models, efforts = _models(leerie)
    caps = {**leerie.DEFAULT_CAPS, "planner_samples": 1,
            "planner_check_rounds": 1}
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_plan("t", st, caps, models, efforts))
    assert decomposed == []
    assert "a planner's rounds are spent" in "".join(capsys.readouterr())


def test_reconciler_retry_re_asks_then_stops_on_an_off_repo_path(
        leerie, tmp_path, monkeypatch, capsys):
    st = _phase_state(leerie, tmp_path)
    prompts = []

    def added(size, path):
        return {"added_subtasks": [
            {"id": "feat-002", "title": "bridge", "size": size,
             "success_criteria_seed": "done", "provides": ["cap"],
             "depends_on": [], "files_likely_touched": [path]}]}

    async def fake_claude_p(*args, user_prompt="", **kw):
        prompts.append(user_prompt)
        # A clean but oversized first answer forces the size retry.
        if len(prompts) == 1:
            return added("large", "a.py")
        return added("small", "../x.py")

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    models, efforts = _models(leerie)
    caps = {**leerie.DEFAULT_CAPS, "judgment_check_rounds": 2}
    plans = [{"domain": "feature-implementation", "status": "ready", "subtasks": [
        {"id": "feat-001", "title": "x", "files_likely_touched": ["b.py"],
         "requires": [{"tag": "cap", "extent": "in_plan"}]}]}]
    with pytest.raises(SystemExit):
        asyncio.run(leerie.phase_reconcile(
            plans, "t", st, caps, models, efforts))
    assert len(prompts) == 3
    assert "OFF_REPO_PATH" not in prompts[1]
    assert "OFF_REPO_PATH" in prompts[2]
    assert "reconciler retry, after 2 round(s)" in "".join(
        capsys.readouterr())
