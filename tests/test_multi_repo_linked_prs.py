"""Linked pull requests of a run over more than one repository.

Titles carry `[i/n]`, the repository's position in `repo_merge_order`
(dropped for one repository). Once every PR exists, pass 2
(`_host_finalize_link_prs`) rewrites each body with the sibling table, a
`Depends-On:` line naming the PR merged just before it, the merge order, its
reverse as the revert order, and the provider compatibility note (expand
before contract).
"""
from __future__ import annotations

import json
import subprocess

import pytest

from tests.conftest import HAS_JQ
from tests.test_host_finalize_rebase import HOST_FINALIZE_SH
from tests.test_multi_repo_finalize import _finalize, _workspace

pytestmark = pytest.mark.skipif(
    not HAS_JQ, reason="host-only script: needs real `jq`")

BEGIN = "<!-- leerie-linked-prs:begin -->"
END = "<!-- leerie-linked-prs:end -->"


def _title(ws, alias: str) -> str:
    return (ws["bin"] / f"title.{alias}").read_text().strip()


def _body(ws, alias: str) -> str:
    return (ws["bin"] / f"body.{alias}").read_text()


def test_titles_carry_position_in_merge_order_for_two_repos(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    assert _title(ws, "api") == "leerie: [1/2] the api change (api)"
    assert _title(ws, "web") == "leerie: [2/2] the web change (web)"


def test_titles_follow_repo_merge_order_not_alias_order(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["web", "api"])
    assert _finalize(ws).returncode == 0
    assert _title(ws, "web").startswith("leerie: [1/2] ")
    assert _title(ws, "api").startswith("leerie: [2/2] ")


def test_single_repo_merge_order_gets_no_prefix(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], changed=["api"], order=["api"])
    assert _finalize(ws).returncode == 0
    t = _title(ws, "api")
    assert "[" not in t and t == "leerie: the api change (api)"


def test_no_recorded_order_gets_no_prefix(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"])
    assert _finalize(ws).returncode == 0
    assert _title(ws, "api") == "leerie: the api change (api)"
    assert _title(ws, "web") == "leerie: the web change (web)"


def test_an_order_that_omits_a_changed_repo_numbers_no_title(tmp_path):
    """`lib` changed but the recorded order names only `api` and `web`: no
    title gets a place the run did not decide (`[1/2]`, `[2/2]` beside a
    third PR), and every repository is still delivered."""
    ws = _workspace(tmp_path, ["api", "lib", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    for a in ("api", "lib", "web"):
        assert _title(ws, a) == f"leerie: the {a} change ({a})"


def test_pass_two_body_has_sibling_table_with_pr_urls(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    body = _body(ws, "web")
    assert BEGIN in body and END in body
    assert "## Linked pull requests" in body
    assert "| Order | Repository | PR |" in body
    assert "| 1/2 | `api` | https://github.com/o/api/pull/1 |" in body
    assert "| 2/2 | `web` | https://github.com/o/web/pull/1 |" in body
    # Same table in the sibling's body.
    assert "| 2/2 | `web` | https://github.com/o/web/pull/1 |" in _body(ws, "api")


def test_depends_on_names_the_pr_merged_just_before(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    assert "Depends-On: https://github.com/o/api/pull/1" in _body(ws, "web")
    # The first in merge order depends on nothing.
    assert "Depends-On:" not in _body(ws, "api")


def test_merge_and_revert_order(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    for a in ("api", "web"):
        body = _body(ws, a)
        assert "**Merge order:** `api` → `web`" in body
        assert "**Revert order:** `web` → `api`" in body


def test_compatibility_note_says_expand_before_contract(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    body = _body(ws, "api")
    assert "**Compatibility note:**" in body
    assert "expand step" in body
    assert "additive, backward compatible" in body
    assert "tightened only after the consumers have merged" in body


def test_original_body_is_kept_above_the_linked_section(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    body = _body(ws, "api")
    assert body.index("what the api change does") < body.index(BEGIN)


def test_single_repo_order_gets_no_linked_section(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], changed=["api"], order=["api"])
    assert _finalize(ws).returncode == 0
    assert BEGIN not in _body(ws, "api")
    assert not any(c.startswith("pr edit") for c in
                   (ws["bin"] / "gh.calls").read_text().splitlines())


def test_no_push_run_skips_pass_two(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    p = ws["run_dir"] / "run.json"
    run = json.loads(p.read_text())
    run["no_push"] = True
    p.write_text(json.dumps(run))
    assert _finalize(ws).returncode == 0
    assert not (ws["bin"] / "gh.calls").exists() or not any(
        c.startswith("pr ") for c in (ws["bin"] / "gh.calls").read_text().splitlines())


def _linked_section(ws, alias: str) -> str:
    out = subprocess.run(
        ["bash", "-c",
         f". {HOST_FINALIZE_SH}; _host_finalize_linked_section "
         f"{ws['run_dir']}/run.json {ws['run_dir']}/state.json {alias}"],
        capture_output=True, text=True, check=True)
    return out.stdout


def test_a_rerun_replaces_the_section_and_does_not_stack_it(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    assert _finalize(ws).returncode == 0
    assert _finalize(ws).returncode == 0
    body = _body(ws, "web")
    assert body.count(BEGIN) == 1 and body.count(END) == 1


def test_three_repo_order_chains_depends_on_and_reverses_revert(tmp_path):
    ws = _workspace(tmp_path, ["api", "lib", "web"], order=["lib", "api", "web"])
    assert _finalize(ws).returncode == 0
    # The section is a pure function of run.json and state.json.
    run = json.loads((ws["run_dir"] / "run.json").read_text())
    assert [run["repos"][a]["pr_url"] for a in ("lib", "api", "web")]
    api = _linked_section(ws, "api")
    web = _linked_section(ws, "web")
    lib = _linked_section(ws, "lib")
    assert "Depends-On: https://github.com/o/lib/pull/1" in api
    assert "Depends-On: https://github.com/o/api/pull/1" in web
    assert "Depends-On:" not in lib
    assert "**Merge order:** `lib` → `api` → `web`" in web
    assert "**Revert order:** `web` → `api` → `lib`" in web
    assert "| 1/3 | `lib` |" in web and "| 3/3 | `web` |" in web


def test_a_sibling_with_no_pr_shows_no_pr_in_the_table(tmp_path):
    ws = _workspace(tmp_path, ["api", "web"], order=["api", "web"])
    (ws["bin"] / "fail-pr-api").write_text("")
    _finalize(ws)
    section = _linked_section(ws, "web")
    assert "| 1/2 | `api` | _(no PR)_ |" in section
    # No sibling URL to depend on.
    assert "Depends-On:" not in section
