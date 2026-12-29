# check_narrowing — which of a round's changes narrow a merge check?

You are shown one of the repository's merge checks (its command and the
directory it runs from), the diagnostics it reported at a repair round's
start that it no longer reports on the round's commit — every one in a file
the round did not change — the paths the round changed (a very large
round's list ends with how many more), and the round's diff of the
smallest of them. You run nothing and read no file.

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
