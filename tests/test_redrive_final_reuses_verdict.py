"""A held-out verdict recorded for a commit is reused for that commit, never
measured again (DESIGN §8 *A finished verdict is reused only on the commit
it was measured on*; #674).

The delivery re-drive's end re-measured every held-out set on the commit
that ships whenever it ended elsewhere than it started or read detection of
an older commit — even when the acceptance gate had just measured that very
commit and the re-drive drove nothing (its budget spent). On a real run that
was four repeats of an 80-minute measurement, the last one ending with no
verdict on a commit that already held one. These drive the real
`_run_delivery_redrive`, with only the set evaluation, the workers, the
test-ID diff and the merge checks stubbed (`World`).
"""
from __future__ import annotations

from tests.conftest import run_git_out as _git
from tests.test_delivery_redrive import World


def _world(leerie, tmp_path, monkeypatch, *, n_sets: int = 2):
    w = World(leerie, tmp_path, n_sets=n_sets)
    w.install(monkeypatch)
    measured: list[tuple[str, str, list[int]]] = []
    fake = leerie._evaluate_acceptance_sets

    async def counting(st, caps, tree, sets, label, *, rev="HEAD",
                       confirm=True):
        measured.append((label, rev, [s_["index"] for s_ in sets]))
        return await fake(st, caps, tree, sets, label, rev=rev,
                          confirm=confirm)
    monkeypatch.setattr(leerie, "_evaluate_acceptance_sets", counting)
    # Its budget spent, the re-drive drives nothing; detection was of an
    # older commit, so its end reads the commit that ships again.
    w.st.data["redrive_rounds"] = {"s1": 2, "s2": 2}
    w.st.data["delivery_gate"]["final_sha"] = "0" * 40
    w.measured = measured
    return w


def _verdict(head: str, indices: list[int]) -> list[dict]:
    return [{"index": i, "passed": False, "unmeasured": False,
             "failing_files": ["src/a.test.ts"], "recorded": head}
            for i in indices]


def test_a_verdict_of_the_commit_that_ships_is_not_measured_again(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    head = _git(w.staging, "rev-parse", "HEAD")
    final = _verdict(head, [1, 2])
    w.st.data["acceptance"]["gate"] = {"final": final, "final_sha": head}
    w.st.save()
    w.run()
    assert w.st.data["delivery_redrive"]["done"]
    assert [m for m in w.measured if m[0] == "redrive-final"] == []
    g = w.st.data["acceptance"]["gate"]
    assert g["final"] == final and g["final_sha"] == head


def test_a_verdict_of_another_commit_is_measured_on_the_one_that_ships(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    head = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["acceptance"]["gate"] = {"final": _verdict("1" * 40, [1, 2]),
                                       "final_sha": "1" * 40}
    w.st.save()
    w.run()
    assert [m for m in w.measured if m[0] == "redrive-final"] == [
        ("redrive-final", head, [1, 2])]
    g = w.st.data["acceptance"]["gate"]
    assert g["final_sha"] == head
    assert [(r["index"], r.get("recorded")) for r in g["final"]] == [
        (1, None), (2, None)]


def test_a_verdict_of_the_commit_that_ships_measures_only_the_sets_it_lacks(
        leerie, tmp_path, monkeypatch):
    w = _world(leerie, tmp_path, monkeypatch)
    head = _git(w.staging, "rev-parse", "HEAD")
    w.st.data["acceptance"]["gate"] = {"final": _verdict(head, [1]),
                                       "final_sha": head, "final_lacks": [2]}
    w.st.save()
    w.run()
    assert [m for m in w.measured if m[0] == "redrive-final"] == [
        ("redrive-final", head, [2])]
    g = w.st.data["acceptance"]["gate"]
    assert "final_lacks" not in g and g["final_sha"] == head
    assert [(r["index"], r.get("recorded")) for r in g["final"]] == [
        (1, head), (2, None)]
