"""A script that imports the orchestrator never compiles it (DESIGN §9 *A
script that imports the orchestrator never compiles it*; #516).

The forbidden-command hook runs before every Bash call of every acting
worker and imports `orchestrator/leerie.py`; no process there can write
bytecode beside the read-only code, so every call compiled the module from
source. The orchestrator now writes checked-hash bytecode of the source it
runs into the code root's sibling `leerie-bytecode`
(`_ensure_orchestrator_bytecode`, from `_forbidden_command_hook_settings`),
and the hook's `load_leerie` runs it only when its hash matches the source.

These run the real code on a copy of leerie's code laid out as the container
lays it out (`<base>/leerie-image` with `<base>/leerie-bytecode` beside it),
its `orchestrator/` read-only as the launch's mount is. That a pyc is what
ran is shown by a pyc whose code differs from the source's: a marker only it
prints."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT
from tests.stub_helpers import _entry_sh_rootful_block
from tests.test_forbidden_commands import _pc, _repo, _spawn
from tests.test_worker_confinement import (  # noqa: F401  (fixture)
    _abi, _grants, run)

HOOK = REPO_ROOT / "scripts" / "forbidden-command-hook.py"
DOCKERFILE = REPO_ROOT / "Dockerfile"
LAUNCHER = REPO_ROOT / "leerie"
ENTRY_SH = REPO_ROOT / "scripts" / "container-entry.sh"
MARKER = "LEERIE-RAN-FROM-BYTECODE"
# A redefinition appended to the source: code that only the marker pyc
# holds, so its output proves the pyc ran and not the source.
_MARKED = (b"\n\ndef _forbidden_command_hook_main(argv, stdin, stdout):\n"
           b"    stdout.write(" + repr(MARKER).encode() + b")\n"
           b"    return 0\n")


def _hook_module(path: Path = HOOK) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("hook_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _payload(forbidden: list, kills: bool = True) -> str:
    return base64.b64encode(json.dumps(
        {"forbidden": forbidden, "kills": kills}).encode()).decode()


def _event(cmd: str) -> str:
    return json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}})


def _code_copy(base: Path, *dirs: str) -> Path:
    """leerie's code at `<base>/leerie-image` (the directories named), with
    `<base>/leerie-bytecode` beside it, as the image lays them out; its
    `orchestrator/` read-only, as the launch's mount is, so no
    `__pycache__` can be written there."""
    root = base / "leerie-image"
    for d in dirs or ("orchestrator", "scripts"):
        shutil.copytree(REPO_ROOT / d, root / d,
                        ignore=shutil.ignore_patterns("__pycache__"))
    (base / "leerie-bytecode").mkdir(mode=0o755)
    (root / "orchestrator").chmod(0o555)
    return root


def _writable(root: Path) -> None:
    (root / "orchestrator").chmod(0o755)


def _run_hook(argv: list[str], cmd: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(argv, input=_event(cmd), capture_output=True,
                          text=True, timeout=300, **kw)


def _compiled_from_source(stderr: str, root: Path) -> list[str]:
    """The modules of leerie's code at `root` that `-v` reports compiled
    from a `.py` file: `# code object from <path>.py`, unquoted (a module
    loaded from bytecode is `# code object from '<path>.pyc'`)."""
    return [p for p in re.findall(r"^# code object from '?(.*?\.py)'?$",
                                  stderr, re.M)
            if p.startswith(str(root))]


@pytest.fixture()
def copy(tmp_path):
    root = _code_copy(tmp_path / "code")
    yield root
    _writable(root)


# --- the loader ---------------------------------------------------------------

def test_the_hook_runs_the_bytecode_that_matches_the_source(copy):
    """A pyc carrying the source's hash is what runs: the hook prints what
    only the pyc's code writes."""
    hook = _hook_module(copy / "scripts" / "forbidden-command-hook.py")
    source = (copy / "orchestrator" / "leerie.py").read_bytes()
    out = copy.parent / "leerie-bytecode" / hook.bytecode_name()
    out.write_bytes(hook.pyc(hook.compile_source(source + _MARKED, "x"),
                             source))
    p = _run_hook([sys.executable, "-I",
                   str(copy / "scripts" / "forbidden-command-hook.py"),
                   _payload(["pnpm test"])], "ls -la")
    assert p.returncode == 0, p.stderr
    assert p.stdout == MARKER


@pytest.mark.parametrize("spoil", [
    "source edited", "other interpreter", "unchecked hash", "timestamp",
    "cut short", "empty"])
def test_bytecode_that_disagrees_with_the_source_never_runs(copy, spoil):
    """Whenever the pyc and the source disagree, the source's behaviour is
    the one that runs: the forbidden command is denied by the matcher, and
    the marker the pyc's code would print is absent."""
    hook = _hook_module(copy / "scripts" / "forbidden-command-hook.py")
    src = copy / "orchestrator" / "leerie.py"
    source = src.read_bytes()
    data = hook.pyc(hook.compile_source(source + _MARKED, "x"), source)
    if spoil == "source edited":
        _writable(copy)
        src.write_bytes(source + b"\n# edited after the bytecode\n")
    elif spoil == "other interpreter":
        data = bytes([data[0] ^ 1]) + data[1:]
    elif spoil == "unchecked hash":
        data = data[:4] + (1).to_bytes(4, "little") + data[8:]
    elif spoil == "timestamp":
        data = data[:4] + (0).to_bytes(4, "little") + data[8:]
    elif spoil == "cut short":
        data = data[:len(data) // 2]
    else:
        data = b""
    (copy.parent / "leerie-bytecode" / hook.bytecode_name()).write_bytes(data)
    for cmd, denied in (("pnpm test", True), ("ls -la", False)):
        p = _run_hook([sys.executable, "-I",
                       str(copy / "scripts" / "forbidden-command-hook.py"),
                       _payload(["pnpm test"])], cmd)
        assert p.returncode == 0, p.stderr
        assert MARKER not in p.stdout
        assert ('"permissionDecision": "deny"' in p.stdout) is denied, cmd


def test_the_loader_changes_no_import_process_wide(copy):
    """Only leerie's own code comes from the bytecode directory: the module
    `leerie` runs the pyc's code (compiled here under the name `pyc-code`),
    and no `sys.pycache_prefix` sends every other module's lookup there
    (#516's third attempt compiled 119 standard-library modules per call
    so)."""
    hook = _hook_module(copy / "scripts" / "forbidden-command-hook.py")
    source = (copy / "orchestrator" / "leerie.py").read_bytes()
    (copy.parent / "leerie-bytecode" / hook.bytecode_name()).write_bytes(
        hook.pyc(hook.compile_source(source, "pyc-code"), source))
    p = subprocess.run(
        [sys.executable, "-I", "-c",
         "import importlib.util, sys\n"
         "s = importlib.util.spec_from_file_location('h', sys.argv[1])\n"
         "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
         "lee = m.load_leerie()\n"
         "print(sys.pycache_prefix, sys.modules['leerie'] is lee,"
         " lee._forbidden_command_hook_main.__code__.co_filename,"
         " lee.__file__ == sys.argv[2])",
         str(copy / "scripts" / "forbidden-command-hook.py"),
         str(copy / "orchestrator" / "leerie.py")],
        capture_output=True, text=True, timeout=300)
    assert p.returncode == 0, p.stderr
    assert p.stdout.split() == ["None", "True", "pyc-code", "True"]


# --- the builder and its wiring ----------------------------------------------

@pytest.fixture(scope="module")
def copied_leerie(tmp_path_factory):
    """The orchestrator of a full code copy (the launch snapshot's four
    directories), loaded in this process: its `ROOT` is the copy's."""
    base = tmp_path_factory.mktemp("full")
    root = _code_copy(base, "orchestrator", "scripts", "prompts",
                      ".claude-plugin")
    spec = importlib.util.spec_from_file_location(
        "leerie_copy", root / "orchestrator" / "leerie.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.ROOT == root.resolve()
    yield mod
    _writable(root)


@pytest.fixture()
def fresh(copied_leerie, monkeypatch):
    """`copied_leerie` with its bytecode directory empty and unbuilt in this
    process."""
    d = copied_leerie.ROOT.parent / "leerie-bytecode"
    d.chmod(0o755)
    for f in d.iterdir():
        f.unlink()
    monkeypatch.setattr(copied_leerie, "_ORCHESTRATOR_BYTECODE_READY", set())
    return copied_leerie


def _hook_command(settings: str) -> list[str]:
    (cmd,) = [h["command"] for e in json.loads(settings)["hooks"]["PreToolUse"]
              for h in e["hooks"] if "forbidden-command-hook" in h["command"]]
    return shlex.split(cmd)


def test_the_hook_s_producer_builds_bytecode_its_interpreter_loads(fresh):
    """`_forbidden_command_hook_settings` writes checked-hash bytecode of the
    source, named by the cache tag of the interpreter the hook command names,
    readable by any uid; that command then runs leerie from it, compiling
    nothing from source."""
    settings = fresh._forbidden_command_hook_settings(["pnpm test"])
    argv = _hook_command(settings)
    tag = subprocess.run(
        [argv[0], "-I", "-c", "import sys; print(sys.implementation.cache_tag)"],
        capture_output=True, text=True, check=True).stdout.strip()
    d = fresh.ROOT.parent / "leerie-bytecode"
    assert [f.name for f in d.iterdir()] == [f"leerie.{tag}.pyc"]
    pyc = d / f"leerie.{tag}.pyc"
    assert stat.S_IMODE(pyc.stat().st_mode) == 0o644
    hook = _hook_module(Path(argv[2]))
    source = (fresh.ROOT / "orchestrator" / "leerie.py").read_bytes()
    assert hook.code_of(pyc.read_bytes(), source) is not None
    for cmd, denied in (("pnpm test", True), ("ls -la", False),
                        ("pkill -f vitest", False)):
        p = _run_hook([argv[0], "-v", *argv[1:]], cmd)
        assert p.returncode == 0, p.stderr
        assert ('"permissionDecision": "deny"' in p.stdout) is denied, cmd
        assert _compiled_from_source(p.stderr, fresh.ROOT) == [], cmd
    # The kill deny rides the same payload when set.
    argv = _hook_command(fresh._forbidden_command_hook_settings([], True))
    p = _run_hook(argv, "pkill -f vitest")
    assert '"permissionDecision": "deny"' in p.stdout


def test_bytecode_is_rebuilt_when_the_file_left_is_stale(fresh):
    """A file another source left (a resumed run on a persisted root) is
    replaced, never trusted."""
    hook = _hook_module(fresh.ROOT / "scripts" / "forbidden-command-hook.py")
    d = fresh.ROOT.parent / "leerie-bytecode"
    stale = d / hook.bytecode_name()
    stale.write_bytes(hook.pyc(hook.compile_source(b"X = 1\n", "x"),
                               b"X = 1\n"))
    fresh._forbidden_command_hook_settings(["pnpm test"])
    source = (fresh.ROOT / "orchestrator" / "leerie.py").read_bytes()
    assert hook.code_of(stale.read_bytes(), source) is not None


def test_a_bytecode_directory_it_cannot_write_stops_the_run(fresh):
    """In the container, bytecode that cannot be written is fatal, not a
    warning: every hook call would compile leerie again."""
    d = fresh.ROOT.parent / "leerie-bytecode"
    d.chmod(0o555)
    try:
        with pytest.raises(SystemExit):
            fresh._forbidden_command_hook_settings(["pnpm test"])
    finally:
        d.chmod(0o755)


def test_outside_the_container_nothing_is_built(leerie, tmp_path):
    """Where the code root has no `leerie-bytecode` beside it (a host-side
    worker, this test suite) nothing is written, and the hook imports leerie
    from its source and still decides as before."""
    assert not (REPO_ROOT.parent / "leerie-bytecode").exists()
    argv = _hook_command(leerie._forbidden_command_hook_settings(["pnpm test"]))
    assert not (REPO_ROOT.parent / "leerie-bytecode").exists()
    p = _run_hook(argv, "pnpm test")
    assert '"permissionDecision": "deny"' in p.stdout


def test_claude_p_builds_the_bytecode_before_the_worker_starts(
        fresh, monkeypatch, tmp_path):
    """The real `claude_p` (only `_invoke` stubbed): when the worker's CLI
    is started, the bytecode its hook loads is already there, fresh for the
    source; a worker spawned with the bytecode build removed would have
    compiled on every call."""
    seen: dict = {}
    real = fresh._worker_guard

    def guard(*a, **kw):
        g = real(*a, **kw)
        d = fresh.ROOT.parent / "leerie-bytecode"
        seen["at_guard"] = sorted(f.name for f in d.iterdir())
        return g

    monkeypatch.setattr(fresh, "_worker_guard", guard)
    argv, _prompt = _spawn(fresh, monkeypatch, _repo(tmp_path, test=""),
                           data=_pc("prisma db push"))
    hook_argv = _hook_command(argv[argv.index("--settings") + 1])
    hook = _hook_module(Path(hook_argv[2]))
    pyc = fresh.ROOT.parent / "leerie-bytecode" / hook.bytecode_name()
    assert seen["at_guard"] == [pyc.name]
    source = (fresh.ROOT / "orchestrator" / "leerie.py").read_bytes()
    assert hook.code_of(pyc.read_bytes(), source) is not None
    p = _run_hook(hook_argv, "prisma db push")
    assert '"permissionDecision": "deny"' in p.stdout


@pytest.mark.skipif(_abi() < 3, reason="the host kernel has no Landlock ABI 3")
def test_a_confined_workers_hook_runs_the_bytecode(leerie, run, tmp_path,
                                                    monkeypatch):
    """The hook as a confined implementer's CLI runs it, under that worker's
    grant (`_worker_grants`): it reads the bytecode directory, cannot write
    it, and runs leerie from the bytecode, compiling nothing from source."""
    # The copy stands where the image's code does, outside the container's
    # `/tmp`, which no worker reads (`_reads_outside(tmp=False)` drops all of
    # it when the state root lies there, as pytest's tmp_path does on CI).
    monkeypatch.setattr(leerie, "SHARED_TMP", tmp_path / "no-shared-tmp")
    copy = _code_copy(tmp_path / "code")
    try:
        hook = _hook_module(copy / "scripts" / "forbidden-command-hook.py")
        d = copy.parent / "leerie-bytecode"
        source = (copy / "orchestrator" / "leerie.py").read_bytes()
        pyc = d / hook.bytecode_name()
        g = _grants(leerie, run)
        env = {**os.environ, **run["env"]}
        argv = [sys.executable, "-I",
                str(copy / "scripts" / "forbidden-command-hook.py"),
                _payload(["pnpm test"])]
        # The marker pyc: what runs inside the worker is the bytecode.
        pyc.write_bytes(hook.pyc(hook.compile_source(source + _MARKED, "x"),
                                 source))
        p = _run_hook(leerie._confined_argv(g, argv), "ls", env=env)
        assert p.returncode == 0, p.stderr
        assert p.stdout == MARKER
        # The real pyc: the deny holds and nothing compiles from source.
        pyc.write_bytes(hook.pyc(hook.compile_source(source, "x"), source))
        p = _run_hook(leerie._confined_argv(g, [argv[0], "-v", *argv[1:]]),
                      "pnpm test", env=env)
        assert '"permissionDecision": "deny"' in p.stdout, p.stderr
        assert _compiled_from_source(p.stderr, copy) == []
        w = subprocess.run(
            leerie._confined_argv(g, ["sh", "-c", f"echo x > {d}/planted"]),
            capture_output=True, text=True, env=env)
        assert w.returncode != 0
        assert not (d / "planted").exists()
    finally:
        _writable(copy)


# --- the directory, on every runtime -----------------------------------------

def test_the_bytecode_directory_is_where_the_image_makes_it(leerie):
    """The loader's rule puts the container's bytecode at
    `/opt/leerie-bytecode` for code at `/opt/leerie-image` (where
    container-entry.sh runs the orchestrator from); the image makes exactly
    that directory, and no launch mounts anything over it."""
    hook = _hook_module()
    assert hook.bytecode_dir("/opt/leerie-image") == "/opt/leerie-bytecode"
    assert "/opt/leerie-image/orchestrator/leerie.py" in ENTRY_SH.read_text()
    assert "RUN mkdir -m 0755 /opt/leerie-bytecode\n" in DOCKERFILE.read_text()
    assert ":/opt/leerie-bytecode" not in LAUNCHER.read_text()


def test_the_image_leaves_the_bytecode_directory_root_owned():
    """Rootless maps outer root to the orchestrator's inner leerie, and
    leerie's image uid to nobody: a directory chowned to leerie at build is
    unwritable there (CLAUDE.md's three-runtime rule)."""
    text = DOCKERFILE.read_text()
    lines = [ln for ln in text.splitlines() if "/opt/leerie-bytecode" in ln
             and not ln.lstrip().startswith("#")]
    assert lines == ["RUN mkdir -m 0755 /opt/leerie-bytecode"]


def test_the_rootful_guard_gives_leerie_the_bytecode_directory():
    """Rootful and Fly switch to leerie for real (`runuser`, the launch
    wrapper's `Popen(user=…)`), so the orchestrator writes the directory
    only once the entry's rootful guard chowns it; the directory only, and
    nowhere but that guard."""
    block = _entry_sh_rootful_block()
    assert "chown leerie: /opt/leerie-bytecode " in block
    assert "chown -R leerie: /opt/leerie-bytecode" not in block
    rest = ENTRY_SH.read_text().replace(block, "")
    assert "chown leerie: /opt/leerie-bytecode" not in rest
