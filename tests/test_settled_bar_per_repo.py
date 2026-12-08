"""The settled bar decided first at several repositories (DESIGN §6 *Held-out
sets at N>1*, §8 *Done is a fixed bar per task*; IMPLEMENTATION Stage 3
*Held-out sets*): each repository's bar is its own, decided bound and kept in
its own record, and the run ends no work before any held-out set only when
every repository's bar holds.

Real `_settled_bar_holds_first`, `_settled_bar_own_start_once`,
`_acceptance_write_every_repo`, `phase_acceptance_write` and
`_settled_bar_settles_run` over a real `State` of two repositories; only the
bar's own measurement (`_settled_bar_check`, which runs the recorded cases in
the held-out sandbox) and the no-work finish's run.json writes are stubbed."""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture
def two_repos(monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)


def _state(leerie, tmp_path):
    """A real `State` of a run of two repositories, each with its own
    own-start HEAD and a scoped test runner, no held-out record yet."""
    repos = {}
    for alias in ("alpha", "beta"):
        root = tmp_path / "work" / alias
        (root / ".leerie").mkdir(parents=True)
        (root / ".leerie" / "config.toml").write_text(
            'test_scoped = "python3 -m pytest -q {test_files}"\n')
        repos[alias] = {"root": str(root),
                        "repo_state_before_planning": {
                            "head": f"{alias[0]}" * 40}}
    state_root = tmp_path / "state"
    (state_root / "runs" / "run-now").mkdir(parents=True)
    st = leerie.State(state_root, "run-now", repo_root=tmp_path / "work")
    st.data = {"task": "fix the report", "categories": ["bug-fixing"],
               "worker_count": 0, "repos": repos}
    st.save()
    return st


def _bars(leerie, monkeypatch, statuses: dict[str, str]) -> list[dict]:
    """Each repository's bar measurement answers its own status; record the
    repository bound and the own start it was measured at."""
    seen: list[dict] = []

    async def check(key, st, caps, sets, base, *, written=0):
        alias = leerie._repo_alias()
        seen.append({"repo": alias, "base": base, "written": written})
        return {"status": statuses[alias], "passed": 2}

    async def no_worker(**kw):
        raise AssertionError(f"no worker may be asked: {kw.get('schema_key')}")
    monkeypatch.setattr(leerie, "_settled_bar_check", check)
    monkeypatch.setattr(leerie, "claude_p", no_worker)
    return seen


def _first(leerie, st) -> bool:
    return asyncio.run(leerie._settled_bar_holds_first(
        st.data["task"], st, dict(leerie.DEFAULT_CAPS)))


def test_every_bar_holding_records_each_repository_and_ends_the_run(
        leerie, tmp_path, monkeypatch, two_repos):
    st = _state(leerie, tmp_path)
    seen = _bars(leerie, monkeypatch, {"alpha": "holds", "beta": "holds"})
    finished: list[dict] = []
    monkeypatch.setattr(leerie, "_finish_no_work_run",
                        lambda st_, reasons, **k: finished.append(reasons))

    assert _first(leerie, st) is True
    # Each bar measured once, bound to its own repository at its own start.
    assert seen == [{"repo": "alpha", "base": "a" * 40, "written": 5},
                    {"repo": "beta", "base": "b" * 40, "written": 5}]
    for alias in ("alpha", "beta"):
        rec = st.data["repos"][alias]["settled_bar_own_start"]
        assert rec["base"] == f"{alias[0]}" * 40
        assert rec["bar"] == {"status": "holds", "passed": 2}
    assert "settled_bar_own_start" not in st.data

    asyncio.run(leerie._acceptance_write_every_repo(
        st.data["task"], st, dict(leerie.DEFAULT_CAPS), {}, {}))
    # The decision is reused, not measured again, and no set is written.
    assert len(seen) == 2
    for alias in ("alpha", "beta"):
        rec = st.data["repos"][alias]
        assert rec["acceptance"]["skipped"] == "settled bar holds"
        assert rec["acceptance"]["settled_bar"]["status"] == "holds"
        assert "settled_bar_own_start" not in rec
    assert "acceptance" not in st.data

    assert leerie._settled_bar_settles_run(st) is True
    assert st.data["no_work_acceptance"] == {"verdict": "settled_bar_holds"}
    # The two repositories' recorded cases, summed.
    assert "4 recorded test case(s)" in finished[0]["<settled bar holds>"]


def test_a_bar_not_holding_in_one_repository_ends_nothing(
        leerie, tmp_path, monkeypatch, two_repos):
    """alpha holds, beta regressed: beta's bar is decided from beta's own
    record (alpha's does not stand in for it) and the run goes on."""
    st = _state(leerie, tmp_path)
    seen = _bars(leerie, monkeypatch, {"alpha": "holds",
                                       "beta": "regressed"})

    assert _first(leerie, st) is False
    assert [s_["repo"] for s_ in seen] == ["alpha", "beta"]
    assert (st.data["repos"]["alpha"]["settled_bar_own_start"]["bar"]
            ["status"]) == "holds"
    assert (st.data["repos"]["beta"]["settled_bar_own_start"]["bar"]
            ["status"]) == "regressed"
    assert "acceptance" not in st.data["repos"]["alpha"]
    assert "acceptance" not in st.data["repos"]["beta"]


def test_the_first_bar_not_holding_stops_the_check(
        leerie, tmp_path, monkeypatch, two_repos):
    st = _state(leerie, tmp_path)
    seen = _bars(leerie, monkeypatch, {"alpha": "unlanded",
                                       "beta": "holds"})

    assert _first(leerie, st) is False
    assert [s_["repo"] for s_ in seen] == ["alpha"]
    assert "settled_bar_own_start" not in st.data["repos"]["beta"]


def test_a_repository_already_recorded_is_not_decided_again(
        leerie, tmp_path, monkeypatch, two_repos):
    """A resume after alpha's record was written: only beta is decided, and
    every record written is no early end."""
    st = _state(leerie, tmp_path)
    st.data["repos"]["alpha"]["acceptance"] = {"skipped": "x"}
    seen = _bars(leerie, monkeypatch, {"alpha": "regressed",
                                       "beta": "holds"})

    assert _first(leerie, st) is True
    assert [s_["repo"] for s_ in seen] == ["beta"]

    st.data["repos"]["beta"]["acceptance"] = {"skipped": "x"}
    assert _first(leerie, st) is False
    assert len(seen) == 1
