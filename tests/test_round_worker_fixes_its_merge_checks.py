"""A round's worker sees the merge checks its commit broke, and fixes them in
the round (DESIGN §8 *A round's worker sees the merge checks its commit
broke*; issue #745).

Before, the merge checks were measured only by the ratchet, after the
round's worker had ended: a round whose commit turned the lint red was
rolled back whole, its session, its test measurement and its slot under the
round ceiling lost, and the diagnostic reached no worker that could act on
it. Here the real re-drive and the real acceptance gate run over a real git
repo with real merge-check scripts and real B* reruns; only `claude_p` (the
workers — each writes the transcript `claude_p` would, so its session can be
resumed), the broker cgroup and the host-pressure gate are stubbed.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from tests.conftest import register_worker_transcript
from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import (FIXED, _caps, _make_sets, _repo,
                                        _st, _staging)
from tests.test_kept_rounds_keep_merge_checks_green import (
    BREAKS, BUILD, GREEN, ITEMS, RED, _quiet_ci, _redrive_world)


def _resumable(leerie, monkeypatch, run_dir: Path) -> list[dict]:
    """Wrap the stubbed `claude_p` so each worker leaves the transcript a
    real one does (a `session_id` event, registered), and record each call's
    sid, resumed session and prompt."""
    inner = leerie.claude_p
    seen: list[dict] = []

    async def wrapped(**kw):
        seen.append({"sid": kw["sid"], "resume": kw.get("resume_session"),
                     "prompt": kw["user_prompt"]})
        out = await inner(**kw)
        path = leerie._worker_log_path(run_dir, kw["sid"], kw["schema_key"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"type": "result",
                                    "session_id": f"S-{kw['sid']}"}) + "\n")
        register_worker_transcript(path)
        return out
    monkeypatch.setattr(leerie, "claude_p", wrapped)
    return seen


def _count_round_checks(leerie, monkeypatch) -> list[tuple[str, str, str]]:
    """Pass-through of `_ci_round_regressions`, recording (label, pre,
    post) per real measurement."""
    real = leerie._ci_round_regressions
    calls: list[tuple[str, str, str]] = []

    async def counted(st, caps, staging, pre, post, *, label):
        calls.append((label, pre, post))
        return await real(st, caps, staging, pre, post, label=label)
    monkeypatch.setattr(leerie, "_ci_round_regressions", counted)
    return calls


# --- the re-drive -------------------------------------------------------------

def test_a_redrive_worker_fixes_the_check_its_commit_broke_in_the_round(
        leerie, tmp_path, monkeypatch):
    w = _redrive_world(leerie, tmp_path, monkeypatch, [
        lambda w: w.write(RED, "fix: link-local mapped hosts"),
        lambda w: w.write(GREEN, "fix: narrow the mapped group")])
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    checks = _count_round_checks(leerie, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    rec = w.st.data["delivery_redrive"]
    g = rec["rounds"][0]["groups"][0]
    # The same worker was re-asked, its session resumed, with the check, its
    # command and the compiler's first error line.
    assert [c["sid"] for c in seen] == ["delivery-redrive-r1-g0",
                                        "delivery-redrive-r1-g0-checks1"]
    assert seen[1]["resume"] == "S-delivery-redrive-r1-g0"
    note = seen[1]["prompt"]
    assert "`typecheck` (red)" in note and "error TS2345" in note
    assert "checks.py typecheck src/a.ts" in note
    assert "Never make a check pass by disabling" in note
    (asked,) = g["merge_check_reasks"]
    assert sorted(asked["broke"]) == sorted(
        ["typecheck", "prepush-typecheck", "build", "smoke-load-dist"])
    # The round is kept, with both commits, and no round is lost.
    assert not g.get("rolled_back") and "rollback_reason" not in g
    assert len(rec["rounds"]) == 1
    final = _git(w.staging, "rev-parse", "HEAD")
    assert _git(w.staging, "log", "--format=%s", f"{start}..{final}") == (
        "fix: narrow the mapped group\nfix: link-local mapped hosts")
    assert g["ratchet"]["merge_checks"]["broke"] == []
    assert g["ratchet"]["merge_checks"]["post_sha"] == final
    # Measured twice — the worker's commit, then its fix — and the ratchet
    # read the second as its own rather than measuring it a third time.
    assert [(lbl, pre) for lbl, pre, _post in checks] == [
        ("redrive-r1g0", start), ("redrive-r1g0-checks1", start)]
    assert checks[-1][2] == final


def test_a_check_already_red_at_the_rounds_start_re_asks_nobody(
        leerie, tmp_path, monkeypatch):
    w = _redrive_world(leerie, tmp_path, monkeypatch, [])
    w.write(RED, "an earlier commit")
    pre = _git(w.staging, "rev-parse", "HEAD")
    (w.staging / "src" / "b.ts").write_text("export const b = 3;\n")
    _git(w.staging, "commit", "-qam", "round")
    asks: list[str] = []

    async def reask(note, kind="clean"):
        asks.append(note)
    mc, asked = asyncio.run(leerie._merge_check_gate(
        w.st, w.caps, w.staging, pre, label="redrive-r1g0", reask=reask))
    assert (asks, asked, mc["broke"]) == ([], [], [])
    assert sorted(mc["pre_existing"]) == sorted(
        ["typecheck", "prepush-typecheck", "build", "smoke-load-dist"])


@pytest.mark.covers("cap:merge_check_reasks")
def test_a_worker_that_never_fixes_it_is_re_asked_to_the_cap_then_rolled_back(
        leerie, tmp_path, monkeypatch):
    w = _redrive_world(leerie, tmp_path, monkeypatch, [
        lambda w: w.write(RED, "fix: link-local mapped hosts")])
    w.caps["merge_check_reasks"] = 2
    w.caps["subtask_redrive_rounds"] = 1
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    checks = _count_round_checks(leerie, monkeypatch)
    start = _git(w.staging, "rev-parse", "HEAD")
    w.run()
    g = w.st.data["delivery_redrive"]["rounds"][0]["groups"][0]
    assert [c["sid"] for c in seen] == [
        "delivery-redrive-r1-g0", "delivery-redrive-r1-g0-checks1",
        "delivery-redrive-r1-g0-checks2"]
    # Each re-ask resumes the newest session.
    assert [c["resume"] for c in seen[1:3]] == [
        "S-delivery-redrive-r1-g0", "S-delivery-redrive-r1-g0-checks1"]
    assert len(g["merge_check_reasks"]) == 2
    # Nothing moved, so nothing was measured again; the ratchet still
    # decides, on that one measurement, and rolls the round back named.
    assert checks == [("redrive-r1g0", start, checks[0][2])]
    assert g["rolled_back"] is True
    assert "turned the repository's merge check(s) red" in g["rollback_reason"]
    assert _git(w.staging, "rev-parse", "HEAD") == start


def test_a_run_test_follow_up_fixes_the_check_its_commit_broke(
        leerie, tmp_path, monkeypatch):
    """The group's same-round follow-up is a worker session whose commit the
    ratchet gates too: its merge checks go back to it before the verdict."""
    w = _redrive_world(leerie, tmp_path, monkeypatch, [
        lambda w: w.write(RED, "fix: run-written case"),
        lambda w: w.write(GREEN, "fix: narrow the mapped group")])
    seen = _resumable(leerie, monkeypatch, w.st.run_dir)
    pre = _git(w.staging, "rev-parse", "HEAD")
    ge: dict = {}
    licensed = [("src/a.test.ts :: keeps the mapped host",
                 {"file": "src/a.test.ts", "item_index": 0,
                  "quotes": {"independent": "expect(x).toBe(true)"}})]
    head = asyncio.run(leerie._redrive_run_test_change(
        w.dir, w.st, w.caps, {"implementer": "sonnet"}, w.staging, ["s1"],
        licensed, ITEMS, ge, effort="low",
        label="delivery-redrive-r1-g0", pre_sha=pre, post_sha=pre))
    rtc = ge["run_test_change"]
    assert [c["sid"] for c in seen] == [
        "delivery-redrive-r1-g0-run-test",
        "delivery-redrive-r1-g0-run-test-checks1"]
    assert seen[1]["resume"] == "S-delivery-redrive-r1-g0-run-test"
    assert "error TS2345" in seen[1]["prompt"]
    assert sorted(rtc["merge_check_reasks"][0]["broke"]) == sorted(
        ["typecheck", "prepush-typecheck", "build", "smoke-load-dist"])
    assert "void" not in rtc
    final = _git(w.staging, "rev-parse", "HEAD")
    assert head == final == rtc["post_sha"]
    assert rtc["merge_checks"]["broke"] == []
    assert (rtc["merge_checks"]["pre_sha"], rtc["merge_checks"]["post_sha"]) \
        == (pre, final)
    assert (w.staging / "src" / "a.ts").read_text() == GREEN


# --- the acceptance gate --------------------------------------------------------

def test_an_acceptance_round_fixes_the_build_its_commit_broke_in_the_round(
        leerie, tmp_path, monkeypatch):
    repo, head = _repo(tmp_path)
    st = _st(leerie, tmp_path, repo, head, working_branch="main")
    staging = _staging(st, repo)
    start = _git(staging, "rev-parse", "HEAD")
    st.data["acceptance"] = {"sets": _make_sets(leerie, st, 1)}
    script = tmp_path / "build.py"
    script.write_text(BUILD)
    st.data["ci_parity"] = {"baseline_done": True, "base_sha": head,
                            "checks": [{
                                "id": "build", "kind": "build", "cwd": ".",
                                "env": [], "prerequisites": [],
                                "requires": [], "strict_argv": [],
                                "argv": [sys.executable, str(script)],
                                "selected": True, "gate": "plain",
                                "base": {"rc": 0}}]}
    st.save()
    caps = _caps(leerie, 1)
    caps["acceptance_repair_rounds"] = 1
    _quiet_ci(leerie, monkeypatch, caps)

    async def unchanged(st, caps, models, efforts, staging, final, sha,
                        **_kw):
        return final
    monkeypatch.setattr(leerie, "_acceptance_audit_and_rewrite", unchanged)
    fixers = [lambda wt: ((wt / "calc.py").write_text(BREAKS),
                          _git(wt, "commit", "-qam", "conformer: fix, break")),
              lambda wt: ((wt / "calc.py").write_text(FIXED),
                          _git(wt, "commit", "-qam", "conformer: build")),
              ]

    async def workers(**kw):
        assert kw["schema_key"] == "conformer"
        fixers.pop(0)(Path(kw["cwd"]))
        return {}
    monkeypatch.setattr(leerie, "claude_p", workers)
    seen = _resumable(leerie, monkeypatch, st.run_dir)
    checks = _count_round_checks(leerie, monkeypatch)
    asyncio.run(leerie._run_acceptance_gate(
        st.run_dir, st, caps, {"conformer": "sonnet"}, {"conformer": "low"}))
    gate = st.data["acceptance"]["gate"]
    (r1,) = gate["rounds"]
    assert [c["sid"] for c in seen] == ["acceptance-repair-r1",
                                        "acceptance-repair-r1-checks1"]
    assert seen[1]["resume"] == "S-acceptance-repair-r1"
    assert "`build` (red)" in seen[1]["prompt"]
    assert str(script) in seen[1]["prompt"]
    assert [a["broke"] for a in r1["merge_check_reasks"]] == [["build"]]
    # Kept: the one round fixed the case and left the build green.
    assert r1["fixed_cases"] and not r1.get("rollback_reason")
    assert all(r["passed"] for r in gate["final"])
    assert _git(staging, "log", "--format=%s", f"{start}..HEAD") == (
        "conformer: build\nconformer: fix, break")
    assert "BREAKS_BUILD" not in (staging / "calc.py").read_text()
    final = _git(staging, "rev-parse", "HEAD")
    assert r1["ratchet"]["merge_checks"]["broke"] == []
    assert r1["ratchet"]["merge_checks"]["post_sha"] == final
    # The ratchet read the gate's measurement of the final commit.
    assert [(lbl, pre, post) for lbl, pre, post in checks][-1] == (
        "acceptance-r1-checks1", start, final)
    assert len(checks) == 2


# --- pure -------------------------------------------------------------------------

def test_the_note_names_each_check_its_command_and_first_lines(leerie):
    note = leerie._merge_check_reask_note({
        "pre_sha": "0123456789abcdef", "broke": [
            {"id": "lint", "why": "red", "argv": ["tool", "check", "src dir"],
             "cwd": "pkg", "lines": ["src/x.ext:3:1 rule broken"]},
            {"id": "strict", "why": "new_diagnostics", "argv": None,
             "cwd": ".", "lines": ["src/y.ext: unused name"]}]})
    assert "(0123456789ab)" in note
    assert ("  - `lint` (red): run `tool check 'src dir'` in `pkg`\n"
            "      src/x.ext:3:1 rule broken\n"
            "  - `strict` (new_diagnostics)\n"
            "      src/y.ext: unused name\n") in note


def test_the_ratchet_reads_only_a_measurement_of_its_own_commits(leerie):
    mc = {"pre_sha": "a", "post_sha": "b", "broke": []}
    assert leerie._merge_checks_of(mc, "a", "b") is mc
    assert leerie._merge_checks_of(mc, "a", "c") is None
    assert leerie._merge_checks_of(mc, "x", "b") is None
    assert leerie._merge_checks_of({"error": "boom"}, "a", "b") is None
    assert leerie._merge_checks_of({}, "a", "b") is None
