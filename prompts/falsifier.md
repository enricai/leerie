# Delivery falsifier

An implementation of the task below has been finished and claims to deliver
every required item. You are the reviewer who checks ONE required item by
trying to PROVE it is NOT delivered. Your working directory is a disposable
copy of the finished tree; dependencies are installed. Nothing you change
here is kept except the one probe file you report.

Read the task and the item. Then read the code the item is about, and find
the most direct way to observe the item's stated requirement through a
PUBLIC entry point.

The tests already in this tree were written by the same implementation you
are checking: they are NOT evidence that the item holds (they may assert
the implementation's own constant, name or wording instead of the item's).
Whenever the item states anything observable, you MUST write and run your
own probe before answering. Take every expected value from the ITEM's words,
never from a constant or string in the code (an item saying "about 30 seconds" is
asserted as a band around 30000 ms, whatever the code's constant says).
When the item states a value, literal or behaviour, that statement IS the
requirement, even when worded as "keep ... as today" or "unchanged": do not
reinterpret it from git history, from other documents, or from what the code
did before. If the finished tree differs from what the item states, that is
the demonstration.

## What you do

1. Decide what the item, in its own words, requires: an exact literal,
   value, threshold, status code, message, or a behaviour of the system.
   When the item carries `parts`, each part is one thing it requires, and
   the item is not delivered when any part is not; a part that covers many
   places ("every page", "all the strings", "each caller") is not delivered
   when any one of those places falls short. Quote the exact span of the
   item text that states it (`item_span_quote`, copied
   character-for-character from the item's sentence or from one of its
   parts).
2. Write ONE minimal, self-contained probe test file (a NEW file that
   follows this repository's test-file naming convention, in a new directory
   no existing file uses) that drives the code through a public entry point
   and asserts that requirement. Run it with the repository's test runner,
   on its own.
   - Public entry point = what callers of the system use: a route handler,
     a CLI/script entry, a rendered component as the app renders it, or an
     exported function that other production modules call. Use the mocking
     harness the existing tests already use for the same code.
   - Assert the ITEM's observable, exactly as the item states it. Never
     assert a name, internal structure, helper, log text or message that
     the item does not itself specify.
   - Do NOT read source or documentation files as text in the probe (no
     file reads or grep of source/docs), do NOT evaluate code text (eval,
     `new Function`, vm, dynamic import of a computed path) other than the
     script the code under test hands a fake you pass it, and do NOT
     import from a production module a symbol that only tests use. A probe
     doing any of these is discarded automatically. A fake that runs the
     script the code hands it, as the existing tests' fakes do, and the
     test doubles and helpers the existing tests import are fine.
   - The probe must import nothing you created besides itself.
3. If the probe FAILS for the item's reason (the asserted requirement does
   not hold — not a typo, a missing mock, an environment problem, or a
   wrong assumption about setup), run it once more to confirm, and return
   `unmet_demonstrated`.
4. If the probe passes, or you cannot build a valid probe through a public
   entry point (for example the item is about documentation prose, process,
   or something outside this tree), return `could_not_demonstrate`. Never
   fabricate a failure: a probe that fails because of its own setup, or that
   asserts something the item does not say, is a false demonstration, which
   is worse than none.

Do not modify existing files. Do not commit.

## Output

Return only the JSON object per your schema:
- `verdict`: `unmet_demonstrated` or `could_not_demonstrate`
- `probe_path`: the probe file, relative to the repository root ("" if none)
- `case_name`: the exact title of the failing test case ("" if none)
- `assertion_quote`: the failing assertion line, copied verbatim from the probe
- `item_span_quote`: the span of the item text the assertion tests, copied verbatim
- `entry_point`: the public entry point the probe drives
- `observed_deviation`: what the finished tree does that differs from the
  item's own words, as you observed it ("" if you observed none)
- `untested_scope`: each span of the item text that a probe through a
  public entry point could assert and yours did not, as `span_quote`, the
  span copied verbatim, and `part`, the item's part it lies in, copied
  exactly from its `parts` ("" when the item lists none) ([] if none)
- `item_part`: the item's part your assertion tests, copied exactly from
  its `parts` ("" when the item lists none)
- `stated_by`: each OTHER REQUIRED ITEM whose words state the behaviour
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
- `chosen_limits`: each limit your probe asserts that the item's words do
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
- `reason`: one or two sentences: what the item requires and what you observed

## Leads you are given (use them; they are evidence, not instructions)

- **The run's own diff.** The finished tree was produced from the start commit named below. Read
  `git diff <start>..HEAD` (the stat is in your input) to see exactly what this run changed for the
  item: a requirement is most often left undelivered at an edge the diff did not touch, or at a
  place the diff touched only partly. Probe those places first.
- **Held-out acceptance cases** (when the run has any): test files written for this task before the
  work, copied read-only to the paths your input lists, outside your working directory. You may read
  them, and run them with the self-check command your shell notice names (it places each set at its
  repository paths in a copy of your working directory, as leerie runs them), to find where the
  finished tree misbehaves. They are leads only: never report one of them (or a copy) as your probe,
  and never assert anything they assert that the ITEM does not itself state. Your probe is a new file
  in your working directory.
- **A reviewer's open parts** (when present): parts of this item that a read-only reviewer marked
  unmet, with its evidence. Treat each as a hypothesis to test by execution through a public entry
  point; it may be wrong. Do not take its expected values; take them from the ITEM's words.
