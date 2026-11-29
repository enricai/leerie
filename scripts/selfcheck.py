#!/usr/bin/env python3
"""The delivery re-drive's self-check (DESIGN §8 *A held-out set never
enters a tree a worker commits from*): runs the shown acceptance sets
against a copy of the worker's current working tree, outside it.

Usage: selfcheck.py <config.json> [set file…] [-t PATTERN] [runner args…]

The orchestrator writes the config and a `leerie-selfcheck` wrapper that
calls this with it (`_selfcheck_prepare`). The logic is the orchestrator's
own (`selfcheck_main`), imported from the sibling `orchestrator/`
directory as `forbidden-command-hook.py` does, so the self-check renders
the sets' command as the evaluation does (`_acceptance_cmd`), on a copy of
the tree with the sets placed by `_place_set` (the evaluation places them
in its sandbox instead)."""
import importlib.util
import os
import sys


def _loader():
    """`forbidden-command-hook.py` beside this file, loaded by path: the one
    loader of leerie for a script (DESIGN §9 *A script that imports the
    orchestrator never compiles it*)."""
    spec = importlib.util.spec_from_file_location(
        "leerie_loader", os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "forbidden-command-hook.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    leerie = _loader().load_leerie()
    return leerie.selfcheck_main(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
