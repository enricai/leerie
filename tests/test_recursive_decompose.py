"""Tests for _partition_files() and _recursive_decompose() (DESIGN §5½ (P1)).

_partition_files: deterministic chunker — 100% coverage + 0 overlap guaranteed
by construction. Tests verify this on small and large inputs.

_recursive_decompose: stubbed via monkeypatching claude_p to return fake
fit_judge / splitter responses. Verifies:
  - A well-fit subtask (score >= 0.70) is returned unsplit as a leaf.
  - An oversized subtask recurses until children pass the threshold.
  - depth >= decompose_max_depth (5) terminates recursion even at low score.
  - 2 consecutive no-progress rounds accept the subtask as a leaf.
  - Every judge/split call goes through st.bump_workers (worker_count rises).
"""
from __future__ import annotations

import importlib.util
import json
import math
import re
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.conftest import _fit_response, _run, _split_response
from tests.conftest import _make_caps as _shared_make_caps


REPO_ROOT = Path(__file__).resolve().parent.parent
LEERIE_PY = REPO_ROOT / "orchestrator" / "leerie.py"


@pytest.fixture(scope="session")
def leerie():
    spec = importlib.util.spec_from_file_location("leerie", LEERIE_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# _partition_files
# ---------------------------------------------------------------------------

def test_partition_files_empty(leerie):
    assert leerie._partition_files([], 8) == []


def test_partition_files_single_chunk(leerie):
    files = ["a.py", "b.py", "c.py"]
    chunks = leerie._partition_files(files, 8)
    assert chunks == [["a.py", "b.py", "c.py"]]


def test_partition_files_exact_multiple(leerie):
    files = [f"f{i}.py" for i in range(16)]
    chunks = leerie._partition_files(files, 8)
    assert len(chunks) == 2
    assert chunks[0] == files[:8]
    assert chunks[1] == files[8:]


def test_partition_files_partial_last_chunk(leerie):
    files = [f"f{i}.py" for i in range(10)]
    chunks = leerie._partition_files(files, 8)
    assert len(chunks) == 2
    assert len(chunks[0]) == 8
    assert len(chunks[1]) == 2


def test_partition_files_coverage_100_percent(leerie):
    """Every file appears in exactly one chunk."""
    files = [f"src/module{i}.ts" for i in range(29)]
    chunks = leerie._partition_files(files, 8)
    flat = [f for chunk in chunks for f in chunk]
    assert sorted(flat) == sorted(files)


def test_partition_files_zero_overlap(leerie):
    """No file appears in more than one chunk."""
    files = [f"src/f{i}.py" for i in range(25)]
    chunks = leerie._partition_files(files, 8)
    seen: set[str] = set()
    for chunk in chunks:
        for f in chunk:
            assert f not in seen, f"{f!r} appears in multiple chunks"
            seen.add(f)


def test_partition_files_chunk_size_1(leerie):
    """chunk_size=1 produces one file per chunk."""
    files = ["a.py", "b.py", "c.py"]
    chunks = leerie._partition_files(files, 1)
    assert chunks == [["a.py"], ["b.py"], ["c.py"]]


def test_partition_files_preserves_order(leerie):
    files = [f"file_{i:03d}.py" for i in range(20)]
    chunks = leerie._partition_files(files, 7)
    flat = [f for chunk in chunks for f in chunk]
    assert flat == files


def test_partition_files_chunk_size_zero_treated_as_one_chunk(leerie):
    """chunk_size < 1 returns all files in a single chunk (degenerate guard)."""
    files = ["a.py", "b.py"]
    chunks = leerie._partition_files(files, 0)
    assert chunks == [["a.py", "b.py"]]


# ---------------------------------------------------------------------------
# _recursive_decompose helpers
# ---------------------------------------------------------------------------

def _make_state(leerie, caps):
    """Build a minimal State-like object with bump_workers tracking."""
    st = MagicMock()
    st.data = {"worker_count": 0}

    def bump(c):
        st.data["worker_count"] += 1
        count = st.data["worker_count"]
        if count > c.get("max_total_workers", 200):
            raise leerie.WorkerBudgetExhausted("budget exhausted")

    st.bump_workers = MagicMock(side_effect=bump)
    return st


def _make_caps(leerie, **overrides):
    """This file's caps always carry `subfile_split_max_span`, which the
    shared builder does not default -- layer it on top."""
    overrides.setdefault(
        "subfile_split_max_span", leerie.DEFAULT_CAPS["subfile_split_max_span"]
    )
    return _shared_make_caps(leerie, **overrides)



# ---------------------------------------------------------------------------
# _recursive_decompose — well-fit subtask is a leaf
# ---------------------------------------------------------------------------

def test_recursive_decompose_well_fit_is_leaf(leerie):
    """A subtask scoring >= 0.70 is returned as-is without splitting."""
    subtask = {"id": "t-001", "title": "Well-fit task",
               "success_criteria_seed": "crit", "files_likely_touched": ["a.py"]}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    call_count = 0

    async def fake_claude_p(*args, schema_key, **kwargs):
        nonlocal call_count
        call_count += 1
        if schema_key == "fit_judge":
            return _fit_response(0.85)
        pytest.fail("splitter should not be called for a well-fit subtask")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 0, st, caps, models, efforts, Path("/tmp")))

    assert leaves == [subtask]
    assert call_count == 1        # only the fit_judge call
    assert st.bump_workers.call_count == 1


# ---------------------------------------------------------------------------
# _recursive_decompose — oversized subtask recurses
# ---------------------------------------------------------------------------

def test_recursive_decompose_oversized_recurses(leerie):
    """An oversized subtask (score < 0.70) is split; children at >= 0.70 are leaves."""
    parent = {
        "id": "big",
        "title": "Big migration",
        "success_criteria_seed": "all files migrated",
        "files_likely_touched": ["a.py", "b.py", "c.py"],
    }
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    judge_calls: list[str] = []
    split_calls: list[str] = []

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            judge_calls.append(sid)
            # Children have depth suffix > 0 (e.g. "fit-judge-big-1-d1");
            # the parent sid is "fit-judge-big-d0" with "-d0" suffix.
            if sid.endswith("-d0"):
                return _fit_response(0.30)  # parent: low score → split
            return _fit_response(0.85)       # children: high score → leaf
        elif schema_key == "splitter":
            split_calls.append(sid)
            return _split_response("big", 3)
        pytest.fail(f"unexpected schema_key {schema_key!r}")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    # One parent judge + 3 child judges = 4 judge calls.
    assert len(judge_calls) == 4
    # One split call for the parent.
    assert len(split_calls) == 1
    # Three leaves from the split.
    assert len(leaves) == 3
    # bump_workers: 1 (parent judge) + 1 (splitter) + 3 (child judges) = 5.
    assert st.bump_workers.call_count == 5


# ---------------------------------------------------------------------------
# _recursive_decompose — depth cap terminates recursion
# ---------------------------------------------------------------------------

@pytest.mark.covers("cap:decompose_max_depth")
def test_recursive_decompose_depth_cap(leerie):
    """At depth >= decompose_max_depth (5), subtask is accepted as leaf regardless
    of fit score."""
    subtask = {"id": "deep", "title": "Deep",
               "success_criteria_seed": "crit",
               "files_likely_touched": ["a.py"]}
    caps = _make_caps(leerie, decompose_max_depth=5)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    judge_calls = []

    async def fake_claude_p(*args, schema_key, **kwargs):
        if schema_key == "fit_judge":
            judge_calls.append(1)
            return _fit_response(0.10)  # always low
        pytest.fail("splitter called at depth cap")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 5, st, caps, models, efforts, Path("/tmp")))

    assert leaves == [subtask]
    assert len(judge_calls) == 1   # only the judge at depth 5; no split


# ---------------------------------------------------------------------------
# _recursive_decompose — no-progress guard
# ---------------------------------------------------------------------------

@pytest.mark.covers("cap:decompose_noprogress_rounds")
def test_recursive_decompose_noprogress_guard(leerie, capsys):
    """If noprogress_rounds consecutive rounds produce no improvement, accept as leaf
    and emit a warning via log()."""
    parent = {
        "id": "stuck",
        "title": "Stuck subtask",
        "success_criteria_seed": "crit",
        "files_likely_touched": ["a.py"],  # small — coupled-minority path
    }
    caps = _make_caps(leerie, decompose_noprogress_rounds=2)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    # Parent score 0.30; child (from splitter) also 0.30 (no progress).
    # After 2 no-progress rounds (child at depth 1, grandchild at depth 2),
    # the grandchild is accepted as leaf.
    call_log: list[tuple[str, str]] = []

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        call_log.append((schema_key, sid))
        if schema_key == "fit_judge":
            return _fit_response(0.30)  # always 0.30 — never progresses
        elif schema_key == "splitter":
            return _split_response("stuck", 1)  # produces exactly one child
        pytest.fail(f"unexpected schema_key {schema_key!r}")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    # Must return exactly one leaf (the stuck subtask or one of its descendants).
    assert len(leaves) == 1
    # Two splits, then the second no-progress round stops it.
    assert [k for k, _ in call_log] == [
        "fit_judge", "splitter", "fit_judge", "splitter", "fit_judge"]
    # The no-progress guard must emit a warning via log() (prints to stdout).
    out = capsys.readouterr().out
    assert "no-progress guard" in out, (
        f"Expected 'no-progress guard' warning in stdout; got: {out!r}"
    )


# ---------------------------------------------------------------------------
# _recursive_decompose — migration: _partition_files owns files, splitter labels
# ---------------------------------------------------------------------------

def test_recursive_decompose_migration_partition_owns_files_splitter_only_labels(leerie):
    """When files_likely_touched > 8, _partition_files() owns the file→chunk
    assignment (100% coverage), and the splitter is invoked ONLY in label-only
    mode to title each chunk (DESIGN §5½ "the LLM only labels"). The splitter
    never decides which files go where."""
    big_files = [f"src/migrate_{i:03d}.ts" for i in range(24)]
    parent = {
        "id": "sweep",
        "title": "Date-fns sweep",
        "success_criteria_seed": "all 24 files migrated",
        "files_likely_touched": big_files,
    }
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    splitter_calls: list[str] = []

    async def fake_claude_p(*args, schema_key, sid="", user_prompt="", **kwargs):
        if schema_key == "fit_judge":
            if sid.endswith("-d0"):
                return _fit_response(0.20)   # parent: low → split via partition
            return _fit_response(0.85)        # children: high → leaf
        elif schema_key == "splitter":
            splitter_calls.append(sid)
            # Label-only: echo distinct titles/criteria per pre-assigned id.
            import re
            ids = re.findall(r'"id": "(sweep-\d+)"', user_prompt)
            return {"children": [
                {"id": i, "title": f"Labeled {i}",
                 "success_criteria_seed": f"crit {i}"} for i in ids]}
        pytest.fail(f"unexpected schema_key {schema_key!r}")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    # Splitter IS called (label-only), exactly once for the migration parent.
    assert len(splitter_calls) == 1
    assert splitter_calls[0].startswith("splitter-label-")
    # 24 files / 8 per chunk = 3 children.
    assert len(leaves) == 3
    # _partition_files owns coverage: every original file in exactly one leaf.
    leaf_files = [f for leaf in leaves for f in leaf.get("files_likely_touched", [])]
    assert sorted(leaf_files) == sorted(big_files)


def test_recursive_decompose_migration_children_have_distinct_labels(leerie):
    """G1 regression: migration chunk children must NOT copy the parent's
    identical title/criteria — each chunk gets a distinct label (from the
    splitter, or the deterministic fallback)."""
    big_files = [f"src/m{i:02d}.ts" for i in range(24)]
    parent = {"id": "mig", "title": "Parent title",
              "success_criteria_seed": "parent criteria",
              "files_likely_touched": big_files}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", user_prompt="", **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.20 if sid.endswith("-d0") else 0.85)
        # splitter returns per-id labels
        import re
        ids = re.findall(r'"id": "(mig-\d+)"', user_prompt)
        return {"children": [
            {"id": i, "title": f"Distinct {i}",
             "success_criteria_seed": f"c {i}"} for i in ids]}

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    titles = [leaf["title"] for leaf in leaves]
    crits = [leaf["success_criteria_seed"] for leaf in leaves]
    assert len(set(titles)) == len(titles)   # all distinct
    assert len(set(crits)) == len(crits)
    assert "Parent title" not in titles       # not a bare parent-copy


def test_recursive_decompose_migration_label_fallback_on_splitter_failure(leerie):
    """G1 §12 belt-and-suspenders: if the label-only splitter crashes, every
    chunk still gets a DISTINCT deterministic title (never identical, never a
    crash)."""
    big_files = [f"src/m{i:02d}.ts" for i in range(24)]
    parent = {"id": "mig", "title": "Parent",
              "success_criteria_seed": "seed",
              "files_likely_touched": big_files}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.20 if sid.endswith("-d0") else 0.85)
        raise leerie.WorkerError("simulated splitter crash")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    titles = [leaf["title"] for leaf in leaves]
    assert len(leaves) == 3
    assert len(set(titles)) == len(titles)   # deterministic fallback is distinct


# ---------------------------------------------------------------------------
# _recursive_decompose — C0 regression: claude_p called with the REAL signature
# ---------------------------------------------------------------------------

def test_recursive_decompose_calls_claude_p_with_full_signature(leerie):
    """C0 regression. The two claude_p call sites in _recursive_decompose must
    pass every REQUIRED keyword-only arg of the real claude_p (cwd, autonomous,
    caps, ...). A permissive ``**kwargs`` stub hid a missing-arg bug that
    crashed every live run with TypeError. This stub binds each call against
    the real signature, so a missing required arg fails here."""
    import inspect
    real_sig = inspect.signature(leerie.claude_p)

    parent = {"id": "sig", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.py"]}  # coupled path exercises splitter
    caps = _make_caps(leerie, decompose_max_depth=1)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    bound_ok: list[str] = []

    async def faithful_claude_p(*args, **kwargs):
        # Raises TypeError if a required kw-only arg is missing — exactly like
        # the real claude_p would.
        real_sig.bind(*args, **kwargs)
        bound_ok.append(kwargs.get("schema_key"))
        if kwargs.get("schema_key") == "fit_judge":
            return _fit_response(0.30)
        return _split_response("sig", 1)

    with patch.object(leerie, "claude_p", new=faithful_claude_p):
        _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    # Both a fit_judge and a splitter call bound successfully.
    assert "fit_judge" in bound_ok
    assert "splitter" in bound_ok


# ---------------------------------------------------------------------------
# _recursive_decompose — bump_workers called for every judge/split
# ---------------------------------------------------------------------------

def test_recursive_decompose_bump_workers_every_call(leerie):
    """Each claude_p invocation (fit_judge or splitter) is preceded by
    st.bump_workers — the worker budget is decremented for every call."""
    parent = {
        "id": "bw",
        "title": "t",
        "success_criteria_seed": "c",
        "files_likely_touched": ["a.py"],  # coupled path
    }
    caps = _make_caps(leerie, decompose_max_depth=1)  # stop after one split
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    claude_calls = [0]

    async def fake_claude_p(*args, schema_key, **kwargs):
        claude_calls[0] += 1
        # bump_workers must already have been called once more than before.
        assert st.bump_workers.call_count == claude_calls[0]
        if schema_key == "fit_judge":
            return _fit_response(0.30)
        return _split_response("bw", 1)

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))


# ---------------------------------------------------------------------------
# _recursive_decompose — G2: repo-map reaches fit_judge / splitter
# ---------------------------------------------------------------------------

def test_recursive_decompose_injects_repo_map_into_worker_prompts(leerie):
    """G2: when a repo_map is passed, each fit_judge/splitter prompt is grounded
    with a per-node ranked subgraph (_rank_repo_map re-ranked to the node's
    files). Uses a stubbed _rank_repo_map so the test is parser-independent."""
    parent = {"id": "g2", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.py"]}  # coupled path → splitter too
    caps = _make_caps(leerie, decompose_max_depth=1)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    SENTINEL = "RANKED-SUBGRAPH-SENTINEL-42"
    prompts_seen: dict[str, str] = {}

    async def fake_claude_p(*args, schema_key, user_prompt="", **kwargs):
        prompts_seen[schema_key] = user_prompt
        if schema_key == "fit_judge":
            return _fit_response(0.30)
        return _split_response("g2", 1)

    with patch.object(leerie, "claude_p", new=fake_claude_p), \
         patch.object(leerie, "_rank_repo_map", return_value=SENTINEL):
        _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp"),
            repo_map={"files": {"a.py": ["f"]}, "refs": {}}))

    assert SENTINEL in prompts_seen.get("fit_judge", "")
    assert SENTINEL in prompts_seen.get("splitter", "")


def test_recursive_decompose_no_repo_map_when_none(leerie):
    """G2: with repo_map=None (skip_repo_map / build failure), no ranked
    subgraph is injected and _rank_repo_map is never called."""
    parent = {"id": "g2b", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.py"]}
    caps = _make_caps(leerie, decompose_max_depth=1)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    prompts_seen: dict[str, str] = {}

    async def fake_claude_p(*args, schema_key, user_prompt="", **kwargs):
        prompts_seen[schema_key] = user_prompt
        if schema_key == "fit_judge":
            return _fit_response(0.30)
        return _split_response("g2b", 1)

    with patch.object(leerie, "claude_p", new=fake_claude_p), \
         patch.object(leerie, "_rank_repo_map",
                      side_effect=AssertionError("must not be called")):
        _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp"),
            repo_map=None))

    assert "RANKED REPO-MAP" not in prompts_seen.get("fit_judge", "")
    assert "RANKED REPO-MAP" not in prompts_seen.get("splitter", "")


# ---------------------------------------------------------------------------
# _recursive_decompose — intra-generation depends_on remap
# (DESIGN §5 *Id-vanishing operations*)
# ---------------------------------------------------------------------------

def test_recursive_decompose_remaps_sibling_dep_on_split_sibling(leerie):
    """A splitter child may depend on a *sibling* child (prompts/splitter.md).
    When that sibling then splits, its id vanishes mid-tree — visible only to
    this frame, never to phase_plan, which sees fully-flattened leaves. The
    surviving sibling must be rewritten to depend on the terminal ids.

    Without the intra-generation remap this is the reported crash class:
    _validate_plan die()s on the dangling edge after the full planner spend.
    """
    parent = {"id": "config-003", "title": "parent",
              "success_criteria_seed": "crit",
              "files_likely_touched": ["a.py", "b.py"]}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    # config-003 and config-003-1 split; everything else is a leaf.
    splitting = {"config-003", "config-003-1"}

    def _which(user_prompt: str) -> str:
        for sid in ("config-003-1", "config-003"):
            if f'"id": "{sid}"' in user_prompt:
                return sid
        return "?"

    async def fake_claude_p(*args, schema_key, user_prompt="", **kwargs):
        who = _which(user_prompt)
        if schema_key == "fit_judge":
            return _fit_response(0.30 if who in splitting else 0.95)
        # Child -2 depends on sibling -1 — the documented splitter contract.
        return {"children": [
            {"id": f"{who}-1", "title": "first",
             "success_criteria_seed": "c", "files_likely_touched": ["a.py"],
             "depends_on": []},
            {"id": f"{who}-2", "title": "second",
             "success_criteria_seed": "c", "files_likely_touched": ["b.py"],
             "depends_on": [f"{who}-1"]},
        ]}

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    ids = {leaf["id"] for leaf in leaves}
    assert ids == {"config-003-1-1", "config-003-1-2", "config-003-2"}

    # The vanished intermediate is referenced nowhere.
    all_deps = [d for leaf in leaves for d in (leaf.get("depends_on") or [])]
    assert "config-003-1" not in all_deps

    # The surviving sibling fans out to every terminal leaf of the vanished one.
    sib = next(leaf for leaf in leaves if leaf["id"] == "config-003-2")
    assert sib["depends_on"] == ["config-003-1-1", "config-003-1-2"]

    # No dangling edge survives — this is the exact gate that killed the run.
    assert not [d for d in all_deps if d not in ids]


def test_recursive_decompose_migration_remap_is_a_noop(leerie):
    """On the migration path children are built by `_migration_child` from the
    parent, so none can name a sibling and the intra-generation map is always
    empty. Guards the ~84% path against the remap perturbing it: every child
    keeps the parent's `depends_on`/`provides` verbatim.
    """
    files = [f"f{i}.py" for i in range(20)]      # > 8 -> migration path
    parent = {"id": "config-003", "title": "parent",
              "success_criteria_seed": "crit", "files_likely_touched": files,
              "depends_on": ["config-002"], "provides": ["cfg"],
              "requires": [], "intent": "i", "scope_note": "s"}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, user_prompt="", **kwargs):
        if schema_key == "fit_judge":
            # Only the depth-0 parent splits; the chunks are leaves.
            return _fit_response(0.30 if '"id": "config-003"' in user_prompt
                                 and "config-003-" not in user_prompt
                                 else 0.95)
        # A hostile label-only worker: tries to inject sibling deps. The
        # label path must discard everything but title/criteria.
        ids = re.findall(r'"id": "(config-003-\d+)"', user_prompt)
        return {"children": [
            {"id": i, "title": f"title {i}", "success_criteria_seed": "c",
             "files_likely_touched": ["x.py"], "depends_on": ["config-003-1"]}
            for i in ids
        ]}

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, Path("/tmp")))

    assert len(leaves) == 3
    ids = {leaf["id"] for leaf in leaves}
    for leaf in leaves:
        # Worker-injected sibling deps discarded; parent's edges preserved.
        assert leaf["depends_on"] == ["config-002"]
        assert leaf["provides"] == ["cfg"]
        # No child names a sibling, so nothing to remap.
        assert not [d for d in leaf["depends_on"] if d in ids]


# ---------------------------------------------------------------------------
# _recursive_decompose — sub-file split (DESIGN §5½ (P1) *Sub-file*)
# ---------------------------------------------------------------------------

def _write_lines(path: Path, n: int) -> None:
    path.write_text("\n".join(f"line {i}" for i in range(1, n + 1)))


# The typed split gate (DESIGN §5½ (P1) *Sub-file*): only an independent-site
# sweep is tiled, and only the regions holding one of its `sweep_sites` —
# `line` is on every line `_write_lines` writes, so these parents tile the
# whole file. A parent without these fields is no longer tiled at all.
_SWEEP = {"change_shape": "sweep", "independent_sites": True,
          "sweep_sites": ["line"]}


def test_subfile_oversized_single_file_region_splits(leerie, tmp_path):
    """A low-fit single-file subtask over the span cap is region-split into
    children that each own the same file, tile it exactly, and pass as leaves —
    with NO splitter worker call (the split is fully code-owned)."""
    f = tmp_path / "big.ts"
    _write_lines(f, 2000)
    parent = {
        **_SWEEP,
        "id": "feat-005",
        "title": "Route everything through the guard",
        "success_criteria_seed": "all sites routed",
        "files_likely_touched": ["big.ts"],
    }
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    # Deterministic ranges: two normal functions + one giant (>cap).
    ranges = [("small1", 1, 100), ("giant", 200, 1900), ("small2", 1901, 1950)]

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            # Parent scores low → split. Region children never reach fit_judge
            # (the owned_region early path is mechanical), so any fit call here
            # is the parent.
            return _fit_response(0.30)
        pytest.fail(f"no worker expected for a sub-file split, got {schema_key!r}")

    with patch.object(leerie, "_extract_symbol_ranges", return_value=ranges), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    # Every leaf owns the same single file with an owned_region + cluster marker.
    assert len(leaves) >= 2
    for leaf in leaves:
        assert leaf["files_likely_touched"] == ["big.ts"]
        assert leaf["owned_region"]["file"] == "big.ts"
        assert leaf["_cofile_cluster"] == "feat-005"
        # every region within the cap after the two tiers composed
        r = leaf["owned_region"]
        assert (r["end"] - r["start"] + 1) <= 700
    # Regions tile [1, 2000] exactly (100% coverage, 0 overlap).
    spans = sorted((l["owned_region"]["start"], l["owned_region"]["end"])
                   for l in leaves)
    covered = set()
    for a, b in spans:
        rng = set(range(a, b + 1))
        assert not (rng & covered), "regions overlap"
        covered |= rng
    assert covered == set(range(1, 2001))


def test_subfile_region_children_have_distinct_intents(leerie, tmp_path):
    """Regression: region children must NOT copy the parent's identical
    `intent` verbatim (unlike _migration_child, where verbatim inheritance
    is safe because chunks own disjoint files). Region children co-own the
    SAME file, so an unscoped intent gives plan_overlap_judge no textual
    signal to distinguish siblings — the direct cause of a real false-
    positive "unresolvable surface collision" incident."""
    f = tmp_path / "big.ts"
    _write_lines(f, 2000)
    parent_intent = ("Add all token-management machinery: probe functions, "
                      "ranking logic, failover hook.")
    parent = {
        **_SWEEP,
        "id": "feat-005",
        "title": "Route everything through the guard",
        "intent": parent_intent,
        "success_criteria_seed": "all sites routed",
        "files_likely_touched": ["big.ts"],
    }
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}
    ranges = [("small1", 1, 100), ("giant", 200, 1900), ("small2", 1901, 1950)]

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.30)
        pytest.fail(f"no worker expected for a sub-file split, got {schema_key!r}")

    with patch.object(leerie, "_extract_symbol_ranges", return_value=ranges), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    assert len(leaves) >= 2
    intents = [leaf["intent"] for leaf in leaves]
    assert len(set(intents)) == len(intents), (
        "region children must have distinct intents, got duplicates: "
        f"{intents}")
    for leaf in leaves:
        assert leaf["intent"] != parent_intent, (
            "a region child's intent must not be a byte-identical copy "
            "of the parent's — plan_overlap_judge cannot distinguish "
            "siblings from unscoped intent text")
        # Children must extend, not discard, the parent's stated purpose.
        assert parent_intent in leaf["intent"], (
            "a region child's intent must still contain the parent's "
            "original intent text")
        r = leaf["owned_region"]
        assert f"lines {r['start']}-{r['end']}" in leaf["intent"], (
            "a region child's intent must name its own line range")


def test_subfile_ids_carry_domain_prefix(leerie, tmp_path):
    """Region-child ids keep the parent's domain prefix so _validate_plan's
    id-prefix check and _schedule() cross-domain wiring still pass."""
    f = tmp_path / "big.ts"
    _write_lines(f, 2000)
    parent = {"id": "feat-005", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["big.ts"], **_SWEEP}
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}
    ranges = [("a", 1, 900), ("b", 901, 1950)]

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        return _fit_response(0.30)

    with patch.object(leerie, "_extract_symbol_ranges", return_value=ranges), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    for leaf in leaves:
        assert leaf["id"].startswith("feat-")


def test_subfile_no_ranges_uses_line_window_fallback(leerie, tmp_path):
    """When tree-sitter yields no ranges (unparseable / absent), a large single
    file still splits via tier-2 line-windows over the whole file."""
    f = tmp_path / "big.ts"
    _write_lines(f, 2000)
    parent = {"id": "feat-005", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["big.ts"], **_SWEEP}
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        return _fit_response(0.30)

    with patch.object(leerie, "_extract_symbol_ranges", return_value=[]), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    assert len(leaves) >= 3  # 2000 / 700 → 3 windows
    covered = set()
    for leaf in leaves:
        r = leaf["owned_region"]
        covered |= set(range(r["start"], r["end"] + 1))
    assert covered == set(range(1, 2001))


def test_subfile_small_file_not_split(leerie, tmp_path):
    """A single-file subtask under the span cap is NOT sub-file split — it
    follows the normal fit-judge path (here scores well-fit → leaf)."""
    f = tmp_path / "small.ts"
    _write_lines(f, 120)
    parent = {"id": "feat-010", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["small.ts"]}
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.85)  # well-fit → leaf
        pytest.fail("no split expected for a small single file")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    assert leaves == [parent]
    assert "owned_region" not in parent


def test_subfile_unreadable_file_degrades_to_normal_path(leerie, tmp_path):
    """A single-file subtask whose file does not exist on disk cannot be
    region-split; it degrades to the normal path (coupled splitter) rather
    than crashing."""
    parent = {"id": "feat-020", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["does-not-exist.ts"]}
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            if sid.endswith("-d0"):
                return _fit_response(0.30)  # parent low → try to split
            return _fit_response(0.85)
        elif schema_key == "splitter":
            # coupled path reached (file unreadable → no sub-file split)
            return {"children": []}  # no children → parent becomes leaf
        pytest.fail(f"unexpected {schema_key!r}")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    # Degraded cleanly to a leaf via the coupled path, no crash.
    assert leaves == [parent]


def test_subfile_bump_workers_not_called_for_region_children(leerie, tmp_path):
    """Region children are decided mechanically (no fit_judge worker), so the
    only worker spawn is the parent's single fit_judge call."""
    f = tmp_path / "big.ts"
    _write_lines(f, 2000)
    parent = {"id": "feat-005", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["big.ts"], **_SWEEP}
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}
    ranges = [("a", 1, 900), ("b", 901, 1950)]

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        return _fit_response(0.30)

    with patch.object(leerie, "_extract_symbol_ranges", return_value=ranges), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    # Exactly one worker call: the parent fit_judge. Region children add none.
    assert st.bump_workers.call_count == 1


# ---------------------------------------------------------------------------
# oversized-file peel (DESIGN §5½ (P1) *Sub-file* → *Oversized-file peel*):
# a small multi-file subtask (impl + test) where exactly one file is over the
# span cap is peeled so the dense file reaches _subfile_split's tiling.
# ---------------------------------------------------------------------------

def test_peel_unit_two_file_impl_test(leerie, tmp_path):
    """`_peel_oversized_file` on the measured feat-005 shape (dense impl +
    small test) → a single-file dense child + a sibling owning the test file,
    both inheriting the parent's edges, and the test sibling ordered after
    the dense child (DESIGN §5½ *Oversized-file peel*)."""
    _write_lines(tmp_path / "flow-runner.ts", 2000)     # oversized
    _write_lines(tmp_path / "flow-runner.test.ts", 50)  # small
    parent = {
        **_SWEEP,
        "id": "feat-005", "title": "Thread FrameTarget",
        "success_criteria_seed": "all sites routed",
        "files_likely_touched": ["flow-runner.ts", "flow-runner.test.ts"],
        "depends_on": ["feat-004"],
        "provides": ["frame-target"],
    }
    children = leerie._peel_oversized_file(parent, tmp_path, 700, 8)
    assert len(children) == 2
    by_files = {tuple(c["files_likely_touched"]): c for c in children}
    assert ("flow-runner.ts",) in by_files          # dense peeled to its own child
    assert ("flow-runner.test.ts",) in by_files      # test file is the sibling
    for c in children:
        # edges inherited (copied, not aliased)
        assert c["depends_on"][0] == "feat-004"
        assert c["provides"] == ["frame-target"]
        assert c["depends_on"] is not parent["depends_on"]
    assert by_files[("flow-runner.ts",)]["depends_on"] == ["feat-004"]
    assert by_files[("flow-runner.test.ts",)]["depends_on"] == \
        ["feat-004", "feat-005-f1"]
    assert parent["depends_on"] == ["feat-004"]


def test_peel_unit_no_oversized_file_falls_through(leerie, tmp_path):
    """Two files, neither over the cap → nothing to peel, returns []."""
    _write_lines(tmp_path / "a.ts", 100)
    _write_lines(tmp_path / "b.ts", 120)
    parent = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.ts", "b.ts"]}
    assert leerie._peel_oversized_file(parent, tmp_path, 700, 8) == []


def test_peel_unit_two_oversized_files_falls_through(leerie, tmp_path):
    """Two files, BOTH over the cap → genuinely coupled multi-file work; the
    peel declines (returns []) so the LLM splitter owns it."""
    _write_lines(tmp_path / "a.ts", 2000)
    _write_lines(tmp_path / "b.ts", 2000)
    parent = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.ts", "b.ts"]}
    assert leerie._peel_oversized_file(parent, tmp_path, 700, 8) == []


def test_peel_unit_single_file_declines(leerie, tmp_path):
    """A single-file subtask is _subfile_split's job, not the peel's."""
    _write_lines(tmp_path / "a.ts", 2000)
    parent = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["a.ts"]}
    assert leerie._peel_oversized_file(parent, tmp_path, 700, 8) == []


@pytest.mark.covers("cap:subfile_split_max_span")
def test_peel_end_to_end_dense_file_tiles(leerie, tmp_path):
    """Full _recursive_decompose on the impl+test shape: the dense file peels
    then tiles into region leaves; the test file survives as its own leaf.
    Uses the tier-2 line-window fallback (no tree-sitter ranges needed)."""
    _write_lines(tmp_path / "flow-runner.ts", 2000)
    _write_lines(tmp_path / "flow-runner.test.ts", 50)
    parent = {
        **_SWEEP,
        "id": "feat-005", "title": "Thread FrameTarget",
        "success_criteria_seed": "all sites routed",
        "files_likely_touched": ["flow-runner.ts", "flow-runner.test.ts"],
    }
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            # The parent (both files) scores low → peel. The peeled test-file
            # sibling (id feat-005-f2) is a small focused file → well-fit leaf,
            # so it never reaches the splitter. The dense-file child (feat-005-f1)
            # carries an owned_region and is decided mechanically (no fit call).
            # `sid` is fit-judge-<subtask-id>-d<depth>.
            if "feat-005-f2" in sid:
                return _fit_response(0.90)  # test-file sibling: well-fit leaf
            return _fit_response(0.30)      # parent: low fit → peel
        pytest.fail(f"peel/tiling is code-owned; no {schema_key!r} worker")

    # No tree-sitter ranges → tier-2 line-window fallback tiles the dense file.
    with patch.object(leerie, "_extract_symbol_ranges", return_value=[]), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))

    # The dense file produced >=2 region leaves (each owning only flow-runner.ts
    # with an owned_region); the test file is exactly one leaf, un-tiled.
    dense_leaves = [l for l in leaves
                    if l["files_likely_touched"] == ["flow-runner.ts"]]
    test_leaves = [l for l in leaves
                   if l["files_likely_touched"] == ["flow-runner.test.ts"]]
    assert len(dense_leaves) >= 2, "dense file was not tiled after the peel"
    assert all(l.get("owned_region") for l in dense_leaves)
    assert len(test_leaves) == 1, "test file should be one untiled sibling leaf"
    assert test_leaves[0].get("owned_region") is None
    # dense regions each within the cap
    for l in dense_leaves:
        r = l["owned_region"]
        assert (r["end"] - r["start"] + 1) <= 700


def _peel_leaves(leerie, tmp_path, *, downstream=None):
    """Run the full peel→tile decomposition for the feat-005 impl+test shape and
    return the flat leaf set. Optionally prepend a `downstream` subtask (a dict)
    that depends on the dense child so the caller can exercise the grandchild
    dep-remap. The dense file tiles via the tier-2 line-window fallback (no
    tree-sitter), mirroring `test_peel_end_to_end_dense_file_tiles`."""
    _write_lines(tmp_path / "flow-runner.ts", 2000)
    _write_lines(tmp_path / "flow-runner.test.ts", 50)
    parent = {
        **_SWEEP,
        "id": "feat-005", "title": "Thread FrameTarget",
        "success_criteria_seed": "all sites routed",
        "files_likely_touched": ["flow-runner.ts", "flow-runner.test.ts"],
    }
    caps = _make_caps(leerie, subfile_split_max_span=700)
    st = _make_state(leerie, caps)
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            # Parent (both files) low → peel; the test-file sibling (feat-005-f2)
            # is a small focused file → well-fit leaf (never reaches the splitter).
            if "feat-005-f2" in sid:
                return _fit_response(0.90)
            return _fit_response(0.30)
        pytest.fail(f"peel/tiling is code-owned; no {schema_key!r} worker")

    with patch.object(leerie, "_extract_symbol_ranges", return_value=[]), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        return _run(leerie._recursive_decompose(
            parent, 0, st, caps, models, efforts, tmp_path))


def test_peel_ids_carry_domain_prefix(leerie, tmp_path):
    """Peel leaf ids (`feat-005-f1-rN`, `feat-005-f2`) inherit the parent's
    domain prefix so `_validate_plan`'s `_ID_PREFIXES` check and `_schedule()`'s
    cross-domain wiring both accept them — mirrors
    `test_subfile_ids_carry_domain_prefix` for the peel path."""
    leaves = _peel_leaves(leerie, tmp_path)
    assert len(leaves) >= 3  # dense file tiles into >=2 regions + the test sibling
    for leaf in leaves:
        assert leaf["id"].startswith("feat-"), (
            f"peel leaf id {leaf['id']!r} must start with 'feat-' so "
            "_validate_plan's id-prefix check passes")
        assert any(leaf["id"].startswith(p) for p in leerie._ID_PREFIXES)


def test_peel_leaves_survive_schedule_and_validate_plan(leerie, tmp_path):
    """The load-bearing gap: peel leaves must feed `_schedule()` and
    `_validate_plan()` end-to-end without a die/dangling-id — the exact
    invariant class that killed a real run after full planner spend. The
    split/migration path has `test_recursive_decompose_schedule.py`; this is
    its peel equivalent."""
    leaves = _peel_leaves(leerie, tmp_path)
    subtasks = {l["id"]: l for l in leaves}
    # No leaf references a vanished intermediate (feat-005, feat-005-f1).
    all_deps = [d for l in leaves for d in (l.get("depends_on") or [])]
    assert not [d for d in all_deps if d not in subtasks], (
        f"dangling depends_on after peel: {all_deps}")
    # _validate_plan die()s on any error; reaching the end means it passed.
    leerie._validate_plan(subtasks)
    # _schedule() accepts the leaves and partitions them into waves (all
    # independent here → a single wave).
    plan = {"domain": "feature-implementation", "status": "ready",
            "subtasks": list(leaves)}
    sched_subtasks, waves = leerie._schedule([plan])
    assert set(sched_subtasks.keys()) == set(subtasks.keys())
    assert sum(len(w) for w in waves) == len(leaves)  # every leaf scheduled


def test_peel_grandchild_expansion_remaps_downstream_dep(leerie, tmp_path):
    """A downstream subtask depending on the dense child `feat-005-f1` must be
    remapped to the dense child's terminal leaves (`feat-005-f1-rN`) when it
    tiles — the peel-grandchild case of `_remap_vanished_deps`. Mirrors
    `test_recursive_decompose_remaps_sibling_dep_on_split_sibling`, but for a
    dep that vanishes via the peel→tile path rather than a splitter sibling.

    The downstream subtask is decomposed in its OWN `_recursive_decompose` call
    (as phase_plan does per top-level subtask), so the intra-frame remap does
    not see it. Instead we assert the invariant at the plan level: after both
    subtasks decompose, the downstream dep on the vanished `feat-005-f1` must
    not survive as a dangling id in the combined leaf set — phase_plan's own
    `_remap_vanished_deps` (keyed by first-pass parent ids) owns that rewrite.
    Here we prove the *building block*: the dense child's id genuinely vanishes
    (replaced by `-rN` leaves), so a downstream dep on it is a vanished-id case
    the plan-level remap must handle."""
    leaves = _peel_leaves(leerie, tmp_path)
    ids = {l["id"] for l in leaves}
    # The dense child id must have vanished (tiled into regions), so any
    # downstream `depends_on: ["feat-005-f1"]` is a vanished-id reference.
    assert "feat-005-f1" not in ids, (
        "dense child id should vanish after tiling")
    assert any(i.startswith("feat-005-f1-r") for i in ids), (
        "dense child should have tiled into -rN region leaves")
    # Build the expansion map the plan-level remap would use and apply it to a
    # downstream dep, exactly as phase_plan does for first-pass parents.
    region_ids = sorted(i for i in ids if i.startswith("feat-005-f1-r"))
    downstream = {"id": "feat-006", "depends_on": ["feat-005-f1"],
                  "requires": [], "provides": [],
                  "success_criteria_seed": "c", "size": "medium",
                  "files_likely_touched": ["x.ts"]}
    leerie._remap_vanished_deps([downstream], {"feat-005-f1": region_ids})
    assert downstream["depends_on"] == region_ids, (
        "downstream dep on the vanished dense child must fan out to its "
        f"terminal region leaves, got {downstream['depends_on']}")
    # And the combined plan (peel leaves + remapped downstream) validates.
    combined = {l["id"]: l for l in leaves}
    combined["feat-006"] = downstream
    leerie._validate_plan(combined)


# ---------------------------------------------------------------------------
# _partition_lines (DESIGN §5½ (P1) *Sub-file* — tier 2 tiling primitive)
# ---------------------------------------------------------------------------

def test_partition_lines_empty_range_returns_empty(leerie):
    """hi < lo is a degenerate empty range: returns []."""
    assert leerie._partition_lines(10, 5, 100) == []


def test_partition_lines_degenerate_max_span_returns_whole_range(leerie):
    """max_span < 1 is a degenerate guard mirroring _partition_files: the
    whole range comes back as a single (unsplit) window rather than looping
    forever or raising."""
    assert leerie._partition_lines(1, 50, 0) == [(1, 50)]
    assert leerie._partition_lines(10, 20, -3) == [(10, 20)]


def test_partition_lines_tiles_exactly(leerie):
    """Normal tiling: every line in [lo, hi] falls in exactly one window."""
    windows = leerie._partition_lines(1, 25, 10)
    assert windows == [(1, 10), (11, 20), (21, 25)]
    covered = set()
    for lo, hi in windows:
        rng = set(range(lo, hi + 1))
        assert not (rng & covered), "windows overlap"
        covered |= rng
    assert covered == set(range(1, 26))


# ---------------------------------------------------------------------------
# _partition_symbols_by_line (DESIGN §5½ (P1) *Sub-file* — tier 1 tiling)
# ---------------------------------------------------------------------------

def test_partition_symbols_by_line_zero_total_lines_returns_empty(leerie):
    """total_lines < 1 (an empty/degenerate file) returns [] rather than a
    bogus (1, 0) region."""
    assert leerie._partition_symbols_by_line([("f", 1, 1)], 0, 100) == []


# ---------------------------------------------------------------------------
# _check_intra_file_surface (zero-tolerance coverage/overlap backstop)
# ---------------------------------------------------------------------------

def test_check_intra_file_surface_zero_total_lines_returns_no_issues(leerie):
    """total_lines < 1 short-circuits to an empty issue list — nothing to
    check against a degenerate/empty file."""
    assert leerie._check_intra_file_surface([(1, 5)], 0) == []


def test_check_intra_file_surface_detects_missing_lines(leerie):
    """A region set that leaves gaps reports INTRA_FILE_UNCOVERED."""
    issues = leerie._check_intra_file_surface([(1, 5)], 10)
    assert any("INTRA_FILE_UNCOVERED" in i for i in issues)


def test_check_intra_file_surface_detects_out_of_range_lines(leerie):
    """A region that extends past total_lines reports INTRA_FILE_OUT_OF_RANGE."""
    issues = leerie._check_intra_file_surface([(1, 15)], 10)
    assert any("INTRA_FILE_OUT_OF_RANGE" in i for i in issues)


def test_check_intra_file_surface_detects_overlap(leerie):
    """Two regions sharing a line report INTRA_FILE_OVERLAP."""
    issues = leerie._check_intra_file_surface([(1, 5), (4, 10)], 10)
    assert any("INTRA_FILE_OVERLAP" in i for i in issues)


def test_check_intra_file_surface_exact_partition_has_no_issues(leerie):
    """A partition that is exactly [1, total_lines] with no gap/overlap is
    clean — the guarantee _partition_lines/_partition_symbols_by_line make
    by construction."""
    assert leerie._check_intra_file_surface([(1, 5), (6, 10)], 10) == []


# ---------------------------------------------------------------------------
# _bump_decompose_workers (N3+N4 decomposition worker-budget partition)
# ---------------------------------------------------------------------------

def test_bump_decompose_workers_raises_when_share_exhausted(leerie):
    """When decompose_worker_count already meets the reserved share, the call
    is refused BEFORE touching worker_count or decompose_worker_count."""
    st = MagicMock()
    st.data = {"decompose_worker_count": 2}
    st.bump_workers = MagicMock()
    caps = {"max_total_workers": 20, "decompose_budget_share": 0.1}  # share*cap=2

    with pytest.raises(leerie.DecompositionBudgetExceeded):
        leerie._bump_decompose_workers(st, caps)

    # Refusal must not touch worker_count or decompose_worker_count.
    st.bump_workers.assert_not_called()
    assert st.data["decompose_worker_count"] == 2


def test_bump_decompose_workers_bumps_and_increments_below_share(leerie):
    """Below the share ceiling, the call goes through: st.bump_workers runs
    and decompose_worker_count increments."""
    st = MagicMock()
    st.data = {"decompose_worker_count": 0}
    st.bump_workers = MagicMock()
    st.save = MagicMock()
    caps = {"max_total_workers": 20, "decompose_budget_share": 0.5}  # share*cap=10

    leerie._bump_decompose_workers(st, caps)

    st.bump_workers.assert_called_once_with(caps)
    assert st.data["decompose_worker_count"] == 1
    st.save.assert_called_once()


# ---------------------------------------------------------------------------
# _recursive_decompose — decomposition-budget exhaustion before a worker spawn
# ---------------------------------------------------------------------------

def test_recursive_decompose_budget_exceeded_before_fit_judge_is_leaf(leerie, capsys):
    """When the decomposition budget share is already exhausted, the subtask
    is accepted as a leaf WITHOUT ever spawning the fit_judge worker."""
    subtask = {"id": "t-100", "title": "t", "success_criteria_seed": "c",
               "files_likely_touched": ["a.py"]}
    caps = _make_caps(leerie, decompose_budget_share=0.0)  # share*cap=0 → exhausted
    st = _make_state(leerie, caps)
    st.data["decompose_worker_count"] = 0
    models = {"fit_judge": "opus", "splitter": "opus"}
    efforts = {"fit_judge": "high", "splitter": "high"}

    async def fake_claude_p(*args, **kwargs):
        pytest.fail("no worker should be spawned once the budget is exhausted")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 0, st, caps, models, efforts, Path("/tmp")))

    assert leaves == [subtask]
    assert st.bump_workers.call_count == 0
    out = capsys.readouterr().out
    assert "decomposition budget exceeded" in out


def test_recursive_decompose_budget_exceeded_before_splitter_is_leaf(leerie):
    """The budget check runs again before the coupled-minority splitter call:
    exhausted after the fit_judge spend, the parent is accepted as a leaf
    WITHOUT ever spawning the splitter worker."""
    subtask = {"id": "t-101", "title": "t", "success_criteria_seed": "c",
               "files_likely_touched": ["a.py"]}  # single small file → coupled path
    # share*cap == 1: the fit_judge bump (spent 0→1) succeeds; the splitter
    # bump (spent 1) then finds spent >= share*cap and refuses.
    caps = _make_caps(leerie, max_total_workers=200, decompose_budget_share=1 / 200)
    st = _make_state(leerie, caps)
    st.data["decompose_worker_count"] = 0

    async def fake_claude_p(*args, schema_key, **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.10)  # low score → attempt to split
        pytest.fail("splitter should not be spawned once the budget is exhausted")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 0, st, caps, models={"fit_judge": "opus", "splitter": "opus"},
            efforts={"fit_judge": "high", "splitter": "high"}, repo_root=Path("/tmp")))

    assert leaves == [subtask]
    assert st.data["decompose_worker_count"] == 1  # only the fit_judge spend


def test_recursive_decompose_budget_exceeded_before_migration_label_call(leerie, capsys):
    """The migration (label-only) path also re-checks the budget before its
    splitter call: when exhausted, chunk children fall back to the
    deterministic labels WITHOUT ever spawning the label-only splitter."""
    big_files = [f"src/m{i:02d}.ts" for i in range(24)]
    parent = {"id": "sweep", "title": "Parent title",
              "success_criteria_seed": "parent criteria",
              "files_likely_touched": big_files}
    # share*cap == 1: the parent fit_judge bump (spent 0→1) succeeds; the
    # label-only splitter's bump (spent 1) then refuses.
    caps = _make_caps(leerie, max_total_workers=200, decompose_budget_share=1 / 200)
    st = _make_state(leerie, caps)
    st.data["decompose_worker_count"] = 0

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.20 if sid.endswith("-d0") else 0.85)
        pytest.fail("label-only splitter should not be spawned once the "
                    "decomposition budget is exhausted")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            parent, 0, st, caps, models={"fit_judge": "opus", "splitter": "opus"},
            efforts={"fit_judge": "high", "splitter": "high"}, repo_root=Path("/tmp")))

    # 24 files / 8 per chunk = 3 children, all deterministically labeled.
    assert len(leaves) == 3
    titles = [leaf["title"] for leaf in leaves]
    assert len(set(titles)) == len(titles)
    assert "Parent title" not in titles
    out = capsys.readouterr().out
    assert "decomposition budget exceeded" in out
    assert "using deterministic chunk labels" in out


# ---------------------------------------------------------------------------
# _recursive_decompose — worker crash degrades to leaf (DESIGN §6 *Credential
# strategy*: one crash must not discard sibling fit/split decisions)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raiser", ["worker_error", "timeout_expired"])
def test_recursive_decompose_fit_judge_crash_degrades_to_leaf(leerie, capsys, raiser):
    """A fit_judge worker crash (WorkerError, or a killed session surfacing as
    subprocess.TimeoutExpired) degrades the node to a leaf rather than
    propagating and discarding sibling decisions."""
    subtask = {"id": "t-102", "title": "t", "success_criteria_seed": "c",
               "files_likely_touched": ["a.py"]}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)

    async def fake_claude_p(*args, schema_key, **kwargs):
        if schema_key == "fit_judge":
            if raiser == "worker_error":
                raise leerie.WorkerError("killed session")
            raise subprocess.TimeoutExpired(cmd="claude", timeout=90)
        pytest.fail("splitter should not be reached")

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 0, st, caps, models={"fit_judge": "opus", "splitter": "opus"},
            efforts={"fit_judge": "high", "splitter": "high"}, repo_root=Path("/tmp")))

    assert leaves == [subtask]
    out = capsys.readouterr().out
    assert "fit_judge crashed" in out


@pytest.mark.parametrize("raiser", ["worker_error", "timeout_expired"])
def test_recursive_decompose_coupled_splitter_crash_degrades_to_leaf(leerie, capsys, raiser):
    """A coupled-minority splitter worker crash (not the migration label-only
    path) degrades the parent to a leaf rather than propagating."""
    subtask = {"id": "t-103", "title": "t", "success_criteria_seed": "c",
               "files_likely_touched": ["a.py"]}  # single small file → coupled path
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)

    async def fake_claude_p(*args, schema_key, sid="", **kwargs):
        if schema_key == "fit_judge":
            return _fit_response(0.10)  # low score → attempt to split
        assert schema_key == "splitter"
        assert not sid.startswith("splitter-label-")  # coupled path, not migration
        if raiser == "worker_error":
            raise leerie.WorkerError("killed session")
        raise subprocess.TimeoutExpired(cmd="claude", timeout=90)

    with patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 0, st, caps, models={"fit_judge": "opus", "splitter": "opus"},
            efforts={"fit_judge": "high", "splitter": "high"}, repo_root=Path("/tmp")))

    assert leaves == [subtask]
    out = capsys.readouterr().out
    assert "splitter crashed" in out


# ---------------------------------------------------------------------------
# _recursive_decompose — repo-map ranking failure degrades silently (P6)
# ---------------------------------------------------------------------------

def test_recursive_decompose_repo_map_rank_exception_degrades_silently(leerie):
    """If _rank_repo_map raises (e.g. a malformed repo_map), the node runs
    without structural grounding instead of crashing — the worker prompt
    carries no RANKED REPO-MAP SUBGRAPH section."""
    subtask = {"id": "t-104", "title": "t", "success_criteria_seed": "c",
               "files_likely_touched": ["a.py"]}
    caps = _make_caps(leerie)
    st = _make_state(leerie, caps)
    seen_prompts: list[str] = []

    async def fake_claude_p(*args, schema_key, user_prompt="", **kwargs):
        seen_prompts.append(user_prompt)
        if schema_key == "fit_judge":
            return _fit_response(0.85)  # well-fit → leaf, no further calls
        pytest.fail("splitter should not be reached")

    with patch.object(leerie, "_rank_repo_map",
                       side_effect=RuntimeError("malformed repo_map")), \
         patch.object(leerie, "claude_p", new=fake_claude_p):
        leaves = _run(leerie._recursive_decompose(
            subtask, 0, st, caps, models={"fit_judge": "opus", "splitter": "opus"},
            efforts={"fit_judge": "high", "splitter": "high"},
            repo_root=Path("/tmp"), repo_map={"nodes": {}}))

    assert leaves == [subtask]
    assert seen_prompts, "fit_judge should still have been called"
    assert "RANKED REPO-MAP SUBGRAPH" not in seen_prompts[0]


# ---------------------------------------------------------------------------
# _subfile_split — degenerate/backstop-failure branches
# ---------------------------------------------------------------------------

def test_subfile_split_whole_file_within_cap_returns_no_children(leerie, tmp_path):
    """First-entry path: a file whose total line count already fits within
    max_span is not split — returns [] so the caller treats it as a leaf."""
    f = tmp_path / "small.ts"
    _write_lines(f, 50)
    subtask = {"id": "feat-030", "files_likely_touched": ["small.ts"]}

    children = leerie._subfile_split(subtask, tmp_path, max_span=700)

    assert children == []


def test_subfile_split_backstop_failure_returns_no_children(leerie, tmp_path, capsys):
    """If _check_intra_file_surface reports issues despite the by-construction
    guarantee, _subfile_split logs the failure and falls back to a leaf
    rather than shipping a broken partition."""
    f = tmp_path / "big.ts"
    _write_lines(f, 2000)
    subtask = {"id": "feat-031", "files_likely_touched": ["big.ts"], **_SWEEP}

    with patch.object(leerie, "_extract_symbol_ranges",
                       return_value=[("a", 1, 900), ("b", 901, 2000)]), \
         patch.object(leerie, "_check_intra_file_surface",
                       return_value=["INTRA_FILE_UNCOVERED: fake"]):
        children = leerie._subfile_split(subtask, tmp_path, max_span=700)

    assert children == []
    out = capsys.readouterr().out
    assert "coverage backstop" in out


def test_subfile_split_reentry_degenerate_max_span_yields_no_gain(leerie):
    """Re-entry path (owned_region set): when max_span < 1, _partition_lines
    degrades to a single unsplit window covering the whole region, which is
    "nothing gained" — _subfile_split returns [] rather than a one-child
    no-op split."""
    subtask = {
        "id": "feat-032",
        "files_likely_touched": ["big.ts"],
        "owned_region": {"file": "big.ts", "start": 1, "end": 500},
    }

    children = leerie._subfile_split(subtask, Path("/tmp"), max_span=0)

    assert children == []


def test_splitter_children_inherit_the_split_gate(leerie, tmp_path):
    """A child the LLM splitter returns carries no `change_shape` of its own
    (the splitter schema has none). It must be gated as its parent was: the
    sweep parent's single-file child tiles; the same child under a `point`
    parent stays a leaf (DESIGN §5½ (P1) *Sub-file*, Q5/E1)."""
    _write_lines(tmp_path / "big.ts", 2000)
    _write_lines(tmp_path / "other.ts", 50)

    def run(parent_fields):
        parent = {"id": "feat-007", "title": "t", "success_criteria_seed": "c",
                  "files_likely_touched": ["big.ts", "other.ts", "x.ts"],
                  **parent_fields}
        caps = _make_caps(leerie, subfile_split_max_span=700)
        st = _make_state(leerie, caps)

        async def fake_claude_p(*args, schema_key, sid="", **kwargs):
            if schema_key == "fit_judge":
                return _fit_response(0.90 if "feat-007-2" in sid else 0.30)
            if schema_key == "splitter":
                return {"children": [
                    {"id": "feat-007-1", "title": "a",
                     "success_criteria_seed": "a",
                     "files_likely_touched": ["big.ts"]},
                    {"id": "feat-007-2", "title": "b",
                     "success_criteria_seed": "b",
                     "files_likely_touched": ["other.ts", "x.ts"]}]}
            pytest.fail(f"unexpected worker {schema_key!r}")

        with patch.object(leerie, "_extract_symbol_ranges", return_value=[]), \
             patch.object(leerie, "_peel_oversized_file", return_value=[]), \
             patch.object(leerie, "claude_p", new=fake_claude_p):
            return _run(leerie._recursive_decompose(
                parent, 0, st, caps, {}, {}, tmp_path))

    swept = run(_SWEEP)
    assert [l["id"] for l in swept if l.get("owned_region")], \
        "the sweep parent's child must tile"
    assert all(l["change_shape"] == "sweep" for l in swept)
    pointed = run({"change_shape": "point", "independent_sites": False})
    assert not [l for l in pointed if l.get("owned_region")]
    assert {l["id"] for l in pointed} == {"feat-007-1", "feat-007-2"}


# ---------------------------------------------------------------------------
# A test child runs after the code child it was peeled from (DESIGN §5½
# *Oversized-file peel*). Run c33bef9e (0.44.11): the peel put the parent's
# end-to-end test (bugfix-004-f2) beside the generator it tests
# (bugfix-004-f1) in one wave; f2 blocked `upstream_missing` on f1's work.
# ---------------------------------------------------------------------------

def _wl(path: Path, n: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_lines(path, n)


_C33_GEN = "src/scripts/recon-generate.ts"
_C33_E2E = ("src/scripts/recon-generate-cart-then-update-writes-threaded-"
            "e2e.test.ts")


def _c33_parent():
    return {"id": "bugfix-004", "title": "Keep marker-body writes ordered",
            "success_criteria_seed": "writes ordered",
            "files_likely_touched": [_C33_GEN, _C33_E2E],
            "depends_on": ["bugfix-003"],
            "requires": [{"tag": "mutating-body-capture-guaranteed",
                          "extent": "in_plan"}],
            "provides": ["ordered-writes-emitted"]}


def test_peel_c33_test_child_runs_after_the_generator(leerie, tmp_path):
    """c33bef9e's split shape, through the real peel and `_schedule`: f2 (the
    e2e test) depends on f1 (the generator) and lands in a later wave; the
    downstream verification subtask follows both."""
    _wl(tmp_path / _C33_GEN, 9000)
    _wl(tmp_path / _C33_E2E, 120)
    f1, f2 = leerie._peel_oversized_file(_c33_parent(), tmp_path, 700, 8)
    assert (f1["id"], f1["files_likely_touched"]) == ("bugfix-004-f1",
                                                      [_C33_GEN])
    assert f1["depends_on"] == ["bugfix-003"]
    assert f2["depends_on"] == ["bugfix-003", "bugfix-004-f1"]
    base = {"title": "t", "success_criteria_seed": "c", "provides": [],
            "requires": []}
    plan = {"domain": "bug-fixing", "status": "ready", "subtasks": [
        {**base, "id": "bugfix-003", "files_likely_touched": [_C33_GEN],
         "provides": ["mutating-body-capture-guaranteed"]},
        f1, f2,
        {**base, "id": "bugfix-006", "files_likely_touched": [_C33_E2E],
         "depends_on": ["bugfix-004-f1", "bugfix-004-f2"],
         "requires": [{"tag": "ordered-writes-emitted",
                       "extent": "in_plan"}]}]}
    _, waves = leerie._schedule([plan])
    at = {sid: i for i, w in enumerate(waves) for sid in w}
    assert at["bugfix-003"] < at["bugfix-004-f1"] < at["bugfix-004-f2"] \
        < at["bugfix-006"]


def test_peel_dense_test_file_runs_after_the_code(leerie, tmp_path):
    """The mirror: the oversized file is the test, the rest is code."""
    _wl(tmp_path / "big.test.ts", 2000)
    _wl(tmp_path / "small.ts", 50)
    parent = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["big.test.ts", "small.ts"]}
    f1, f2 = leerie._peel_oversized_file(parent, tmp_path, 700, 8)
    assert f1["depends_on"] == ["feat-001-f2"]
    assert f2["depends_on"] == []


@pytest.mark.parametrize("dense, rest", [
    ("big.ts", ["other.ts"]),                       # neither is a test
    ("big.test.ts", ["other.spec.ts"]),             # both are tests
    ("big.ts", ["tests/helpers.ts"]),               # a helper, not a test
])
def test_peel_without_a_test_signal_adds_no_edge(leerie, tmp_path, dense,
                                                  rest):
    _wl(tmp_path / dense, 2000)
    for r in rest:
        _wl(tmp_path / r, 50)
    parent = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": [dense, *rest], "depends_on": ["x"]}
    f1, f2 = leerie._peel_oversized_file(parent, tmp_path, 700, 8)
    assert f1["depends_on"] == ["x"] and f2["depends_on"] == ["x"]


def test_peel_reads_the_repositorys_test_file_globs(leerie, tmp_path):
    """`test_file_globs` replaces the built-in shapes: a file only the
    repository calls a test orders the peel; a built-in shape it does not
    list no longer does."""
    (tmp_path / ".leerie").mkdir()
    (tmp_path / ".leerie" / "config.toml").write_text(
        'test_file_globs = "checks/*.ts"\n')
    _wl(tmp_path / "big.ts", 2000)
    _wl(tmp_path / "checks" / "big_check.ts", 50)
    parent = {"id": "feat-001", "title": "t", "success_criteria_seed": "c",
              "files_likely_touched": ["big.ts", "checks/big_check.ts"]}
    f1, f2 = leerie._peel_oversized_file(parent, tmp_path, 700, 8)
    assert f2["depends_on"] == ["feat-001-f1"]
    _wl(tmp_path / "x.test.ts", 50)
    parent["files_likely_touched"] = ["big.ts", "x.test.ts"]
    f1, f2 = leerie._peel_oversized_file(parent, tmp_path, 700, 8)
    assert f2["depends_on"] == []


def test_peel_edge_fans_out_when_the_code_child_tiles(leerie, tmp_path):
    """The dense child tiles into regions; the test sibling's edge on it is
    remapped to every region leaf, never left dangling."""
    leaves = _peel_leaves(leerie, tmp_path)
    regions = sorted(l["id"] for l in leaves
                     if l["files_likely_touched"] == ["flow-runner.ts"])
    test_leaf = next(l for l in leaves
                     if l["files_likely_touched"] == ["flow-runner.test.ts"])
    assert len(regions) >= 2
    assert sorted(test_leaf["depends_on"]) == regions
