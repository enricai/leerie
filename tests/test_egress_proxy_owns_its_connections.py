"""The egress proxy owns every connection it serves (DESIGN §6 *A confined
process has its own network*, §14 *A fan-out owns every task it starts*;
#1351).

A proxy stopped with live connections used to leave their handler tasks
pending on a loop nobody closed. When collected, each one's coroutine was
closed inside an `await` that could no longer run, and the error landed in
the unraisable hook of whatever test ran next (#1347's heal test kept its
frames, and a run-directory lock with them). So: once `stop()` returns, no
connection task is pending, the proxy's thread has ended, its loop is
closed, and nothing is ever finalised un-awaited.
"""
from __future__ import annotations

import asyncio
import contextlib
import gc
import select
import socket
import sys
import threading

import pytest

from tests.model_time import HANG_SEC, until


def _unraisable(monkeypatch) -> list[str]:
    got: list[str] = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: got.append(
        f"{u.exc_type.__name__}: {u.exc_value} [{u.object!r}]"))
    return got


def _listener(n: int) -> tuple[socket.socket, int, list[socket.socket]]:
    """A loopback listener whose first `n` accepted sockets are kept (never
    answered) in the returned list, by a thread of its own that ends with
    the `n`th: a closed socket does not wake a blocked `accept`."""
    lst = socket.socket()
    lst.bind(("127.0.0.1", 0))
    lst.listen(16)
    held: list[socket.socket] = []

    def accept() -> None:
        for _ in range(n):
            held.append(lst.accept()[0])
    threading.Thread(target=accept, daemon=True).start()
    return lst, lst.getsockname()[1], held


def _served(sock: socket.socket, sent: bytes = b"") -> bytes:
    """Every byte the peer serves `sock`, to the connection's end, once
    `sent` is sent. A peer's close shows up as EOF on the read, or as a
    broken pipe or reset on the send or the read, whichever the scheduling
    gives: each is the same end, and none is a failure of the test's. A
    peer that never ends it fails the test at the bound `until` has."""
    got = b""
    sock.settimeout(HANG_SEC)
    if sent:
        # A failed send ends nothing the peer wrote before it closed: what
        # it served is still read below.
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            sock.sendall(sent)
    with contextlib.suppress(ConnectionResetError):
        while chunk := sock.recv(4096):
            got += chunk
    return got


def _stopped(leerie, monkeypatch, p) -> tuple[list, bool, bool]:
    """Stop `p`, then collect it: what is still pending on its loop, whether
    its thread is alive and whether its loop is closed."""
    p.stop()
    pending = [t for t in asyncio.all_tasks(p._loop) if not t.done()]
    alive, closed = p._thread.is_alive(), p._loop.is_closed()
    leerie._rmtree_owned(p.dir)
    leerie._PRIVATE_TMPS.pop(str(p.dir), None)
    monkeypatch.setattr(leerie, "_EGRESS", None)
    for _ in range(3):
        gc.collect()
    return pending, alive, closed


@pytest.mark.parametrize("live", [1, 4])
def test_stopping_with_live_connections_leaves_nothing_pending(
        leerie, monkeypatch, live):
    got = _unraisable(monkeypatch)
    lst, port, held = _listener(live)
    monkeypatch.setattr(leerie, "_EGRESS", None)
    p = leerie._egress_server()
    path = p.forward(port)
    clients = []
    for _ in range(live):
        c = socket.socket(socket.AF_UNIX)
        c.connect(path)
        c.sendall(b"x")
        clients.append(c)
    until(lambda: len(held) == live)
    pending, alive, closed = _stopped(leerie, monkeypatch, p)
    for s in clients + held:
        s.close()
    lst.close()
    assert got == []
    assert (pending, alive, closed) == ([], False, True)


def test_stopping_ends_a_connection_still_being_made(leerie, monkeypatch):
    """A CONNECT through the operator's proxy (`_egress_proxy`), here a
    listener that never answers: no socket of the connection's is spliced
    yet, so only the task's own end stops it, and its tunnel socket is
    closed on the way out."""
    got = _unraisable(monkeypatch)
    lst, port, held = _listener(1)
    monkeypatch.setattr(leerie, "_egress_proxy",
                        lambda host: ("127.0.0.1", port, ""))
    monkeypatch.setattr(leerie, "_EGRESS", None)
    p = leerie._egress_server()
    c = socket.socket(socket.AF_UNIX)
    c.connect(str(p.socket_path))
    c.sendall(b"CONNECT 192.0.2.1:443 HTTP/1.1\r\n\r\n")
    until(lambda: held)
    pending, alive, closed = _stopped(leerie, monkeypatch, p)
    c.close()
    for h in held:
        h.close()
    lst.close()
    assert got == []
    assert (pending, alive, closed) == ([], False, True)


@pytest.mark.parametrize("order", ["close_first", "send_first"])
def test_a_connection_reaching_a_stopping_proxy_is_closed_unserved(
        leerie, monkeypatch, order):
    """A connection accepted once the stop has begun (in the same loop
    iteration as it, so its task is not yet among those `stop` ends) is
    closed without being served, whether the proxy's close lands before the
    client's request (#1356: a broken pipe on the send) or after it."""
    monkeypatch.setattr(leerie, "_EGRESS", None)
    p = leerie._egress_server()
    p._closing = True
    c = socket.socket(socket.AF_UNIX)
    if order == "close_first":
        c.connect(str(p.socket_path))
        until(lambda: select.select([c], [], [], 0)[0])
        answer = _served(c, b"x\r\n\r\n")
    else:
        # The proxy's loop held until the request is in the socket.
        sent = threading.Event()
        p._loop.call_soon_threadsafe(sent.wait)
        try:
            c.connect(str(p.socket_path))
            c.sendall(b"x\r\n\r\n")
        finally:
            sent.set()
        answer = _served(c)
    c.close()
    assert (answer, p.connections) == (b"", 0)
    _stopped(leerie, monkeypatch, p)


def test_a_connection_that_reaches_its_splice_after_the_stop_began_is_closed(
        leerie, monkeypatch):
    """The connect a stop's cancel arrives at can finish anyway: before
    Python 3.12 `asyncio.wait_for` returns a result that raced its cancel,
    and the handler goes on to its splice. Here the stop begins exactly as
    the upstream connection is made: the splice closes both sockets and
    pipes nothing, so the stop never waits on a served connection."""
    lst, port, held = _listener(1)
    monkeypatch.setattr(leerie, "_EGRESS", None)
    p = leerie._egress_server()
    path = p.forward(port)
    real = asyncio.open_connection

    async def connect_as_the_stop_begins(*a, **kw):
        got = await real(*a, **kw)
        p._closing = True
        return got
    monkeypatch.setattr(asyncio, "open_connection", connect_as_the_stop_begins)
    c = socket.socket(socket.AF_UNIX)
    c.connect(path)
    answer = _served(c, b"x")
    until(lambda: held)
    assert (answer, _served(held[0])) == (b"", b"")
    c.close()
    held[0].close()
    lst.close()
    _stopped(leerie, monkeypatch, p)
