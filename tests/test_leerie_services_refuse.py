"""Leerie's own services refuse what they do not serve (DESIGN §6 *No leerie
service is reachable by a path from a process it does not serve (I3, I5)*,
*A confined process has its own network; the outside is reached only through
leerie's proxy*, *CPU is one host-wide budget, and a command waits for its
share of it*; enricai/leerie#1199).

Three layers, each executed:

- each refusal branch of the egress proxy (`_EgressProxy._handle`) and of the
  CPU claim socket (`_CpuClaimServer._serve`), driven by a real client on the
  real socket;
- the start refusals of `_egress_server` and `_cpu_claim_server`: a service
  that cannot listen stops the run (`die`) and is never cached as started;
- a process a service does not serve cannot name its socket: a repository
  command (no CLI) cannot reach the CPU claim socket, and a held-out sandbox
  cannot reach either, while the process each serves can (a control that
  proves the probe can see a reachable socket at all). These need leerie's
  isolation: `needs_isolation` runs them where it can be built.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap

import pytest

from tests.test_confined_network import _ask, proxy  # noqa: F401 (fixture)
from tests.test_cpu_budget import _fix_budget, _records, ledger  # noqa: F401


@pytest.fixture
def no_upstream(monkeypatch, leerie):
    """No operator proxy: every refusal below is the egress proxy's own,
    never a tunnel through the container's proxy variables."""
    for var in leerie._PROXY_ENV_VARS + ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)


# --- the egress proxy: every refusal branch ---------------------------------

# (request, the status line the proxy answers, what its body names). One row
# per refusal branch of `_EgressProxy._handle` / `_connect`.
_EGRESS_REFUSALS = [
    pytest.param(b"GARBAGE\r\n\r\n", b"HTTP/1.1 400 Bad Request",
                 b"bad request line", id="bad-request-line"),
    pytest.param(b"CONNECT nohost HTTP/1.1\r\n\r\n",
                 b"HTTP/1.1 400 Bad Request", b"bad CONNECT target",
                 id="bad-connect-target"),
    pytest.param(b"CONNECT 127.0.0.1:1 HTTP/1.1\r\n\r\n",
                 b"HTTP/1.1 403 Forbidden", b"refused 127.0.0.1:1 (loopback)",
                 id="connect-inside-the-container"),
    pytest.param(b"CONNECT leerie-no-such-host.invalid:443 HTTP/1.1\r\n\r\n",
                 b"HTTP/1.1 502 Bad Gateway",
                 b"cannot resolve leerie-no-such-host.invalid",
                 id="connect-unresolvable"),
    pytest.param(b"GET ftp://example.invalid/ HTTP/1.1\r\n\r\n",
                 b"HTTP/1.1 400 Bad Request",
                 b"only CONNECT and absolute http:// requests",
                 id="not-http"),
    pytest.param(b"GET http://127.0.0.1:1/ HTTP/1.1\r\nHost: x\r\n\r\n",
                 b"HTTP/1.1 403 Forbidden", b"refused 127.0.0.1:1 (loopback)",
                 id="http-inside-the-container"),
]


@pytest.mark.parametrize("request_,status,named", _EGRESS_REFUSALS)
def test_the_egress_proxy_refuses_each_request_it_does_not_serve(
        leerie, proxy, no_upstream, request_, status, named):
    out = _ask(str(proxy.socket_path), request_, read_all=True)
    head, _, body = out.partition(b"\r\n\r\n")
    assert head.split(b"\r\n", 1)[0] == status, out
    assert body.startswith(b"leerie egress proxy: ") and named in body, out
    assert b"Connection: close" in head


def test_a_request_head_over_the_limit_is_closed_unanswered(leerie, proxy):
    """A head the proxy cannot read within `_EGRESS_HEAD_MAX` is not parsed
    at all: the connection is closed and nothing is answered."""
    big = (b"GET http://example.invalid/ HTTP/1.1\r\nX: "
           + b"x" * (leerie._EGRESS_HEAD_MAX + 1) + b"\r\n\r\n")
    assert _ask(str(proxy.socket_path), big, read_all=True) == b""


def test_a_refusal_inside_the_container_is_counted(leerie, proxy,
                                                   no_upstream):
    before = proxy.refusals
    _ask(str(proxy.socket_path), b"CONNECT 127.0.0.1:1 HTTP/1.1\r\n\r\n")
    _ask(str(proxy.socket_path), b"GARBAGE\r\n\r\n")
    # Only an address inside the container counts as a refusal; a malformed
    # request is a bad request, not a destination refused.
    assert proxy.refusals == before + 1


def test_a_forward_to_a_port_nothing_listens_on_is_closed(leerie, proxy):
    """`forward(port)`'s socket pipes only to a listener on that port: with
    none there the connection is closed, nothing answered, nothing piped."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    path = proxy.forward(port)
    c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    c.settimeout(20)
    c.connect(path)
    # Nothing sent: the refusal may close before a write, which would fail
    # the write rather than the service.
    assert c.recv(64) == b""
    c.close()


# --- the CPU claim socket: only `claim` is served ---------------------------

def _claim_server(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_CPU_SERVER", None)
    return leerie._cpu_claim_server()


@pytest.mark.parametrize("sent", [b"nope\n", b"claim-all\n", b"",
                                  b"CLAIM\n"],
                         ids=["other-word", "longer-word", "nothing",
                              "other-case"])
def test_the_claim_socket_answers_only_a_claim(leerie, ledger, monkeypatch,
                                               sent):
    """A request that is not `claim` is closed unanswered and claims
    nothing; `claim` itself is answered `OK <cpus>` (the control)."""
    _fix_budget(ledger, 2)
    monkeypatch.setattr(leerie, "_CPU_CLAIM_REQUEST_SEC", 2)
    srv = _claim_server(leerie, monkeypatch)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(20)
    s.connect(str(srv.path))
    if sent:
        s.sendall(sent)
    else:
        s.shutdown(socket.SHUT_WR)
    assert s.recv(64) == b""
    s.close()
    assert _records(ledger) == []
    ok = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    ok.settimeout(20)
    ok.connect(str(srv.path))
    ok.sendall(b"claim\n")
    assert ok.recv(64).startswith(b"OK ")
    ok.close()


def test_a_client_that_never_asks_is_closed_after_the_request_deadline(
        leerie, ledger, monkeypatch):
    _fix_budget(ledger, 2)
    monkeypatch.setattr(leerie, "_CPU_CLAIM_REQUEST_SEC", 0.5)
    srv = _claim_server(leerie, monkeypatch)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(20)
    s.connect(str(srv.path))
    assert s.recv(64) == b""
    s.close()
    assert _records(ledger) == []


# --- a service that cannot listen stops the run -----------------------------

@pytest.mark.parametrize("starter,cached,said", [
    ("_cpu_claim_server", "_CPU_SERVER",
     "could not open the socket its workers' commands claim CPUs on"),
    ("_egress_server", "_EGRESS", "the egress proxy could not listen on"),
])
def test_a_service_that_cannot_listen_stops_the_run_and_is_not_kept(
        leerie, monkeypatch, tmp_path, capsys, starter, cached, said):
    """Its directory gone before it binds: `die`, nothing cached as
    started, and the next call (with a directory) starts it."""
    monkeypatch.setattr(leerie, cached, None)
    real = leerie._new_private_tmp
    monkeypatch.setattr(leerie, "_new_private_tmp",
                        lambda prefix: tmp_path / "gone" / prefix)
    with pytest.raises(SystemExit) as ex:
        getattr(leerie, starter)()
    assert ex.value.code == 1
    err = capsys.readouterr().err
    assert said in err and "DESIGN §6" in err, err
    assert getattr(leerie, cached) is None
    monkeypatch.setattr(leerie, "_new_private_tmp", real)
    started = getattr(leerie, starter)()
    try:
        assert getattr(leerie, cached) is started
        assert os.path.exists(getattr(started, "path", None)
                              or started.socket_path)
    finally:
        if starter == "_egress_server" and started._loop is not None:
            started._loop.call_soon_threadsafe(started._loop.stop)


# --- a process a service does not serve cannot name its socket --------------

# Prints, as JSON, what a connect to each socket given on argv found: the
# string "reached" or the errno's name.
_CONNECT_PROBE = textwrap.dedent("""
    import errno, json, socket, sys
    out = {}
    for path in sys.argv[1:]:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.connect(path)
            out[path] = "reached"
        except OSError as e:
            out[path] = errno.errorcode.get(e.errno, str(e.errno))
        finally:
            s.close()
    print(json.dumps(out))
""")


def _reach(leerie, argv: list[str], cwd) -> dict[str, str]:
    r = subprocess.run(argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.needs_isolation
@pytest.mark.real_heldout_sandbox
def test_only_the_processes_a_service_serves_can_name_its_socket(
        leerie, proxy, ledger, monkeypatch, tmp_path):
    """Each kind of confined process, isolated as every run's are, connects
    to the egress socket and the CPU claim socket. A worker's CLI reaches
    both; a repository command reaches the egress proxy and not the claim
    socket; a held-out sandbox reaches neither."""
    if str(tmp_path.resolve()).startswith("/tmp/"):
        pytest.skip("a held-out view must lie outside /tmp")
    _fix_budget(ledger, 2)
    monkeypatch.setenv(leerie.ISOLATE_ENV, "1")
    cpu = str(_claim_server(leerie, monkeypatch).path)
    egress = str(proxy.socket_path)
    view = tmp_path / "view"
    view.mkdir()
    probe = [sys.executable, "-I", "-S", "-c", _CONNECT_PROBE, egress, cpu]
    g = leerie.WorkerGrants(rw=("/dev/null", str(view)), ro=("/",),
                            egress=True)
    cli = _reach(leerie, leerie._confined_argv(
        g, probe, cli=True, worker_root=False), view)
    command = _reach(leerie, leerie._confined_argv(
        g, probe, worker_root=False), view)
    sandbox = _reach(leerie, leerie._confined_argv(
        g, probe, sandbox=leerie.HeldOutSandbox(view=str(view)),
        worker_root=False), view)
    assert cli == {egress: "reached", cpu: "reached"}
    assert command[egress] == "reached" and command[cpu] != "reached"
    assert sandbox[egress] != "reached" and sandbox[cpu] != "reached"
