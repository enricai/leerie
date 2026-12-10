"""Static guards for stage 4: run.json's flat pr_url/pushed_at/branch are retired.

Per-repo delivery state lives under ``repos[<alias>]``. These checks are
purely static: ast-parse the orchestrator, ``bash -n`` the shell files, and
grep for flat jq reads of the retired fields.
"""
import ast
import glob
import os
import re
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FLAT = ("pr_url", "pushed_at", "branch")

SHELL_FILES = ["leerie"] + sorted(
    os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "scripts", "*.sh"))
)

# A jq program reading a retired field straight off the document root:
# the field follows a quote, pipe, paren or "(" rather than ".repos[...]".
_FLAT_JQ = re.compile(
    r"""jq\b[^\n]*?(?:['"(|]\s*|\|\s*)\.(?:%s)\b""" % "|".join(FLAT)
)


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def test_orchestrator_parses():
    ast.parse(_read("orchestrator/leerie.py"))


@pytest.mark.parametrize("rel", SHELL_FILES)
def test_shell_syntax(rel):
    res = subprocess.run(["bash", "-n", os.path.join(ROOT, rel)],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("rel", SHELL_FILES)
def test_no_flat_jq_reads_of_retired_fields(rel):
    offenders = [
        f"{rel}:{n}: {line.strip()}"
        for n, line in enumerate(_read(rel).splitlines(), 1)
        if not line.lstrip().startswith("#") and _FLAT_JQ.search(line)
    ]
    assert not offenders, "flat run.json reads survive:\n" + "\n".join(offenders)


def test_orchestrator_has_no_flat_subscript_reads():
    tree = ast.parse(_read("orchestrator/leerie.py"))
    bad = []
    for node in ast.walk(tree):
        # run_json["pr_url"] style subscripts on a run.json-ish name
        if (isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Constant)
                and node.slice.value in ("pr_url", "pushed_at")
                and isinstance(node.value, ast.Name)
                and node.value.id in ("run_json", "rj", "run_data")):
            bad.append(node.lineno)
    assert not bad, f"flat subscript reads at lines {bad}"
