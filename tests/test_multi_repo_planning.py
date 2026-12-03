"""The planning contract of a run of several repositories, over two synthetic
aliases (DESIGN §6 *The workspace*, *Every path that crosses a worker
boundary names its repo*): `repo` is an enum of the run's aliases, a path
outside its repository goes back to its author and is never soft-dropped,
plan checks key on `(repo, path)`, and paths are shown as `alias:rel/path`.
"""
from __future__ import annotations

import asyncio
import copy

import pytest

ALIASES = ("alpha", "beta")
DOMAIN = "feature-implementation"

# (schema key, path to the object that must carry `repo`)
_REPO_OBJECTS = (
    ("planner", ("subtasks",)),
    ("reconciler", ("added_subtasks",)),
    ("splitter", ("children",)),
    ("integrator", ()),
    ("integrator", ("superseded",)),
    ("conformer", ("solution_defects",)),
    ("conformer", ("file_updates",)),
    ("conformer", ("rules_files_read",)),
)


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


@pytest.fixture
def one_repo(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha")
    monkeypatch.setenv("LEERIE_REPO_ALIAS", "alpha")


@pytest.fixture
def work(tmp_path, two_repos):
    """{alias: root}, both holding `src/`; only `alpha` has `src/deep/`."""
    base = tmp_path / "work"
    for alias in ALIASES:
        (base / alias / "src").mkdir(parents=True)
    (base / "alpha" / "src" / "deep" / "er").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    return {a: base / a for a in ALIASES}


def _sub(sid, repo, *files, **extra):
    return {"id": sid, "repo": repo, "title": sid, "intent": sid,
            "success_criteria_seed": "done",
            "files_likely_touched": list(files),
            "depends_on": [], "requires": [], "provides": [], **extra}


def _plan(*subtasks):
    return {"domain": DOMAIN, "subtasks": list(subtasks),
            "repo_merge_order": list(ALIASES)}


def _off_repo(issues):
    return [i for i in issues if i.startswith("OFF_REPO_PATH:")]


# the repo enum

def _repo_object(schema, path):
    """The object schema at `path`, a tuple of array property names."""
    for name in path:
        schema = schema["properties"][name]["items"]
    return schema


@pytest.mark.parametrize("key,path", _REPO_OBJECTS)
@pytest.mark.parametrize("aliases", [ALIASES, ("gamma", "delta", "epsilon")])
def test_repo_is_a_required_enum_of_the_runs_aliases(
        leerie, key, path, aliases):
    before = copy.deepcopy(leerie.SCHEMAS[key])
    schema = leerie._workspace_schema(key, aliases)
    obj = _repo_object(schema, path)
    repo = obj["properties"]["repo"]
    if "$ref" in repo:
        assert repo["$ref"] == "#/$defs/repo"
        repo = schema["$defs"]["repo"]
    assert repo == {"type": "string", "enum": list(aliases)}
    assert "repo" in obj["required"]
    assert leerie.SCHEMAS[key] == before


@pytest.mark.parametrize("key,path", _REPO_OBJECTS)
def test_an_unknown_alias_is_rejected_by_the_schema(leerie, key, path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = leerie._workspace_schema(key, ALIASES)
    where = [step for name in path for step in (name, 0)] + ["repo"]

    def repo_errors(alias):
        instance = {"repo": alias}
        for name in reversed(path):
            instance = {name: [instance]}
        return [e.validator for e in
                jsonschema.Draft7Validator(schema).iter_errors(instance)
                if list(e.absolute_path) == where]

    assert repo_errors("beta") == []
    assert repo_errors("gamma") == ["enum"]


@pytest.mark.parametrize("key,path", _REPO_OBJECTS)
def test_one_repository_is_asked_for_no_repo(leerie, key, path):
    schema = leerie._workspace_schema(key, ("alpha",))
    assert schema is leerie.SCHEMAS[key]
    assert "repo" not in _repo_object(schema, path).get("required", [])


# off-repo paths go back to their author

def _escapes(work, tmp_path):
    """Paths that leave `alpha`, one per way of leaving it."""
    (work["alpha"] / "link").symlink_to(tmp_path / "outside")
    return ["../other/x", "../beta/src/x.py",
            str(work["alpha"] / "src" / "x.py"),
            str(tmp_path / "outside" / "x.py"),
            "link/x.py", "beta:src/x.py"]


def test_every_escaping_path_is_a_gating_issue(leerie, work, tmp_path):
    escapes = _escapes(work, tmp_path)
    plan = _plan(_sub("feat-001", "alpha", "src/ok.py", *escapes))
    before = copy.deepcopy(plan)
    issues = _off_repo(leerie.check_planner_output(
        plan, work, DOMAIN, work))
    assert len(issues) == len(escapes)
    for path, issue in zip(escapes, issues):
        assert repr(path) in issue and "feat-001" in issue
    gating, _ = leerie._partition_issues_by_severity(issues)
    assert gating == issues
    # Reported, not repaired: the subtask and its paths are all still there.
    assert plan == before


def test_reconciler_and_splitter_paths_are_checked_too(leerie, work):
    child = _sub("feat-002", "beta", "../alpha/src/x.py")
    reconciled = leerie.check_reconciler_output(
        {"added_subtasks": [child]}, [], roots=work)
    split = leerie.check_splitter_output(
        {"children": [child]}, _sub("feat-001", "beta"), roots=work)
    assert len(_off_repo(reconciled)) == 1
    assert len(_off_repo(split)) == 1


def test_an_off_repo_subtask_is_not_soft_dropped(leerie, work):
    class St:
        data: dict = {}

    plans = [_plan(_sub("feat-001", "alpha", "../beta/src/x.py"))]
    leerie._filter_offtree_subtasks(plans, work, [], St())
    assert [s["id"] for s in plans[0]["subtasks"]] == ["feat-001"]
    assert "dropped_subtasks" not in St.data
    with pytest.raises(SystemExit):
        leerie._die_on_off_repo(
            leerie._off_repo_issues(plans[0]["subtasks"], work, []), "here")


def _planning_state(leerie, tmp_path, work):
    st = leerie.State(tmp_path / "state", "r1",
                      repo_root=work["alpha"].parent)
    st.run_dir.mkdir(parents=True, exist_ok=True)
    st.data = {
        "repos": {a: {"root": str(root)} for a, root in work.items()},
        "task": "change the thing", "categories": [DOMAIN],
        "answers": {"source_of_truth": "codebase"}, "inspect_dirs": [],
        "skip_repo_map": True, "skip_coverage_check": True,
        "worker_count": 0, "verbosity": "quiet",
    }
    return st


def _run_phase_plan(leerie, st, monkeypatch, answers):
    """Drive `phase_plan` with a planner answering `answers` in turn (the
    last one repeats) and a fit judge that splits nothing; returns the plans
    and every prompt the planner was sent."""
    prompts: list[str] = []

    async def worker(*_args, schema_key, user_prompt="", **_kw):
        if schema_key == "fit_judge":
            return {"score": 0.9}
        assert schema_key == "planner"
        prompts.append(user_prompt)
        return copy.deepcopy(answers[min(len(prompts), len(answers)) - 1])

    monkeypatch.setattr(leerie, "claude_p", worker)
    caps = {**leerie.DEFAULT_CAPS, "planner_samples": 1,
            "planner_check_rounds": 3}
    models = {"planner": "sonnet"}
    efforts = {"planner": None}
    try:
        plans = asyncio.run(leerie.phase_plan(
            st.data["task"], st, caps, models, efforts))
    finally:
        st.release_lock()
    return plans, prompts


def test_an_off_repo_plan_is_sent_back_for_replanning(
        leerie, work, tmp_path, monkeypatch):
    bad = _plan(_sub("feat-001", "alpha", "../beta/src/x.py"))
    good = _plan(_sub("feat-001", "beta", "src/x.py"))
    st = _planning_state(leerie, tmp_path, work)
    plans, prompts = _run_phase_plan(leerie, st, monkeypatch, [bad, good])
    assert len(prompts) == 2
    assert "OFF_REPO_PATH" not in prompts[0]
    assert "OFF_REPO_PATH" in prompts[1] and "../beta/src/x.py" in prompts[1]
    [subtask] = plans[0]["subtasks"]
    assert (subtask["repo"], subtask["files_likely_touched"]) == (
        "beta", ["src/x.py"])


def test_a_plan_still_off_repo_stops_the_run(
        leerie, work, tmp_path, monkeypatch):
    bad = _plan(_sub("feat-001", "alpha", "../beta/src/x.py"),
                _sub("feat-002", "beta", "src/y.py"))
    st = _planning_state(leerie, tmp_path, work)
    with pytest.raises(SystemExit):
        _run_phase_plan(leerie, st, monkeypatch, [bad])
    assert "dropped_subtasks" not in st.data


# plan checks key on (repo, path)

def _pair(repo_b):
    return (_sub("feat-001", "alpha", "src/x.py"),
            _sub("feat-002", repo_b, "src/x.py"))


@pytest.mark.parametrize("repo_b,waves,pairs", [
    ("beta", [["feat-001", "feat-002"]], []),
    ("alpha", [["feat-001"], ["feat-002"]], [["feat-001", "feat-002"]]),
])
def test_planned_overlap_serialises_only_the_same_repo_path(
        leerie, two_repos, repo_b, waves, pairs):
    subtasks = {s["id"]: s for s in _pair(repo_b)}
    assert leerie._serialize_planned_overlap(
        subtasks, [["feat-001", "feat-002"]], 3) == (waves, pairs)


@pytest.mark.parametrize("repo_b,overlaps", [("beta", False), ("alpha", True)])
def test_cross_planner_overlap_is_per_repo_path(
        leerie, two_repos, monkeypatch, repo_b, overlaps):
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", logged.append)
    a, b = _pair(repo_b)
    leerie._warn_cross_planner_file_overlap(
        [{"domain": "d1", "subtasks": [a]}, {"domain": "d2", "subtasks": [b]}])
    if overlaps:
        assert any("alpha:src/x.py" in m for m in logged)
    else:
        assert logged == []


@pytest.mark.parametrize("repo_b,overlaps", [("beta", False), ("alpha", True)])
def test_intra_domain_overlap_is_per_repo_path(leerie, work, repo_b, overlaps):
    issues = leerie.check_planner_output(
        _plan(*_pair(repo_b)), work, DOMAIN, work)
    assert any(i.startswith("INTRA_DOMAIN_OVERLAP")
               for i in issues) is overlaps


def test_another_repos_directory_does_not_satisfy_a_phantom_path(
        leerie, work):
    """`src/deep/er/` exists in `alpha` only, and `beta` is left with no
    `src/` at all: the same path is real in one and a phantom in the other."""
    path = "src/deep/er/x.py"
    (work["beta"] / "src").rmdir()
    issues = leerie.check_planner_output(
        _plan(_sub("feat-001", "alpha", path), _sub("feat-002", "beta", path)),
        work, DOMAIN, work)
    [phantom] = [i for i in issues if i.startswith("PHANTOM_PATH")]
    assert "feat-002" in phantom and f"beta:{path}" in phantom


@pytest.mark.parametrize("resolution", ["merge", "drop_a", "drop_b"])
def test_a_cross_repo_fold_is_refused(leerie, two_repos, resolution):
    a, b = _pair("beta")
    issues = leerie.check_overlap_judge_output(
        {"collisions": [{"a_sid": a["id"], "b_sid": b["id"],
                         "resolution": resolution}]},
        [_plan(a, b)], None)
    assert any(i.startswith("CROSS_REPO_MERGE") for i in issues)
    with pytest.raises(SystemExit):
        leerie._refuse_cross_repo_fold(a, b)


# display

def test_two_repositories_show_alias_prefixed_paths(
        leerie, two_repos, monkeypatch):
    assert leerie._shown_path("src/x.py", "beta") == "beta:src/x.py"
    assert leerie._repo_path_label("beta", "src/x.py") == "beta:src/x.py"
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", logged.append)
    a, b = _pair("alpha")
    leerie._warn_cross_planner_file_overlap(
        [{"domain": "d1", "subtasks": [a]}, {"domain": "d2", "subtasks": [b]}])
    assert any("alpha:src/x.py" in m for m in logged)
    # Labels are for reading: the plan keeps the bare path.
    assert a["files_likely_touched"] == ["src/x.py"]


def test_one_repository_shows_bare_paths(leerie, one_repo, monkeypatch):
    assert leerie._shown_path("src/x.py", "alpha") == "src/x.py"
    logged: list[str] = []
    monkeypatch.setattr(leerie, "log", logged.append)
    subs = [{"id": s, "files_likely_touched": ["src/x.py"]}
            for s in ("feat-001", "feat-002")]
    leerie._warn_cross_planner_file_overlap(
        [{"domain": f"d{i}", "subtasks": [s]} for i, s in enumerate(subs)])
    assert any("src/x.py" in m for m in logged)
    assert not any("alpha:" in m for m in logged)
