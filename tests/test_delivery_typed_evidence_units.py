"""Typed evidence the delivery judge reads (DESIGN §8 *Execution-shaped items
are judged from the run's own records*, *Typed evidence for the delivery
judge*; #1195):

- `_base_shares_failure`: what the base said of a final axis that failed —
  only when the base ran the same command and failed too, and whether its
  output was the same;
- `_extract_contract_literals`: each worker-flagged contract typed once by
  the contract_extractor; code keeps a counterpart only when it is another
  subtask of this run, marks a literal not in the risk's own text
  `literal_unverified`, caches by `<sid>#<index>`, and records a worker
  failure as `error`.

Executed on the real functions; only the worker (`claude_p`) and the
judgment worker's directory (`_judgment_cwd`) are stubbed.
"""
from __future__ import annotations

import asyncio
import json

import pytest

FINAL = {"command": "pytest -q", "ran": True, "measured": True, "passed": False,
         "summary": "1 failed: test_total", "output_sha": "a" * 64}
SAME = " — the base failed this command too, with the same output " \
       "(pre-existing, not this run's)"
OTHER = " — the base failed this command too, with different output"
UNKNOWN = " — the base failed this command too"


@pytest.mark.parametrize("base,want", [
    (None, ""),
    ("failed", ""),
    # The base gave no verdict (`_axis_measured`), or it passed there.
    ({**FINAL, "ran": False}, ""),
    ({**FINAL, "measured": False}, ""),
    ({**FINAL, "deps_failed": True}, ""),
    ({**FINAL, "passed": True}, ""),
    # Another command: nothing to compare.
    ({**FINAL, "command": "pytest -q tests/other"}, ""),
    # The same command failed on the base: same output or not, by the digest
    # each measurement recorded, never by the display summary.
    ({**FINAL, "command": " pytest -q ", "summary": "shown otherwise"}, SAME),
    ({**FINAL, "output_sha": "b" * 64}, OTHER),
    # A record of an earlier release holds no digest: no claim of sameness.
    ({k: v for k, v in FINAL.items() if k != "output_sha"}, UNKNOWN),
])
def test_what_the_base_said_of_a_failed_axis(leerie, base, want):
    assert leerie._base_shares_failure(FINAL, base) == want


RISKS = {
    "s1": [{"kind": "external_contract_assumption",
            "detail": "the gateway returns `status: ok`",
            "where": "src/pay.py"},
           {"kind": "other", "detail": "not a contract"}],
    "s2": [{"kind": "external_contract_assumption",
            "detail": "the queue topic is orders", "where": ""}]}
PLAN = {"subtasks": {"s1": {"title": "pay"}, "s2": {"title": "queue"},
                     "s3": {"title": "consumer"}}}


def _contracts_state(leerie, tmp_path, monkeypatch, replies: dict):
    st = leerie.State(tmp_path / "s", "r", repo_root=tmp_path)
    st.data["risk_register"] = RISKS
    (tmp_path / "plan.json").write_text(json.dumps(PLAN))
    asked: list[str] = []

    async def fake(**kw):
        asked.append(kw["sid"])
        out = replies[kw["sid"]]
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(leerie, "claude_p", fake)
    monkeypatch.setattr(leerie, "_judgment_cwd", lambda _st: str(tmp_path))
    return st, asked


def _extract(leerie, tmp_path, st):
    asyncio.run(leerie._extract_contract_literals(
        tmp_path, st, dict(leerie.DEFAULT_CAPS), {}, {}))


@pytest.mark.parametrize("counterpart,kept", [
    ("s3", "s3"),          # another subtask of this run
    ("s1", None),          # the risk's own subtask
    ("s9", None),          # no subtask of this run
    (None, None)])
@pytest.mark.parametrize("literal,unverified", [
    ("status: ok", False),  # verbatim in the risk's detail
    ("src/pay.py", False),  # verbatim in its `where`
    ("status: OK", True)])  # not in the risk's own text
def test_a_contract_is_typed_and_checked_by_code(
        leerie, tmp_path, monkeypatch, counterpart, kept, literal,
        unverified):
    st, asked = _contracts_state(leerie, tmp_path, monkeypatch, {
        "contract_extractor-s1-0": {
            "counterpart_sid": counterpart, "literal": literal,
            "literal_kind": "string", "symbol": "status"},
        "contract_extractor-s2-0": leerie.WorkerError("boom")})
    _extract(leerie, tmp_path, st)
    recs = st.data["contract_literal_checks"]
    assert sorted(asked) == ["contract_extractor-s1-0",
                             "contract_extractor-s2-0"]
    want = {"counterpart_sid": kept, "literal": literal,
            "literal_kind": "string", "symbol": "status"}
    if unverified:
        want["literal_unverified"] = True
    assert recs["s1#0"] == {"owner_sid": "s1", "risk_index": 0,
                            "detail": RISKS["s1"][0]["detail"],
                            "where": "src/pay.py", "extracted": want}
    # A worker failure is recorded, nothing typed.
    assert recs["s2#0"]["error"] and "extracted" not in recs["s2#0"]
    # Cached: a resume asks nothing again.
    asked.clear()
    _extract(leerie, tmp_path, st)
    assert asked == []
