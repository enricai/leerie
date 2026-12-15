"""Every path a worker emits outside subtask items names its repository, and
code resolves it there (DESIGN §6 *The workspace*)."""
from __future__ import annotations

import asyncio
import copy
import json
import re

import pytest

_ALIASES = ("svc-a", "svc-b")


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(_ALIASES))


def _path_properties(schema):
    """Dotted names of every path-like property of `schema`."""
    found = []

    def walk(node, path):
        for name, sub in (node.get("properties") or {}).items():
            # A `$ref` property is judged at its `$defs` target.
            ref = "$ref" in sub or "$ref" in (sub.get("items") or {})
            if not ref and re.search(r"path|file|(^|_)dir|where|location",
                                     name):
                found.append((*path, name))
            walk(sub, (*path, name))
        if isinstance(node.get("items"), dict):
            walk(node["items"], path)
        for name, sub in (node.get("$defs") or {}).items():
            walk(sub, ("$defs", name))

    walk(schema, ())
    return found


def _row_name(row):
    """A `REPO_SCOPED_FIELDS` path as `_path_properties` names it: the
    property names, `items` steps dropped — but a property itself named
    `items` (the observability judge's) kept."""
    out, i = [], 0
    while i < len(row):
        if row[i] == "properties":
            out.append(row[i + 1])
            i += 2
            continue
        if row[i] != "items":
            out.append(row[i])
        i += 1
    return ".".join(out)


@pytest.mark.repo_guard
def test_every_path_property_is_scoped_or_exempt(leerie):
    # No worker is deferred any more (stage 3): every path a worker returns
    # names its repository, or is exempt with a reason.
    assert not hasattr(leerie, "REPO_DEFERRED_SCHEMAS")
    for key, schema in leerie.SCHEMAS.items():
        paths = _path_properties(schema)
        if not paths:
            continue
        scoped = []
        for row, _ in leerie.REPO_SCOPED_FIELDS.get(key, ()):
            scoped.append(_row_name(row))
        exempt = [f for k, f in leerie.REPO_EXEMPT_FIELDS if k == key]
        for path in paths:
            name = ".".join(path)
            holders = (name, ".".join(path[:-1]))
            is_exempt = any(name == f or name.startswith(f + ".")
                            for f in exempt)
            # A row covers its own node and the fields of its object; the
            # result's own row (`()`) names the one repository every path
            # of a worker bound to it is in.
            is_scoped = ("" in scoped
                         or any(h in scoped for h in holders)
                         or (path[-2:-1] == ("sweep",)
                             and ".".join(path[:-2]) in scoped)
                         or name in scoped
                         or any(s.startswith(name + ".") for s in scoped))
            assert is_exempt or is_scoped, f"{key}: {name} names no repo"


@pytest.mark.parametrize("key", [
    "classifier", "artifact_registry", "plan_overlap_judge",
    "defect_scope_auditor", "plan_item_checker", "intent_resolver",
    "implementer", "integrator", "integration_judge", "conformer",
    "provision", "blt_discovery", "ci_checks", "set_auditor",
    "surrogate_fixer", "falsifier", "delivery_enumerator", "delivery_judge",
    "delivery_ratchet", "observability_judge", "pr_reviewer"])
def test_rewrite_is_a_copy_and_n1_is_the_original(leerie, key):
    before = copy.deepcopy(leerie.SCHEMAS[key])
    schema = leerie._workspace_schema(key, _ALIASES)
    assert '"enum": ["svc-a", "svc-b"]' in json.dumps(schema)
    assert leerie.SCHEMAS[key] == before
    assert leerie._workspace_schema(key, ("app",)) is leerie.SCHEMAS[key]


@pytest.mark.parametrize("key", ["integrator", "conformer"])
def test_integrator_and_conformer_require_repo(leerie, key):
    schema = leerie._workspace_schema(key, _ALIASES)
    if key == "integrator":
        assert "repo" in schema["required"]
    else:
        for field in ("solution_defects", "file_updates"):
            assert "repo" in schema["properties"][field]["items"]["required"]
        assert schema["properties"]["rules_files_read"]["items"][
            "required"] == ["repo", "path"]


def _conformer_result():
    return {
        "repo": "svc-a",
        "rules_files_read": [{"repo": "svc-a", "path": "CLAUDE.md"},
                             {"repo": "svc-b", "path": "OTHER.md"}],
        "file_updates": [{"repo": "svc-b", "kind": "docs", "path": "x.md",
                          "reason": "r"}],
        "solution_defects": [{"repo": "svc-b", "where": "y.py:1"}],
    }


def test_ingest_rejects_the_other_repo(leerie, two_repos):
    raw = _conformer_result()
    got = leerie._ingest_subtask_result("conformer", raw, "svc-a")
    assert got["rules_files_read"] == ["CLAUDE.md"]
    assert got["file_updates"] == []
    # A defect is never un-gated by naming the wrong repo.
    assert len(got["solution_defects"]) == 1
    assert len(got["repo_mismatches"]) == 3
    assert raw == _conformer_result()


def test_ingest_follows_refs_and_nested_objects(leerie, two_repos):
    got = leerie._ingest_subtask_result("implementer", {
        "criteria_results": [{"locations": [{"repo": "svc-b", "path": "a"}]}],
        "self_reported_risks": [
            {"where_paths": [{"repo": "svc-a", "path": "b.py"}]}],
    }, "svc-a")
    assert got["criteria_results"][0]["locations"] == []
    assert got["self_reported_risks"][0]["where_paths"] == ["b.py"]
    assert leerie.check_implementer_output(got, {}, set()) == got[
        "repo_mismatches"]
    judged = leerie._ingest_subtask_result("integration_judge", {"defects": [
        {"repo": "svc-a", "coverage_elsewhere": {"repo": "svc-b"}}]}, "svc-a")
    assert judged["defects"] == [{"repo": "svc-a"}]


def test_foreign_integration_is_failed(leerie, two_repos):
    got = leerie._ingest_subtask_result(
        "integrator", {"repo": "svc-b", "status": "resolved"}, "svc-a")
    assert leerie.check_integrator_output(got)
    assert leerie._reject_foreign_integration(got, "svc-a")[
        "status"] == "failed"


def test_resend_stops_at_a_clean_result(leerie):
    results = [{"repo_mismatches": ["RESULT_REPO_MISMATCH: x"]}, {"ok": 1}]
    seen = []

    async def once(feedback):
        seen.append(list(feedback))
        return results[len(seen) - 1]

    assert asyncio.run(leerie._resend_repo_mismatches(
        once, {"judgment_check_rounds": 3}, "w")) == {"ok": 1}
    assert not seen[0] and "RESULT_REPO_MISMATCH" in seen[1][0]


@pytest.mark.parametrize("field,at", [
    ("solution_defects", "where"), ("defects", "location")])
@pytest.mark.parametrize("crash", [False, True])
def test_resend_never_ungates_a_defect(leerie, field, at, crash):
    first = {field: [{at: "y.py:1"}],
             "repo_mismatches": ["RESULT_REPO_MISMATCH: x"]}

    async def once(feedback):
        if not feedback:
            return first
        if crash:
            raise leerie.WorkerError("boom")
        return {field: []}

    got = asyncio.run(leerie._resend_repo_mismatches(
        once, {"judgment_check_rounds": 3}, "w"))
    assert got[field] == [{at: "y.py:1"}]


def test_planning_paths_resolve_in_their_repo(leerie, two_repos, tmp_path):
    roots = {a: str(tmp_path / a) for a in _ALIASES}
    result = {"artifacts": [
        {"repo": "svc-a", "path": "src/new.py"},
        {"repo": "svc-a", "path": "../svc-b/x.py"},
        {"repo": "svc-b", "path": roots["svc-a"] + "/x.py"}]}
    issues = leerie._repo_path_issues("artifact_registry", result, roots)
    assert [i.split()[1] for i in issues] == [
        "artifacts[1].path", "artifacts[2].path"]


def test_overlap_artifacts_are_keyed_by_repo(leerie, two_repos, tmp_path):
    roots = {a: str(tmp_path / a) for a in _ALIASES}
    plans = [{"subtasks": [
        {"id": s, "repo": "svc-a", "files_likely_touched": ["x.py"]}
        for s in ("bugfix-001", "bugfix-002")]}]

    def run(repo):
        return leerie.check_overlap_judge_output({"collisions": [
            {"a_sid": "bugfix-001", "b_sid": "bugfix-002",
             "resolution": "unresolvable",
             "artifact_paths": [{"repo": repo, "path": "x.py"}]}]},
            plans, None, roots)

    assert not any("ARTIFACT" in i for i in run("svc-a"))
    assert {i.split(":")[0] for i in run("svc-b")} >= {
        "ARTIFACT_REPO_MISMATCH", "PHANTOM_ARTIFACT"}


@pytest.mark.parametrize("key,where", [
    ("provision", ("required",)),
    ("blt_discovery", ("required",)),
    ("ci_checks", ("required",)),
    ("set_auditor", ("required",)),
    ("surrogate_fixer", ("required",)),
    ("falsifier", ("required",)),
    ("delivery_enumerator", ("properties", "sets", "items", "properties",
                             "members", "items", "required")),
    ("delivery_enumerator", ("properties", "sets", "items", "properties",
                             "searches", "items", "required")),
    ("delivery_judge", ("$defs", "cite", "required")),
    ("delivery_ratchet", ("$defs", "cite", "required")),
    ("observability_judge", ("properties", "items", "items", "properties",
                             "parts", "items", "properties", "cites",
                             "items", "required")),
    ("pr_reviewer", ("properties", "findings", "items", "required")),
])
def test_every_formerly_deferred_worker_names_its_repo(leerie, key, where):
    # Stage 3 runs these at N>1: each requires `repo` where its paths are.
    node = leerie._workspace_schema(key, _ALIASES)
    for k in where:
        node = node[k]
    assert "repo" in node


def test_ratchet_evidence_files_name_their_repo(leerie):
    schema = leerie._workspace_schema("delivery_ratchet", _ALIASES)
    ev = schema["properties"]["verdicts"]["items"]["properties"][
        "evidence_files"]["items"]
    assert ev["required"] == ["repo", "path"]
    # The enum is spelled once, in `$defs`, for the grammar budget.
    assert ev["properties"]["repo"] == {"$ref": "#/$defs/repo"}
    assert schema["$defs"]["repo"]["enum"] == list(_ALIASES)


def test_formerly_deferred_worker_spawns_at_n_gt_1(leerie, two_repos,
                                                   monkeypatch):
    # `claude_p` no longer refuses a provision worker at N>1: it reaches
    # the spawn, which this test stops before anything runs.
    class Reached(Exception):
        pass

    def stop(*a, **k):
        raise Reached

    monkeypatch.setattr(leerie, "_workspace_schema", stop)
    with pytest.raises(Reached):
        asyncio.run(leerie.claude_p(
            "u", "s", schema_key="provision", cwd=".", allowed_tools="",
            max_turns=1, autonomous=False, caps={}, st=None, model="m",
            effort=None, sid="provision"))


def test_bound_worker_result_naming_another_repo_is_resent(leerie,
                                                           two_repos):
    # A per-repository worker's result is held to the bound repository:
    # another is a RESULT_REPO_MISMATCH the worker is asked again about.
    got = leerie._ingest_subtask_result(
        "provision", {"repo": "svc-b", "recipe": []}, "svc-a")
    assert any(m.startswith("RESULT_REPO_MISMATCH")
               for m in got["repo_mismatches"])
    assert "repo_mismatches" not in leerie._ingest_subtask_result(
        "provision", {"repo": "svc-a", "recipe": []}, "svc-a")
    reasons = leerie._falsifier_reask_reasons(
        leerie._ingest_subtask_result(
            "falsifier", {"repo": "svc-b", "verdict": "could_not_demonstrate",
                          "probe_path": "", "untested_scope": []}, "svc-a"),
        {}, [])
    assert "repo" in reasons


def test_resend_keeps_a_second_defect_at_a_restated_location(leerie):
    first = {"where": "a.py:1", "concrete_case": "empty input"}
    second = {"where": "a.py:1", "concrete_case": "missing guard"}
    restated = {"where": "a.py:1", "concrete_case": "empty list input"}
    out = leerie._carry_defects(
        {"solution_defects": [first, second]},
        {"solution_defects": [restated]})
    assert out["solution_defects"] == [restated, first, second]
