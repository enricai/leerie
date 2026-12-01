"""Coupling tests for DISALLOWED_TOOLS — the hard-deny list passed via
--disallowedTools to every worker.

Unlike --allowedTools (permission-tier, bypassed by
--dangerously-skip-permissions), --disallowedTools removes tools from
the model's context entirely.  This test pins the deny list CONTENTS;
that the flag reaches every `claude -p` argv is
`tests/test_claude_argv_containment.py`'s job, derived across both the
orchestrator module and `scripts/**/*.sh`.
"""
from __future__ import annotations

import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent
OBSERVED_TOOLS_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "observed_tools.json"

REQUIRED_DENIALS = {
    "Agent", "SendMessage",
    "ScheduleWakeup",
    "CronCreate", "CronDelete", "CronList",
    "RemoteTrigger", "PushNotification",
    "Workflow", "ReportFindings", "Skill", "Monitor",
    "TaskCreate", "TaskGet", "TaskList", "TaskUpdate", "TaskOutput",
    "ListAgents", "EnterWorktree", "ExitWorktree", "DesignSync",
    # ToolSearch is a judgment call, not strictly required like the rest —
    # denied here for consistency with the other autonomy/spawn-shaped tools.
    "ToolSearch",
    # `Task` is the LIVE CLI's subagent-spawning tool; `Agent` above is the
    # retired name. Until this entry existed, CLAUDE.md's "No subagent
    # spawning" invariant was enforced only against a name current builds no
    # longer ship. Measured in the preflight smoke test's own then-uncontained
    # surface; contained workers never reported it, so this is
    # defense-in-depth rather than a fix for an observed leak.
    "Task",
    # Inert once --strict-mcp-config leaves zero servers; denied so the
    # surface stays enumerable rather than partly unclassified.
    "ListMcpResourcesTool", "ReadMcpResourceTool", "ReadMcpResourceDirTool",
    # Asks an MCP server for a background MCP task's status (CLI 2.1.333): a
    # task-status reader like TaskGet/TaskOutput, reported in every worker's
    # surface even under --strict-mcp-config, where a worker has no MCP task.
    "McpTaskCheck",
}

# NotebookEdit is deliberately NOT here — see ACT_TOOLS in leerie.py. The deny
# list is a single global constant, so denying a writer would strip notebook
# editing from every acting worker in every
# user repo, while judgment workers (autonomous=False) do not carry
# --dangerously-skip-permissions by default and so are already held by
# --allowedTools. Bash/Write/Edit stay allowed regardless, so the deny never
# produced the read-only property it was justified by.


def test_taskstop_is_granted_not_denied(leerie):
    """TaskStop stops only the calling session's own background commands (a
    foreign task ID gets "No task found"), and it is what the process-kill
    notice sends a worker to instead of `pkill` (DESIGN §2, §9). Denying it
    would leave a worker no handle on its own background command but a
    pattern kill that reaches its siblings."""
    denied = {e.strip() for e in leerie.DISALLOWED_TOOLS.split(",")}
    assert "TaskStop" not in denied
    assert "TaskStop" in {e.strip() for e in leerie.ACT_TOOLS.split(",")}
    assert "TaskStop" in leerie.KNOWN_TOOLS
    # Every other Task* name and both subagent spellings stay denied.
    assert {"Task", "Agent", "TaskOutput", "TaskCreate"} <= denied
    assert "TaskStop" in leerie.PROCESS_KILL_NOTICE


def test_disallowed_tools_contains_required_denials(leerie):
    entries = {e.strip() for e in leerie.DISALLOWED_TOOLS.split(",")}
    missing = REQUIRED_DENIALS - entries
    assert not missing, (
        f"DISALLOWED_TOOLS must deny {missing} — these tools spawn "
        "untracked parallel work or set timers the orchestrator cannot track"
    )


def test_observed_tools_fixture_is_fully_partitioned(leerie):
    """The converse of REQUIRED_DENIALS: rather than pinning that specific
    names remain denied, assert every tool name leerie has ever observed
    in the wild is covered by KNOWN_TOOLS | DISALLOWED_TOOLS. A CLI-shipped
    tool that lands in neither set must fail this test instead of passing
    silently — the gap REQUIRED_DENIALS alone cannot catch, since it only
    fails on a name's *removal*, never on a new name going unclassified.
    """
    observed = json.loads(OBSERVED_TOOLS_FIXTURE.read_text())

    # Anti-vacuity: an emptied fixture must not vacuously pass.
    assert observed, "observed_tools.json fixture must not be empty"
    assert "Agent" in observed, (
        "fixture must include 'Agent' (a known-denied name) as a sanity check"
    )
    assert "Read" in observed, (
        "fixture must include 'Read' (a known-allowed name) as a sanity check"
    )
    # The two names this fixture was blind to until 2026-08-18: both were in
    # the live surface of every worker while the partition test reported full
    # coverage, because the fixture itself never listed them. Without these
    # rows, removing either from DISALLOWED_TOOLS leaves the suite green.
    assert "Task" in observed, (
        "fixture must include 'Task' — the live CLI's subagent-spawning tool"
    )
    assert "NotebookEdit" in observed, (
        "fixture must include 'NotebookEdit' — observed in every worker's "
        "reported surface"
    )
    # Reported by CLI 2.1.333 in every worker's surface while leerie had
    # classified it nowhere (#572); without this row the partition is blind
    # to it again.
    assert "McpTaskCheck" in observed, (
        "fixture must include 'McpTaskCheck' — reported by CLI 2.1.333 in "
        "every worker's surface"
    )
    # mcp__* names are deliberately absent: the partition is over BARE tool
    # names, and MCP exposure is cut off by --strict-mcp-config plus the
    # latch's own startswith("mcp__") rule. Admitting them here would make
    # this test permanently unsatisfiable and invite "fixing" it by deleting
    # names.
    assert not [t for t in observed if t.startswith("mcp__")], (
        "observed_tools.json must carry bare tool names only"
    )

    disallowed = {e.strip() for e in leerie.DISALLOWED_TOOLS.split(",")}
    covered = leerie.KNOWN_TOOLS | disallowed

    unclassified = sorted(set(observed) - covered)
    assert not unclassified, (
        f"observed tool(s) {unclassified} are in neither leerie.KNOWN_TOOLS "
        "nor leerie.DISALLOWED_TOOLS — a CLI-shipped tool has gone "
        "unclassified"
    )


def test_the_two_lists_are_disjoint(leerie):
    """Nothing an acting worker is allowed may also be denied.

    Derived rather than enumerated: a hand-written list of "writers that must
    not be denied" covers only the names someone thought of, and needs editing
    every time ACT_TOOLS grows. The deny list is global, so any overlap
    silently removes a capability from implementer/integrator/conformer/rebaser
    against arbitrary user repos.
    """
    allowed = leerie._bare_tool_names(leerie.ACT_TOOLS)
    denied = {e.strip() for e in leerie.DISALLOWED_TOOLS.split(",")}
    overlap = allowed & denied
    assert not overlap, (
        f"{sorted(overlap)} are in ACT_TOOLS and also denied; the deny list is "
        "global, so this strips the capability from every acting worker in "
        "every user repo")


def test_notebook_edit_is_classified_as_an_act_tool(leerie):
    """Not denied, but still classified — otherwise it drops out of
    KNOWN_TOOLS and the observed-surface partition below reports it as an
    unclassified CLI tool."""
    assert "NotebookEdit" in {e.split("(", 1)[0]
                              for e in leerie.ACT_TOOLS.split(",")}
    assert "NotebookEdit" in leerie.KNOWN_TOOLS
