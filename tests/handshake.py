"""A handshake announces only what is already true (docs/TESTING.md *A
handshake announces only what is already true*).

A file one process waits for is published whole (#1432). A file written in
place is created empty and then filled, so a process polling for it can find
it between the two and read nothing, or part of it.
So the writer writes a temp beside the file and renames it into place, and
the reader waits for the file to exist and then reads it once: existence is
completeness. Nothing re-polls on an empty file or swallows a parse error,
which would only hide a torn write. tests/test_handshakes_are_published.py
holds every test's waits to this.

A child that waits for a signal says it waits only once a signal it takes can
no longer be lost (#1434): `signal_wait`.
"""
from __future__ import annotations

import os
from pathlib import Path

from tests.model_time import until


def publish(path: str | os.PathLike, text: str) -> None:
    """`text` to `path`, whole: through a temp beside it and a rename."""
    tmp = f"{os.fspath(path)}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def published(path: Path) -> str:
    """The text of the file `path` once it is there, which its writer
    published whole (`publish`, or a rename into place)."""
    until(path.exists)
    return path.read_text()


def signal_wait(announce: str) -> str:
    """The Python source of a child that waits for signals: `announce` (the
    source that says it waits) runs once a signal it takes can no longer be
    lost, then the child blocks for good. A handler that returns leaves it
    waiting; a KeyboardInterrupt, or a handler that raises, ends it.

    CPython's handler only sets a flag, which the interpreter reads at its
    next bytecode or when a blocking call returns with EINTR. A signal taken
    after that read and before `time.sleep` or `signal.pause` blocks wakes
    nothing, and the call runs to its end (#1434: a stand-in runner leerie
    interrupted the moment it said it ran slept its whole 600 s). The handler
    also writes the wakeup fd, so a read of it returns however early the
    signal came, and the flag is read as it returns. Top-level statements:
    indent them into a function with `textwrap.indent`."""
    return ("import os as _os, signal as _signal\n"
            "_r, _w = _os.pipe()\n"
            "_os.set_blocking(_w, False)\n"
            "_signal.set_wakeup_fd(_w)\n"
            f"{announce}\n"
            "while True:\n"
            "    _os.read(_r, 1)\n")
