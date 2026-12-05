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


def test_every_path_property_is_scoped_exempt_or_deferred(leerie):
    for key, schema in leerie.SCHEMAS.items():
        paths = _path_properties(schema)
        if not paths:
            continue
        if key in leerie.REPO_DEFERRED_SCHEMAS:
            assert key not in leerie.REPO_SCOPED_FIELDS
            continue
        scoped = []
        for row, _ in leerie.REPO_SCOPED_FIELDS.get(key, ()):
            scoped.append(".".join(p for p in row
                                   if p not in ("properties", "items")))
        exempt = [f for k, f in leerie.REPO_EXEMPT_FIELDS if k == key]
        for path in paths:
            name = ".".join(path)
            holders = (name, ".".join(path[:-1]))
            is_exempt = any(name == f or name.startswith(f + ".")
                            for f in exempt)
            # A row covers its own node and the fields of its object.
            is_scoped = (any(h in scoped for h in holders)
                         or (path[-2:-1] == ("sweep",)
                             and ".".join(path[:-2]) in scoped)
                         or name in scoped
                         or any(s.startswith(name + ".") for s in scoped))
            assert is_exempt or is_scoped, f"{key}: {name} names no repo"


@pytest.mark.parametrize("key", [
    "classifier", "artifact_registry", "plan_overlap_judge",
    "defect_scope_auditor", "plan_item_checker", "intent_resolver",
    "implementer", "integrator", "integration_judge", "conformer"])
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


def test_deferred_schema_is_not_spawned(leerie, two_repos):
    with pytest.raises(ValueError, match="not run over several"):
        asyncio.run(leerie.claude_p(
            "u", "s", schema_key="provision", cwd=".", allowed_tools="",
            max_turns=1, autonomous=False, caps={}, st=None, model="m",
            effort=None, sid="provision"))


def test_resend_keeps_a_second_defect_at_a_restated_location(leerie):
    first = {"where": "a.py:1", "concrete_case": "empty input"}
    second = {"where": "a.py:1", "concrete_case": "missing guard"}
    restated = {"where": "a.py:1", "concrete_case": "empty list input"}
    out = leerie._carry_defects(
        {"solution_defects": [first, second]},
        {"solution_defects": [restated]})
    assert out["solution_defects"] == [restated, first, second]
