"""No test file may REPRODUCE a launcher function or block that another
test already extracts verbatim.

This is the general form of `tests/test_no_duplicate_ec2_knob.py`, which
guards one such name. N13 is what makes the general rule necessary: five
bash-harness files each hand-copied a launcher block into a string literal,
so no change to `leerie` could fail them. Converting those five fixed the
instances; it did not stop the next one. Three MORE reproductions were
found afterwards outside the original list, and two had already drifted:

- `tests/test_launcher_state_mount.py` reproduced the `nerdctl run` argv,
  missing `--cidfile`, `--cgroupns=host`, `SECOPT`, the `LEERIE_*`
  auto-forward and `${REPO_IMAGE_TAG:-$IMAGE_TAG}`, and inlining one of
  three `CGROUP_MOUNT_ARG` branches as a literal.
- `tests/test_launcher_runtime_knob.py` reproduced the RUNTIME block with
  `_RUNTIME_EXPLICIT` missing entirely — a flag set at six sites and read
  by the resume auto-detect, with zero coverage anywhere in the suite.
- a state-dir guard harness (since removed) reproduced `_state_dir_default`
  with nine stale launcher line citations in its own docstring.

None of those produced a WRONG answer. They were blind — they would have
passed identically if the launcher deleted the behaviour under test, which
is the failure mode worth a standing guard.

**Markers are anchored to the start of a line.** A reproduction opens the
body at column 0 (or at the block's own indent); a legitimate reference
inside an extractor is always quoted mid-line, e.g.
`src.index("_state_dir_default() {")`. Matching the bare token would flag
the very extractors this guard exists to encourage — see the same reasoning
in `tests/test_no_duplicate_ec2_knob.py` and CLAUDE.md.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

# A repo-wide guard: `pytest -m repo_guard` runs it before every change
# (CLAUDE.md *Testing*).
pytestmark = pytest.mark.repo_guard

REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "leerie"
TESTS_DIR = REPO_ROOT / "tests"

# (label, start-of-line marker). Each must appear exactly once in the
# launcher and never at the start of a line in any test file.
#
# `_resolve_ec2_knob` is also covered by tests/test_no_duplicate_ec2_knob.py,
# which additionally pins its extractor list. Kept here so the table is the
# complete statement of the rule rather than "the rule, minus one row you
# have to know about" — two guards asserting one property fail together and
# cost nothing, unlike two copies of an extraction, which drift.
_BLOCKS = [
    ("_resolve_ec2_knob", "_resolve_ec2_knob() {"),
    ("_state_dir_default", "_state_dir_default() {"),
    ("_resolve_seed_knob", "_resolve_seed_knob() {"),
    ("ensure_image", "ensure_image() {"),
    ("resolve_repo_image_tag", "resolve_repo_image_tag() {"),
    # Not a `name() {` shape — a case arm, matched at its own indent.
    ("config) case arm", "  config)"),
    ("runtime-mode knob block", "# --- runtime-mode knob ---"),
    # Anchored on the array literal's first element (`_run_argv=(` opens the
    # block, `--rm` is its first line): the run argv is assembled in two
    # steps — the literal, then a one-line rebuild that names the launcher's
    # own `-e`s in LEERIE_LAUNCHER_ENV — and only the literal is "the block"
    # this guard forbids reproducing. Matching the bare `_run_argv=(` would
    # also count that rebuild.
    ("nerdctl run argv", "  _run_argv=(\n    --rm"),
    ("pre-push preflight block", "# 4. pre-push hook preflight."),
    # The chain arm's per-wave probe — a second block added by the same
    # change that registered the row above, and initially unregistered,
    # which is this guard's whole thesis restated. Matched at its own
    # 8-space indent, like the two rows above.
    ("chain per-wave probe", "        # One pre-push hook probe per WAVE"),
]


def _line_start_re(marker: str) -> re.Pattern[str]:
    return re.compile("^" + re.escape(marker), re.MULTILINE)


@pytest.mark.parametrize("label,marker", _BLOCKS,
                         ids=[b[0] for b in _BLOCKS])
def test_launcher_defines_it_exactly_once(label, marker):
    """Anti-vacuity: a marker that matches nothing in the launcher would
    certify "no duplicates" forever. If this fails, the launcher was
    refactored and the table needs updating — not the guard deleting."""
    hits = _line_start_re(marker).findall(LAUNCHER.read_text())
    assert len(hits) == 1, (
        f"expected exactly one launcher definition of {label} at a line "
        f"start, found {len(hits)}; the marker in _BLOCKS is stale")


def _offending_files(tests_dir: Path, marker: str, self_name: str) -> list[str]:
    """Every `*.py` under `tests_dir` (except `self_name`) whose text
    reproduces `marker` at a line start. Extracted out of the parametrized
    test below so the whole-directory scan itself — not just the regex in
    isolation — can be driven against a planted fixture."""
    pattern = _line_start_re(marker)
    offenders = []
    for path in sorted(tests_dir.glob("*.py")):
        if path.name == self_name:
            continue
        if pattern.search(path.read_text()):
            offenders.append(path.name)
    return offenders


@pytest.mark.parametrize("label,marker", _BLOCKS,
                         ids=[b[0] for b in _BLOCKS])
def test_no_test_file_reproduces_it(label, marker):
    offenders = _offending_files(TESTS_DIR, marker, Path(__file__).name)
    assert not offenders, (
        f"{offenders} reproduce the launcher's {label} instead of "
        f"extracting it. Read it out of `leerie` at test time (see "
        f"tests/test_resolve_state_dir.py::_extract_state_dir_block or "
        f"tests/test_launcher_env_forwarding.py::_extract_run_argv) so a "
        f"change to the launcher can actually fail the test.")


def test_scan_actually_detects_a_planted_reproduction(tmp_path):
    """The parametrized test above never fires its `offenders` branch on
    this repo's real tests/ tree (there are, by design, zero
    reproductions right now) — so nothing proves the whole-directory scan
    itself would catch one if it existed, only that the regex matches a
    bare string (`test_the_scan_can_find_a_reproduction`). Drive the real
    `_offending_files` scan against a temp directory holding a planted
    reproduction to close that gap."""
    label, marker = _BLOCKS[1]  # _state_dir_default
    assert label == "_state_dir_default"
    (tmp_path / "test_fake_reproduction.py").write_text(
        marker + "\n  echo nope\n}\n")
    (tmp_path / "test_fake_clean.py").write_text(
        "def test_noop():\n    pass\n")
    offenders = _offending_files(tmp_path, marker, "test_no_duplicate_launcher_blocks.py")
    assert offenders == ["test_fake_reproduction.py"]


def test_scan_does_not_flag_a_quoted_extractor_reference(tmp_path):
    """Negative control paired with the positive one above: a file that
    legitimately extracts the block (quoting the marker mid-line, the
    pattern every converted harness uses) must not itself be flagged."""
    label, marker = _BLOCKS[1]  # _state_dir_default
    (tmp_path / "test_fake_extractor.py").write_text(
        f'    start = src.index({marker!r})\n')
    offenders = _offending_files(tmp_path, marker, "test_no_duplicate_launcher_blocks.py")
    assert offenders == []


def test_the_scan_can_find_a_reproduction():
    """Guard-the-guard: prove the predicate fires on a planted copy. A scan
    that silently matched nothing would pass every test above."""
    planted = "_state_dir_default() {\n  echo nope\n}\n"
    assert _line_start_re("_state_dir_default() {").search(planted)
    # ...and does NOT fire on a legitimate quoted reference, which is the
    # whole reason the marker is line-anchored.
    quoted = '    start = src.index("_state_dir_default() {")\n'
    assert not _line_start_re("_state_dir_default() {").search(quoted)


def test_converted_files_actually_extract():
    """The counterpart to the absence checks: absence of a reproduction is
    also satisfied by a file that tests nothing at all. Each converted
    harness must read the launcher AND use what it read.

    Reading alone is too weak — a file could call `LAUNCHER.read_text()`
    and discard the result. So walk the AST and require the extraction to
    reach the harness the tests actually execute, which is the property
    that makes the file coupled rather than merely adjacent."""
    for name in ("test_launcher_state_mount.py",
                 "test_launcher_runtime_knob.py",
                 "test_resolve_state_dir.py"):
        src = (TESTS_DIR / name).read_text()
        assert ("LAUNCHER.read_text()" in src
                or "_extract_state_dir_block" in src), (
            f"{name} no longer reads the launcher — it cannot be coupled "
            f"to it")
        tree = ast.parse(src)
        # An extraction is "used" when its result is concatenated into a
        # harness string or assigned to a module-level name the tests run.
        used = False
        for node in ast.walk(tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                if any(isinstance(n, ast.Call) and _extract_name(n)
                       for n in ast.walk(node)):
                    used = True
            if isinstance(node, ast.Assign):
                for n in ast.walk(node.value):
                    if isinstance(n, ast.Call) and _extract_name(n):
                        used = True
        assert used, (
            f"{name} reads the launcher but never feeds the result into a "
            f"harness — the extraction is decorative")


def _extract_name(call: ast.Call) -> bool:
    """True when `call` is one of the extraction helpers.

    A bare `read_text` is deliberately NOT enough. Every one of these files
    calls `(TESTS_DIR / name).read_text()`, `path.read_text()` or similar
    for reasons unrelated to the launcher, so accepting the method by name
    let any assignment anywhere in the file satisfy the "extraction is
    used" check — which is most of the strength the caller's docstring
    claims. Only `LAUNCHER.read_text()` counts: that is the receiver that
    makes the read an extraction of the file under guard.
    """
    fn = call.func
    name = getattr(fn, "id", None) or getattr(fn, "attr", None) or ""
    if name.startswith("_extract"):
        return True
    if name == "read_text":
        recv = getattr(fn, "value", None)
        return isinstance(recv, ast.Name) and recv.id == "LAUNCHER"
    return False
