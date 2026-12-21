"""DESIGN §9 *Self-reported risk is routed, not read* — the risk-routing
helpers:

- `_typed_risks` / `_collect_subtask_risks` — the pure routing from worker
  structured output to `risk_register` entries, including the positional
  `risk_dispositions` answers and the verifiable-act co-occurrence checks.
- `_format_self_reported_risks` — the conformer-facing challenge block
  (whose item order IS the disposition-index contract).
- `_format_pr_end_state_section` — the PR-body renderer that replaced the
  generic risk dump: register entries reach the PR only by their typed
  `gap` (DESIGN §6 *The PR's end-state section is rendered by code, from
  typed state*; the rest of that renderer is pinned in
  tests/test_pr_end_state.py).

The incident these pin: an implementer disclosed, in typed fields, that its
new path was unexercised and keyed on an external API's message wording —
`check_production_evidence` passed it silently (exercised:false WITH a
reason is a clean pass by design) and nothing downstream consumed the
disclosure. These tests assert the VALUE flows (the reason text, the detail
text), not key presence — a key can ship with its content discarded
(CLAUDE.md: structure must be paired with substance).
"""
from __future__ import annotations

import pytest


def _impl(reason="needs a live billing API", risks=None):
    """An implementer result in the exact shape that passes
    check_production_evidence silently today: exercised:false WITH a
    non-empty unexercisable_reason."""
    res = {
        "subtask_id": "feat-x",
        "status": "complete",
        "production_evidence": {"exercised": False,
                                "unexercisable_reason": reason},
    }
    if risks is not None:
        res["self_reported_risks"] = risks
    return res


_CONTRACT_RISK = {"kind": "external_contract_assumption",
                  "detail": "matches the provider's error-message wording",
                  "where": "app/services/x.rb"}


# --- the incident pin ------------------------------------------------------

def test_silently_passing_evidence_still_lands_in_the_register(leerie):
    """The exact shape that passes check_production_evidence with zero
    issues must STILL produce a risk entry — the whole point of the
    change. Assert the reason text as the value, not the key."""
    res = _impl(reason="requires a live provider API and DB")
    assert leerie.check_production_evidence(res) == []  # silent pass today
    out = leerie._collect_subtask_risks(res, None)
    assert len(out) == 1
    assert out[0]["kind"] == "unexercised_behavior"
    assert out[0]["detail"] == "requires a live provider API and DB"
    assert out[0]["source"] == "implementer"
    assert out[0]["addressed"] is False


def test_typed_risks_union_with_tier_two(leerie):
    out = leerie._collect_subtask_risks(_impl(risks=[_CONTRACT_RISK]), None)
    assert [e["kind"] for e in out] == ["unexercised_behavior",
                                       "external_contract_assumption"]
    assert out[1]["detail"] == "matches the provider's error-message wording"
    assert out[1]["where"] == "app/services/x.rb"


def test_malformed_tier_two_entries_are_dropped_not_guessed(leerie):
    res = _impl(risks=[
        {"kind": "not_a_kind", "detail": "x"},     # unknown kind
        {"kind": "untested_change", "detail": ""},  # empty detail
        "just a string",                            # not a dict
        {"kind": "untested_change", "detail": "no tests exercise the branch"},
    ])
    out = leerie._collect_subtask_risks(res, None)
    details = [e["detail"] for e in out if e["kind"] == "untested_change"]
    assert details == ["no tests exercise the branch"]


# --- dispositions: the fail-safe union -------------------------------------

def test_conformer_silence_does_not_clear_a_risk(leerie):
    """A conformer that ran, reported cleanly, and said nothing about the
    risks leaves every entry unaddressed — inputs disagree on purpose: the
    conformer result is present and empty-handed, which must be
    indistinguishable from no answer."""
    conf = {"subtask_id": "feat-x", "solution_defects": [],
            "file_updates": [], "risk_dispositions": []}
    out = leerie._collect_subtask_risks(_impl(risks=[_CONTRACT_RISK]), conf)
    assert all(e["addressed"] is False for e in out)
    assert all("disposition" not in e for e in out)


def test_accepted_is_recorded_but_never_clears(leerie):
    conf = {"solution_defects": [], "file_updates": [],
            "risk_dispositions": ["accepted", "accepted"]}
    out = leerie._collect_subtask_risks(_impl(risks=[_CONTRACT_RISK]), conf)
    assert [e.get("disposition") for e in out] == ["accepted", "accepted"]
    assert all(e["addressed"] is False for e in out)


def test_confirmed_defect_never_reads_as_addressed(leerie):
    """'confirmed_defect' records escalation into the gating channel and
    NEVER sets addressed — even with an actionable entry filed. A
    confirmed entry surviving to a finalized PR is structurally a
    gate-didn't-deliver case (skip-flag or accept-blocked), so an
    "addressed" annotation there would be anti-correlated with reality
    (a pre-merge review finding). The anchoring measurement behind the disposition
    channel itself: disclosure without a typed answer channel suppressed
    detection 0/3 vs 2/3 (DESIGN §9 *Self-reported risk is routed, not
    read*)."""
    bare = {"solution_defects": [], "file_updates": [],
            "risk_dispositions": ["confirmed_defect"]}
    out = leerie._collect_subtask_risks(_impl(), bare)
    assert out[0]["disposition"] == "confirmed_defect"
    assert out[0]["addressed"] is False

    with_act = {"solution_defects": [
        {"kind": "external_contract_assumption", "concrete_case": "c",
         "where": "w", "why_ships_a_defect": "y"}],
        "file_updates": [], "risk_dispositions": ["confirmed_defect"]}
    out = leerie._collect_subtask_risks(_impl(), with_act)
    assert out[0]["disposition"] == "confirmed_defect"
    assert out[0]["addressed"] is False


def test_mitigated_requires_a_recorded_repair(leerie):
    bare = {"solution_defects": [], "file_updates": [],
            "risk_dispositions": ["mitigated"]}
    assert leerie._collect_subtask_risks(_impl(), bare)[0]["addressed"] is False

    with_act = {"solution_defects": [],
                "file_updates": [{"kind": "tests", "path": "t.rb",
                                  "reason": "covers the new branch"}],
                "risk_dispositions": ["mitigated"]}
    assert leerie._collect_subtask_risks(_impl(), with_act)[0]["addressed"] is True


def test_unrecognised_disposition_degrades_to_unanswered(leerie):
    """The wire schema deliberately carries no enum (grammar budget); the
    value set is enforced here, and a typo must fail SAFE."""
    conf = {"solution_defects": [], "file_updates": [],
            "risk_dispositions": ["confirmed"]}  # not a recognised value
    out = leerie._collect_subtask_risks(_impl(), conf)
    assert "disposition" not in out[0]
    assert out[0]["addressed"] is False


def test_short_disposition_array_leaves_the_tail_unanswered(leerie):
    conf = {"solution_defects": [], "file_updates": [],
            "risk_dispositions": ["accepted"]}  # answers risk 0 only
    out = leerie._collect_subtask_risks(_impl(risks=[_CONTRACT_RISK]), conf)
    assert out[0].get("disposition") == "accepted"
    assert "disposition" not in out[1]


def test_positional_mapping_matches_challenge_block_order(leerie):
    """Entry i of risk_dispositions must answer the i-th item of the
    challenge block — inputs disagree (different kinds, different
    dispositions) so a swapped mapping cannot pass."""
    res = _impl(risks=[_CONTRACT_RISK])  # risk 0 = unexercised, 1 = contract
    block = leerie._format_self_reported_risks(leerie._open_risks(None, res))
    assert block.index("unexercised_behavior") < \
        block.index("external_contract_assumption")
    conf = {"solution_defects": [], "file_updates": [
        {"kind": "tests", "path": "t.rb", "reason": "r"}],
        "risk_dispositions": ["mitigated", "accepted"]}
    out = leerie._collect_subtask_risks(res, conf)
    assert out[0]["kind"] == "unexercised_behavior"
    assert out[0]["disposition"] == "mitigated" and out[0]["addressed"]
    assert out[1]["kind"] == "external_contract_assumption"
    assert out[1]["disposition"] == "accepted" and not out[1]["addressed"]


def test_conformer_own_unexercised_evidence_joins_unchallenged(leerie):
    """The conformer's own exercised:false rides the register too, but is
    never challenged and so never addressed. It is external because it
    names the resource."""
    conf = {"production_evidence": {
        "exercised": False, "unexercisable_reason": "needs live API",
        "unexercisable_resource": "the provider's live API"},
            "solution_defects": [], "file_updates": [],
            "risk_dispositions": []}
    out = leerie._collect_subtask_risks(None, conf)
    assert out == [{"kind": "unexercised_behavior",
                    "detail": "needs live API", "source": "conformer",
                    "gap": "unverified_external", "where_paths": [],
                    "resource": "the provider's live API",
                    "evidence": True, "addressed": False}]


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-prose-caveat-to-reach")
def test_no_risks_means_empty_register_entry(leerie):
    res = {"subtask_id": "s", "status": "complete",
           "production_evidence": {"exercised": True, "how": "ran it",
                                   "observed": "worked"}}
    assert leerie._collect_subtask_risks(res, None) == []
    assert leerie._format_self_reported_risks(leerie._open_risks(None, res)) is None


# --- the challenge block ---------------------------------------------------

def test_challenge_block_carries_each_detail_verbatim(leerie):
    res = _impl(reason="requires a live provider API",
                risks=[_CONTRACT_RISK])
    block = leerie._format_self_reported_risks(leerie._open_risks(None, res))
    assert "requires a live provider API" in block
    assert "matches the provider's error-message wording" in block
    assert "risk_dispositions" in block  # names the answer channel
    for value in ("confirmed_defect", "mitigated", "accepted"):
        assert value in block  # schema has no enum; the block documents them


# --- the PR section --------------------------------------------------------

def _ext(detail, addressed=False, **kw):
    # External names its resource (DESIGN §9); a test passes `resource=None`
    # for an entry an older leerie stored without one.
    kw.setdefault("resource", "the provider's sandbox")
    return {"kind": "external_contract_assumption", "detail": detail,
            "source": "implementer", "gap": "unverified_external",
            "where_paths": [], "addressed": addressed, **kw}


def test_pr_section_routes_register_entries_by_gap(leerie):
    """Only typed external entries reach "Needs human verification", grouped
    by resource; a simulated interleaving with no resource is listed under
    "Not verified by this run"; an addressed
    entry, a `test_missing` gap and a `none` entry stay in state only. The
    retired dump rendered all four verbatim."""
    state = {"risk_register": {"feat-x": [
        _ext("matches the provider's error-message wording",
             resource="the provider's live API",
             where_paths=["app/services/x.rb"]),
        _ext("already mitigated", addressed=True),
        {"kind": "untested_change", "detail": "no test for the parser",
         "source": "implementer", "gap": "test_missing",
         "where_paths": ["app/parser.rb"], "addressed": False},
        {"kind": "untested_change", "detail": "informational note",
         "source": "implementer", "gap": "none", "where_paths": [],
         "addressed": False},
        {"kind": "unexercised_behavior", "detail": "two writers race",
         "source": "implementer", "gap": "test_weak", "where_paths": [],
         "simulated_interleaving": True, "addressed": False},
    ]}}
    sec = leerie._format_pr_end_state_section(state)
    assert "Residual risks" not in sec
    assert "## Needs human verification" in sec
    assert ("**the provider's live API**\n- [ ] **feat-x**: matches the "
            "provider's error-message wording (`app/services/x.rb`)") in sec
    # Names no resource: a limit on what the run measured, not a human
    # check (DESIGN §6 *Only a typed external resource reaches "Needs
    # human verification"*).
    nhv = sec.split("## Needs human verification", 1)[1].split("\n## ")[0]
    assert "two writers race" not in nhv
    assert ("## Not verified by this run" in sec
            and "**Concurrency the tests only simulate**\n- [ ] **feat-x**: "
            "two writers race — tests simulate the interleaving") in sec
    for gone in ("already mitigated", "no test for the parser",
                 "informational note"):
        assert gone not in sec


def test_pr_section_empty_register_renders_nothing(leerie):
    assert leerie._format_pr_end_state_section({}) == ""
    assert leerie._format_pr_end_state_section({"risk_register": {}}) == ""
    assert leerie._format_pr_end_state_section(
        {"risk_register": {"s": []}}) == ""


def test_pr_section_skips_still_blocked_subtasks(leerie):
    """A sid still `blocked` (or settled `unconverged`) at finalize was
    excluded from integration — its risks describe code the PR does not
    contain. An accept-blocked'ed sid is likewise skipped, via the
    `accepted_blocked` registry (see
    test_pr_section_skips_accept_blocked_sids)."""
    entry = [_ext("orphan risk")]
    state = {"risk_register": {"s1": entry, "s2": entry, "s3": entry},
             "subtask_status": {"s1": "blocked", "s2": "complete",
                                "s3": "unconverged"}}
    sec = leerie._format_pr_end_state_section(state)
    # s3 is named under `## Unconverged`, which comes first; its risks are
    # not in what follows.
    start = sec.index("## Unconverged")
    end = sec.index("\n## ", start)
    head, rest = sec[start:end], sec[end:]
    assert "**s3**" in head
    assert "**s2**" in rest
    assert "**s1**" not in sec and "**s3**" not in rest
    only_blocked = {"risk_register": {"s1": entry},
                    "subtask_status": {"s1": "blocked"}}
    assert leerie._format_pr_end_state_section(only_blocked) == ""


# --- schema substance ------------------------------------------------------

def test_implementer_schema_rejects_an_unknown_risk_kind(leerie):
    """The enum is real, not decorative: a payload carrying an unknown kind
    must fail validation (the planner-invented-vocabulary case)."""
    jsonschema = pytest.importorskip("jsonschema")
    good = {"subtask_id": "s", "status": "complete",
            "self_reported_risks": [
                {"kind": "untested_change", "detail": "d",
                 "gap": "test_missing", "where_paths": ["a.py"],
                 "settle_by": "test"}]}
    jsonschema.validate(good, leerie.SCHEMAS["implementer"])
    for bad_item in ({"kind": "spooky_vibes", "detail": "d", "gap": "none",
                      "where_paths": []},
                     {"kind": "untested_change", "detail": "d",
                      "gap": "vibes", "where_paths": []},
                     {"kind": "untested_change", "detail": "d",
                      "gap": "none", "where_paths": [],
                      "settle_by": "prayer"},
                     # the routed fields are required
                     {"kind": "untested_change", "detail": "d"}):
        bad = {"subtask_id": "s", "status": "complete",
               "self_reported_risks": [bad_item]}
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, leerie.SCHEMAS["implementer"])


def test_risk_item_lives_in_defs_behind_a_ref(leerie):
    sch = leerie.SCHEMAS["implementer"]
    assert sch["properties"]["self_reported_risks"]["items"] == {
        "$ref": "#/$defs/risk"}
    item = sch["$defs"]["risk"]
    assert item["properties"]["gap"]["enum"] == [
        "test_missing", "test_weak", "unverified_external", "none"]
    assert item["properties"]["settle_by"]["enum"] == [
        "test", "typecheck", "install", "build"]
    assert "process_note" in item["properties"]["kind"]["enum"]


def test_process_note_never_enters_the_register(leerie):
    """A note about the worker's own process is informational: dropped at
    ingestion, so neither the register nor the conformer's challenge block
    (whose order is the disposition index) carries it."""
    res = {"subtask_id": "s", "status": "complete", "self_reported_risks": [
        {"kind": "process_note", "detail": "typecheck was not run",
         "gap": "none", "where_paths": []},
        {"kind": "untested_change", "detail": "parser untested",
         "gap": "test_missing", "where_paths": ["p.py"],
         "settle_by": "typecheck", "resource": "",
         "simulated_interleaving": True}]}
    out = leerie._typed_risks(res, "implementer")
    assert [e["detail"] for e in out] == ["parser untested"]
    assert out[0]["gap"] == "test_missing"
    assert out[0]["where_paths"] == ["p.py"]
    assert out[0]["settle_by"] == "typecheck"
    assert out[0]["simulated_interleaving"] is True
    assert "resource" not in out[0]
    block = leerie._format_self_reported_risks(leerie._open_risks(None, res))
    assert "typecheck was not run" not in block
    assert "  0. [untested_change]" in block


def test_a_result_without_gap_is_typed_none(leerie):
    """A result from before the typed fields routes nowhere, rather than
    being guessed into a re-drive or the human list."""
    out = leerie._typed_risks({"self_reported_risks": [
        {"kind": "untested_change", "detail": "d", "gap": "bogus"}]},
        "implementer")
    assert out[0]["gap"] == "none" and out[0]["where_paths"] == []


def test_where_paths_are_kept_only_when_they_are_files(leerie, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.ts").write_text("x")
    entries = [{"where_paths": ["src/a.ts", "./src/a.ts", "src/missing.ts",
                                "src", "../outside.ts", "/etc/passwd"]},
               {"kind": "integration_content_loss"}]
    out = leerie._verify_risk_paths(entries, tmp_path)
    assert out[0]["where_paths"] == ["src/a.ts", "src/a.ts"]
    assert out[0]["where_paths_unverified"] == [
        "src/missing.ts", "src", "../outside.ts", "/etc/passwd"]
    assert "where_paths" not in out[1]


def test_conformer_schema_accepts_positional_dispositions(leerie):
    jsonschema = pytest.importorskip("jsonschema")
    payload = {
        "subtask_id": "s", "rules_files_read": [], "rule_violations": [],
        "file_updates": [], "summary": "ok", "solution_defects": [],
        "build": {"ran": False, "passed": False, "command": ""},
        "lint": {"ran": False, "passed": False, "command": ""},
        "tests": {"ran": False, "passed": False, "command": ""},
        "risk_dispositions": ["accepted", "mitigated"],
    }
    jsonschema.validate(payload, leerie.SCHEMAS["conformer"])


# --- the production call site (settle path), executed ----------------------
# The PR #271 round-1 class: every helper test above stays green if the
# `impl_res=res` threading or the register write is deleted. This drives
# the REAL `_settle_subtask` success path (harness mirrors
# tests/test_oom_naming.py's env) and asserts the VALUES land in state.

import asyncio
import json as _json


from tests.conftest import run_git_cwd_kw


@pytest.fixture
def settle_env(leerie, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    run_git_cwd_kw("init", "-q", "-b", "main", cwd=repo)
    run_git_cwd_kw("config", "user.email", "t@t", cwd=repo)
    run_git_cwd_kw("config", "user.name", "t", cwd=repo)
    (repo / "README.md").write_text("# repo\n")
    run_git_cwd_kw("add", "-A", cwd=repo)
    run_git_cwd_kw("commit", "-q", "-m", "initial", cwd=repo)

    run_id = "risk-001-abcdef"
    run_branch = f"leerie/runs/{run_id}"
    run_git_cwd_kw("checkout", "-q", "-b", run_branch, cwd=repo)

    sid = "t1"
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / run_id
    for d in ("subtasks", "criteria", "logs", "worktrees"):
        (run_dir / d).mkdir(parents=True, exist_ok=True)
    worktree = leerie._subtask_worktree_path(run_dir, sid)
    run_git_cwd_kw("worktree", "add", "-q", "-b",
          f"leerie/subtasks/{run_id}/{sid}", str(worktree), run_branch, cwd=repo)
    # The implementer's committed work, so check_branch_has_commits passes.
    (worktree / "src.py").write_text("def f():\n    return 1\n")
    run_git_cwd_kw("add", "-A", cwd=worktree)
    run_git_cwd_kw("commit", "-q", "-m", "implementer: add f()", cwd=worktree)

    (run_dir / "criteria" / f"{sid}.md").write_text("# Criteria\n- f()\n")
    subtask = {"id": sid, "files_likely_touched": ["src.py"]}
    (run_dir / "subtasks" / f"{sid}.json").write_text(_json.dumps(subtask))

    st = leerie.State(leerie_root, run_id)
    st.data = {"task": "x", "answers": {"source_of_truth": "codebase"}}
    st.save()
    return {"leerie": leerie, "sid": sid, "run_dir": run_dir, "st": st,
            "caps": dict(leerie.DEFAULT_CAPS),
            "models": {w: "sonnet" for w in leerie.WORKER_TYPES},
            "efforts": {}}


def _complete_impl_result(sid, risks=True):
    res = {
        "subtask_id": sid,
        "status": "complete",
        "summary": "did the work",
        "confidence": {"root_cause": 9.5, "solution": 9.5,
                       "basis": "ran it", "falsifiers_tested": ["x"],
                       "contradictions_reconciled": []},
        "production_evidence":
            ({"exercised": False,
              "unexercisable_reason": "needs a live provider API"}
             if risks else
             {"exercised": True, "how": "ran it", "observed": "ok"}),
    }
    if risks:
        res["self_reported_risks"] = [
            {"kind": "untested_change",
             "detail": "no test exercises the new branch"}]
    return res


@pytest.mark.covers(
    "check:the-orchestrator-does-not-trust-a-prose-caveat-to-reach")
def test_settle_success_path_populates_and_keeps_the_register(
        settle_env, monkeypatch):
    c = settle_env["leerie"]
    sid = settle_env["sid"]
    seen = {}

    async def _impl_stub(sid_, leerie_dir, caps, st, models, efforts,
                         continuation=False, note=""):
        return _complete_impl_result(sid_, risks=_impl_stub.risky)
    _impl_stub.risky = True
    monkeypatch.setattr(c, "_run_implementer", _impl_stub)

    async def _conf_stub(sid_, leerie_dir, worktree, subtask, caps, st,
                         models, efforts, impl_res=None):
        seen["impl_res"] = impl_res
        return ({"subtask_id": sid_, "solution_defects": [],
                 "file_updates": [],
                 "risk_dispositions": ["accepted"]}, [], None)
    monkeypatch.setattr(c, "_run_conformance_phase", _conf_stub)

    res = asyncio.run(c._settle_subtask(
        sid, settle_env["run_dir"], settle_env["caps"], settle_env["st"],
        settle_env["models"], settle_env["efforts"]))
    assert res["status"] == "complete", res

    # The threading: the REAL settle passed the implementer result through.
    assert seen["impl_res"]["self_reported_risks"][0]["detail"] == \
        "no test exercises the new branch"

    # The register: persisted through State with the VALUES, not just keys.
    reg = settle_env["st"].data["risk_register"][sid]
    details = {e["detail"] for e in reg}
    assert "needs a live provider API" in details
    assert "no test exercises the new branch" in details
    # And the positional disposition applied to entry 0 (tier-1).
    assert reg[0]["disposition"] == "accepted"
    assert all(e["addressed"] is False for e in reg)

    # A later pass that discloses nothing and answers nothing retires
    # nothing (DESIGN §9 *A subtask's risks outlive the pass that disclosed
    # them*): the implementer's disclosure stays, open, and is answered again (the stub
    # accepts it); its
    # `exercised: false` entry is replaced by that implementer's newer
    # `production_evidence` report (exercised: true).
    _impl_stub.risky = False
    res2 = asyncio.run(c._settle_subtask(
        sid, settle_env["run_dir"], settle_env["caps"], settle_env["st"],
        settle_env["models"], settle_env["efforts"],
        redrive_note="RE-DRIVE 1: finish it"))
    assert res2["status"] == "complete", res2
    reg2 = settle_env["st"].data["risk_register"][sid]
    assert [(e["kind"], e["detail"], e.get("disposition"), e["addressed"])
            for e in reg2] == [
        ("untested_change", "no test exercises the new branch",
         "accepted", False)]


def test_a_later_conformer_mitigates_an_earlier_risk(settle_env,
                                                     monkeypatch):
    """An earlier open entry is put to the next pass's conformer, ahead of
    that pass's own disclosures, and a `mitigated` answer with a recorded
    repair addresses it — the act, not the silence, retires it."""
    c = settle_env["leerie"]
    sid = settle_env["sid"]
    passes = [
        {"risks": [{"kind": "untested_change", "detail": "first pass risk",
                    "gap": "none", "where_paths": []}],
         "disps": ["accepted"], "tests": False},
        {"risks": [{"kind": "external_contract_assumption",
                    "detail": "second pass risk", "gap": "none",
                    "where_paths": []}],
         "disps": ["mitigated", "accepted"], "tests": True},
    ]
    blocks = []

    async def _impl(sid_, leerie_dir, caps, st, models, efforts,
                    continuation=False, note=""):
        res = _complete_impl_result(sid_, risks=False)
        res["self_reported_risks"] = passes[len(blocks)]["risks"]
        return res
    monkeypatch.setattr(c, "_run_implementer", _impl)

    async def _conf(sid_, leerie_dir, worktree, subtask, caps, st, models,
                    efforts, impl_res=None):
        blocks.append(c._format_self_reported_risks(c._open_risks(
            (st.data.get("risk_register") or {}).get(sid_), impl_res)))
        p = passes[len(blocks) - 1]
        return ({"subtask_id": sid_, "solution_defects": [],
                 "file_updates": ([{"kind": "tests", "path": "src.py",
                                    "reason": "r"}] if p["tests"] else []),
                 "risk_dispositions": p["disps"]}, [], None)
    monkeypatch.setattr(c, "_run_conformance_phase", _conf)

    for note in (None, "RE-DRIVE 1: go on"):
        r = asyncio.run(c._settle_subtask(
            sid, settle_env["run_dir"], settle_env["caps"],
            settle_env["st"], settle_env["models"], settle_env["efforts"],
            redrive_note=note))
        assert r["status"] == "complete", r
    assert blocks[1].index("first pass risk") < \
        blocks[1].index("second pass risk")
    reg = settle_env["st"].data["risk_register"][sid]
    assert [(e["detail"], e["disposition"], e["addressed"]) for e in reg] \
        == [("first pass risk", "mitigated", True),
            ("second pass risk", "accepted", False)]


def test_an_addressed_entry_is_kept_and_not_asked_again(leerie):
    prior = [{"kind": "untested_change", "detail": "done", "source":
              "implementer", "gap": "none", "where_paths": [],
              "disposition": "mitigated", "addressed": True},
             {"kind": "untested_change", "detail": "open", "source":
              "implementer", "gap": "none", "where_paths": [],
              "disposition": "accepted", "addressed": False}]
    assert [e["detail"] for e in leerie._open_risks(prior, None)] == ["open"]
    out = leerie._collect_subtask_risks(
        None, {"risk_dispositions": ["confirmed_defect"]}, prior=prior)
    assert [(e["detail"], e["disposition"], e["addressed"]) for e in out] \
        == [("done", "mitigated", True), ("open", "confirmed_defect", False)]


def test_an_evidence_entry_is_replaced_only_by_its_sources_next_report(
        leerie):
    """An earlier `exercised: false` entry is answered by the same worker's
    next `production_evidence` report — never by the conformer's positional
    answers (it is not in the challenge) and never by a result that carries
    no report."""
    first = leerie._collect_subtask_risks(
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "impl: no run"}},
        {"production_evidence": {"exercised": False,
                                 "unexercisable_reason": "conf: no run"},
         "risk_dispositions": ["accepted"]})
    assert [(e["source"], e["evidence"]) for e in first] == [
        ("implementer", True), ("conformer", True)]
    # Neither worker reports again: both stay, and neither is re-asked.
    assert leerie._open_risks(first, {"summary": "x"}) == []
    kept = leerie._collect_subtask_risks({"summary": "x"}, {}, prior=first)
    assert [e["detail"] for e in kept] == ["impl: no run", "conf: no run"]
    assert kept[0]["disposition"] == "accepted"
    # Only the conformer reports again (exercised): only its entry goes.
    out = leerie._collect_subtask_risks(
        {"summary": "x"},
        {"production_evidence": {"exercised": True, "how": "ran",
                                 "observed": "ok"}}, prior=first)
    assert [e["detail"] for e in out] == ["impl: no run"]


# --- pre-merge adversarial-review pins (fix-round regressions) -------------

def test_docs_only_update_does_not_clear_mitigated(leerie):
    """One unrelated docs touch must not clear a risk — a docs update
    is not a mitigation; a fixed defect or a tests update is."""
    docs_only = {"solution_defects": [],
                 "file_updates": [{"kind": "docs", "path": "README.md",
                                   "reason": "typo"}],
                 "risk_dispositions": ["mitigated"]}
    assert leerie._collect_subtask_risks(
        _impl(), docs_only)[0]["addressed"] is False

    fixed_defect = {"solution_defects": [
        {"kind": "missing_guard", "concrete_case": "c", "where": "w",
         "why_ships_a_defect": "y", "fixed": True}],
        "file_updates": [], "risk_dispositions": ["mitigated"]}
    assert leerie._collect_subtask_risks(
        _impl(), fixed_defect)[0]["addressed"] is True


def test_fixed_or_nonactionable_defect_does_not_clear_confirmed(leerie):
    """No solution_defects shape of any kind affects a 'confirmed_defect'
    answer — it never reads as addressed (see
    test_confirmed_defect_never_reads_as_addressed for the design
    rationale); these two shapes (fixed:true, case-less) are the inputs
    that gamed an earlier draft where an entry's mere presence cleared
    the confirmation, kept as disagreeing inputs."""
    fixed_only = {"solution_defects": [
        {"kind": "missing_guard", "concrete_case": "c", "where": "w",
         "why_ships_a_defect": "y", "fixed": True}],
        "file_updates": [], "risk_dispositions": ["confirmed_defect"]}
    assert leerie._collect_subtask_risks(
        _impl(), fixed_only)[0]["addressed"] is False

    non_actionable = {"solution_defects": [
        {"kind": "missing_guard", "concrete_case": "", "where": "w",
         "why_ships_a_defect": "y"}],
        "file_updates": [], "risk_dispositions": ["confirmed_defect"]}
    assert leerie._collect_subtask_risks(
        _impl(), non_actionable)[0]["addressed"] is False


def test_dict_disposition_degrades_instead_of_raising(leerie):
    """A disposition item in the superseded object shape must not TypeError the settle
    success path — it degrades to unanswered."""
    conf = {"solution_defects": [], "file_updates": [],
            "risk_dispositions": [{"disposition": "accepted"}, ["x"]]}
    out = leerie._collect_subtask_risks(_impl(risks=[_CONTRACT_RISK]), conf)
    assert all("disposition" not in e for e in out)
    assert all(e["addressed"] is False for e in out)


def test_nine_item_challenge_is_fully_answerable(leerie):
    """Tier-1 + 8 tier-2 risks = 9 challenge items; the dispositions
    schema must admit 9 answers so the ninth risk is clearable."""
    jsonschema = pytest.importorskip("jsonschema")
    risks = [{"kind": "untested_change", "detail": f"risk {i}"}
             for i in range(8)]
    res = _impl(risks=risks)
    block = leerie._format_self_reported_risks(leerie._open_risks(None, res))
    assert "  8. " in block  # 9 items, 0-indexed
    payload = {
        "subtask_id": "s", "rules_files_read": [], "rule_violations": [],
        "file_updates": [], "summary": "ok", "solution_defects": [],
        "build": {"ran": False, "passed": False, "command": ""},
        "lint": {"ran": False, "passed": False, "command": ""},
        "tests": {"ran": False, "passed": False, "command": ""},
        "risk_dispositions": ["accepted"] * 9,
    }
    jsonschema.validate(payload, leerie.SCHEMAS["conformer"])
    out = leerie._collect_subtask_risks(res, payload)
    assert out[8].get("disposition") == "accepted"


def test_long_and_multiline_details_are_normalized_not_rejected(leerie):
    """Honesty must not cost a retry — a 301-char detail VALIDATES
    (no schema maxLength) and lands trimmed; newlines collapse so a
    disclosure cannot open a markdown heading in the PR section."""
    jsonschema = pytest.importorskip("jsonschema")
    long_detail = "x" * 301
    payload = {"subtask_id": "s", "status": "complete",
               "self_reported_risks": [
                   {"kind": "untested_change", "detail": long_detail,
                    "gap": "none", "where_paths": []}]}
    jsonschema.validate(payload, leerie.SCHEMAS["implementer"])
    out = leerie._collect_subtask_risks(payload, None)
    assert len(out[0]["detail"]) == 300

    sneaky = _impl(reason="line one\n## Injected heading\nline two")
    sneaky["production_evidence"]["unexercisable_resource"] = "a live API"
    out = leerie._collect_subtask_risks(sneaky, None)
    assert "\n" not in out[0]["detail"]
    sec = leerie._format_pr_end_state_section(
        {"risk_register": {"s": out}})
    assert "\n## Injected heading" not in sec
    assert "line one ## Injected heading line two" in sec


def test_malformed_register_degrades_to_no_section(leerie):
    """A garbage register must render nothing, never raise — a raise
    inside _compose_pr_via_llm's fail-open discards the accepted body."""
    assert leerie._format_pr_end_state_section(
        {"risk_register": ["not", "a", "dict"]}) == ""
    assert leerie._format_pr_end_state_section(
        {"risk_register": {"s": "not-a-list"}}) == ""
    assert leerie._format_pr_end_state_section(
        {"risk_register": {"s": ["x", 3, None]}}) == ""


# --- round-3 pins: rollback-neutralized repairs, accepted_blocked skip, ----
# statuses guard, confirmed-without-filing advisory ------------------------

def test_rolled_back_repair_never_counts_as_mitigation(leerie):
    """A conformer result whose round the phase rolled back carries
    repair records for commits that no longer exist — measured, they
    rendered 'addressed (mitigated)' for a repair absent from the PR.
    The orchestrator-set flag neutralizes the act."""
    conf = {"solution_defects": [
        {"kind": "missing_guard", "concrete_case": "c", "where": "w",
         "why_ships_a_defect": "y", "fixed": True}],
        "file_updates": [{"kind": "tests", "path": "t.py", "reason": "r"}],
        "risk_dispositions": ["mitigated"],
        "conformer_repair_rolled_back": True}
    out = leerie._collect_subtask_risks(_impl(), conf)
    assert out[0]["disposition"] == "mitigated"
    assert out[0]["addressed"] is False  # both acts present, both reverted


def test_pr_section_skips_accept_blocked_sids(leerie):
    """An accept-blocked'ed sid's status is rewritten to `complete` by
    the launcher mutator but its branch is NEVER merged (the verified
    chain at the completeness gate) — so a status filter alone misses
    it; the accepted_blocked registry is the discriminator."""
    entry = [_ext("orphan risk")]
    state = {"risk_register": {"s1": entry, "s2": entry},
             "subtask_status": {"s1": "complete", "s2": "complete"},
             "accepted_blocked": {"s1": {"at": "2026-10-01"}}}
    sec = leerie._format_pr_end_state_section(state)
    assert "**s2**" in sec
    assert "**s1**" not in sec


def test_malformed_statuses_degrade_instead_of_raising(leerie):
    """subtask_status/accepted_blocked of the wrong type must degrade to
    'no filter', never raise — a raise here is swallowed fail-open and
    discards the accepted pr_writer body."""
    entry = [_ext("d")]
    state = {"risk_register": {"s1": entry},
             "subtask_status": ["s1"], "accepted_blocked": "nope"}
    sec = leerie._format_pr_end_state_section(state)
    assert "**s1**" in sec  # rendered; filters degraded, no crash


def test_confirmed_without_filing_draws_settle_warning(
        settle_env, monkeypatch):
    """§12: the prompt rule ('also file it') gets a code check — a
    confirmed_defect answer with no actionable filing is the third way
    a confirmed entry survives, and it must be named, not silent."""
    c = settle_env["leerie"]
    sid = settle_env["sid"]

    async def _impl_stub(sid_, leerie_dir, caps, st, models, efforts,
                         continuation=False, note=""):
        return _complete_impl_result(sid_, risks=True)
    monkeypatch.setattr(c, "_run_implementer", _impl_stub)

    async def _conf_stub(sid_, leerie_dir, worktree, subtask, caps, st,
                         models, efforts, impl_res=None):
        return ({"subtask_id": sid_, "solution_defects": [],
                 "file_updates": [],
                 "risk_dispositions": ["confirmed_defect",
                                       "confirmed_defect"]}, [], None)
    monkeypatch.setattr(c, "_run_conformance_phase", _conf_stub)

    res = asyncio.run(c._settle_subtask(
        sid, settle_env["run_dir"], settle_env["caps"], settle_env["st"],
        settle_env["models"], settle_env["efforts"]))
    assert res["status"] == "complete", res
    warnings = res.get("conformance_warnings") or []
    assert any("confirmed_defect" in w and "no actionable" in w
               for w in warnings), warnings
    reg = settle_env["st"].data["risk_register"][sid]
    assert all(e["addressed"] is False for e in reg)


def test_nonlist_dispositions_neither_raise_nor_warn_at_settle(
        settle_env, monkeypatch):
    """The advisory predicate sits on the settle success path outside
    the advisory try/except: a non-list risk_dispositions (int raises
    on `in`; a string substring-matches) must degrade silently."""
    c = settle_env["leerie"]
    sid = settle_env["sid"]

    async def _impl_stub(sid_, leerie_dir, caps, st, models, efforts,
                         continuation=False, note=""):
        return _complete_impl_result(sid_, risks=True)
    monkeypatch.setattr(c, "_run_implementer", _impl_stub)

    async def _conf_stub(sid_, leerie_dir, worktree, subtask, caps, st,
                         models, efforts, impl_res=None):
        return ({"subtask_id": sid_, "solution_defects": [],
                 "file_updates": [],
                 "risk_dispositions": 7}, [], None)
    monkeypatch.setattr(c, "_run_conformance_phase", _conf_stub)

    res = asyncio.run(c._settle_subtask(
        sid, settle_env["run_dir"], settle_env["caps"], settle_env["st"],
        settle_env["models"], settle_env["efforts"]))
    assert res["status"] == "complete", res
    assert not any("confirmed_defect" in w
                   for w in res.get("conformance_warnings") or [])


def test_no_disclosed_risks_means_no_confirmed_warning(
        settle_env, monkeypatch):
    """A schema-valid but pointless 'confirmed_defect' answering NO
    disclosed risk must not generate advisory noise."""
    c = settle_env["leerie"]
    sid = settle_env["sid"]

    async def _impl_stub(sid_, leerie_dir, caps, st, models, efforts,
                         continuation=False, note=""):
        return _complete_impl_result(sid_, risks=False)
    monkeypatch.setattr(c, "_run_implementer", _impl_stub)

    async def _conf_stub(sid_, leerie_dir, worktree, subtask, caps, st,
                         models, efforts, impl_res=None):
        return ({"subtask_id": sid_, "solution_defects": [],
                 "file_updates": [],
                 "risk_dispositions": ["confirmed_defect"]}, [], None)
    monkeypatch.setattr(c, "_run_conformance_phase", _conf_stub)

    res = asyncio.run(c._settle_subtask(
        sid, settle_env["run_dir"], settle_env["caps"], settle_env["st"],
        settle_env["models"], settle_env["efforts"]))
    assert res["status"] == "complete", res
    assert not any("confirmed_defect" in w
                   for w in res.get("conformance_warnings") or [])


# --- only a named external resource is external (DESIGN §9; the 0.43.0
# barnacle runs: 36 of 39 "Needs human verification" entries named none) -----

def test_an_unexercised_path_with_no_resource_is_not_external(leerie):
    """`exercised: false` with no `unexercisable_resource` (the live shapes:
    "docs-only change", "I only ran the two changed test files") is a gap
    the changed-line coverage measurement answers, kept in state only."""
    for reason in ("docs-only change",
                   "I only ran the two changed test files."):
        res = _impl(reason=reason)
        (e,) = leerie._collect_subtask_risks(res, None)
        assert e["gap"] == "test_missing" and "resource" not in e
        assert e["detail"] == reason
        assert leerie._format_pr_end_state_section(
            {"risk_register": {"feat-x": [e]}}) == ""


def test_an_unexercised_path_naming_its_resource_is_external(leerie):
    res = _impl(reason="needs a real browser session that defers the body")
    res["production_evidence"]["unexercisable_resource"] = \
        "a real Chrome/CDP session"
    (e,) = leerie._collect_subtask_risks(res, None)
    assert e["gap"] == "unverified_external"
    assert e["resource"] == "a real Chrome/CDP session"
    sec = leerie._format_pr_end_state_section(
        {"risk_register": {"feat-x": [e]}})
    assert ("**a real Chrome/CDP session**\n- [ ] **feat-x**: needs a real "
            "browser session that defers the body") in sec


def test_a_self_reported_external_risk_naming_nothing_is_retyped(leerie):
    """External names what a human must supply; one that names nothing is
    a gap leerie's checks settle — its paths kept for them."""
    res = _impl(risks=[{"kind": "external_contract_assumption",
                        "detail": "assumes the upstream header",
                        "gap": "unverified_external",
                        "where_paths": ["src/a.ts"]}])
    res["production_evidence"] = {"exercised": True, "how": "x",
                                  "observed": "y"}
    (e,) = leerie._typed_risks(res, "implementer")
    assert e["gap"] == "test_missing" and e["where_paths"] == ["src/a.ts"]


def test_an_entry_an_older_leerie_stored_without_a_resource_never_renders(
        leerie):
    """A resumed run's register holds entries typed external with no
    resource (every unexercised path was): they are not rendered."""
    sec = leerie._format_pr_end_state_section({"risk_register": {"s": [
        _ext("Only ran the changed tests; did not exercise the path.",
             resource=None),
        _ext("Needs a live origin", resource="a live HTTP origin")]}})
    assert "Only ran the changed tests" not in sec
    assert "**a live HTTP origin**\n- [ ] **s**: Needs a live origin" in sec


def test_a_fresh_subtask_reset_empties_the_register(settle_env, monkeypatch):
    """A corrective retry that deletes the subtask's branch to start fresh
    takes every pass's risks with it: none of the work they describe is
    left (DESIGN §9 *A subtask's risks outlive the pass that disclosed
    them*). Driven through the real `fail()`: the implementer hands off to
    a checkpoint that does not exist, with nothing committed
    (`empty_handoff`)."""
    c = settle_env["leerie"]
    sid = settle_env["sid"]
    wt = c._subtask_worktree_path(settle_env["run_dir"], sid)
    run_git_cwd_kw("reset", "-q", "--hard", "HEAD~1", cwd=wt)
    settle_env["st"].data["risk_register"] = {sid: [
        {"kind": "untested_change", "detail": "about deleted work",
         "source": "implementer", "gap": "none", "where_paths": [],
         "disposition": "accepted", "addressed": False}]}
    resets = []

    async def _reset(sid_, leerie_dir, run_id):
        # The branch deletion itself is `_reset_subtask_worktree`'s, pinned
        # elsewhere; what is asserted here is the register going with it.
        resets.append(sid_)
    monkeypatch.setattr(c, "_reset_subtask_worktree", _reset)

    async def _impl(sid_, leerie_dir, caps, st, models, efforts,
                    continuation=False, note=""):
        return {"subtask_id": sid_, "status": "incomplete-handoff",
                "summary": "ran out", "checkpoint_path": "no/such/file.md"}
    monkeypatch.setattr(c, "_run_implementer", _impl)
    caps = dict(settle_env["caps"], failed_retries=1)
    r = asyncio.run(c._settle_subtask(
        sid, settle_env["run_dir"], caps, settle_env["st"],
        settle_env["models"], settle_env["efforts"]))
    assert r["status"] == "failed", r
    assert resets == [sid]
    assert sid not in settle_env["st"].data.get("risk_register", {})
