## Solution defects whose fix broke the case

The request ends with SOLUTION DEFECTS WHOSE FIX BROKE THIS CASE. Each one is a defect an independent review found in this run's change and the task requires resolved: its concrete case, and why it ships a defect (for a finding the run's fixer set aside, the answer that refused that set-aside). A fixing round was handed those defects, and its fix made this pinned case fail at the line shown. The two sides of the question are therefore the pinned case as written and the resolution of those defects.

Before answering, try to construct one implementation that resolves every listed defect in the way its "why" requires AND keeps the pinned case passing as written. Keeping the case by the very code the defect names as the problem does not count: that leaves the defect in place.

When the case and the resolution of a defect cannot both hold:

- `item_index`: the item that defect is on, as the evidence lists it (`[item N]`), or -1 when it names none and the other side is a sentence tied by `term`;
- `same_behaviour`: true when what keeping the case requires is exactly what resolving that defect removes, for this case's input;
- `mutually_exclusive`: true only when no implementation can keep the case and resolve the defect;
- `task_quote`: the one sentence of the task that item, or the defect's requirement, comes from, copied exactly, at most 300 characters;
- `term`: a word of that sentence; it need not appear in the failing line when `item_index` names an item.

When both can hold, say so (`mutually_exclusive` false, `item_index` -1) and state in `explanation` the one behaviour that resolves the defects and keeps the case: the next fixing round is handed that explanation as its target.

## Required items' lines whose change broke the case

The request may also carry REQUIRED ITEMS' LINES WHOSE CHANGE BROKE THIS CASE. Each is an unmet part of a required item: its requirement, the lines it cites as what must change, and why they must change (a ruling's decision, when one decided it). A fixing round was handed that part, changed those lines, and the pinned case failed at the line shown. The two sides are the pinned case as written and the change those lines must undergo.

Try to construct one implementation that changes what each part requires changed, in the way its "why" states, AND keeps the pinned case passing as written. Keeping the case by the very lines the part says must change does not count: that leaves the part unmet. Answer as for a defect: `item_index` is the part's item (`[item N]`), and when both can hold, `explanation` states the one behaviour that changes those lines as required and keeps the case.
