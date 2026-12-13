"""A stand-in for the `claude` CLI's side of `claude_p`'s schema contract.

`claude_p` validates nothing itself: it passes the schema inline as
`--json-schema`, the CLI validates the worker's final output against it and
sets `structured_output` in the result envelope only when it conforms. So the
stub replaces `_invoke`, reads the schema out of the argv `claude_p` built
(never out of `SCHEMAS`), and applies `jsonschema` to the payload it was
given. Everything between the caller and `_invoke` is the real code.

Needs `jsonschema`; a test module gates itself on `conftest.HAS_JSONSCHEMA`.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import ModuleType
from typing import Any

# The workers that act in a tree of their own; every other one is called the
# way a judgment worker is, `autonomous=False` (DESIGN §12).
_ACTING_WORKERS = frozenset(
    {"implementer", "integrator", "rebaser", "conformer"})

_CAPS = {"worker_timeout_sec": 60, "max_total_workers": 99}


class ClaudeCliStub:
    """An `_invoke` replacement whose worker always answers `payload`."""

    def __init__(self, payload: Any) -> None:
        self.payload = payload
        self.schemas: list[dict] = []  # parsed from each invocation's argv
        self.prompts: list[str] = []   # each invocation's stdin

    @property
    def invocations(self) -> int:
        return len(self.schemas)

    async def __call__(self, cmd: list[str], *args: Any,
                       **kwargs: Any) -> dict:
        import jsonschema  # type: ignore

        schema = json.loads(cmd[cmd.index("--json-schema") + 1])
        self.schemas.append(schema)
        self.prompts.append(kwargs.get("stdin_data") or "")
        envelope = {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "terminal_reason": "completed",
            "num_turns": 1,
            "total_cost_usd": 0.0,
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "result": json.dumps(self.payload),
        }
        validator = jsonschema.validators.validator_for(schema)(schema)
        if validator.is_valid(self.payload):
            # Through JSON, as the real envelope comes: the caller gets an
            # equal value, never the test's own object.
            envelope["structured_output"] = json.loads(envelope["result"])
        return envelope


def _state(leerie: ModuleType, state_root: Path) -> Any:
    """Enough of a `State` for `claude_p`, without a run (the setup of
    tests/test_capture_call.py)."""
    run_dir = state_root / "runs" / "test-run-001"
    run_dir.mkdir(parents=True, exist_ok=True)
    st = leerie.State.__new__(leerie.State)
    st.leerie_root = state_root
    st.repo_root = "/leerie-test-user-repo"
    st.run_id = "test-run-001"
    st.run_dir = run_dir
    st.path = run_dir / "state.json"
    st.path.write_text("{}")
    st.data = {"telemetry": {"calls": 0, "cost_usd": 0.0,
                             "input_tokens": 0, "output_tokens": 0},
               "verbosity": "quiet"}
    return st


def run_claude_p(leerie: ModuleType, monkeypatch: Any, tmp_path: Path,
                 schema_key: str, stub: ClaudeCliStub) -> dict:
    """Call the real `claude_p` for `schema_key` with `stub` as the CLI."""
    monkeypatch.setattr(leerie, "_invoke", stub)
    # Otherwise the first call probes a real `claude` binary for the flag.
    monkeypatch.setattr(leerie, "_APPEND_SYSTEM_PROMPT_FILE_SUPPORTED", True)
    st = _state(leerie, tmp_path)
    cwd = tmp_path / "tree"  # not `st.repo_root`: the §12 containment gate
    cwd.mkdir(exist_ok=True)
    return asyncio.run(leerie.claude_p(
        user_prompt="synthetic user prompt",
        system_prompt="synthetic system prompt",
        schema_key=schema_key,
        cwd=str(cwd),
        allowed_tools="Read",
        max_turns=5,
        autonomous=schema_key in _ACTING_WORKERS,
        caps=_CAPS,
        st=st,
        model="sonnet",
        sid=f"test-{schema_key}",
    ))
