"""Vitest's command line, as every stand-in vitest that writes a report reads
it.

A stand-in that looks for the spelling of one option leerie happened to use
when it was written ignores every other, writes no report and exits as if it
had run: changing how leerie asks for the report left two modules with no
report to read, one of them still green (#1256). So `VITEST_CLI` reads the
command line as vitest does (checked on vitest 4.1.11):

- an option is `--name=value` or `--name value`;
- an option vitest does not have is an error, exit 1, and nothing runs;
- `--outputFile=<path>` names every reporter's file and
  `--outputFile.<reporter>=<path>` that reporter's;
- a JSON report is written only when the `json` reporter is asked for.

It defines `out` (the JSON report's path, or None), `tests` (the operands),
`pat` (`-t`), `covon`, `cov` (the coverage directory) and `inc` (the covered
files); what "running" a test means is each stand-in's own body after it.
"""
from __future__ import annotations

VITEST_CLI = r"""#!/usr/bin/env python3
import sys

FLAGS = {"--passWithNoTests", "--no-file-parallelism"}
VALUED = {"--reporter", "--outputFile", "--outputFile.json",
          "--maxWorkers", "-t", "--testNamePattern",
          "--coverage.enabled", "--coverage.provider", "--coverage.reporter",
          "--coverage.reportsDirectory", "--coverage.include",
          "--coverage.exclude"}
opts, tests = {}, []
argv = sys.argv[1:]
if argv and argv[0] == "run":
    argv = argv[1:]
words = iter(argv)
for word in words:
    if not word.startswith("-"):
        tests.append(word)
        continue
    name, eq, value = word.partition("=")
    if name in FLAGS:
        continue
    if name not in VALUED:
        sys.exit(f"CACError: Unknown option `{name}`")
    opts.setdefault(name, []).append(value if eq else next(words))


def last(*names):
    return next((opts[n][-1] for n in names if n in opts), None)


out = (last("--outputFile.json", "--outputFile")
       if "json" in opts.get("--reporter", []) else None)
pat = last("-t", "--testNamePattern")
covon = last("--coverage.enabled") == "true"
cov = last("--coverage.reportsDirectory")
inc = opts.get("--coverage.include", [])
"""
