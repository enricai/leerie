#!/usr/bin/python3 -IS
"""The shell a confined worker's CLI runs each of its commands through
(DESIGN §6 *A worker's commands cannot reach its CLI*).

Every confined worker's CLI carries `CLAUDE_CODE_SHELL_PREFIX` naming this
file (`_invoke`, and leerie's `--settings`), so it runs every Bash-tool
command and every hook as `worker-shell.py <command>`. This enters a
Landlock domain nested inside the worker's (`landlock_exec.nest`: the same
reach, the parent's grants still binding) and then runs the command with
`bash -c`. Landlock refuses a nested domain ptrace-class access to its
parent's processes, so nothing the command starts can open the CLI's
`/proc/<pid>/fd/1` — the stream leerie reads the worker's record from — or
attach to the CLI. Exits 126 without running the command when the domain
cannot be made: never a command the CLI's stream is reachable from.

The interpreter is named absolutely, with `-I -S`: this runs in the CLI's
own domain until it nests, so nothing a worker can write — a `python3`
earlier on `PATH`, a `PYTHONPATH`, a `site` directory — may run here. It
imports only the standard library and the shim beside it, by path.

When the shim gave the CLI a worker view (`--worker-root`, DESIGN §6 *The
orchestrator's root is leerie's; a repository's root is only a confined
process's*), the command then runs in it: `chroot` into the view, every
ambient capability dropped, the worker stage's environment laid over the
CLI's. This file and the CLI stay in leerie's root, and so does leerie's
own PreToolUse hooks (`forbidden-command-hook.py` and `tree-reader-hook.py`
beside this file, run by the interpreter running this): they are leerie's
code.

Each command of the worker's own (never one of leerie's hooks) first claims
its CPUs on the host's budget (DESIGN §6 *CPU is one host-wide budget, and a
command waits for its share of it*): when the shim named the orchestrator's
claim socket (`LEERIE_CPU_SOCKET`), this connects, waits for `OK <cpus>`,
pins itself to them and sets `PYTHON_CPU_COUNT`, and keeps the connection
open across the `exec`, so the claim lasts while any process of the command
holds it. A claim that cannot be made exits 126 without running the
command; a pin the kernel refuses is logged and the command runs."""
import importlib.util
import os
import socket
import sys

SHELL = "/bin/bash"
CPU_SOCKET_ENV = "LEERIE_CPU_SOCKET"
# The claim's connection, kept referenced so nothing closes it before the
# `exec` hands it on.
_CLAIM: socket.socket | None = None


_B64 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                 "0123456789+/=")


def _is_leeries_hook(words: list[str], here: str) -> bool:
    """The command is one of leerie's PreToolUse hooks as the orchestrator
    writes it: this interpreter, `-I` and the tree reader's hook beside this
    file, exactly (`_tree_reader_hook_settings`), or the forbidden-command
    hook beside this file and one base64 payload
    (`_forbidden_command_hook_settings`). Anything else is the worker's."""
    if len(words) != 1:
        return False
    reader = os.path.join(here, "tree-reader-hook.py")
    if words[0] == f"{sys.executable} -I {reader}":
        return True
    hook = os.path.join(here, "forbidden-command-hook.py")
    head = f"{sys.executable} -I {hook} "
    rest = words[0][len(head):]
    return words[0].startswith(head) and bool(rest) and set(rest) <= _B64


def claim_cpus(path: str) -> list[int]:
    """Claim this command's CPUs on the orchestrator's socket `path` and
    pin this process to them; waits for its turn. Raises OSError when the
    claim cannot be made; a pin the kernel refuses is logged and the
    command runs."""
    global _CLAIM
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        s.connect(path)
        s.sendall(b"claim\n")
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(4096)
            if not chunk:
                raise OSError("the orchestrator closed the claim")
            buf += chunk
        head, _sp, rest = buf.decode().strip().partition(" ")
        if head != "OK" or not all(c.isdigit() for c in rest.split(",")
                                   if c):
            raise OSError(f"unexpected answer {buf[:80]!r}")
        cpus = [int(c) for c in rest.split(",") if c]
        if cpus:
            try:
                os.sched_setaffinity(0, cpus)
                os.environ["PYTHON_CPU_COUNT"] = str(len(cpus))
            except OSError as e:
                # As before the budget: the command runs on every CPU, and
                # its claim still holds its own.
                print(f"leerie: could not set the command's CPU share "
                      f"({cpus}: {e.strerror or e}); it sees every CPU",
                      file=sys.stderr)
        os.set_inheritable(s.fileno(), True)
    except BaseException:
        s.close()
        raise
    _CLAIM = s
    return cpus


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: worker-shell.py COMMAND [ARGS...]", file=sys.stderr)
        return 2
    here = os.path.dirname(os.path.realpath(__file__))
    try:
        spec = importlib.util.spec_from_file_location(
            "landlock_exec", os.path.join(here, "landlock_exec.py"))
        lk = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lk)
        lk.nest()
    except OSError as e:
        print(f"leerie: cannot run the command in its own Landlock domain, "
              f"so it does not run: {e} (DESIGN §6 *A worker's commands "
              "cannot reach its CLI*)", file=sys.stderr)
        return 126
    view = os.environ.pop(lk.VIEW_ENV, None)
    root = os.environ.pop(lk.WORKER_ROOT_ENV, None)
    sock = os.environ.pop(CPU_SOCKET_ENV, None)
    if sock and not _is_leeries_hook(argv[1:], here):
        try:
            claim_cpus(sock)
        except OSError as e:
            print(f"leerie: cannot claim the command's CPUs, so it does not "
                  f"run: {e} (DESIGN §6 *CPU is one host-wide budget, and a "
                  "command waits for its share of it*)", file=sys.stderr)
            return 126
    if view and root and not _is_leeries_hook(argv[1:], here):
        try:
            lk.enter_worker_view(view, lk.worker_env_changes(root))
        except OSError as e:
            print(f"leerie: cannot run the command in the repository's "
                  f"root, so it does not run: {e} (DESIGN §6 *The "
                  "orchestrator's root is leerie's; a repository's root is "
                  "only a confined process's*)", file=sys.stderr)
            return 126
    # Marks the command as the worker's own for the CLI's `git` on PATH
    # (`scripts/cli-bin/git`): inside this domain the real git runs as the
    # worker asked (DESIGN §6 *The CLI's own git runs on leerie's terms*).
    env = {**os.environ, "LEERIE_WORKER_COMMAND": "1"}
    try:
        os.execve(SHELL, [SHELL, "-c", *argv[1:]], env)
    except OSError as e:
        print(f"leerie: cannot run {SHELL}: {e}", file=sys.stderr)
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv))
