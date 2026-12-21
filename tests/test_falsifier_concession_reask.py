"""A falsifier sample that concedes the item is re-asked (DESIGN §8 *One
re-ask*, #660).

Measured (#660): samples that wrote and ran a probe answered
`could_not_demonstrate` while their own `reason` said the tree splits the
item's quoted literal, or that part of the item's scope went untested; code
re-asked only a sample with no probe, so the items read met. The concession
is now data (`observed_deviation`, `untested_scope`), and a
`could_not_demonstrate` reporting either is resumed once with a note that
quotes it back — through the real `_run_delivery_detection` path."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from tests.test_delivery_detection import (EFFORTS, ITEMS, MODELS,
                                           PASSING_PROBE_SRC, R24_PY_HEREDOC,
                                           R24_PY_PROBE, _claim, _demonstrate,
                                           _detection_env, _falsifier_stub,
                                           _tool, _write_log)

DEVIATION = ("the captures are recorded as skippedReason \"<reason> "
             "(retry-after N s)\", not the item's contiguous string")
# The item lists no parts, so every span lies in part 0 ("").
UNTESTED = [{"part": "", "span_quote": "image and other asset responses"}]
BLANK = {"part": "", "span_quote": ""}


def _one_item_env(leerie, tmp_path, monkeypatch):
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          k=1)
    st.data["required_items"] = [ITEMS[0]]
    st.save()
    return st, caps


def _ran_a_passing_probe(leerie, st, kw, session="sess-9"):
    """What the #660 samples did: a probe written and run in one heredoc."""
    lane = Path(kw["cwd"])
    (lane / "probe_x").mkdir(exist_ok=True)
    (lane / R24_PY_PROBE).write_text(PASSING_PROBE_SRC)
    _write_log(leerie._worker_log_path(st.run_dir, kw["sid"], "falsifier"),
               [_tool("Bash", {"command": R24_PY_HEREDOC}, session=session)])


def _detect(leerie, st, caps, monkeypatch, behave):
    calls = _falsifier_stub(leerie, monkeypatch, st, behave)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, MODELS, EFFORTS))
    fc = [c for c in calls if c["schema_key"] == "falsifier"]
    gate = st.data["delivery_gate"]
    smp = gate["items"][0]["falsifier"]["samples"][0]
    return fc, gate, smp


def _cnd(**over) -> dict:
    return _claim(**{"verdict": "could_not_demonstrate", "probe_path": "",
                     "observed_deviation": "", "untested_scope": [], **over})


class TestAConcedingSampleIsReasked:
    def test_an_observed_deviation_is_reasked_and_then_demonstrated(
            self, leerie, tmp_path, monkeypatch):
        st, caps = _one_item_env(leerie, tmp_path, monkeypatch)

        def behave(kw, n):
            if not kw.get("resume_session"):
                _ran_a_passing_probe(leerie, st, kw)
                return _cnd(observed_deviation=DEVIATION)
            return _demonstrate(kw, n)
        fc, gate, smp = _detect(leerie, st, caps, monkeypatch, behave)
        assert [c["sid"] for c in fc] == ["falsifier-i0-s0",
                                          "falsifier-i0-s0-reask"]
        assert fc[1]["resume_session"] == "sess-9"
        assert fc[1]["cwd"] == fc[0]["cwd"]
        # The note is the concession note and quotes the sample's own words
        # back; the missing-probe note is not sent (it ran its probe).
        note = fc[1]["user_prompt"]
        assert note.startswith(leerie.FALSIFIER_CONCESSION_NOTE)
        assert leerie.FALSIFIER_REASK_NOTE not in note
        assert json.loads(note[len(leerie.FALSIFIER_CONCESSION_NOTE):]) == {
            "observed_deviation": DEVIATION, "untested_scope": []}
        assert smp["probe_activity"]["ran"] is True
        assert (smp["reasked"], smp["reask_reasons"]) == (True,
                                                          [["conceded"]])
        assert smp["confirmed"] is True
        # The item no longer reads met.
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]
        assert gate["items"][0]["verdict"] == "unmet"

    def test_an_untested_span_is_reasked(self, leerie, tmp_path,
                                         monkeypatch):
        st, caps = _one_item_env(leerie, tmp_path, monkeypatch)

        def behave(kw, n):
            if not kw.get("resume_session"):
                _ran_a_passing_probe(leerie, st, kw)
                return _cnd(untested_scope=[BLANK, *UNTESTED])
            return _demonstrate(kw, n)
        fc, gate, smp = _detect(leerie, st, caps, monkeypatch, behave)
        assert [c["sid"] for c in fc] == ["falsifier-i0-s0",
                                          "falsifier-i0-s0-reask"]
        # Only the spans a probe is held to are quoted back: a blank one is
        # no span.
        assert json.loads(fc[1]["user_prompt"][
            len(leerie.FALSIFIER_CONCESSION_NOTE):])["untested_scope"] == (
            UNTESTED)
        assert smp["reask_reasons"] == [["conceded"]]
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]

    def test_a_sample_conceding_nothing_is_not_reasked(self, leerie, tmp_path,
                                                       monkeypatch):
        st, caps = _one_item_env(leerie, tmp_path, monkeypatch)

        def behave(kw, n):
            _ran_a_passing_probe(leerie, st, kw)
            return _cnd(observed_deviation="  ", untested_scope=[
                {"part": "", "span_quote": " "}])
        fc, gate, smp = _detect(leerie, st, caps, monkeypatch, behave)
        assert [c["sid"] for c in fc] == ["falsifier-i0-s0"]
        assert (smp["reasked"], smp["reask_reasons"]) == (False, [])
        assert gate["unmet_final"] == []

    def test_a_concession_after_the_probe_reask_is_asked_once_more(
            self, leerie, tmp_path, monkeypatch):
        st, caps = _one_item_env(leerie, tmp_path, monkeypatch)

        def behave(kw, n):
            log = leerie._worker_log_path(st.run_dir, kw["sid"], "falsifier")
            if n == 0:
                # Gave up without writing or running a probe.
                _write_log(log, [_tool("Bash", {"command": "ls"},
                                       session="sess-1")])
                return _cnd()
            if n == 1:
                _write_log(log, [_tool("Bash", {"command": "ls"},
                                       session="sess-2")])
                return _cnd(observed_deviation=DEVIATION)
            return _demonstrate(kw, n)
        fc, gate, smp = _detect(leerie, st, caps, monkeypatch, behave)
        assert [(c["sid"], c.get("resume_session")) for c in fc] == [
            ("falsifier-i0-s0", None),
            ("falsifier-i0-s0-reask", "sess-1"),
            ("falsifier-i0-s0-reask2", "sess-2")]
        assert fc[1]["user_prompt"] == leerie.FALSIFIER_REASK_NOTE
        assert fc[2]["user_prompt"].startswith(
            leerie.FALSIFIER_CONCESSION_NOTE)
        assert smp["reask_reasons"] == [["no_probe"], ["conceded"]]
        assert [u["item_index"] for u in gate["unmet_final"]] == [0]

    def test_each_reason_reasks_at_most_once(self, leerie, tmp_path,
                                             monkeypatch):
        st, caps = _one_item_env(leerie, tmp_path, monkeypatch)

        def behave(kw, n):
            # Never writes a probe, and concedes every time.
            _write_log(leerie._worker_log_path(st.run_dir, kw["sid"],
                                               "falsifier"),
                       [_tool("Bash", {"command": "ls"})])
            return _cnd(observed_deviation=DEVIATION)
        fc, gate, smp = _detect(leerie, st, caps, monkeypatch, behave)
        assert [c["sid"] for c in fc] == ["falsifier-i0-s0",
                                          "falsifier-i0-s0-reask"]
        note = fc[1]["user_prompt"]
        assert note.startswith(leerie.FALSIFIER_REASK_NOTE + "\n\n"
                               + leerie.FALSIFIER_CONCESSION_NOTE)
        assert smp["reask_reasons"] == [["no_probe", "conceded"]]
        # What it conceded stays on the record for an audit.
        assert smp["observed_deviation"] == DEVIATION
        assert gate["unmet_final"] == []


def test_conceded_reads_the_fields_not_the_reason(leerie):
    item = {"item": "the handler retries"}

    def f(res):
        return leerie._falsifier_conceded(
            res, leerie._falsifier_held_scope(res, item, set()))
    cnd = {"verdict": "could_not_demonstrate"}
    span = {"part": "", "span_quote": "y"}
    assert f({**cnd, "observed_deviation": "x", "untested_scope": []}) is True
    assert f({**cnd, "observed_deviation": "", "untested_scope": [span]})
    assert f({**cnd, "observed_deviation": " ", "untested_scope": [
        {"part": "", "span_quote": " "}, {"part": "", "span_quote": ""}],
              "reason": "the tree differs from the item"}) is False
    assert f({**cnd}) is False
    assert f({"verdict": "unmet_demonstrated",
              "observed_deviation": "x"}) is False
    assert f(None) is False
