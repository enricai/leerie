"""At several repositories each delivery re-drive pass drives its own
repository's subtasks, and is handed the items final conformance hands that
repository: one a subtask of it claims, or one no subtask claims
(IMPLEMENTATION §0.5 *Stage 3*, *The post-wave steps at N>1*).

The defect: each bound pass built its subtask files, item claims and
site claimers from the whole plan, so repository A's pass routed and drove
repository B's subtasks — in A's staging — for an item only B claims.

Drives the real `_run_delivery_redrive` per repository up to the point it
builds its item notes (the real `_redrive_item_notes`, recorded), with the
measurements before it stubbed: what each pass is handed is what it routes.
"""
from __future__ import annotations

import asyncio
import json
import types

import pytest


class _Stop(Exception):
    pass


@pytest.fixture
def world(leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    run = tmp_path / "run"
    for alias in ("alpha", "beta"):
        leerie._staging_path(run, alias).mkdir(parents=True)
    claims = lambda *i: {"items": [{"item_index": n, "kind": "deliverable"}
                                   for n in i]}
    (run / "plan.json").write_text(json.dumps({"subtasks": {
        "a1": {"repo": "alpha", "title": "a1", "claims": claims(1)},
        "b1": {"repo": "beta", "title": "b1", "claims": claims(0, 1)},
        "b2": {"repo": "beta", "title": "b2", "claims": {}}}}))
    unmet = [{"item_index": i, "item": f"item {i}", "by": ["judge"],
              "evidence": f"evidence {i}"} for i in range(3)]
    st = types.SimpleNamespace(
        run_dir=run, save=lambda: None,
        data={"delivery_gate": {"unmet_final": unmet, "items": [],
                                "final_sha": ""},
              "subtask_status": {}, "accepted_blocked": {}})
    files_seen: list = []
    notes_seen: list = []

    async def false(*a, **k):
        return False

    async def head(*a, **k):
        return "h" * 40

    async def epoch(*a, **k):
        return {"alpha": "h" * 40, "beta": "h" * 40}

    async def none(*a, **k):
        return []

    def basis(st_):
        return {"all_sets": [], "sets": [], "by_index": {},
                "shown_idx": set(), "shown": [], "held": [],
                "normalized": [f"item {i}" for i in range(3)]}

    def subfiles(staging, sid, spec):
        files_seen.append((leerie._repo_alias(), sid, staging))
        return []

    real = leerie._redrive_item_notes

    def notes(*a, **kw):
        got = real(*a, **kw)
        notes_seen.append((leerie._repo_alias(), got[0]))
        raise _Stop

    for name, fn in (("_resolve_in_flight_redrive", false),
                     ("_branch_head_sha", head),
                     ("_workspace_epoch", epoch),
                     ("_redrive_basis", basis),
                     ("_redrive_subtask_files", subfiles),
                     ("_redrive_base_form_notes", none),
                     ("_redecide_every_repository", none),
                     ("_redrive_item_notes", notes)):
        monkeypatch.setattr(leerie, name, fn)
    return types.SimpleNamespace(run=run, st=st, files=files_seen,
                                 notes=notes_seen)


def _pass(leerie, w, alias):
    with leerie._bound_repo(alias):
        with pytest.raises(_Stop):
            asyncio.run(leerie._run_delivery_redrive(
                w.run, w.st, dict(leerie.DEFAULT_CAPS), {}, {}))


def test_each_pass_drives_only_its_own_repositorys_subtasks(leerie, world):
    _pass(leerie, world, "alpha")
    _pass(leerie, world, "beta")
    assert [(a, s) for a, s, _t in world.files] == [
        ("alpha", "a1"), ("beta", "b1"), ("beta", "b2")]
    for alias, _sid, staging in world.files:
        assert staging == leerie._staging_path(world.run, alias).resolve()


def test_an_item_only_another_repository_claims_is_not_handed(
        leerie, world):
    _pass(leerie, world, "alpha")
    _pass(leerie, world, "beta")
    got = {alias: {n["item_index"]: n["claimed_by"] for n in ns}
           for alias, ns in world.notes}
    # Item 0 is claimed only by beta's b1: alpha's pass is not handed it.
    # Item 1 is claimed in both: each pass hands it to its own claimer.
    # Item 2 no subtask claims: every repository's pass is handed it.
    assert got == {"alpha": {1: ["a1"], 2: []},
                   "beta": {0: ["b1"], 1: ["b1"], 2: []}}


def test_unmet_items_of_repo_and_the_redrive_share_one_rule(leerie, world):
    unmet = world.st.data["delivery_gate"]["unmet_final"]
    for alias in ("alpha", "beta"):
        assert leerie._unmet_items_of_repo(world.run, unmet, alias) == (
            leerie._unmet_items_of_specs(json.loads(
                (world.run / "plan.json").read_text())["subtasks"],
                unmet, alias))
