"""A change to the way leerie makes a kept tree's install raises
`INSTALL_FORMAT_VERSION` (DESIGN §6 *What leerie keeps is keyed on what it
was made from*; #1258).

An install made by one leerie is kept by every later one that installs the
same way, so that way has a number, and this file holds the number to it:
the variables leerie gives an install's commands, as the command itself read
them, and the record it persists, both from the real path (`_prepare_eval_tree`
over real git and the real scripts). A leerie that changes either fails here
until the number is raised and the table below gets that number's row: raising
it is what makes the kept installs of the way before be made again.
"""
from __future__ import annotations

import json
import os
import re
import sys

import pytest

from tests.test_eval_tree_reuse import INSTALL, _commit, _prepare
from tests.test_eval_tree_reuse import env  # noqa: F401
from tests.test_falsifier_checkout_reuse import _prepare as _prepare_lane

pytestmark = pytest.mark.real_planning_worktree

# The install of `test_eval_tree_reuse`, which also leaves its environment
# beside its output.
_TELLS = INSTALL + ("import json\n"
                    "pathlib.Path('node_modules/.env').write_text("
                    "json.dumps(dict(os.environ)))\n")

# version -> for each kind of kept tree (one leerie alone writes, and a
# writer's checkout, installed on that side's worker cache), the variables an
# install's commands are given that this process has not, or has otherwise,
# and the persisted record's shape. A row says how the installs of that
# number were made and is never edited: another way of making them is another
# number, with a row of its own.
_OWN = "<run>/worktrees.app/.stores/tree-stores/r1abcdef0123-acceptance-eval"
_SIDE = "<run>/worktrees.app/.stores/cache-held-out"


def _scratch(tree: str) -> dict[str, str]:
    measure = f"<run>/measure/r1abcdef0123-{tree}-<id>"
    return {"MISE_STATE_DIR": f"{measure}/mise-state",
            "TEMP": "/tmp/l/<id>",
            "TMP": "/tmp/l/<id>",
            "TMPDIR": "/tmp/l/<id>",
            "XDG_CACHE_HOME": "/tmp/l/<id>",
            "XDG_RUNTIME_DIR": "/tmp/l/<id>/run",
            "XDG_STATE_HOME": f"{measure}/state"}


_RECORD = {
    "toolchain": "str",
    # The install key; the outputs and their listing; the files read and
    # opened; the tracked listing's digest.
    "install": ["str", [["str"], "str"], [["str"], ["str"]], "str"],
    "clone_cache": "NoneType",
    "clone_times": "NoneType",
    "recipe": [{"kind": "str", "command": ["str", "str", "str"],
                "working_dir": "str"}],
    "providers": {},
}
FORMATS: dict[int, dict[str, tuple[dict[str, str], object]]] = {
    1: {"evaluation": (_scratch("acceptance-eval") | {
            "BUNDLE_PATH":
                "<run>/worktrees.app/.stores/stores/keyed/c-<id>/bundle",
            "GOCACHE": f"{_OWN}/go-build",
            "NUGET_PACKAGES": f"{_OWN}/nuget",
            "PLAYWRIGHT_BROWSERS_PATH": f"{_OWN}/playwright-browsers",
            "UV_CACHE_DIR": f"{_OWN}/uv",
            "npm_config_cache_dir": f"{_OWN}/pnpm-cache",
            "pnpm_config_cache_dir": f"{_OWN}/pnpm-cache",
        }, _RECORD),
        "writer": (_scratch("falsifier-lane0") | {
            "BUN_INSTALL_CACHE_DIR": f"{_SIDE}/bun",
            "BUNDLE_PATH": f"{_SIDE}/bundle",
            "BUNDLE_USER_CACHE": f"{_SIDE}/bundle-cache",
            "COMPOSER_CACHE_DIR": f"{_SIDE}/composer",
            "COREPACK_HOME": f"{_SIDE}/corepack",
            "GOCACHE": f"{_SIDE}/go-build",
            "GOMODCACHE": f"{_SIDE}/go-mod",
            "NUGET_PACKAGES": f"{_SIDE}/nuget",
            "PIP_CACHE_DIR": f"{_SIDE}/pip",
            "PLAYWRIGHT_BROWSERS_PATH": f"{_SIDE}/playwright-browsers",
            "POETRY_CACHE_DIR": f"{_SIDE}/poetry",
            "UV_CACHE_DIR": f"{_SIDE}/uv",
            "YARN_CACHE_FOLDER": f"{_SIDE}/yarn",
            "YARN_GLOBAL_FOLDER": f"{_SIDE}/yarn-berry",
            "npm_config_cache": f"{_SIDE}/npm",
            "npm_config_cache_dir": f"{_SIDE}/pnpm-cache",
            "npm_config_store_dir": f"{_SIDE}/pnpm-store",
            "pnpm_config_cache_dir": f"{_SIDE}/pnpm-cache",
            "pnpm_config_store_dir": f"{_SIDE}/pnpm-store",
        }, _RECORD | {
            "clone_cache": "str",
            "clone_times": {".gitignore": "int", "app.py": "int",
                            "package.json": "int", "src/a.txt": "int"},
        })},
}


def _shape(v: object) -> object:
    """The types `v` is made of: a list's as its elements', a dict's by key."""
    if isinstance(v, dict):
        return {k: _shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_shape(x) for x in v]
    return type(v).__name__


@pytest.mark.parametrize("tree", ["evaluation", "writer"])
def test_the_way_leerie_installs_is_the_one_its_number_names(
        leerie, env, monkeypatch, tree):  # noqa: F811
    """Falsified: a variable added to or moved in an install's environment, or
    a field added to the record, with the number left as it was."""
    st, staging, caps = env
    monkeypatch.setenv("LEERIE_IMAGE_ID", "sha256:" + "a" * 64)
    st.data["provision"]["recipe"][0]["command"] = [sys.executable, "-c",
                                                    _TELLS]
    tip = _commit(leerie, staging, {"src/a.txt": "2"})
    if tree == "writer":
        wt = _prepare_lane(leerie, st, caps, "falsifier-lane0", tip,
                           writer="falsifier")
    else:
        status, wt = _prepare(leerie, st, caps, tip)
        assert status == "ok"
    told = json.loads((wt / "node_modules" / ".env").read_text())
    given = {k: re.sub(r"[0-9a-f]{16,}", "<id>",
                       v.replace(str(st.run_dir), "<run>"))
             for k, v in told.items() if os.environ.get(k) != v}
    rec = json.loads(leerie._kept_install_record_path(wt).read_text())
    assert (given, _shape(rec)) == \
        FORMATS[leerie.INSTALL_FORMAT_VERSION][tree], (
        "leerie makes an install, or records it, another way than "
        f"INSTALL_FORMAT_VERSION {leerie.INSTALL_FORMAT_VERSION} says: raise "
        "that number (the installs made before are then made again) and add "
        "its row to FORMATS")
    assert leerie.INSTALL_FORMAT_VERSION == max(FORMATS)
