## Sides the fixing round was handed, whose fix broke the case

The request ends with SIDES THE FIXING ROUND WAS HANDED, WHOSE FIX BROKE THIS CASE. A fixing round was handed each of them, and its fix made this pinned case fail at the line shown. Each side is one of:

- a required item read unmet: the item, the reading that found it unmet, and the parts read unmet with the code they cite — what the round was asked to change;
- a solution defect an independent review found in this run's change and the task requires resolved: its concrete case, and why it ships a defect (for a finding the run's fixer set aside, the answer that refused that set-aside).

The two sides of the question are therefore the pinned case as written and what those sides require.

Before answering, try to construct one implementation that satisfies every listed side in the way its reading or "why" requires AND keeps the pinned case passing as written. Keeping the case by the very code a side names as the problem (code a reading says must be removed, a fallback or branch a reading or defect rejects) does not count: that leaves the side unmet.

When the case and one side cannot both hold:

- `item_index`: the item that side is (`[item N]`), or the item a defect is on, as the evidence lists it; -1 when it names none and the other side is a sentence tied by `term`;
- `same_behaviour`: true when what keeping the case requires is exactly what satisfying that side removes or changes, for this case's input;
- `mutually_exclusive`: true only when no implementation can keep the case and satisfy the side;
- `task_quote`: the one sentence of the task that item, or the defect's requirement, comes from, copied exactly, at most 300 characters;
- `term`: a word of that sentence; it need not appear in the failing line when `item_index` names an item.

When both can hold, say so (`mutually_exclusive` false, `item_index` -1) and state in `explanation` the one behaviour that satisfies every side and keeps the case: the fixing round is handed that explanation as its target.
