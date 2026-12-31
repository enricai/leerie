"""The falsifier ships the prompt and payload bench Q2 F+ measured (DESIGN §8
*What ships is what was measured*): the frozen `falsifier_prompt.md` +
`fplus_addendum.md`, verbatim but for the listed edits, and the frozen
user prompt line for line. The Q2 numbers describe only that text, so any
other edit must first be listed in DESIGN — and this pin updated with it."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# sha256 of the frozen falsifier_prompt.md + fplus_addendum.md, concatenated
# as the bench's fplus.py did (bench q2/fp/frozen, 2026-10-26T18:06).
FROZEN_SHA256 = (
    "2e6bbf4db44f68a3132ec1452a6c0e21170914e5d549993e78709586950923df")


# DESIGN §8 *What ships is what was measured*, item 1 (#1384): the leads are
# the self-check's, read at the paths the input lists and run by its command,
# never a copy under a leads directory the repository's runner may not
# collect. Not benched.
F_PLUS_LEADS = """  work, copied read-only under `.q2ctx/acceptance/`. You may read and run them to find where the
  finished tree misbehaves. They are leads only: never report one of them (or a copy) as your probe,
  and never assert anything they assert that the ITEM does not itself state. Your probe is a new file
  outside `.q2ctx/`.
"""
SELFCHECK_LEADS = """  work, copied read-only to the paths your input lists, outside your working directory. You may read
  them, and run them with the self-check command your shell notice names (it places each set at its
  repository paths in a copy of your working directory, as leerie runs them), to find where the
  finished tree misbehaves. They are leads only: never report one of them (or a copy) as your probe,
  and never assert anything they assert that the ITEM does not itself state. Your probe is a new file
  in your working directory.
"""

# Step 1 as F+ froze it, and as bench SW measured it with the item's parts
# (DESIGN §8 *The falsifier gets the item whole*).
F_PLUS_STEP_1_TAIL = """   Quote the exact span of the item text that states it (`item_span_quote`,
   copied character-for-character from the item)."""
SW_STEP_1_TAIL = """   When the item carries `parts`, each part is one thing it requires, and
   the item is not delivered when any part is not; a part that covers many
   places ("every page", "all the strings", "each caller") is not delivered
   when any one of those places falls short. Quote the exact span of the
   item text that states it (`item_span_quote`, copied
   character-for-character from the item's sentence or from one of its
   parts)."""
# DESIGN §8 *What ships is what was measured*, item 8 (#660, #1385, #1387):
# the Output lines naming what a sample conceded, and the part its assertion
# tests, as data. Not benched.
CONCESSION_OUTPUT_LINES = """- `observed_deviation`: what the finished tree does that differs from the
  item's own words, as you observed it ("" if you observed none)
- `untested_scope`: each span of the item text that a probe through a
  public entry point could assert and yours did not, as `span_quote`, the
  span copied verbatim, and `part`, the item's part it lies in, copied
  exactly from its `parts` ("" when the item lists none) ([] if none)
- `item_part`: the item's part your assertion tests, copied exactly from
  its `parts` ("" when the item lists none)
"""

# DESIGN §8 *What ships is what was measured*, item 9 (#699, #760): the three
# Output lines naming the sample's reading, as data. Not benched.
READING_OUTPUT_LINES = """- `stated_by`: each OTHER REQUIRED ITEM whose words state the behaviour
  your probe asserts, as `item_index`, `item_quote`, the span of that
  item copied verbatim, and `part`, that item's part the span lies in,
  copied exactly from its `parts` ("" when it lists none) ([] if none)
- `reading_settled`: true when the words that state the behaviour your
  probe asserts (the item's own, and every item in `stated_by`) settle it;
  false when they leave it open and your probe picks one of the readings
  they allow (a value given only as an example, a case none of them
  mentions either way)
- `conflicts_with`: each OTHER REQUIRED ITEM whose stated behaviour cannot
  hold together with what your probe asserts, as `item_index` and
  `item_quote`, the span of that item copied verbatim ([] if none)
"""

# DESIGN §8 *What ships is what was measured*, item 11 (#1506): the Output
# line naming each limit the probe chose for words the item leaves open.
# Not benched.
CHOSEN_LIMITS_OUTPUT_LINES = """- `chosen_limits`: each limit your probe asserts that the item's words do
  not state — a number, size, count or duration you picked for words such
  as "within seconds", "quickly" or "small" — as `line_quote`, the probe
  line that sets it, copied verbatim (it must occur once in your probe);
  `limit_quote`, the limit exactly as written in that line; `item_quote`,
  the item's words it reads, copied verbatim; and `stricter_limit`, a
  stricter value of the same kind, written as it would replace
  `limit_quote` in that line, that the same words still plainly allow — one
  a change that removes the cause of the deviation would still meet, while
  a value moved only just across your limit would not. A limit the item
  states, in any unit, is not chosen: leave it out ([] if none)
"""

# DESIGN §8 *What ships is what was measured*, item 10 (#929): step 2's
# discard sentence describes the coupling rule as code applies it. Not
# benched.
F_PLUS_DISCARD_BULLET = """   - Do NOT read source or documentation files as text in the probe (no
     file reads or grep of source/docs), do NOT evaluate code text (eval,
     `new Function`, vm, dynamic import of a computed path), and do NOT
     import a symbol that only tests use. A probe doing any of these is
     discarded automatically.
"""
COUPLING_DISCARD_BULLET = """   - Do NOT read source or documentation files as text in the probe (no
     file reads or grep of source/docs), do NOT evaluate code text (eval,
     `new Function`, vm, dynamic import of a computed path) other than the
     script the code under test hands a fake you pass it, and do NOT
     import from a production module a symbol that only tests use. A probe
     doing any of these is discarded automatically. A fake that runs the
     script the code hands it, as the existing tests' fakes do, and the
     test doubles and helpers the existing tests import are fine.
"""


def test_system_prompt_is_the_frozen_one_but_for_the_listed_edits(leerie):
    """The frozen F+ text but for the leads sentence (#1384), bench SW's step-1
    sentence on the item's parts, the concession Output lines, the
    reading Output lines, the chosen-limits Output line (#1506) and the
    coupling discard sentence (#929) — each
    edit present exactly once."""
    shipped = (ROOT / "prompts" / "falsifier.md").read_text()
    assert shipped.count(SELFCHECK_LEADS) == 1
    assert shipped.count(SW_STEP_1_TAIL) == 1
    assert shipped.count(CONCESSION_OUTPUT_LINES) == 1
    assert shipped.count(READING_OUTPUT_LINES) == 1
    assert shipped.count(COUPLING_DISCARD_BULLET) == 1
    assert shipped.count(CHOSEN_LIMITS_OUTPUT_LINES) == 1
    frozen = (shipped.replace(SELFCHECK_LEADS, F_PLUS_LEADS)
              .replace(SW_STEP_1_TAIL, F_PLUS_STEP_1_TAIL)
              .replace(CONCESSION_OUTPUT_LINES, "")
              .replace(READING_OUTPUT_LINES, "")
              .replace(CHOSEN_LIMITS_OUTPUT_LINES, "")
              .replace(COUPLING_DISCARD_BULLET, F_PLUS_DISCARD_BULLET))
    assert hashlib.sha256(frozen.encode()).hexdigest() == FROZEN_SHA256


def _benched(task, item, own, stat, ctx, refs, parts):
    """fplus.py's user prompt (frozen), with the item already mapped."""
    return "\n".join([
        "TASK:", task, "", "Files the task references:",
        *[f"- {r}" for r in refs], "",
        "THE ITEM TO CHECK:", json.dumps(item, indent=1), "",
        f"START COMMIT of this run: {own}. Diff stat of the run's own "
        f"changes (`git diff {own}..HEAD`):",
        stat[-12000:] or "(empty)", "",
        ("HELD-OUT ACCEPTANCE FILES of this run (read-only leads):\n"
         + "\n".join(f"- {x}" for x in ctx[:60]))
        if ctx else "HELD-OUT ACCEPTANCE FILES: none for this run.", "",
        ("A REVIEWER'S OPEN PARTS for this item (hypotheses to test by "
         "execution):\n" + json.dumps(parts, indent=1)[:6000])
        if parts else "", "",
        "Your working directory is a disposable copy of the FINISHED tree. "
        "Try to demonstrate this item is NOT delivered per your rules, and "
        "return the JSON object per your schema."])


def test_an_items_parts_ride_in_the_item_and_nothing_else_moves(leerie):
    """Bench SW's one input edit: the item's classifier parts, in order,
    inside THE ITEM TO CHECK; every other line is F+'s."""
    parts = ["the sum is returned", "every caller gets the sum"]
    got = leerie._falsifier_user_prompt(
        "Fix add.", {"item": "add returns the sum", "span": "task ¶2",
                     "parts": [*parts, 7, " "]},
        "abc123", "", [], [], [])
    assert got == _benched(
        "Fix add.", {"item": "add returns the sum", "source_ref": "task ¶2",
                     "parts": parts}, "abc123", "", [], [], [])


def test_user_prompt_is_the_frozen_one(leerie):
    item = {"item": "add returns the sum", "source_ref": "task ¶2"}
    parts = [{"requirement": "sum", "status": "unmet"}]
    for refs, ctx, prt, stat in (
            ([], [], [], ""),
            (["docs/spec.md"], ["/run/selfcheck/s/sets/set-1/a.test.ts"],
             parts, " src/add.ts | 2 +-\n")):
        got = leerie._falsifier_user_prompt(
            "Fix add.", {"item": item["item"], "span": item["source_ref"]},
            "abc123", stat, ctx, refs, prt)
        assert got == _benched("Fix add.", item, "abc123", stat, ctx, refs,
                               prt)
