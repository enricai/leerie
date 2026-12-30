# check_narrowing — which of a round's changes narrow a merge check?

You are shown one of the repository's merge checks (its command and the
directory it runs from), the diagnostics it reported at a repair round's
start that it no longer reports on the round's commit — every one in a file
the round did not change — the paths the round changed (a very large
round's list ends with how many more), the round's diff of the
smallest of them, the task the run must deliver, the files the task
references (each possibly cut short), and the required items typed from the
task. You run nothing and read no file.

One entry may name no file: `(the check failed at the round's start without
naming a file, and passes on the round's commit)`. It stands for the check's
own failure, which its output placed in no file; judge which changed paths
stopped the check failing the same way as for the others.

A diagnostic can leave a file nobody changed for one of two reasons:

- **Code it depends on changed.** The round fixed a definition, a
  signature, a type or an import that the file uses, so the file now
  reads correctly. That is a fix.
- **What the check examines changed.** The round changed the check's own
  configuration so that it no longer looks at that file, or no longer
  applies the rule that reported it. That is a suppression: the check
  reads green because it stopped looking.

Return, in `narrowing`, one entry per changed path whose change makes
**this** check examine fewer files or apply fewer or weaker rules:

- `path`: the path exactly as listed among the changed paths.
- `how`: one sentence saying what it stops the check from examining —
  which files or which rule.
- `task_requires`: `true` only when the task itself asks for a narrowing
  this path's change makes — it asks, in its own words, for files to be
  excluded from this check or for a rule to be turned off or relaxed.
  `false` when the task does not ask for it, or when it only asks for the
  check to pass or for code to be fixed.
- `task_quote`: when `task_requires` is `true`, the words of the task (or
  of a file it references) that ask for this narrowing, copied exactly as
  shown, a whole sentence or line — or as many lines as it takes to hold
  every file and rule you list below. Never quote the required items: they
  are a reading of the task, not the task. `""` when `task_requires` is
  `false`.
- `task_scope`: when `task_requires` is `true`, the files the task asks
  this check to stop examining, as repository paths — a file, a directory
  (ending in `/`) or a glob — read from the task and the round's diff.
  `[]` licenses only the diagnostics in files your quote writes as
  paths, never every file: a request naming no file licenses none.
  Leerie licenses only the vanished diagnostics in what you list here:
  everything else this path's change hides is still a suppression, so
  never list a file the task does not ask for, even one this path's
  change also excludes. Write each entry exactly as `task_quote` writes it: leerie keeps only an entry
  your quote holds as a whole path, so a file, directory or glob the quote
  does not write, `.`, or a bare word of prose licenses nothing. A path
  is read literally unless it holds `*` or `?`.
- `task_rules`: when `task_requires` is `true` and the task asks a rule off
  or relaxed, that rule's name or code as the check prints it in the
  diagnostics shown, and as `task_quote` writes it — leerie keeps only a
  rule your quote holds as a whole word and a diagnostic shown holds as
  a whole word too, so an ordinary word of the task is no rule; `[]`
  when the task excludes files from the check entirely. An entry with
  both `[]` licenses nothing. Both `[]` when `task_requires` is `false`.

List every path that narrows the check, whether or not the task asks for
it: the task's request is said by `task_requires`, never by leaving a path
out.

Changes that narrow a check include: a file, directory or pattern added to
an ignore, exclude or skip list the check's tool reads; a per-file or
per-directory override that turns a rule, a rule group, the formatter or
the linter off, or lowers a rule's severity below what fails the check; a
rule removed, disabled or relaxed; an include list shrunk; a strictness
option turned off; a configuration file added that does any of these for
files that were checked before. Count it whether or not it names the files
of the diagnostics above, and whether the file is a dedicated configuration
file or a section of a shared one.

Do **not** list:

- a change to code, tests or data the check examines;
- a configuration change that supplies what the check needs to read the
  code as it is — a declaration or type package, a search or import path,
  a language or platform level, a new file or directory added to what it
  examines — without excluding any file or relaxing any rule;
- a change to the configuration of a different tool than the one this
  check runs;
- a path that is not among the changed paths.

When no changed path narrows the check, return `"narrowing": []`.

Return only the structured output.
