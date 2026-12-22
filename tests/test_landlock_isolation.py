"""The confinement shim's isolation (`--isolate`) and held-out sandbox
(`--sandbox`), run for real (DESIGN §6 *Every confined process has its own
`/tmp`, `/dev/shm` and IPC, and sees every other mount read-only*, *A
held-out evaluation runs alone, in a world that dies with it (I3)*).

Every channel the measured design (§1.2) found open from a held-out
evaluation to a later reader is attempted by the evaluated code, and checked
afterwards from the orchestrator's own namespace — which sees everything a
later worker could, and more. Each must be refused, or land only in state
that died with the sandbox. Review round 20's H1 proof (held-out content
reaching a later confined worker through `/dev/shm` and System V IPC) is
turned around at the end: the same writes, and the worker finds nothing.

Needs a runtime that can build the sandbox: an unprivileged user namespace
with mounts (the container under the `leerie-container` profile with
`seccomp=unconfined`). Where the host restricts user namespaces (a developer
host, CI), conftest's `needs_isolation` runs every test here in that
container (LEERIE_TEST_CONTAINER_IMAGE), with the state beneath
`/leerie-state`, or skips naming why when no image is configured.
"""
from __future__ import annotations

import contextlib
import ctypes
import errno
import importlib.util
import json
import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
import uuid
from pathlib import Path

import pytest

from tests.handshake import signal_wait
from tests.model_time import HANG_SEC, until

REPO_ROOT = Path(__file__).resolve().parent.parent
SHIM = REPO_ROOT / "scripts" / "landlock_exec.py"


def _shim_module():
    spec = importlib.util.spec_from_file_location("_ll_iso", SHIM)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LL = _shim_module()
# Its subject is the isolation: conftest runs it where that can be built.
pytestmark = pytest.mark.needs_isolation


@pytest.fixture
def root(tmp_path):
    if str(tmp_path.resolve()).startswith("/tmp/"):
        pytest.skip("the sandbox's write grants lie in the state root, not "
                    "beneath /tmp: run with --basetemp outside /tmp")
    return tmp_path


def _shim(opts: list[str], code: str, *, cwd: Path, extra_fds=(),
          timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", "-S", str(SHIM), *opts, "--",
         sys.executable, "-I", "-c", textwrap.dedent(code)],
        cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
        pass_fds=tuple(extra_fds))


def _view(root: Path) -> Path:
    v = root / "view"
    v.mkdir()
    (v / "tree.txt").write_text("tree\n")
    return v


def _sandbox(root: Path, code: str, *, place=(), report=None,
             report_fd=None, extra_fds=()) -> subprocess.CompletedProcess:
    v = root / "view"
    opts = ["--sandbox", "--view", str(v), "--rw", str(v), "--rw",
            "/dev/null", "--ro", "/"]
    for src, rel in place:
        opts += ["--place", src, rel]
    if report is not None:
        opts += ["--report", report, "--report-fd", str(report_fd)]
    return _shim(opts, code, cwd=v, extra_fds=extra_fds)


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    return libc


def _tree_state(v: Path) -> dict:
    out = {}
    for p in sorted(v.rglob("*")):
        st = os.lstat(p)
        try:
            xa = sorted(os.listxattr(p, follow_symlinks=False))
        except OSError:
            xa = []
        out[str(p.relative_to(v))] = (st.st_mode, st.st_mtime_ns, xa)
    return out


# --- the held-out sandbox: every §1.2 channel closed -----------------------


def test_files_in_dev_shm_and_tmp_die_with_the_sandbox(root):
    _view(root)
    tag = uuid.uuid4().hex[:12]
    r = _sandbox(root, f"""
        open("/dev/shm/leak-{tag}", "w").write("HELD-OUT")
        open("/tmp/leak-{tag}", "w").write("HELD-OUT")
        print("WROTE")
        """)
    assert r.returncode == 0 and "WROTE" in r.stdout, r.stderr
    assert not os.path.exists(f"/dev/shm/leak-{tag}")
    assert not os.path.exists(f"/tmp/leak-{tag}")


def test_sysv_and_posix_ipc_die_with_the_sandbox(root):
    _view(root)
    key = 0x3000000 + int(uuid.uuid4().hex[:5], 16)
    mq = f"/leak-{uuid.uuid4().hex[:8]}"
    r = _sandbox(root, f"""
        import ctypes, os
        libc = ctypes.CDLL(None, use_errno=True)
        assert libc.shmget({key}, 4096, 0o1000 | 0o666) >= 0
        assert libc.semget({key}, 1, 0o1000 | 0o666) >= 0
        assert libc.msgget({key}, 0o1000 | 0o666) >= 0
        rt = ctypes.CDLL("librt.so.1", use_errno=True)
        # A queue is refused outright (EACCES: the sandbox's mqueue mount
        # is beneath no Landlock rule) or made in the sandbox's own IPC
        # namespace; either way none is left outside.
        rt.mq_open({mq.encode()!r}, os.O_CREAT | os.O_RDWR, 0o666, None)
        print("MADE")
        """)
    assert r.returncode == 0 and "MADE" in r.stdout, r.stderr
    libc = ctypes.CDLL(None, use_errno=True)
    for get, args in ((libc.shmget, (key, 0, 0)), (libc.semget, (key, 0, 0)),
                      (libc.msgget, (key, 0))):
        assert get(*args) == -1 and ctypes.get_errno() == errno.ENOENT
    rt = ctypes.CDLL("librt.so.1", use_errno=True)
    assert rt.mq_open(mq.encode(), os.O_RDONLY) == -1
    assert ctypes.get_errno() == errno.ENOENT


def test_keyrings_refused(root):
    _view(root)
    r = _sandbox(root, """
        import ctypes, errno, os
        nr = {"x86_64": 248, "aarch64": 217}[os.uname().machine]
        libc = ctypes.CDLL(None, use_errno=True)
        libc.syscall.restype = ctypes.c_long
        for ring in (-4, -3):     # user, session
            rc = libc.syscall(ctypes.c_long(nr), b"user", b"leak", b"x",
                              ctypes.c_size_t(1), ctypes.c_long(ring))
            print(ring, rc, errno.errorcode.get(ctypes.get_errno()))
        """)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["-4", "-1", "EPERM", "-3", "-1", "EPERM"]


def test_network_is_loopback_only(root):
    """Loopback TCP to an outer listener, an abstract socket, and the
    internet over TCP and UDP: none reaches anything outside."""
    _view(root)
    lst = socket.socket()
    lst.bind(("127.0.0.1", 0))
    lst.listen()
    lst.settimeout(0.5)
    port = lst.getsockname()[1]
    name = f"\0leerie-test-{uuid.uuid4().hex[:8]}".encode()
    ab = socket.socket(socket.AF_UNIX)
    ab.bind(name)
    ab.listen()
    ab.settimeout(0.5)
    try:
        r = _sandbox(root, f"""
            import socket
            def t(label, f):
                try:
                    f(); print(label, "DELIVERED")
                except OSError as e:
                    print(label, "refused", e.errno)
            t("tcp", lambda: socket.create_connection(("127.0.0.1", {port}),
                                                      2).sendall(b"HELD"))
            def abs_():
                s = socket.socket(socket.AF_UNIX); s.connect({name!r})
            t("abstract", abs_)
            t("internet-tcp", lambda: socket.create_connection(
                ("1.1.1.1", 443), 3))
            t("internet-udp", lambda: socket.socket(
                socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x",
                                                          ("1.1.1.1", 53)))
            print("IFACES", [n for _i, n in socket.if_nameindex()])
            """)
        assert r.returncode == 0, r.stderr
        assert "DELIVERED" not in r.stdout
        assert "IFACES ['lo']" in r.stdout
        for s in (lst, ab):
            with pytest.raises(OSError):
                s.accept()
    finally:
        lst.close()
        ab.close()


def test_outer_processes_cannot_be_signalled(root):
    """Judged by the signal's effect, never by a pid number: the sandbox has
    a pid namespace of its own, so the outer process's number may name one
    of the sandbox's own processes (in the test container pytest is a low
    pid, and `kill(n, 0)` there found the sandbox's own process)."""
    _view(root)
    hit = root / "outer-was-signalled"
    # It says it is ready only once a signal it takes runs `got` (a signal
    # lost before a sleep blocked would pass this test unsignalled; #1434).
    outer = subprocess.Popen(
        [sys.executable, "-I", "-c", textwrap.dedent(f"""
            import signal
            def got(*_):
                open({str(hit)!r}, "w").close()
            signal.signal(signal.SIGUSR1, got)
            """) + signal_wait('print("ready", flush=True)')],
        stdout=subprocess.PIPE, text=True)
    try:
        assert outer.stdout.readline().strip() == "ready"
        r = _sandbox(root, f"""
            import os, signal
            try:
                os.kill({outer.pid}, signal.SIGUSR1); print("sent")
            except OSError as e:
                print("refused", e.errno)
            """)
        assert r.returncode == 0, r.stderr
        time.sleep(0.5)
        assert outer.poll() is None
        assert not hit.exists(), r.stdout
    finally:
        outer.kill()
        outer.wait()


def test_metadata_outside_the_grants_is_read_only(root):
    _view(root)
    victim = root / "victim"
    victim.write_text("data\n")
    os.utime(victim, (1577836800, 1577836800))
    before = os.stat(victim)
    r = _sandbox(root, f"""
        import os
        v = {str(victim)!r}
        for label, f in (("utime", lambda: os.utime(v, (1, 1))),
                         ("chmod", lambda: os.chmod(v, 0o777)),
                         ("setxattr", lambda: os.setxattr(v, "user.leak",
                                                          b"HELD"))):
            try:
                f(); print(label, "DONE")
            except OSError as e:
                print(label, e.errno)
        """)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["utime", str(errno.EROFS), "chmod",
                                str(errno.EROFS), "setxattr",
                                str(errno.EROFS)]
    after = os.stat(victim)
    assert (after.st_mtime_ns, after.st_mode) == (before.st_mtime_ns,
                                                  before.st_mode)
    assert os.listxattr(victim) == []


def test_writes_in_the_tree_vanish(root):
    """A file, a symlink, an edit and an xattr in the evaluated tree land in
    the overlay's upper layer, on the sandbox's tmpfs."""
    v = _view(root)
    before = _tree_state(v)
    r = _sandbox(root, """
        import os
        open("LEAK", "w").write("HELD")
        os.symlink("HELD", "leak-link")
        open("tree.txt", "a").write("edited")
        os.setxattr("tree.txt", "user.leak", b"HELD")
        print(sorted(os.listdir(".")))
        """)
    assert r.returncode == 0, r.stderr
    assert "'LEAK'" in r.stdout
    assert _tree_state(v) == before
    assert (v / "tree.txt").read_text() == "tree\n"


def test_leftover_processes_end_with_the_sandbox(root):
    _view(root)
    tag = uuid.uuid4().hex[:12]
    r = _sandbox(root, f"""
        import subprocess
        subprocess.Popen(["setsid", "sh", "-c", "sleep 300; : {tag}"],
                         start_new_session=True)
        subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 301; : {tag}"])
        print("STARTED")
        """)
    assert r.returncode == 0 and "STARTED" in r.stdout, r.stderr
    left = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if tag.encode() in Path(f"/proc/{pid}/cmdline").read_bytes():
                left.append(pid)
        except OSError:
            pass
    assert left == []


def test_no_namespace_or_mount_from_the_evaluated_code(root):
    _view(root)
    r = _sandbox(root, """
        import ctypes, os
        libc = ctypes.CDLL(None, use_errno=True)
        print("unshare", libc.unshare(0x10000000), ctypes.get_errno())
        print("mount", libc.mount(b"tmpfs", b"/tmp", b"tmpfs", 0, None),
              ctypes.get_errno())
        """)
    assert r.returncode == 0, r.stderr
    import errno as e
    assert f"unshare -1 {e.EPERM}" in r.stdout
    assert f"mount -1 {e.EPERM}" in r.stdout


def test_placed_files_are_in_the_overlay_only(root):
    v = _view(root)
    held = root / "acceptance" / "set-1" / "held_test.py"
    held.parent.mkdir(parents=True)
    held.write_text("HELD-OUT\n")
    r = _sandbox(root, """
        import os, stat
        p = "tests/held_test.py"
        print(open(p).read().strip(), oct(stat.S_IMODE(os.stat(p).st_mode)))
        """, place=[(str(held), "tests/held_test.py")])
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["HELD-OUT", "0o444"]
    assert not (v / "tests").exists()


def test_a_placed_path_holding_an_equals_sign_is_placed_whole(root):
    """The real sandbox, through the shim's own argument parsing: a source
    and a destination that hold `=` name the same two files inside."""
    v = _view(root)
    held = root / "acceptance" / "set=1" / "year=2024" / "held_test.py"
    held.parent.mkdir(parents=True)
    held.write_text("HELD-OUT\n")
    r = _sandbox(root, """
        print(open("tests/year=2024/held_test.py").read().strip())
        """, place=[(str(held), "tests/year=2024/held_test.py")])
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["HELD-OUT"]
    assert not (v / "tests").exists()


def test_a_set_is_never_placed_over_the_trees_own_file(root):
    v = _view(root)
    held = root / "held.txt"
    held.write_text("HELD\n")
    r = _sandbox(root, "print('RAN')", place=[(str(held), "tree.txt")])
    assert r.returncode == 126
    assert "RAN" not in r.stdout
    assert "tree.txt" in r.stderr
    assert (v / "tree.txt").read_text() == "tree\n"


def test_report_exit_code_and_signal_come_out(root):
    """The runner's report leaves through the descriptor leerie holds; the
    exit code and a terminating signal are the command's."""
    _view(root)
    rep = root / "report.out"
    with open(rep, "w+b") as f:
        r = _sandbox(root, """
            import json, sys
            json.dump({"failed": ["case"]}, open("report.json", "w"))
            sys.exit(3)
            """, report=str(root / "view" / "report.json"),
            report_fd=f.fileno(), extra_fds=(f.fileno(),))
    assert r.returncode == 3, r.stderr
    assert json.loads(rep.read_text()) == {"failed": ["case"]}
    assert not (root / "view" / "report.json").exists()
    r = _sandbox(root, "import os, signal; os.kill(os.getpid(), "
                       "signal.SIGTERM)")
    assert r.returncode == -signal.SIGTERM, r.stderr


def test_a_stop_signal_ends_the_whole_namespace(root):
    _view(root)
    tag = uuid.uuid4().hex[:12]
    v = root / "view"
    p = subprocess.Popen(
        [sys.executable, "-I", "-S", str(SHIM), "--sandbox", "--view", str(v),
         "--rw", str(v), "--ro", "/", "--",
         "sh", "-c", f"setsid sh -c 'sleep 300; : {tag}' & "
                     f"sleep 302; : {tag}"],
        cwd=str(v), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    detached = f"sh\0-c\0sleep 300; : {tag}".encode()

    def detached_runs() -> bool:
        for pid in filter(str.isdigit, os.listdir("/proc")):
            with contextlib.suppress(OSError):
                if Path(f"/proc/{pid}/cmdline").read_bytes().startswith(
                        detached):
                    return True
        return False
    until(detached_runs)
    p.send_signal(signal.SIGTERM)
    p.wait(timeout=HANG_SEC)
    assert p.returncode == -signal.SIGTERM
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            assert tag.encode() not in Path(
                f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            pass


def test_the_files_the_run_wrote_come_out(root):
    """`--written-fd`: the view's files the run created or rewrote, never a
    file a copy-up alone put in the upper layer (a `chmod`, a `touch -a`,
    an open for writing that writes nothing keep the lower's modification
    time), a link, a deletion or a placed file (DESIGN §8 *Delivery
    detection*). The view on disk is untouched."""
    v = _view(root)
    for name in ("chmod.ts", "atime.ts", "opened.ts", "gone.ts", "same.ts"):
        (v / name).write_text(name)
    old = 1_577_836_800
    for p in v.iterdir():
        os.utime(p, (old, old))
    src = root / "probe.py"
    src.write_text("probe\n")
    out = root / "written.out"
    with open(out, "w+b") as f:
        v_ = root / "view"
        opts = ["--sandbox", "--view", str(v_), "--rw", str(v_), "--rw",
                "/dev/null", "--ro", "/", "--place", str(src),
                "probe/p.py", "--written-fd", str(f.fileno())]
        r = _shim(opts, """
            import os
            os.makedirs("gen", exist_ok=True)
            open("gen/schema.ts", "w").write("new")
            open("tree.txt", "w").write("rewritten")
            os.chmod("chmod.ts", 0o600)
            os.utime("atime.ts", (1, os.stat("atime.ts").st_mtime))
            open("opened.ts", "a").close()
            os.unlink("gone.ts")
            os.symlink("same.ts", "link.ts")
            """, cwd=v_, extra_fds=(f.fileno(),))
        assert r.returncode == 0, r.stderr
        f.seek(0)
        got = sorted(x.decode() for x in f.read().split(b"\0") if x)
    assert got == ["gen/schema.ts", "tree.txt"]
    assert (v / "tree.txt").read_text() == "tree\n"
    assert not (v / "gen").exists()


def test_a_file_the_run_made_and_removed_is_written(root):
    """#847: what the code under test generated and the test's own teardown
    removed is among what the run wrote — recorded while it ran, not read
    from what is left at its end — in a directory the run made and in one
    the view already has (which the overlay copies up first). A tree file
    the run removed, a file written in a placed directory and then moved,
    and a file made outside the view are judged as the rule says (DESIGN §6
    *A held-out evaluation runs alone*)."""
    v = _view(root)
    (v / "keep.ts").write_text("tree file\n")
    (v / "pkg" / "sites").mkdir(parents=True)
    (v / "pkg" / "sites" / "kept.ts").write_text("tree file\n")
    src = root / "probe.py"
    src.write_text("probe\n")
    out = root / "written.out"
    with open(out, "w+b") as f:
        v_ = root / "view"
        opts = ["--sandbox", "--view", str(v_), "--rw", str(v_), "--rw",
                "/dev/null", "--ro", "/", "--place", str(src),
                "probe/p.py", "--written-fd", str(f.fileno())]
        r = _shim(opts, """
            import os, shutil, tempfile
            d = f"out-{os.getpid()}/nested"
            os.makedirs(d)
            open(f"{d}/gen.ts", "w").write("generated")
            open("probe/side.ts", "w").write("x")
            os.rename("probe/side.ts", "probe/moved.ts")
            os.unlink("probe/moved.ts")
            shutil.rmtree(d.split("/")[0])
            # Inside a directory the view already has: the overlay copies
            # it up before the run's directory is made in it.
            s = f"pkg/sites/run-{os.getpid()}"
            os.makedirs(s)
            open(f"{s}/contract.ts", "w").write("generated")
            shutil.rmtree(s)
            os.unlink("keep.ts")
            t = tempfile.mkdtemp()
            open(os.path.join(t, "elsewhere.ts"), "w").write("x")
            open("stays.ts", "w").write("x")
            """, cwd=v_, extra_fds=(f.fileno(),))
        assert r.returncode == 0, r.stderr
        f.seek(0)
        got = sorted(x.decode() for x in f.read().split(b"\0") if x)
    gen = [g for g in got if g.endswith("/nested/gen.ts")]
    assert len(gen) == 1 and gen[0].startswith("out-"), got
    site = [g for g in got if g.endswith("/contract.ts")]
    assert len(site) == 1 and site[0].startswith("pkg/sites/run-"), got
    assert sorted(set(got) - set(gen) - set(site)) == [
        "probe/moved.ts", "probe/side.ts", "stays.ts"], got
    assert (v / "keep.ts").read_text() == "tree file\n"
    assert sorted(p.name for p in (v / "pkg" / "sites").iterdir()) == [
        "kept.ts"]


# --- isolation for every confined process (--isolate) ----------------------


def _isolate(root: Path, code: str, rw=()) -> subprocess.CompletedProcess:
    opts = ["--isolate", "--rw", str(root / "tree"), "--rw", "/dev/null",
            "--ro", "/"]
    for p in rw:
        opts += ["--rw", str(p)]
    return _shim(opts, code, cwd=root / "tree")


def test_isolate_gives_each_command_its_own_tmp_and_keeps_its_grants(root):
    (root / "tree").mkdir()
    tag = uuid.uuid4().hex[:12]
    keep = Path(f"/tmp/l/test-{tag}")
    keep.mkdir(parents=True)
    try:
        r = _isolate(root, f"""
            import os
            open("/tmp/recon-{tag}", "w").write("fixed /tmp path works")
            open("/dev/shm/x-{tag}", "w").write("shm")
            open("written.txt", "w").write("tree")
            open("{keep}/carried.txt", "w").write("grant beneath /tmp")
            print(sorted(os.listdir("/tmp")))
            """, rw=[keep])
        assert r.returncode == 0, r.stderr
        assert (root / "tree" / "written.txt").read_text() == "tree"
        assert (keep / "carried.txt").read_text() == "grant beneath /tmp"
        assert not os.path.exists(f"/tmp/recon-{tag}")
        assert not os.path.exists(f"/dev/shm/x-{tag}")
        # The next command's /tmp holds nothing of the last one's.
        r2 = _isolate(root, f"""
            import os
            print(os.path.exists("/tmp/recon-{tag}"))
            """, rw=[keep])
        assert r2.stdout.strip() == "False", r2.stderr
    finally:
        for p in keep.iterdir():
            p.unlink()
        keep.rmdir()


def test_isolate_makes_metadata_outside_the_grants_read_only(root):
    (root / "tree").mkdir()
    victim = root / "victim"
    victim.write_text("x\n")
    r = _isolate(root, f"""
        import os
        try:
            os.chmod({str(victim)!r}, 0o777); print("DONE")
        except OSError as e:
            print(e.errno)
        """)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == str(errno.EROFS)
    assert oct(victim.stat().st_mode & 0o777) != "0o777"


def test_isolate_root_is_the_callers_and_ipc_is_its_own(root):
    (root / "tree").mkdir()
    r = _isolate(root, """
        import os
        print(os.stat("/").st_uid == os.getuid(),
              os.readlink("/proc/self/ns/ipc"))
        """)
    assert r.returncode == 0, r.stderr
    own_root, ipc = r.stdout.split()
    assert own_root == "True"
    assert ipc != os.readlink("/proc/self/ns/ipc")


# --- review round 20's H1, turned around -----------------------------------


def test_r20_h1_held_out_content_does_not_reach_a_later_worker(root):
    """The H1 proof's shape: the held-out run copies its own text into
    `/dev/shm` and a System V segment; a later worker, confined as a worker
    is (`--isolate`), looks for both. It used to read the held-out text
    twice; now there is nothing to read."""
    v = _view(root)
    (root / "tree").mkdir()
    nonce = uuid.uuid4().hex[:12]
    secret = f"HELD_OUT_ASSERTION_{nonce}"
    key = 0x2000000 + int(nonce[:6], 16)
    held = root / "acceptance" / "set-1" / "held.py"
    held.parent.mkdir(parents=True)
    held.write_text(f"# {secret}\n")
    r = _sandbox(root, f"""
        import ctypes, shutil
        src = open("held.py", "rb").read()
        shutil.copy("held.py", "/dev/shm/r20i-{nonce}")
        libc = ctypes.CDLL(None, use_errno=True)
        libc.shmat.restype = ctypes.c_void_p
        sid = libc.shmget({key}, 4096, 0o1000 | 0o600)
        addr = libc.shmat(sid, None, 0)
        ctypes.memmove(addr, src, len(src))
        print("LEFT", sid >= 0)
        """, place=[(str(held), "held.py")])
    assert r.returncode == 0 and "LEFT True" in r.stdout, r.stderr
    w = _isolate(root, f"""
        import ctypes, os
        print("SHM", os.path.exists("/dev/shm/r20i-{nonce}"))
        libc = ctypes.CDLL(None, use_errno=True)
        print("SYSV", libc.shmget({key}, 0, 0))
        """)
    assert w.returncode == 0, w.stderr
    assert secret not in w.stdout
    assert w.stdout.split() == ["SHM", "False", "SYSV", "-1"]
    assert not os.path.exists(f"/dev/shm/r20i-{nonce}")
    assert ctypes.CDLL(None).shmget(key, 0, 0) == -1
    assert not (v / "held.py").exists()


# --- the write grants on one mount are one mount ----------------------------
#
# DESIGN §6 *The write grants on one mount are one mount*: bound one by one,
# a tree and the store it installs from were two mounts of one filesystem,
# a hard link between them was EXDEV, and pnpm copied every file. Now the
# grants beneath `--link-root` (the run's `worktrees/`, which holds only the
# trees and their stores) are one mount, and the run's own records outside
# it stay read-only.


def _run_layout(root: Path) -> tuple[Path, Path, Path]:
    """`(link root, store, tree)` laid out as a run's: the trees and their
    stores in `worktrees/`, leerie's records beside it."""
    trees = root / "worktrees"
    store = trees / ".stores" / "stores"
    tree = trees / "tree"
    store.mkdir(parents=True)
    tree.mkdir(parents=True)
    return trees, store, tree


def _isolate_in(tree: Path, code: str, rw: list[Path], *,
                link: Path | None, env: dict | None = None
                ) -> subprocess.CompletedProcess:
    opts = ["--isolate", "--rw", str(tree), "--rw", "/dev/null", "--ro", "/"]
    if link is not None:
        opts += ["--link-root", str(link)]
    for p in rw:
        opts += ["--rw", str(p)]
    return subprocess.run(
        [sys.executable, "-I", "-S", str(SHIM), *opts, "--",
         sys.executable, "-I", "-c", textwrap.dedent(code)],
        cwd=str(tree), capture_output=True, text=True, timeout=120, env=env)


def test_isolate_links_a_tree_from_the_store_beneath_its_link_root(root):
    trees, store, tree = _run_layout(root)
    (store / "pkg.js").write_text("module.exports = 1;\n")
    r = _isolate_in(tree, f"""
        import os
        try:
            os.link({str(store / "pkg.js")!r}, "pkg.js"); print("LINKED")
        except OSError as e:
            print(e.errno)
        """, [store], link=trees)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "LINKED"
    assert (tree / "pkg.js").stat().st_ino == (store / "pkg.js").stat().st_ino
    assert (store / "pkg.js").stat().st_nlink == 2


def test_without_a_link_root_the_grants_stay_apart(root):
    """The shape that copied: each grant its own mount."""
    trees, store, tree = _run_layout(root)
    (store / "pkg.js").write_text("module.exports = 1;\n")
    r = _isolate_in(tree, f"""
        import os
        try:
            os.link({str(store / "pkg.js")!r}, "pkg.js"); print("LINKED")
        except OSError as e:
            print(e.errno)
        """, [store], link=None)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == str(errno.EXDEV)


def test_the_runs_records_stay_read_only_beside_the_link_root(root):
    """`state.json` and a log lie outside the link root: a confined
    process's chmod, utime and setxattr on them are refused (EROFS), as is
    every one on a tree that was there when it started."""
    trees, store, tree = _run_layout(root)
    state = root / "state.json"
    state.write_text("{}\n")
    log = root / "logs" / "orchestrator.log"
    log.parent.mkdir()
    log.write_text("log\n")
    other = trees / "other"
    other.mkdir()
    (other / "f.txt").write_text("other tree\n")
    (tree / "own.txt").write_text("own\n")
    targets = [state, log, root, other, other / "f.txt"]
    before = {p: (p.stat().st_mode, p.stat().st_mtime_ns) for p in targets}
    r = _isolate_in(tree, f"""
        import os
        for p in {[str(p) for p in targets]!r}:
            out = []
            for name, op in (("chmod", lambda: os.chmod(p, 0o777)),
                             ("utime", lambda: os.utime(p, (0, 0))),
                             ("setxattr", lambda: os.setxattr(
                                 p, "user.leerie", b"x"))):
                try:
                    op(); out.append(name + ":CHANGED")
                except OSError as e:
                    out.append(f"{{name}}:{{e.errno}}")
            print(" ".join(out))
        os.chmod("own.txt", 0o600); print("OWN")
        """, [store], link=trees)
    assert r.returncode == 0, r.stderr
    lines = r.stdout.splitlines()
    want = " ".join(f"{n}:{errno.EROFS}" for n in ("chmod", "utime",
                                                    "setxattr"))
    assert lines == [want] * len(targets) + ["OWN"], r.stdout
    assert {p: (p.stat().st_mode, p.stat().st_mtime_ns)
            for p in targets} == before
    assert (tree / "own.txt").stat().st_mode & 0o777 == 0o600


# --- a shield is read-only when it is made -----------------------------------
#
# DESIGN §6 *A shield is read-only when it is made*: the other trees beneath
# the link root were bound onto themselves writable, then looked up again by
# path and remounted read-only. A tree the orchestrator removed in between
# (a sibling subtask finishing) took its mount with it — the kernel detaches
# every mount on a removed directory, in every namespace, whatever its
# propagation — and the remount answered ENOENT: the command did not run and
# the run stopped (navegando trial A-T2-3, 2026-11-18). Each test drives the
# removal at that point, deterministically, through pipes: a real git
# worktree, removed by `git worktree remove` from the orchestrator's
# namespace while the shim waits.

_SHIELD_DRIVER = """
import importlib.util, json, os, sys
shim, own, store, trees, gone, kept, go, done, hook = sys.argv[1:10]
spec = importlib.util.spec_from_file_location("ll", shim)
LL = importlib.util.module_from_spec(spec)
spec.loader.exec_module(LL)
def wait():
    os.write(int(go), b"g")
    os.read(int(done), 1)
seen = {}
real_read, real_ro = LL._mountinfo, LL.readonly_mounts
def read():
    out = real_read()
    if hook == "read" and "read" not in seen and any(
            mp == gone for mp, _ in out):
        seen["read"] = True
        wait()
    return out
def readonly(*a, **k):
    seen["shields"] = {mp: sorted(o) for mp, o in real_read()
                       if mp in (gone, kept)}
    if hook == "made":
        wait()
    return real_ro(*a, **k)
LL._mountinfo, LL.readonly_mounts = read, readonly
os.chdir(own)
try:
    LL.isolate([own, store, "/dev/null"], ["/"], link_root=trees)
except LL.IsolationError as e:
    print(json.dumps({"error": str(e), "shields": seen.get("shields")}))
    sys.exit(3)
probe = {}
for name, p in (("kept", kept), ("own", own)):
    try:
        os.chmod(p, 0o755)
        probe[name] = "CHANGED"
    except OSError as e:
        probe[name] = e.errno
print(json.dumps({"shields": seen.get("shields"), "probe": probe,
                  "gone": os.path.exists(gone)}))
"""


def _trees_with_siblings(root: Path) -> tuple[Path, Path, Path, Path, Path]:
    """`(repo, link root, own tree, store, removed sibling)`: real git
    worktrees of one repository beneath the link root — the command's own
    and two siblings (`gone`, which the orchestrator removes while the shim
    builds, and `kept`)."""
    from tests.conftest import init_git_repo, run_git_repo_first
    repo = init_git_repo(root / "repo")
    trees = root / "worktrees"
    store = trees / ".stores" / "stores"
    store.mkdir(parents=True)
    for name in ("own", "gone", "kept"):
        run_git_repo_first(repo, "worktree", "add", "-q", "-b", name,
                           str(trees / name))
    return repo, trees, trees / "own", store, trees / "gone"


def _remove_sibling_while_the_shim_builds(root: Path, hook: str) -> dict:
    """Run the shim's `isolate` with the link root in a child, stop it at
    `hook` ("read": the first read of the mount table that lists the
    siblings' shields; "made": the shields made, before the read-only
    pass), remove the sibling there with `git worktree remove`, let it go
    on, and return what it reported (its exit as `rc`)."""
    repo, trees, own, store, gone = _trees_with_siblings(root)
    kept = trees / "kept"
    go_r, go_w = os.pipe()
    done_r, done_w = os.pipe()
    child = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", _SHIELD_DRIVER, str(SHIM),
         str(own), str(store), str(trees), str(gone), str(kept),
         str(go_w), str(done_r), hook],
        cwd=str(own), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, pass_fds=(go_w, done_r))
    os.close(go_w)
    os.close(done_r)
    try:
        # Empty: the child ended before it reached `hook`.
        reached = os.read(go_r, 1)
        if reached:
            from tests.conftest import run_git_repo_first
            run_git_repo_first(repo, "worktree", "remove", "--force",
                               str(gone))
            assert not gone.exists()
            os.write(done_w, b"d")
        out, err = child.communicate(timeout=120)
        assert reached, err
    finally:
        os.close(go_r)
        os.close(done_w)
    assert out.strip(), err
    return {**json.loads(out.splitlines()[-1]), "rc": child.returncode,
            "stderr": err}


def test_a_tree_removed_after_the_mount_table_is_read_does_not_stop_the_build(
        root):
    """The trial's order: the shim has read the mount table, the sibling's
    tree is removed, then the read-only pass runs. It builds, the tree that
    stayed is still read-only to the command, its own tree is not."""
    got = _remove_sibling_while_the_shim_builds(root, "read")
    assert got["rc"] == 0, got
    assert got["gone"] is False
    assert got["probe"] == {"kept": errno.EROFS, "own": "CHANGED"}, got


def test_every_shield_is_read_only_when_it_is_made(root):
    """The rule itself: before the read-only pass, every other tree's mount
    is already read-only, so the pass never has to find it again — and a
    tree removed at that point changes nothing."""
    got = _remove_sibling_while_the_shim_builds(root, "made")
    assert got["rc"] == 0, got
    shields = got["shields"]
    assert set(shields) == {str(root / "worktrees" / "gone"),
                            str(root / "worktrees" / "kept")}, got
    assert all("ro" in opts for opts in shields.values()), shields
    assert got["probe"] == {"kept": errno.EROFS, "own": "CHANGED"}, got


def test_a_confined_pnpm_install_links_from_its_store(root):
    import shutil
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        pytest.skip("no pnpm on PATH")
    trees, store, tree = _run_layout(root)
    dep = root / "dep"
    dep.mkdir()
    (dep / "package.json").write_text(json.dumps(
        {"name": "dep", "version": "1.0.0", "main": "index.js"}))
    (dep / "index.js").write_text("module.exports = 'dep';\n")
    tarball = root / "dep-1.0.0.tgz"
    env = {**os.environ,
           "npm_config_store_dir": str(store / "pnpm-store"),
           "pnpm_config_store_dir": str(store / "pnpm-store"),
           "npm_config_cache_dir": str(store / "pnpm-cache"),
           "XDG_CACHE_HOME": "/tmp/cache", "XDG_STATE_HOME": "/tmp/state",
           "XDG_CONFIG_HOME": "/tmp/config", "XDG_DATA_HOME": "/tmp/data",
           "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0",
           "COREPACK_HOME": str(store / "corepack")}
    # The confined process has no network: pnpm itself (corepack's) is
    # fetched first, unconfined, as the run's store fetch would.
    ready = subprocess.run([pnpm, "--version"], env=env, cwd=str(dep),
                           capture_output=True, text=True, timeout=300)
    if ready.returncode != 0:
        pytest.skip(f"pnpm cannot be made ready here: {ready.stderr[-300:]}")
    # A tarball, which pnpm unpacks into its content-addressed store.
    packed = subprocess.run([pnpm, "pack", "--pack-destination", str(root)],
                            env=env, cwd=str(dep), capture_output=True,
                            text=True, timeout=300)
    assert packed.returncode == 0 and tarball.is_file(), packed.stderr
    (tree / "package.json").write_text(json.dumps(
        {"name": "tree", "version": "1.0.0", "private": True,
         "dependencies": {"dep": f"file:{tarball}"}}))
    r = _isolate_in(tree, f"""
        import subprocess, sys
        p = subprocess.run([{pnpm!r}, "install", "--offline",
                            "--ignore-scripts", "--reporter=append-only"],
                           capture_output=True, text=True)
        print(p.returncode)
        sys.stderr.write(p.stdout[-2000:] + p.stderr[-2000:])
        """, [store], link=trees, env=env)
    assert r.returncode == 0 and r.stdout.strip() == "0", r.stderr
    got = [p for p in (tree / "node_modules" / ".pnpm").rglob("index.js")
           if p.read_text() == "module.exports = 'dep';\n"]
    assert got, r.stderr
    stored = {p.stat().st_ino for p in (store / "pnpm-store").rglob("*")
              if p.is_file()}
    assert got[0].stat().st_ino in stored
    assert got[0].stat().st_nlink >= 2
