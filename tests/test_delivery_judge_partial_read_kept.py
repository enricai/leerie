"""A delivery judge read refused at its budget bound in some packs keeps the
verdicts its other packs reached (`_delivery_judge_read_kept`, DESIGN §13
*Judging cannot spend the budget the fixing rounds need*; #1195).

Executed on the real function over reads that return or raise as
`_delivery_judge_unmet` does.
"""
from __future__ import annotations

import asyncio

import pytest

UNMET = [{"item_index": 1, "evidence": "still adds", "by": ["judge"]},
         {"item_index": 3, "evidence": "probe fails", "by": ["falsifier"]}]
CONTRACT = {"verdict": "unmet", "evidence": "the contract still breaks"}


def _refused(leerie, partial):
    async def read():
        raise leerie.DeliveryJudgeBudgetExceeded(
            "bound", calls=9, bound=8.0, partial=partial, refused=[2, 4])
    return read()


@pytest.mark.parametrize("contract", [CONTRACT, None])
def test_a_partial_read_keeps_what_its_packs_answered(leerie, contract):
    got = asyncio.run(leerie._delivery_judge_read_kept(
        _refused(leerie, (UNMET, 5, contract)), "final", True))
    assert got == (UNMET, 5, contract)


def test_a_refused_enumerator_is_a_crashed_gate(leerie):
    with pytest.raises(leerie.DeliveryJudgeBudgetExceeded) as e:
        asyncio.run(leerie._delivery_judge_read_kept(
            _refused(leerie, None), "final", False))
    assert e.value.partial is None


def test_a_whole_read_is_returned_as_it_is(leerie):
    async def read():
        return UNMET, 3, CONTRACT
    assert asyncio.run(leerie._delivery_judge_read_kept(
        read(), "recheck", True)) == (UNMET, 3, CONTRACT)
