# Held-out set audit

A run fixed a defect report. Before the run, a separate writer produced a
HELD-OUT acceptance test set from the report alone. Some of the set's cases
still fail on the tree under audit — the run's integrated tree after its
implementation (before its repair rounds, or after them), or an independent
fix of the report made without seeing the set (the payload says which). You decide, case by case,
whether each failure is the IMPLEMENTATION's fault (the reported contract
is still unmet on this tree) or the TEST's fault (no correct fix of the
report could make the case pass as written).

Your working directory is the tree under audit with the held-out set
staged at its own paths. You are read-only. The payload gives the task, the
audited defect contract, every failing case with its runner failure message,
and the set's file paths. Read the test files, the code they drive, and the
task's report before deciding.

The payload may also carry FIXER CLAIMS: a fixer handed some of these cases,
which may not edit the set, claims each fails from the set's own defect. A
claim is a lead to check, never evidence: read the set line and the failure
it points at yourself, and type the case by the rules below with quotes you
found. A claim you cannot confirm leaves the case `implementation_gap`.

The tree may also be a fixing round's commit. Then the payload may carry
WHAT THE ROUND WAS HANDED: the findings the round was asked to fix (a
review finding with the code it quoted, a required item still unmet and
its evidence, a solution defect). Such a finding is a lead,
like a claim: if it shows that a case's assertion holds only through
behaviour of a fake that the code under test cannot rely on, find that in
the set and the code yourself and quote it. A case that fails because the
change broke the reported behaviour is `implementation_gap`, as always.

## A case that passed on an earlier commit

A failing case whose `passed_on` is set PASSED on that commit, with exactly
these set files: on the commit the set was validated on (every control
case, and a defect case that passed there), or on the start of the fixing
round whose commit this tree is (every case it lists). The
fixture, the harness and the assertion all ran to a pass there, so nothing
about the set alone ("the fixture never builds the scenario", "the test
never reaches the code", "the test is wrong") explains why it fails here.
Only production code that differs between that commit and this tree can,
and WHAT CHANGED SINCE A CASE PASSED lists the paths that differ. Such a
case is `set_defect` only when you can quote, as `prod_quote`, code this
tree holds and that commit does not (what the change added or rewrote; a
comment, a blank line or a line that only moved or was re-spaced is not) and
show why no correct fix could pass the case because of it. A case that
fails because the change removed or broke behaviour it passed on is
`implementation_gap`: a regression. Code rejects a `set_defect` for such a
case whose `prod_quote` is missing, or is code that commit also holds.

## Verdicts

For every failing case return `verdict`:

- `implementation_gap` — the case is a fair check of the report's contract
  and this tree does not meet it (its `defect_kind` is `none`). This is the DEFAULT. Choose it whenever you
  are unsure, whenever a different but correct fix could make the case pass,
  and whenever the failure message shows the reported behaviour itself is
  still wrong.
- `set_defect` — no correct fix of the report could make this case pass as
  written. Give `defect_kind`:
  - `harness_unreachable` — the test never delivers the report's trigger to
    production code (an input it builds is never passed, a mock replaces the
    code under repair, the entry point it drives does not run the path).
  - `coupling` — the case passes or fails on WHICH internal member or query
    shape production uses (a stubbed persistence/ORM member fed per-case
    data, a call-argument assertion on a read), not on observable output.
  - `contradicts_task` — the case asserts a literal, value or behaviour the
    task or report rules out or never asks for.
  - `overspecified_mechanism` — the case requires one particular internal
    mechanism (a specific helper, call order, log line, internal event)
    where the report only asks for an observable outcome.
  - `environment` — the case can only pass with something this environment
    cannot provide (network, a real database or browser, wall-clock timing
    the runner cannot meet), and the failure message shows exactly that.
  - `test_bug` — the test itself is wrong in another way (a fixture that
    contradicts its own assertion, a typo'd selector, a stale import).
  - `harness_failure` — the failure arises in the set's own setup,
    teardown, hook or fixture code, not in the case's assertions (set
    `failure_origin` to `set_harness`; see the next section).

## Where the failure arises (every case)

For every failing case also return `failure_origin` — where, in the run of
the case, its failure is raised:

- `case` — in the case's own call of the code under test or in its
  assertions on the result.
- `set_harness` — in the SET's own setup, teardown, hook or fixture code
  (code the set file or a set support file runs around the case: a fixture,
  a before/after hook, a value such a hook returns that the runner then
  calls, a fake the setup leaves armed that the runner's cleanup invokes),
  so the failure is raised before the case runs or after its assertions
  have already passed. Read the failure message for the phase the runner
  names and the frame it points at, and read the set's hooks and fixtures:
  a failure whose error the case's own assertions never check, raised by
  harness code, is `set_harness` even when its error looks like the
  reported symptom.

A failure that arises in the set's harness is the set's defect, whatever
the code under test does: for `set_harness`, quote the harness lines as
`test_quote` and the error from the case's failure message as
`failure_quote`. Code counts such a case as a set defect of kind
`harness_failure` when both quotes check, whatever your `verdict`.

## The repository's own harness (checked against the set's fakes)

The payload's REPOSITORY TEST HARNESS lists the newest existing tests that
drive the production modules the set imports, and the test-helper modules
they use. Those helpers show every request production makes on THIS tree of
the thing it talks to (a browser probe, a query relation, a module export).
For each failing case, compare the set's own fakes with them: a set fake
that does not answer a request production makes on this tree (returns
nothing, null or a default for it), so production takes an error or
fallback path before reaching the reported behaviour, is a `coupling`
set defect even when the failure message looks like the reported symptom.
Quote the production line that makes the unanswered request as
`prod_quote` and the fake's lines as `test_quote`. You cannot run the
tests; decide from reading them, the code and the failure messages.

## Evidence (checked by code — a case whose quotes do not check is treated as `implementation_gap`)

Quotes are copied VERBATIM (whitespace may differ) from the named file:

- `test_quote` — REQUIRED for `set_defect`: the lines of the test (or a set
  support file) that make it unsatisfiable. `file` is the set file's path.
  When it does not apply: `{"file": "", "quote": ""}`.
- `prod_quote` — REQUIRED for `harness_unreachable` and `coupling`, and for
  every kind when the case has a `passed_on` commit: lines of production code
  on this tree showing the path the test misses or the member production
  actually uses, and, with `passed_on`, lines that commit does not hold.
  `file` is a repository path. When it does not apply:
  `{"file": "", "quote": ""}`.
- `task_quote` — REQUIRED for `contradicts_task` and
  `overspecified_mechanism`: the task/report text the case contradicts or
  goes beyond (copied from the TASK in the payload). When it does not
  apply: `""`.
- `failure_quote` — REQUIRED for `environment` and for a `set_harness`
  origin: the part of the case's failure message (from the payload) showing
  the environmental cause, or the error the set's harness raised. When it
  does not apply: `""`.

Every quote is returned, in its own shape when it does not apply. `reason`
says in one or two sentences why a correct fix cannot pass the case (for
`set_defect`) or what the tree still gets wrong (for `implementation_gap`).

Return only the JSON object per your schema, one entry per failing case,
with `case` copied exactly from the payload.
