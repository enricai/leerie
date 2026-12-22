"""A file one process waits for is published whole (docs/TESTING.md *A file
waited for is published whole*; #1432).

A file written in place is created empty and then filled, so a process
polling for it can find it between the two and read nothing, or part of it.
So the writer writes a temp beside the file and renames it into place, and
the reader waits for the file to exist and then reads it once: existence is
completeness. Nothing re-polls on an empty file or swallows a parse error,
which would only hide a torn write. tests/test_handshakes_are_published.py
holds every test's waits to this.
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
