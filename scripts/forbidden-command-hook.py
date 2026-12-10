#!/usr/bin/env python3
"""PreToolUse hook: deny a Bash call that runs a command the task forbids, or
that kills processes by name or pattern; and, for a worker whose shell grant
is a list of Bash rules, allow a call whose every command the grant names or
runs no program (DESIGN §8 *A reader's grant holds in every shape the shell
composes it*).

Wired by `claude_p` through `--settings` (`_forbidden_command_hook_settings`
in orchestrator/leerie.py; DESIGN §9 *A command the task forbids is denied in
every spelling* and *A worker never kills a process by name*). argv[1] is the
payload, base64-encoded JSON: {"forbidden": [...], "kills": bool}, plus
"reader": {"allow": [...], "revisions": [...] | null} for a reader, and
"probe_shell" for a falsifier, whose shell runs its probe and reads: a call
its grant does not hold is denied, and "test_runs" for a judgment worker
granted the test runner, whose runner runs only the test files it names
(DESIGN §9 *An advisory whole-PR review feeds the final conformer*), and
"axes" for a conformer, whose build, lint or test run reaching the axis's
breadth is denied (DESIGN §9 *A conformer cannot re-run a whole axis, and
code enforces it*).
`revisions` is a list for a base-tree
reader, whose git the hook holds to HEAD and those commits
(`_base_tree_git_denial`). A bare list is the forbidden-commands-only
shape. The matcher is leerie's own, imported
from the sibling `orchestrator/` directory, so the hook and the orchestrator
can never disagree about what matches.

This hook runs before EVERY Bash call of every acting worker, and no process
here can write bytecode beside leerie's source (a read-only mount; a confined
worker writes nothing of leerie's), so leerie is loaded by `load_leerie`
below: from the checked-hash bytecode the orchestrator wrote for exactly this
source (`_ensure_orchestrator_bytecode`), never compiled per call (DESIGN §9
*A script that imports the orchestrator never compiles it*). The loader lives
in this file, the per-call process, so it adds no module of its own to
compile; `worker-guard.py`, `selfcheck.py` and the orchestrator take it from
here. A kills-only payload first checks the raw command text for the
substrings every kill form the matcher recognises must contain, and allows
without loading leerie when none is there. `tests/test_process_kill_deny.py`
pins that every recognised kill form passes this prefilter. Fails open: any
error allows the call — the deny rules still stand."""
import base64
import importlib.util
import io
import json
import marshal
import os
import sys
import types

# PEP 552 flags: hash-based (bit 0), checked against the source (bit 1).
_CHECKED_HASH = 0b11
_HEADER = 16


def code_root() -> str:
    """Leerie's code root: the directory holding `orchestrator/` and
    `scripts/`, this file's parent's parent."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bytecode_dir(root: str) -> str:
    """Where the orchestrator's bytecode lives for the code at `root`: the
    root's sibling `leerie-bytecode` (in the container
    `/opt/leerie-bytecode`), outside the read-only code mount."""
    return os.path.join(os.path.dirname(root), "leerie-bytecode")


def bytecode_name() -> str:
    """The file's name, by this interpreter's cache tag: an interpreter of
    another version never reads it."""
    return f"leerie.{sys.implementation.cache_tag}.pyc"


def header(source: bytes) -> bytes:
    """The header checked-hash bytecode of `source` carries for this
    interpreter."""
    return (importlib.util.MAGIC_NUMBER
            + _CHECKED_HASH.to_bytes(4, "little")
            + importlib.util.source_hash(source))


def compile_source(source: bytes, path: str) -> types.CodeType:
    """`source` compiled as the import system compiles a module (no
    inherited future flags), at optimisation level 0."""
    return compile(source, path, "exec", dont_inherit=True, optimize=0)


def pyc(code: types.CodeType, source: bytes) -> bytes:
    """Checked-hash bytecode holding `code`, compiled from `source`."""
    return header(source) + marshal.dumps(code)


def code_of(data: bytes, source: bytes) -> types.CodeType | None:
    """The code object in `data` when it is checked-hash bytecode of exactly
    `source` for this interpreter, else None: another source, another
    interpreter version, an unchecked or timestamp file, or a cut-short one
    is never run."""
    if len(data) <= _HEADER or data[:_HEADER] != header(source):
        return None
    try:
        code = marshal.loads(memoryview(data)[_HEADER:])
    except (EOFError, ValueError, TypeError):
        return None
    return code if isinstance(code, types.CodeType) else None


def load_leerie(root: str | None = None) -> types.ModuleType:
    """`orchestrator/leerie.py` under `root` (default: this file's code
    root) as the module `leerie`: run from its bytecode when that is
    checked-hash bytecode of the source as it stands, else imported from the
    source, as the scripts always did. Nothing process-wide changes (no
    `sys.pycache_prefix`): every other module loads from its own bytecode."""
    root = root or code_root()
    orch = os.path.join(root, "orchestrator")
    sys.path.insert(0, orch)
    src = os.path.join(orch, "leerie.py")
    try:
        with open(src, "rb") as f:
            source = f.read()
        with open(os.path.join(bytecode_dir(root), bytecode_name()),
                  "rb") as f:
            code = code_of(f.read(), source)
    except OSError:
        code = None
    if code is None:
        import leerie
        return leerie
    spec = importlib.util.spec_from_file_location("leerie", src)
    mod = importlib.util.module_from_spec(spec)
    # Registered before it runs, as an import registers a module: anything
    # that looks itself up by module name (a dataclass) finds it.
    sys.modules["leerie"] = mod
    try:
        exec(code, mod.__dict__)
    except BaseException:
        sys.modules.pop("leerie", None)
        raise
    return mod


# Every kill the matcher denies has a `kill`-family head (pkill, killall,
# killall5, kill) or `fuser -k` somewhere in the command text.
_KILL_SUBSTRINGS = ("kill", "fuser")


def _needs_matcher(payload: object, command: object) -> bool:
    if not isinstance(command, str):
        return False
    if isinstance(payload, list):
        return bool(payload)
    if not isinstance(payload, dict):
        return False
    if (payload.get("forbidden") or isinstance(payload.get("reader"), dict)
            or isinstance(payload.get("probe_shell"), dict)
            or isinstance(payload.get("test_runs"), dict)
            or payload.get("axes")):
        return True
    return payload.get("kills") is True and any(
        s in command for s in _KILL_SUBSTRINGS)


def main() -> int:
    try:
        payload = json.loads(base64.b64decode(sys.argv[1]).decode("utf-8"))
        raw = sys.stdin.read()
        event = json.loads(raw)
        command = ((event.get("tool_input") or {}).get("command")
                   if isinstance(event, dict) else None)
    except Exception:
        return 0
    if not _needs_matcher(payload, command):
        return 0
    try:
        leerie = load_leerie()
    except Exception:
        return 0
    return leerie._forbidden_command_hook_main(
        sys.argv, io.StringIO(raw), sys.stdout)


if __name__ == "__main__":
    sys.exit(main())
