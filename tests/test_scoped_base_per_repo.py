"""The measured base side (`base_files`) is kept per repository at several
(`_repo_record`), beside the baseline whose sha keys it (IMPLEMENTATION §0.5
*Stage 3*, **Per-repository provision**: one baseline per alias).

The defect: `scoped_base` (since #1168 `base_files`) was one flat
`st.data["scoped_base"]` keyed by the
bound repository's base sha, so measuring repository B's base replaced A's
record, and A's next read found a foreign sha and measured its base again —
each repository evicting the other on every alternation.
"""
from __future__ import annotations

import asyncio
import types


SHA_A, SHA_B = "a" * 40, "b" * 40


def _state(repos=None, **flat):
    return types.SimpleNamespace(data={**({"repos": repos} if repos else {}),
                                       **flat},
                                 run_dir=None, save=lambda: None)


def _measure(leerie, st):
    asyncio.run(leerie._measure_base_files(
        st, dict(leerie.DEFAULT_CAPS), [], log_path=None, label="t"))


def test_two_repositories_keep_both_bases(leerie, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "alpha,beta")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    st = _state({a: {"conformance": {"_baseline": {"sha": s}}}
                 for a, s in (("alpha", SHA_A), ("beta", SHA_B))})
    with leerie._bound_repo("alpha"):
        _measure(leerie, st)
        leerie._base_files_record(st)["files"]["t/a.py"] = {
            "measured": True, "failing_ids": ["t/a.py::x"]}
    with leerie._bound_repo("beta"):
        _measure(leerie, st)
        assert leerie._base_files_record(st)["sha"] == SHA_B
        assert leerie._base_files_record(st)["files"] == {}
    with leerie._bound_repo("alpha"):
        rec = leerie._base_files_record(st)
        assert rec is not None and rec["sha"] == SHA_A
        assert rec["files"] == {"t/a.py": {"measured": True,
                                           "failing_ids": ["t/a.py::x"]}}
    assert st.data["repos"]["alpha"]["base_files"]["sha"] == SHA_A
    assert st.data["repos"]["beta"]["base_files"]["sha"] == SHA_B
    assert "base_files" not in st.data


def test_one_repository_keeps_the_flat_record(leerie, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "app")
    st = _state(conformance={"_baseline": {"sha": SHA_A}})
    _measure(leerie, st)
    assert st.data["base_files"] == {"sha": SHA_A, "files": {},
                                      "failing_ids": [],
                                      "failing_id_files": {}}
    assert leerie._base_files_record(st) is st.data["base_files"]
