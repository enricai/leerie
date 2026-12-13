"""Tests for the mechanical-check functions used by the CRITIC-pattern
feedback loop (DESIGN §8 + §12).  Each check function is pure Python
(no LLM, no I/O except the repo_root path) and returns a list[str] of
issue descriptions — empty when clean.
"""
from __future__ import annotations

from pathlib import Path

import textwrap

import pytest


def _conf(**axes: float) -> dict:
    """Build a valid confidence dict that clears the 9.0 gate."""
    return {**axes, "basis": "test", "falsifiers_tested": [],
            "contradictions_reconciled": [], "gap_to_close": {}}


# --- check_classifier_output -------------------------------------------- #

class TestCheckClassifierOutput:
    def test_clean_output(self, leerie, tmp_path):
        (tmp_path / "infra").mkdir()
        result = {"categories": ["infrastructure"], "questions": [],
                  "confidence": _conf(classification=9.5)}
        assert leerie.check_classifier_output(result, tmp_path) == []

    def test_infra_no_dir(self, leerie, tmp_path):
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("CATEGORY_NO_DIR" in i for i in issues)

    def test_docs_no_dir(self, leerie, tmp_path):
        result = {"categories": ["documentation"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("CATEGORY_NO_DIR" in i for i in issues)

    def test_docs_no_dir_suppressed_when_judge_confirmed(
            self, leerie, tmp_path):
        """The advisory yields to the independent judge, like the two RISK
        checks. Without this, `phase_classification_gate` re-runs this
        function every re-classify round and strips a category the judge
        just confirmed — and the heuristic is wrong anyway for a repo whose
        documentation deliverable is a root README or CHANGELOG."""
        result = {"categories": ["documentation"], "questions": []}
        issues = leerie.check_classifier_output(
            result, tmp_path, judge_confirmed=frozenset({"documentation"}))
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_docs_no_dir_still_fires_for_an_unconfirmed_category(
            self, leerie, tmp_path):
        """Anti-vacuity control: a DIFFERENT category being confirmed must
        not suppress this one, or the test above would pass against a check
        that had simply been deleted. `testing` rather than the sibling
        `infrastructure`, so the control cannot pass merely because the
        confirmed name is absent from `cats`."""
        result = {"categories": ["documentation"], "questions": []}
        issues = leerie.check_classifier_output(
            result, tmp_path, judge_confirmed=frozenset({"testing"}))
        assert any("CATEGORY_NO_DIR" in i for i in issues), issues

    # P1: the advisory must not fire on a CORRECT classification before the
    # judge has run at all — `judge_confirmed` is empty on the initial
    # `phase_classify`, so suppression alone never covered this case.
    @pytest.mark.parametrize("doc_file", ["README.md", "CHANGELOG.md"])
    def test_root_doc_file_satisfies_the_signal_with_no_judge(
            self, leerie, tmp_path, doc_file):
        """DESIGN §4: the deciding question is whether docs were asked for,
        not whether a `docs/` tree exists. A repo whose documentation is a
        root README or CHANGELOG is the ordinary case, and flagging it
        pressured the classifier to drop a correct `documentation` inside
        `phase_classify`'s own retry loop."""
        (tmp_path / doc_file).write_text("# docs\n")
        result = {"categories": ["documentation"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_root_doc_file_does_not_rescue_infrastructure(
            self, leerie, tmp_path):
        """The root-file signal is per-category, not a blanket escape: a
        README says nothing about whether infra-as-code lives here."""
        (tmp_path / "README.md").write_text("# readme\n")
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_infrastructure_also_yields_to_the_judge(self, leerie, tmp_path):
        """The suppression lives in the `_DIR_SIGNALS` loop, so it covers
        `infrastructure` too. Pinned because every justification written for
        it — the comment, the spec row, the other tests — speaks only about
        `documentation`, which is how an unstated behaviour change survives.
        """
        result = {"categories": ["infrastructure"], "questions": []}
        assert any("CATEGORY_NO_DIR" in i
                   for i in leerie.check_classifier_output(result, tmp_path))
        issues = leerie.check_classifier_output(
            result, tmp_path, judge_confirmed=frozenset({"infrastructure"}))
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    # === CATEGORY_NO_DIR: evidence predicate =========================
    # Measured origin: across 468 recorded runs the advisory fired 27 times,
    # all for `infrastructure`, all on a repo that is a conventional CDK
    # project (`cdk.json` at the root, stacks under `src/infrastructure/`) —
    # a layout the old "directory named infra/cdk/... at the root" rule
    # matched neither way. It gates, so each firing cost a re-classify round:
    # 4.36 mean classifier calls when it fired against 1.39 when it did not,
    # within that one repo.

    def test_root_marker_file_satisfies_infrastructure(
            self, leerie, tmp_path):
        """The recorded false positive: a CDK repo carries `cdk.json` at the
        root and no `cdk/` directory."""
        (tmp_path / "cdk.json").write_text("{}\n")
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_nested_dir_satisfies_infrastructure(self, leerie, tmp_path):
        """The other half of that layout: `src/infrastructure/`, one level
        down rather than at the root."""
        (tmp_path / "src" / "infrastructure").mkdir(parents=True)
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_terraform_glob_satisfies_infrastructure(self, leerie, tmp_path):
        (tmp_path / "main.tf").write_text("\n")
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_vendored_match_is_not_evidence(self, leerie, tmp_path):
        """`node_modules/cdk` says nothing about what this repo authors. The
        anti-vacuity counterpart to the nested-dir test: without the skip,
        that test would pass for the wrong reason on any npm project."""
        (tmp_path / "node_modules" / "cdk").mkdir(parents=True)
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("CATEGORY_NO_DIR" in i for i in issues), issues

    @pytest.mark.parametrize("doc_file", ["README.md", "readme.md",
                                          "Readme.rst", "CHANGELOG.md"])
    def test_root_doc_file_satisfies_documentation(
            self, leerie, tmp_path, doc_file):
        """Case-folded by stem. The previous rule globbed `README*`, which is
        case-sensitive on Linux, so `readme.md` still flagged a correct
        classification — and `judge_confirmed` is empty on the initial
        `phase_classify`, so suppression could never have covered it."""
        (tmp_path / doc_file).write_text("# docs\n")
        result = {"categories": ["documentation"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_evidence_is_per_category(self, leerie, tmp_path):
        """A README is not evidence of infrastructure-as-code."""
        (tmp_path / "README.md").write_text("# readme\n")
        result = {"categories": ["infrastructure"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("CATEGORY_NO_DIR" in i for i in issues), issues

    def test_message_names_every_form_of_evidence(self, leerie, tmp_path):
        """The advisory gates, so its text is the remedy the classifier acts
        on. The old wording named only the directories and so misreported the
        remedy on all 27 recorded firings. Derived from `CATEGORY_EVIDENCE`,
        asserted against that table rather than a hardcoded sentence."""
        result = {"categories": ["infrastructure"], "questions": []}
        msg = [i for i in leerie.check_classifier_output(result, tmp_path)
               if "CATEGORY_NO_DIR" in i][0]
        spec = leerie.CATEGORY_EVIDENCE["infrastructure"]
        for token in spec["dirs"] + spec["files"] + spec["globs"]:
            assert token in msg, (token, msg)

    def test_partial_evidence_entry_does_not_crash(
            self, leerie, tmp_path, monkeypatch):
        """A category added with only `dirs` must not raise.

        `_category_evidence_found` and `_category_evidence_summary` read the
        same table, so they must tolerate the same entries. They did not: the
        predicate indexed every key while the summary used `.get`, so a
        maintainer who added a category and sanity-checked the *message* saw
        it work while the predicate raised `KeyError`. This runs inside a
        gating check, and `KeyError` is not `WorkerError`, so
        `_run_checked_loop` abandons the loop rather than retrying.
        """
        monkeypatch.setitem(leerie.CATEGORY_EVIDENCE, "testing",
                            {"dirs": ["tests"]})
        result = {"categories": ["testing"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("CATEGORY_NO_DIR" in i for i in issues), issues
        # The summary half must stay tolerant too, or the pair diverges again.
        assert "tests" in leerie._category_evidence_summary("testing")
        (tmp_path / "tests").mkdir()
        assert not any("CATEGORY_NO_DIR" in i for i in
                       leerie.check_classifier_output(result, tmp_path))

    def test_docs_with_dir(self, leerie, tmp_path):
        (tmp_path / "docs").mkdir()
        result = {"categories": ["documentation"], "questions": [],
                  "confidence": _conf(classification=9.0)}
        assert leerie.check_classifier_output(result, tmp_path) == []

    def test_empty_why_underivable(self, leerie, tmp_path):
        result = {"categories": ["testing"],
                  "questions": [{"id": "q1", "question": "?",
                                 "why_underivable": ""}]}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("EMPTY_WHY" in i for i in issues)

    def test_prescribed_procedure_empty_evidence(self, leerie, tmp_path):
        result = {"categories": ["testing"], "questions": [],
                  "prescribed_procedure": {
                      "is_prescribed": True,
                      "commands": ["recon browser", "recon generate"],
                      "forbid_manual": True,
                      "evidence": ""}}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("EMPTY_EVIDENCE" in i for i in issues)

    def test_prescribed_procedure_whitespace_only_evidence(self, leerie, tmp_path):
        result = {"categories": ["testing"], "questions": [],
                  "prescribed_procedure": {
                      "is_prescribed": True,
                      "commands": ["recon generate"],
                      "evidence": "   "}}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("EMPTY_EVIDENCE" in i for i in issues)

    def test_prescribed_procedure_with_evidence_ok(self, leerie, tmp_path):
        result = {"categories": ["testing"], "questions": [],
                  "confidence": _conf(classification=9.5),
                  "prescribed_procedure": {
                      "is_prescribed": True,
                      "commands": ["recon browser", "recon generate"],
                      "forbid_manual": True,
                      "evidence": "your ONLY job is to run recon browser "
                                  "then recon generate"}}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("EMPTY_EVIDENCE" in i for i in issues)

    def test_prescribed_procedure_not_prescribed_no_evidence_needed(
            self, leerie, tmp_path):
        result = {"categories": ["testing"], "questions": [],
                  "confidence": _conf(classification=9.5),
                  "prescribed_procedure": {
                      "is_prescribed": False, "commands": [],
                      "evidence": ""}}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("EMPTY_EVIDENCE" in i for i in issues)

    def test_prescribed_procedure_absent_no_evidence_needed(self, leerie, tmp_path):
        result = {"categories": ["testing"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("EMPTY_EVIDENCE" in i for i in issues)

    def test_many_categories(self, leerie, tmp_path):
        result = {"categories": ["a", "b", "c", "d", "e"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("MANY_CATEGORIES" in i for i in issues)

    def test_four_categories_ok(self, leerie, tmp_path):
        result = {"categories": ["a", "b", "c", "d"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("MANY_CATEGORIES" in i for i in issues)

    def test_same_work_risk_bug_and_feature(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "feature-implementation"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("SAME_WORK_RISK" in i for i in issues)

    def test_same_work_risk_bug_and_refactoring(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "refactoring"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("SAME_WORK_RISK" in i for i in issues)

    def test_same_work_risk_feature_and_refactoring(self, leerie, tmp_path):
        result = {"categories": ["feature-implementation", "refactoring"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("SAME_WORK_RISK" in i for i in issues)

    def test_no_same_work_risk_bug_and_testing(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "testing"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("SAME_WORK_RISK" in i for i in issues)

    def test_no_same_work_risk_single_category(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("SAME_WORK_RISK" in i for i in issues)

    # TEST_OWNERSHIP_RISK: a code category + testing can collide on test-file
    # ownership (the barnacle fake-timer incident). Distinct label from
    # SAME_WORK_RISK (those are same-intent overlaps); bug+testing correctly
    # produces NO SAME_WORK_RISK (test above) but DOES produce this advisory.
    def test_test_ownership_risk_bug_and_testing(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "testing"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("TEST_OWNERSHIP_RISK" in i for i in issues)
        # And it is NOT mislabeled as a same-intent overlap.
        assert not any("SAME_WORK_RISK" in i for i in issues)

    def test_test_ownership_risk_feature_and_testing(self, leerie, tmp_path):
        result = {"categories": ["feature-implementation", "testing"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("TEST_OWNERSHIP_RISK" in i for i in issues)

    def test_test_ownership_risk_refactoring_and_testing(self, leerie, tmp_path):
        result = {"categories": ["refactoring", "testing"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("TEST_OWNERSHIP_RISK" in i for i in issues)

    def test_no_test_ownership_risk_without_testing(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "feature-implementation"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("TEST_OWNERSHIP_RISK" in i for i in issues)

    def test_no_test_ownership_risk_testing_alone(self, leerie, tmp_path):
        result = {"categories": ["testing"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("TEST_OWNERSHIP_RISK" in i for i in issues)

    def test_no_test_ownership_risk_testing_and_docs(self, leerie, tmp_path):
        # documentation is not a code category — no test-file ownership clash.
        result = {"categories": ["documentation", "testing"], "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("TEST_OWNERSHIP_RISK" in i for i in issues)

    # --- judge_confirmed suppression (regression: barnacle classification-
    # gate exhaustion, 2026-07-31 — the independent classification_judge
    # would confirm a category the classifier's own SAME_WORK_RISK/
    # TEST_OWNERSHIP_RISK self-check kept stripping on the next re-classify
    # round, oscillating forever) ---------------------------------------- #

    def test_judge_confirmed_suppresses_same_work_risk(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "feature-implementation"],
                  "questions": []}
        issues = leerie.check_classifier_output(
            result, tmp_path,
            judge_confirmed=frozenset({"bug-fixing", "feature-implementation"}))
        assert not any("SAME_WORK_RISK" in i for i in issues)

    def test_judge_confirmed_suppresses_test_ownership_risk(self, leerie, tmp_path):
        result = {"categories": ["bug-fixing", "testing"], "questions": []}
        issues = leerie.check_classifier_output(
            result, tmp_path,
            judge_confirmed=frozenset({"bug-fixing", "testing"}))
        assert not any("TEST_OWNERSHIP_RISK" in i for i in issues)

    def test_judge_confirmed_partial_pair_does_not_suppress(self, leerie, tmp_path):
        # Only ONE member of the pair is judge-confirmed — the advisory
        # must still fire, since the pair as a whole was never vetted.
        result = {"categories": ["bug-fixing", "feature-implementation"],
                  "questions": []}
        issues = leerie.check_classifier_output(
            result, tmp_path, judge_confirmed=frozenset({"bug-fixing"}))
        assert any("SAME_WORK_RISK" in i for i in issues)

    def test_judge_confirmed_does_not_suppress_unconfirmed_pair(self, leerie, tmp_path):
        # judge_confirmed only covers bug-fixing/feature-implementation;
        # an unrelated SAME_WORK_RISK pair (bug-fixing/refactoring) present
        # in the same categories list must still fire.
        result = {"categories": ["bug-fixing", "feature-implementation",
                                  "refactoring"], "questions": []}
        issues = leerie.check_classifier_output(
            result, tmp_path,
            judge_confirmed=frozenset({"bug-fixing", "feature-implementation"}))
        assert not any(
            "SAME_WORK_RISK: 'bug-fixing' and 'feature-implementation'" in i
            for i in issues)
        assert any(
            "SAME_WORK_RISK: 'bug-fixing' and 'refactoring'" in i
            for i in issues)

    def test_judge_confirmed_default_is_empty_no_behavior_change(self, leerie, tmp_path):
        # Regression pin: omitting judge_confirmed entirely (every caller
        # except phase_classification_gate's re-classify loop) must behave
        # exactly as before this parameter was added.
        result = {"categories": ["bug-fixing", "feature-implementation"],
                  "questions": []}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert any("SAME_WORK_RISK" in i for i in issues)


# --- check_planner_output ---------------------------------------------- #

class TestCheckPlannerOutput:
    def _plan(self, subtasks, conf=True):
        d = {"subtasks": subtasks, "status": "ready",
             "domain": "testing"}
        if conf:
            d["confidence"] = _conf(task_understanding=9.5,
                                    decomposition_quality=9.5)
        return d

    @pytest.mark.covers(
        "check:the-orchestrator-does-not-trust-a-worker-s-confidence-score-at")
    def test_clean_plan(self, leerie, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "foo.ts").touch()
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app", "files_likely_touched": ["src/foo.ts"],
            "depends_on": [], "size": "small",
        }])
        assert leerie.check_planner_output(plan, tmp_path, "testing") == []

    @pytest.mark.covers(
        "check:the-orchestrator-does-not-trust-a-worker-s-confidence-score-at")
    def test_phantom_path(self, leerie, tmp_path):
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app",
            "files_likely_touched": ["nonexistent/deep/file.ts"],
            "depends_on": [], "size": "small",
        }])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("PHANTOM_PATH" in i for i in issues)

    def test_parent_exists_ok(self, leerie, tmp_path):
        (tmp_path / "src").mkdir()
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app", "files_likely_touched": ["src/new-file.ts"],
            "depends_on": [], "size": "small",
        }])
        assert leerie.check_planner_output(plan, tmp_path, "testing") == []

    def test_dangling_dep(self, leerie, tmp_path):
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "depends_on": ["test-999"], "size": "small",
        }])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("DANGLING_DEP" in i for i in issues)

    def test_cross_domain_dep_not_flagged(self, leerie, tmp_path):
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "depends_on": ["feat-001"], "size": "small",
        }])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("DANGLING_DEP" in i for i in issues)

    def test_empty_criteria(self, leerie, tmp_path):
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "",
            "depends_on": [], "size": "small",
        }])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("EMPTY_CRITERIA" in i for i in issues)

    def test_oversized(self, leerie, tmp_path):
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "depends_on": [], "size": "large",
        }])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("OVERSIZED" in i for i in issues)

    def test_intra_domain_overlap(self, leerie, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "foo.ts").touch()
        plan = self._plan([
            {"id": "test-001", "title": "a",
             "success_criteria_seed": "x",
             "repo": "app", "files_likely_touched": ["src/foo.ts"],
             "depends_on": [], "size": "small"},
            {"id": "test-002", "title": "b",
             "success_criteria_seed": "y",
             "repo": "app", "files_likely_touched": ["src/foo.ts"],
             "depends_on": [], "size": "small"},
        ])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("INTRA_DOMAIN_OVERLAP" in i for i in issues)

    def test_intra_domain_overlap_suppressed_for_cofile_cluster(self, leerie, tmp_path):
        # Deliberate sub-file split (DESIGN §5½ (P1) *Sub-file*): region children
        # of one file share a _cofile_cluster marker — their same-file overlap is
        # intentional and must NOT trip the advisory.
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "big.ts").touch()
        plan = self._plan([
            {"id": "test-001-r1", "title": "region 1",
             "success_criteria_seed": "x",
             "repo": "app", "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "test-001",
             "depends_on": [], "size": "small"},
            {"id": "test-001-r2", "title": "region 2",
             "success_criteria_seed": "y",
             "repo": "app", "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "test-001",
             "depends_on": [], "size": "small"},
        ])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("INTRA_DOMAIN_OVERLAP" in i for i in issues)

    def test_intra_domain_overlap_still_warns_on_mixed_cluster(self, leerie, tmp_path):
        # A cluster child plus an UNRELATED subtask on the same file is an
        # accidental overlap, not a coherent cluster — the advisory still fires.
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "big.ts").touch()
        plan = self._plan([
            {"id": "test-001-r1", "title": "region 1",
             "success_criteria_seed": "x",
             "repo": "app", "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "test-001",
             "depends_on": [], "size": "small"},
            {"id": "test-009", "title": "unrelated",
             "success_criteria_seed": "z",
             "repo": "app", "files_likely_touched": ["src/big.ts"],
             "depends_on": [], "size": "small"},
        ])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("INTRA_DOMAIN_OVERLAP" in i for i in issues)

    def test_protected_path(self, leerie, tmp_path):
        plan = self._plan([{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app", "files_likely_touched": [".leerie/state.json"],
            "depends_on": [], "size": "small",
        }])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("PROTECTED_PATH" in i for i in issues)

    @pytest.mark.covers(
        "check:the-orchestrator-does-not-trust-a-worker-s-confidence-score-at")
    def test_intra_domain_cycle(self, leerie, tmp_path):
        plan = self._plan([
            {"id": "test-001", "title": "a",
             "success_criteria_seed": "x",
             "depends_on": ["test-002"], "size": "small"},
            {"id": "test-002", "title": "b",
             "success_criteria_seed": "y",
             "depends_on": ["test-001"], "size": "small"},
        ])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert any("INTRA_DOMAIN_CYCLE" in i for i in issues)

    @pytest.mark.covers(
        "check:the-orchestrator-does-not-trust-a-worker-s-confidence-score-at")
    def test_no_cycle_when_linear(self, leerie, tmp_path):
        plan = self._plan([
            {"id": "test-001", "title": "a",
             "success_criteria_seed": "x",
             "depends_on": [], "size": "small"},
            {"id": "test-002", "title": "b",
             "success_criteria_seed": "y",
             "depends_on": ["test-001"], "size": "small"},
        ])
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("INTRA_DOMAIN_CYCLE" in i for i in issues)

    # G3 — decomposition_quality is demoted to an advisory self-report: it is
    # retained in the schema but NO LONGER gates. The independent fit_judge is
    # the authoritative decomposition gate (DESIGN §5½).
    def test_low_decomposition_quality_does_not_gate(self, leerie, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "foo.ts").touch()
        plan = {"subtasks": [{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app", "files_likely_touched": ["src/foo.ts"],
            "depends_on": [], "size": "small"}],
            "status": "ready", "domain": "testing",
            # decomposition_quality below the 9.0 gate, task_understanding above
            "confidence": _conf(task_understanding=9.5,
                                decomposition_quality=2.0)}
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("decomposition_quality" in i for i in issues)

    # feat-003 — task_understanding is likewise demoted to an advisory
    # self-report: the independent task_coverage_judge
    # (phase_planning_coverage_gate) is now the authoritative coverage gate
    # (DESIGN §8), removing the planner's self-grading bias.
    def test_low_task_understanding_does_not_gate(self, leerie, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "foo.ts").touch()
        plan = {"subtasks": [{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app", "files_likely_touched": ["src/foo.ts"],
            "depends_on": [], "size": "small"}],
            "status": "ready", "domain": "testing",
            "confidence": _conf(task_understanding=2.0,
                                decomposition_quality=9.5)}
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("task_understanding" in i for i in issues)


# --- instruction-adherence gate: advisory-vs-gating split --------------- #
#
# Mirrors the G3 decomposition_quality / task_understanding does-not-gate
# pair above (both axes advisory; the task_coverage_judge gates), but for
# the instruction-adherence gate (DESIGN:
# instruction-adherence is code-enforced, sibling to §12). The deterministic
# floor (check_prescribed_command_coverage) is a SEPARATE function from
# check_planner_output — it is wired into phase_adherence_gate, not into the
# planner check loop — so these tests assert the OUTCOME (a prescribed,
# uncovered command gates; a goal-only task never gates) rather than
# asserting against a specific confidence axis name, per the investigation
# note that the exact wiring choice must not be baked into the test.
class TestAdherenceGateAdvisoryVsGating:
    def test_prescribed_cmd_unrun_gates(self, leerie):
        """A prescribed command with no covering subtask is a gating
        issue — the deterministic floor is the PRIMARY, always-enforced
        layer of the instruction-adherence gate."""
        prescribed = {
            "is_prescribed": True,
            "commands": ["recon browser", "recon generate"],
            "forbid_manual": True,
            "evidence": "your ONLY job is to run recon browser then "
                        "recon generate",
        }
        subtasks = [{"id": "feat-001", "runs_commands": ["write contract.ts"]}]
        issues = leerie.check_prescribed_command_coverage(prescribed, subtasks)
        assert any("PRESCRIBED_CMD_UNRUN" in i for i in issues)

    def test_goal_only_task_does_not_gate(self, leerie):
        """A goal-only task (no prescribed procedure) never gates — the
        floor is silent by construction, guarding the ~90% ordinary-task
        case against false positives."""
        prescribed = {"is_prescribed": False, "commands": []}
        subtasks = [{"id": "feat-001", "runs_commands": []}]
        issues = leerie.check_prescribed_command_coverage(prescribed, subtasks)
        assert not any("PRESCRIBED_CMD_UNRUN" in i for i in issues)

    def test_covered_prescribed_command_does_not_gate(self, leerie):
        """A prescribed command that some subtask's runs_commands does
        cover must not gate — the floor only fires on a genuine gap."""
        prescribed = {
            "is_prescribed": True,
            "commands": ["recon generate"],
            "forbid_manual": True,
            "evidence": "explicit procedure",
        }
        subtasks = [{"id": "feat-001", "runs_commands": ["run recon generate"]}]
        issues = leerie.check_prescribed_command_coverage(prescribed, subtasks)
        assert not any("PRESCRIBED_CMD_UNRUN" in i for i in issues)

    def test_check_planner_output_carries_no_separate_adherence_axis(
            self, leerie, tmp_path):
        """check_planner_output itself has no self-reported adherence axis
        to demote to advisory (unlike decomposition_quality) — the gate
        lives entirely in the independent, always-enforced floor above.
        A clean plan with no prescribed_procedure at all must not surface
        any PRESCRIBED_CMD_UNRUN-shaped issue from check_planner_output."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "foo.ts").touch()
        plan = {"subtasks": [{
            "id": "test-001", "title": "t",
            "success_criteria_seed": "check",
            "repo": "app", "files_likely_touched": ["src/foo.ts"],
            "depends_on": [], "size": "small"}],
            "status": "ready", "domain": "testing",
            "confidence": _conf(task_understanding=9.5,
                                decomposition_quality=9.5)}
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("PRESCRIBED_CMD_UNRUN" in i for i in issues)


# --- check_reconciler_output -------------------------------------------- #

class TestCheckReconcilerOutput:
    def _plans_with_provides(self, tags):
        return [{"subtasks": [{"id": "feat-001", "provides": tags}]}]

    def test_clean(self, leerie):
        output = {"renames": [], "added_subtasks": [],
                  "confidence": _conf(reconciliation=9.0)}
        plans = self._plans_with_provides(["tag-a"])
        assert leerie.check_reconciler_output(output, plans, roots={}) == []

    def test_rename_to_nowhere(self, leerie):
        output = {"renames": [{"sid": "x", "from": "a", "to": "ghost"}],
                  "added_subtasks": []}
        plans = self._plans_with_provides(["tag-a"])
        issues = leerie.check_reconciler_output(output, plans, roots={})
        assert any("RENAME_TO_NOWHERE" in i for i in issues)

    def test_rename_to_existing_clean(self, leerie):
        output = {"renames": [{"sid": "x", "from": "a", "to": "tag-a"}],
                  "added_subtasks": [],
                  "confidence": _conf(reconciliation=9.0)}
        plans = self._plans_with_provides(["tag-a"])
        assert leerie.check_reconciler_output(output, plans, roots={}) == []

    def test_bad_prefix(self, leerie):
        output = {"renames": [],
                  "added_subtasks": [{"id": "zz-001", "depends_on": []}]}
        issues = leerie.check_reconciler_output(output, [{"subtasks": []}], roots={})
        assert any("BAD_PREFIX" in i for i in issues)

    def test_self_dep(self, leerie):
        output = {"renames": [],
                  "added_subtasks": [{"id": "feat-001",
                                      "depends_on": ["feat-001"]}]}
        issues = leerie.check_reconciler_output(output, [{"subtasks": []}], roots={})
        assert any("SELF_DEP" in i for i in issues)


# --- check_provision_output --------------------------------------------- #

class TestCheckProvisionOutput:
    def test_clean(self, leerie, tmp_path):
        (tmp_path / "pnpm-lock.yaml").touch()
        result = {"recipe": [{"kind": "install",
                               "command": ["pnpm", "install"],
                               "working_dir": "."}],
                  "confidence": _conf(recipe_correctness=9.0)}
        assert leerie.check_provision_output(result, tmp_path) == []

    def test_wrong_pm(self, leerie, tmp_path):
        (tmp_path / "pnpm-lock.yaml").touch()
        result = {"recipe": [{"kind": "install",
                               "command": ["npm", "install"],
                               "working_dir": "."}]}
        issues = leerie.check_provision_output(result, tmp_path)
        assert any("WRONG_PM" in i for i in issues)

    def test_missing_workdir(self, leerie, tmp_path):
        result = {"recipe": [{"kind": "install",
                               "command": ["pip", "install"],
                               "working_dir": "nonexistent"}]}
        issues = leerie.check_provision_output(result, tmp_path)
        assert any("MISSING_WORKDIR" in i for i in issues)

    def test_empty_recipe_with_lockfile(self, leerie, tmp_path):
        (tmp_path / "package-lock.json").touch()
        result = {"recipe": []}
        issues = leerie.check_provision_output(result, tmp_path)
        assert any("EMPTY_RECIPE" in i for i in issues)

    def test_empty_recipe_no_lockfile(self, leerie, tmp_path):
        result = {"recipe": [],
                  "confidence": _conf(recipe_correctness=9.5)}
        assert leerie.check_provision_output(result, tmp_path) == []


# --- check_overlap_judge_output ----------------------------------------- #

class TestCheckOverlapJudgeOutput:
    def _plans(self):
        return [{"subtasks": [
            {"id": "feat-001", "provides": ["tag-a"],
             "repo": "app", "files_likely_touched": ["src/a.ts"]},
            {"id": "refactor-001", "provides": [],
             "repo": "app", "files_likely_touched": ["src/b.ts"]},
        ]}]

    def test_clean(self, leerie, tmp_path):
        output = {"collisions": [],
                  "confidence": _conf(judgment=9.0)}
        assert leerie.check_overlap_judge_output(
            output, self._plans(), tmp_path) == []

    def test_no_file_overlap(self, leerie, tmp_path):
        output = {"collisions": [{
            "a_sid": "feat-001", "b_sid": "refactor-001",
            "artifact": "some thing", "resolution": "merge",
            "reason": "overlap"}]}
        issues = leerie.check_overlap_judge_output(
            output, self._plans(), tmp_path)
        assert any("NO_FILE_OVERLAP" in i for i in issues)

    def test_drop_breaks_graph(self, leerie, tmp_path):
        plans = [{"subtasks": [
            {"id": "feat-001", "provides": ["needed-tag"],
             "repo": "app", "files_likely_touched": ["src/a.ts"],
             "requires": []},
            {"id": "feat-002", "provides": [],
             "repo": "app", "files_likely_touched": ["src/a.ts"],
             "requires": [{"tag": "needed-tag", "extent": "in_plan"}]},
        ]}]
        output = {"collisions": [{
            "a_sid": "feat-001", "b_sid": "feat-002",
            "artifact": "src/a.ts", "resolution": "drop_a",
            "reason": "superseded"}]}
        issues = leerie.check_overlap_judge_output(
            output, plans, tmp_path)
        assert any("DROP_BREAKS_GRAPH" in i for i in issues)

    def test_spurious_cofile_collision_flagged(self, leerie, tmp_path):
        """A P1 sub-file split's region siblings share a _cofile_cluster —
        an `unresolvable` verdict between them is always wrong (DESIGN
        §5½ *Sub-file*) and must be flagged regardless of the judge's
        free-text reasoning."""
        plans = [{"subtasks": [
            {"id": "feat-002-r1", "repo": "app",
             "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "feat-002"},
            {"id": "feat-002-r2", "repo": "app",
             "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "feat-002"},
        ]}]
        output = {"collisions": [{
            "a_sid": "feat-002-r1", "b_sid": "feat-002-r2",
            "artifact": "src/big.ts", "resolution": "unresolvable",
            "reason": "identical intents"}]}
        issues = leerie.check_overlap_judge_output(
            output, plans, tmp_path)
        assert any("SPURIOUS_COFILE_COLLISION" in i for i in issues)

    def test_spurious_cofile_collision_not_flagged_for_different_clusters(
            self, leerie, tmp_path):
        """A genuine collision between subtasks in DIFFERENT (or absent)
        _cofile_cluster groups must still be reported — the check must
        not over-suppress an accidental same-file overlap."""
        plans = [{"subtasks": [
            {"id": "feat-002-r1", "repo": "app",
             "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "feat-002"},
            {"id": "refactor-009", "repo": "app",
             "files_likely_touched": ["src/big.ts"]},
        ]}]
        output = {"collisions": [{
            "a_sid": "feat-002-r1", "b_sid": "refactor-009",
            "artifact": "src/big.ts", "resolution": "unresolvable",
            "reason": "genuine conflict"}]}
        issues = leerie.check_overlap_judge_output(
            output, plans, tmp_path)
        assert not any("SPURIOUS_COFILE_COLLISION" in i for i in issues)

    def test_spurious_cofile_collision_ignores_non_unresolvable(
            self, leerie, tmp_path):
        """The check only fires on `unresolvable` — a `merge`/`drop_a`/
        `drop_b` resolution between cluster siblings is not the failure
        mode this guards against (an unresolvable die() is)."""
        plans = [{"subtasks": [
            {"id": "feat-002-r1", "repo": "app",
             "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "feat-002"},
            {"id": "feat-002-r2", "repo": "app",
             "files_likely_touched": ["src/big.ts"],
             "_cofile_cluster": "feat-002"},
        ]}]
        output = {"collisions": [{
            "a_sid": "feat-002-r1", "b_sid": "feat-002-r2",
            "artifact": "src/big.ts", "resolution": "merge",
            "reason": "unrelated"}]}
        issues = leerie.check_overlap_judge_output(
            output, plans, tmp_path)
        assert not any("SPURIOUS_COFILE_COLLISION" in i for i in issues)


# --- check_implementer_output ------------------------------------------ #

class TestCheckImplementerOutput:
    # A `complete` result is no longer clean without production_evidence
    # (DESIGN §9 *Evidence must be production-grounded*), so the two
    # expects-empty tests below carry it. That is the contract change, not
    # test noise: an implementer that never ran its own new path against
    # real repo state is exactly what run fa979580 shipped four times.
    # check_production_evidence's own branches are covered in
    # tests/test_production_evidence.py.
    _EVIDENCE = {"exercised": True, "how": "pytest -k foo",
                 "observed": "2 passed"}

    def test_clean(self, leerie):
        result = {"status": "complete",
                  "criteria_results": [
                      {"criterion": "test passes", "met": True}],
                  "production_evidence": self._EVIDENCE}
        subtask = {"files_likely_touched": ["src/foo.ts"]}
        assert leerie.check_implementer_output(
            result, subtask, {"src/foo.ts"}) == []

    def test_clean_result_without_evidence_is_gated(self, leerie):
        """Anti-vacuity partner to `test_clean`: strip only the evidence
        from an otherwise-clean result and the gate must fire, or the
        addition above is decorative."""
        result = {"status": "complete", "criteria_results": [
            {"criterion": "test passes", "met": True}]}
        subtask = {"files_likely_touched": ["src/foo.ts"]}
        issues = leerie.check_implementer_output(
            result, subtask, {"src/foo.ts"})
        assert any("NO_PRODUCTION_EVIDENCE" in i for i in issues)

    def test_no_planned_files_touched(self, leerie):
        result = {"status": "complete"}
        subtask = {"files_likely_touched": ["src/foo.ts"]}
        issues = leerie.check_implementer_output(
            result, subtask, {"src/bar.ts"})
        assert any("NO_PLANNED_FILES_TOUCHED" in i for i in issues)

    def test_unmet_criterion(self, leerie):
        result = {"status": "complete", "criteria_results": [
            {"criterion": "test passes", "met": False}]}
        subtask = {}
        issues = leerie.check_implementer_output(
            result, subtask, set())
        assert any("UNMET_CRITERION" in i for i in issues)

    def test_non_dict_subtask_raises_rather_than_silently_passing(self, leerie):
        """The valuable half of this hardening — and it guards a FIX, not a bug.

        The function already fails loudly on a non-dict `subtask`. The hazard
        is the tempting "fix": `subtask = subtask or {}`. Measured, an empty
        dict yields an empty `planned`, so `NO_PLANNED_FILES_TOUCHED` can
        never fire — a caller's mistake would silently disable a check
        instead of announcing itself, which is the inert-mechanism class
        DESIGN §9 exists to prevent. This test fails against that change and
        passes against the raise, which is the only reason it is here.
        """
        for bad in (None, "feat-001", ["feat-001"], 3):
            with pytest.raises(TypeError, match="must be a dict"):
                leerie.check_implementer_output(
                    {"status": "complete"}, bad, {"src/foo.ts"})

    def test_empty_subtask_dict_is_accepted_and_silent(self, leerie):
        """Anti-vacuity partner: `{}` is a LEGITIMATE input (a subtask spec
        file that does not exist yet), so the guard must reject non-dicts
        without rejecting the empty dict the real call site can produce."""
        assert leerie.check_implementer_output(
            {"status": "complete",
             "production_evidence": self._EVIDENCE}, {}, {"src/foo.ts"}) == []

    def test_no_criteria_is_ok(self, leerie):
        result = {"status": "complete",
                  "production_evidence": self._EVIDENCE}
        assert leerie.check_implementer_output(
            result, {}, {"src/foo.ts"}) == []


# --- _confidence_issues (deleted) ---------------------------------------- #

class TestConfidenceIssuesDeleted:
    """`_confidence_issues` computed a LOW_CONFIDENCE issue from a worker's
    own self-reported score. Every gate that consumed it was replaced by an
    independent adversarial verifier (DESIGN §8) — after which
    IMPLEMENTATION.md recorded that it had "zero remaining callers", but the
    function itself was left behind along with these unit tests, which were
    the only thing still calling it.

    A self-score is exactly what leerie does not gate on, so this must not
    come back by accident: an unused helper is an invitation to wire it up.
    The absence-of-callers guards in
    `tests/test_phase_planning_coverage_gate.py` and
    `tests/test_integrate_wave_judge_gate.py` remain, and are stronger now
    that there is no function to call."""

    def test_function_is_gone(self, leerie):
        assert not hasattr(leerie, "_confidence_issues")

    def test_no_worker_gates_on_its_own_confidence(self, leerie):
        """The property the deletion protects, asserted directly rather
        than through the helper's absence.

        Comments are stripped first: `check_overlap_judge_output` carries a
        comment explaining why the LOW_CONFIDENCE threshold was removed, and
        a naive substring test reads that explanation as the defect it
        documents."""
        import ast
        import inspect
        for fn in (leerie.check_planner_output,
                   leerie.check_integrator_output,
                   leerie.check_overlap_judge_output):
            tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            emitted = {
                n.value for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            }
            assert not any("LOW_CONFIDENCE" in s for s in emitted), (
                f"{fn.__name__} emits a LOW_CONFIDENCE issue — no gate may "
                "rest on a worker's score for its own output")


# --- LOW_CONFIDENCE in check functions ---------------------------------- #

class TestLowConfidenceGating:
    def test_classifier_self_score_does_not_gate(self, leerie, tmp_path):
        """DESIGN §8: the classifier's `classification` self-score is NO
        LONGER a gating axis — the independent classification_judge is the
        authoritative gate. A low self-score must NOT produce LOW_CONFIDENCE."""
        result = {"categories": ["testing"], "questions": [],
                  "confidence": _conf(classification=2.0)}
        issues = leerie.check_classifier_output(result, tmp_path)
        assert not any("LOW_CONFIDENCE" in i for i in issues)

    def test_planner_self_score_does_not_gate(self, leerie, tmp_path):
        """DESIGN §8: the planner's `task_understanding` self-score is NO
        LONGER a gating axis — the independent task_coverage_judge
        (phase_planning_coverage_gate) is the authoritative gate. A low
        self-score must NOT produce LOW_CONFIDENCE."""
        plan = {"subtasks": [], "status": "ready", "domain": "testing",
                "confidence": _conf(task_understanding=2.0,
                                    decomposition_quality=9.5)}
        issues = leerie.check_planner_output(plan, tmp_path, "testing")
        assert not any("LOW_CONFIDENCE" in i for i in issues)

    def test_reconciler_self_score_does_not_gate(self, leerie):
        """DESIGN §8: the reconciler's `reconciliation` self-score is NO
        LONGER a gating axis — the deterministic check_plan_wiring + the
        independent wiring_judge are authoritative. Low self-score must NOT
        produce LOW_CONFIDENCE."""
        output = {"renames": [], "added_subtasks": [],
                  "confidence": _conf(reconciliation=2.0)}
        issues = leerie.check_reconciler_output(
            output, [{"subtasks": []}], roots={})
        assert not any("LOW_CONFIDENCE" in i for i in issues)

    def test_overlap_judge_self_score_does_not_gate(self, leerie, tmp_path):
        """DESIGN §8: the overlap judge's `judgment` self-score is NO LONGER
        a gating axis — this worker is already the independent adversarial
        check, so its own deterministic validators (PHANTOM_ARTIFACT,
        NO_FILE_OVERLAP, DROP_BREAKS_GRAPH, DUPLICATE_PAIR) are
        authoritative. A low self-score with otherwise-clean output must
        NOT produce LOW_CONFIDENCE."""
        output = {"collisions": [],
                  "confidence": _conf(judgment=1.0)}
        issues = leerie.check_overlap_judge_output(
            output, [{"subtasks": []}], tmp_path)
        assert not any("LOW_CONFIDENCE" in i for i in issues)

    def test_provision_self_score_does_not_gate(self, leerie, tmp_path):
        """DESIGN §8: the provision worker's `recipe_correctness` self-score
        is NO LONGER a gating axis — the independent provision_judge is
        authoritative. A recipe with content but a low self-score must NOT
        produce LOW_CONFIDENCE (empty recipe with lockfiles is a separate
        mechanical EMPTY_RECIPE check; tmp_path has no lockfiles)."""
        result = {"recipe": [{"kind": "install", "command": ["true"],
                              "working_dir": "."}],
                  "confidence": _conf(recipe_correctness=2.0)}
        issues = leerie.check_provision_output(result, tmp_path)
        assert not any("LOW_CONFIDENCE" in i for i in issues)

    # feat-006 — integrator's resolution self-score is demoted to an advisory
    # self-report: the independent integration_judge (in integrate_wave) is now
    # the authoritative behavioral-integration gate (DESIGN §8), removing the
    # integrator's self-grading bias.
    def test_integrator_low_resolution_does_not_gate(self, leerie):
        result = {"confidence": _conf(resolution=7.5)}
        issues = leerie.check_integrator_output(result)
        assert not any("resolution" in i.lower() for i in issues)
        assert not any("LOW_CONFIDENCE" in i for i in issues)

    def test_integrator_clean(self, leerie):
        result = {"confidence": _conf(resolution=9.0)}
        assert leerie.check_integrator_output(result) == []
