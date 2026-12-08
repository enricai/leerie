"""A worker's tool surface is its grant (DESIGN §12 *A worker's tool surface
is its grant*, #880).

The surface used to be bounded by subtraction: whatever the CLI and the
operator's login offered, minus `DISALLOWED_TOOLS`. After a login change,
every worker reported `PublishPlugin` and `ShareOnboardingGuide`, which the
deny list did not name and which `--allowedTools` cannot hold back under
`--dangerously-skip-permissions`; the `system/init` check only logged them.

Now the builder hands the CLI the worker's whole tool set (`--tools`,
`_worker_tool_surface`), and `_invoke` asserts the `system/init` surface lies
within it (`_argv_tool_surface`), stopping the worker otherwise. The
assertion itself is driven through the real `_invoke` in
`tests/test_invoke_streaming.py`; this file pins the two pure helpers by
value, and `_bare_tool_names`, which both rest on.
"""
from __future__ import annotations

import pytest


# ----- _worker_tool_surface: the set handed to `--tools` ---------------------

def test_the_acting_set_is_its_list(leerie):
    assert leerie._worker_tool_surface(leerie.ACT_TOOLS) == (
        "Bash,Edit,Glob,Grep,NotebookEdit,Read,TaskStop,WebFetch,WebSearch,"
        "Write")


def test_a_judgment_set_is_its_bare_names_plus_read(leerie):
    """`Bash(<verb>:*)` rules grant the `Bash` tool (the CLI drops a tool
    whose `--tools` entry is a rule), and `Read`, which no judgment list
    names, is in it: the CLI runs it ungated inside the working
    directories."""
    assert leerie._worker_tool_surface(leerie.INSPECT_TOOLS) == (
        "Bash,Read,WebFetch,WebSearch")
    assert leerie._worker_tool_surface(leerie.TREE_READER_TOOLS) == (
        "Bash,Read,WebFetch,WebSearch")


def test_a_payload_only_set_is_read_alone(leerie):
    assert leerie._worker_tool_surface(leerie.PAYLOAD_ONLY_TOOLS) == "Read"


@pytest.mark.parametrize("name", ["PublishPlugin", "ShareOnboardingGuide",
                                  "Agent", "Task", "Workflow", "Skill"])
def test_no_set_names_a_tool_outside_every_grant(leerie, name):
    """A tool the login adds, or a denied one, is in no worker's set."""
    for tools in (leerie.ACT_TOOLS, leerie.INSPECT_TOOLS,
                  leerie.SATISFIED_PROBE_TOOLS, leerie.TREE_READER_TOOLS,
                  leerie.PAYLOAD_ONLY_TOOLS, leerie.SMOKE_TOOLS):
        assert name not in leerie._worker_tool_surface(tools).split(",")


# ----- _argv_tool_surface: what the assertion reads back ---------------------

def test_the_argv_set_is_the_value_after_tools(leerie):
    cmd = leerie._contained_claude_argv(
        schema='{"type":"object"}', allowed_tools=leerie.INSPECT_TOOLS,
        max_turns=3, model="sonnet")
    assert leerie._argv_tool_surface(cmd) == frozenset(
        {"Bash", "Read", "WebFetch", "WebSearch"})


def test_an_argv_without_tools_has_an_empty_set(leerie):
    assert leerie._argv_tool_surface(["claude", "-p", "x"]) == frozenset()


def test_an_empty_tools_value_is_an_empty_set(leerie):
    assert leerie._argv_tool_surface(
        ["claude", "-p", "--tools", "", "--model", "m"]) == frozenset()


# ----- _bare_tool_names parsing ---------------------------------------------

def test_bare_tool_names_plain_comma_separated_list(leerie):
    assert leerie._bare_tool_names("Read,Write,Bash") == {"Read", "Write", "Bash"}


def test_bare_tool_names_strips_allow_pattern_suffix(leerie):
    assert leerie._bare_tool_names("Bash(git:*)") == {"Bash"}
    assert leerie._bare_tool_names("Read,Bash(git:*),Write") == {
        "Read", "Bash", "Write"}


def test_bare_tool_names_single_entry_no_comma(leerie):
    assert leerie._bare_tool_names("Read") == {"Read"}


def test_bare_tool_names_empty_string(leerie):
    assert leerie._bare_tool_names("") == {""}
