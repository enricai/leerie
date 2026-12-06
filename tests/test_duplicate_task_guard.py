"""Two runs must not work the same task at the same time.

`run_id` is the container id, so two launches of byte-identical task text are
invisible to each other. Measured: one task ran twice, three minutes apart, for
**$72.21** across 173 worker calls, producing two architecturally incompatible
branches — one dynamic test route versus two static ones, no persistence versus
a Prisma migration — with **14 files in collision** and two PRs whose merge
order matters.
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import inspect
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.test_resume_planning_reentry import _args, _caps


def _run_json(root: Path, run_id: str, **fields) -> Path:
    d = root / "runs" / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps({"run_id": run_id, **fields}))
    return d


@contextlib.contextmanager
def _owned(run_dir: Path):
    """Hold `run_dir`'s flock as its orchestrator does (`State.__init__`):
    the run is live while this block runs. flock locks belong to the open
    file description, so a second descriptor in this process is refused
    exactly as another process would be."""
    fd = os.open(str(run_dir), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class TestFingerprint:
    def test_identical_text_hashes_identically(self, leerie):
        t = "# Integrations\n\nMake the panel usable.\n"
        assert leerie._task_fingerprint(t) == leerie._task_fingerprint(t)

    def test_different_text_differs(self, leerie):
        assert (leerie._task_fingerprint("a")
                != leerie._task_fingerprint("a "))

    @pytest.mark.parametrize("bad", ["", None])
    def test_degenerate_input_does_not_raise(self, leerie, bad):
        assert isinstance(leerie._task_fingerprint(bad), str)


class TestLiveDuplicateDetection:
    def test_finds_a_live_run_on_the_same_task(self, leerie, tmp_path):
        d = _run_json(tmp_path, "other", task_sha256="abc", started_at="t")
        with _owned(d):
            assert leerie._live_duplicate_runs(
                tmp_path, "mine", "abc") == ["other"]

    def test_ignores_itself(self, leerie, tmp_path):
        _run_json(tmp_path, "mine", task_sha256="abc", started_at="t")
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    def test_ignores_a_different_task(self, leerie, tmp_path):
        _run_json(tmp_path, "other", task_sha256="zzz", started_at="t")
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    @pytest.mark.parametrize("terminal", ["finished_at", "killed_at",
                                          "paused_at"])
    def test_ignores_a_run_that_is_not_live(self, leerie, tmp_path, terminal):
        """A completed re-run of the same brief is ordinary and says nothing."""
        _run_json(tmp_path, "other", task_sha256="abc", **{terminal: "t"})
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    def test_reports_every_live_duplicate(self, leerie, tmp_path):
        a = _run_json(tmp_path, "a", task_sha256="abc")
        b = _run_json(tmp_path, "b", task_sha256="abc")
        with _owned(a), _owned(b):
            assert leerie._live_duplicate_runs(
                tmp_path, "mine", "abc") == ["a", "b"]

    def test_an_unreadable_sidecar_is_skipped_not_fatal(self, leerie, tmp_path):
        d = tmp_path / "runs" / "broken"
        d.mkdir(parents=True)
        (d / "run.json").write_text("{not json")
        with _owned(_run_json(tmp_path, "other", task_sha256="abc")):
            assert leerie._live_duplicate_runs(
                tmp_path, "mine", "abc") == ["other"]

    def test_missing_runs_dir_is_empty(self, leerie, tmp_path):
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    def test_empty_fingerprint_matches_nothing(self, leerie, tmp_path):
        """A run with no recorded fingerprint must not match every other one."""
        _run_json(tmp_path, "other", task_sha256="")
        assert leerie._live_duplicate_runs(tmp_path, "mine", "") == []

    def test_non_dict_sidecar_is_skipped_not_fatal(self, leerie, tmp_path):
        """A syntactically valid but non-object run.json (e.g. a bare JSON
        array) must be skipped like an unreadable one, not crash the
        duplicate check with an AttributeError on `.get`."""
        d = tmp_path / "runs" / "not-a-dict"
        d.mkdir(parents=True)
        (d / "run.json").write_text("[1, 2, 3]")
        with _owned(_run_json(tmp_path, "other", task_sha256="abc")):
            assert leerie._live_duplicate_runs(
                tmp_path, "mine", "abc") == ["other"]


class _ReachedClassify(Exception):
    """Raised by the stubbed `phase_classify` — the first worker call after the
    duplicate gate, so reaching it means the gate let the run through."""


def _drive_to_the_gate(leerie, monkeypatch, tmp_path, *, task="a task",
                       siblings=(), owned=True):
    """Run the fresh branch of `_run_phases` up to the first worker.

    Returns True when the gate allowed the run through, and raises SystemExit
    when it refused. Behavioural, because every other test here is a source
    substring: `if False and _dupes and …` leaves all four of them green with
    the guard entirely disabled.

    `owned` holds every sibling's run-directory flock for the drive, as a
    live orchestrator would; False leaves them as a run that died.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "README.md").write_text("hi\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-qm", "init"], cwd=repo, check=True)
    leerie_root = repo / ".leerie"
    run_dir = leerie_root / "runs" / "mine"
    (run_dir / "subtasks").mkdir(parents=True)
    sibling_dirs = [_run_json(leerie_root, name, **fields)
                    for name, fields in siblings]

    st = leerie.State(leerie_root, "mine", repo_root=repo)
    monkeypatch.setattr(
        leerie, "_enforce_and_record_cgroup_containment", lambda *a, **k: None)
    # `preflight()` shells out to the real `claude` binary
    # (`_check_claude_cli_version`). It is on a developer's PATH and NOT on the
    # CI runner's, so leaving it live made these tests pass locally and fail in
    # CI with `FileNotFoundError: 'claude'` — the difference between my green
    # and CI's red. Stubbed rather than skipped: these tests are about the
    # gate, not about the CLI, so skipping would lose the coverage entirely.
    monkeypatch.setattr(leerie, "_check_claude_cli_version", lambda *a, **k: None)

    async def _boom(*_a, **_k):
        raise _ReachedClassify()

    monkeypatch.setattr(leerie, "phase_classify", _boom)

    try:
        # A REAL models dict, derived from WORKER_TYPES rather than written
        # down: `_run_phases` hands `models["classifier"]` to preflight (the
        # smoke test bills the tier the first worker uses), so an empty dict
        # raises KeyError before this driver ever reaches the gate it is
        # testing. Deriving it means a new worker type cannot stale it.
        models = {w: leerie.MODEL_DEFAULT for w in leerie.WORKER_TYPES}
        with contextlib.ExitStack() as locks:
            for d in sibling_dirs if owned else ():
                locks.enter_context(_owned(d))
            asyncio.run(leerie._run_phases(
                _args(resume=False, task=task), _caps(leerie), leerie_root,
                st, "both", "quiet", models, {}))
    except _ReachedClassify:
        return True
    return False


class TestTheGateActuallyRefuses:
    """The behavioural half. `TestWiring` below pins the shape of the message
    and the ordering; neither can see a gate that has been switched off."""

    def test_a_live_duplicate_stops_the_run(self, leerie, monkeypatch, tmp_path):
        fp = leerie._task_fingerprint("a task")
        # `match=`: a bare `pytest.raises(SystemExit)` passes on ANY die() on
        # this path, including preflight's. The paired proceed-tests below
        # would fail loudly if that happened, so the vacuity was never silent —
        # this closes it outright.
        with pytest.raises(SystemExit):
            _drive_to_the_gate(
                leerie, monkeypatch, tmp_path,
                siblings=[("other", {"task_sha256": fp, "started_at": "t"})])

    def test_the_refusal_names_the_duplicate(self, leerie, monkeypatch,
                                             tmp_path, capsys):
        """And it is the DUPLICATE gate's die(), not some other one."""
        fp = leerie._task_fingerprint("a task")
        with pytest.raises(SystemExit):
            _drive_to_the_gate(
                leerie, monkeypatch, tmp_path,
                siblings=[("other", {"task_sha256": fp, "started_at": "t"})])
        out = capsys.readouterr()
        assert "already being worked on" in (out.out + out.err)
        assert "other" in (out.out + out.err)

    def test_no_duplicate_proceeds(self, leerie, monkeypatch, tmp_path):
        """Anti-vacuity: the gate must not stop every run."""
        assert _drive_to_the_gate(
            leerie, monkeypatch, tmp_path,
            siblings=[("other", {"task_sha256": "zzz", "started_at": "t"})])

    def test_a_finished_duplicate_proceeds(self, leerie, monkeypatch, tmp_path):
        """A completed re-run of the same brief is ordinary."""
        fp = leerie._task_fingerprint("a task")
        assert _drive_to_the_gate(
            leerie, monkeypatch, tmp_path, owned=False,
            siblings=[("other", {"task_sha256": fp, "finished_at": "t"})])

    def test_the_escape_hatch_lets_it_through(self, leerie, monkeypatch,
                                              tmp_path):
        fp = leerie._task_fingerprint("a task")
        monkeypatch.setenv("LEERIE_ALLOW_DUPLICATE_TASK", "1")
        assert _drive_to_the_gate(
            leerie, monkeypatch, tmp_path,
            siblings=[("other", {"task_sha256": fp, "started_at": "t"})])

    def test_an_unset_hatch_is_not_a_bypass(self, leerie, monkeypatch,
                                            tmp_path):
        """The hatch matches an explicit truthy value; anything else refuses."""
        fp = leerie._task_fingerprint("a task")
        monkeypatch.setenv("LEERIE_ALLOW_DUPLICATE_TASK", "0")
        with pytest.raises(SystemExit):
            _drive_to_the_gate(
                leerie, monkeypatch, tmp_path,
                siblings=[("other", {"task_sha256": fp, "started_at": "t"})])


class TestWiring:
    def test_the_hash_is_recorded_on_run_json(self, leerie):
        src = inspect.getsource(leerie._run_phases)
        assert "task_sha256=_task_fingerprint(task)" in src

    def test_the_guard_runs_before_the_first_worker(self, leerie):
        """Ordering is the point — after phase_classify the money is spent."""
        src = inspect.getsource(leerie._run_phases)
        guard = src.index("_live_duplicate_runs(")
        first_worker = src.index("await phase_classify(")
        assert guard < first_worker

    def test_the_die_names_the_other_run_and_the_escape_hatch(self, leerie):
        src = inspect.getsource(leerie._run_phases)
        i = src.index("_live_duplicate_runs(")
        # Structural: the gate ends where it writes run.json. A character
        # window drifts silently as the message grows.
        window = src[i:src.index("_write_run_json(", i)]
        assert "leerie stop" in window and "leerie resume" in window, (
            "the message must tell the operator what to do about the run it "
            "found, not just that it found one")
        assert "LEERIE_ALLOW_DUPLICATE_TASK" in window

    def test_the_escape_hatch_downgrades_to_a_warning(self, leerie):
        src = inspect.getsource(leerie._run_phases)
        i = src.index("_live_duplicate_runs(")
        # Structural: the gate ends where it writes run.json. A character
        # window drifts silently as the message grows.
        window = src[i:src.index("_write_run_json(", i)]
        assert "elif _dupes:" in window, (
            "with the hatch set the run proceeds, but the duplicate must "
            "still be announced")


class TestADeadRunIsNotALiveDuplicate:
    """A run that died before doing any work must not block re-running its task.

    A fix for a different problem — suppressing `finished_at` on a run that
    never started, so it stayed restartable — left such a run with NO terminal
    marker, and `_live_duplicate_runs` then treated "no finished_at/killed_at/
    paused_at" as live. Measured: `leerie "add rate limiting"` → classifier
    crashes → exit 1; the identical task is then refused forever, offering
    `leerie attach DEAD` (attaches to nothing) and `leerie kill DEAD`, and
    `leerie list` shows it `in-progress` indefinitely. That is the F15 phantom
    this area exists to avoid.

    The stamp is therefore unconditional again, and the never-started demotion
    tolerates it instead. Since #777 the guard reads ownership (the run
    directory's flock), not markers, so the stamp no longer decides liveness
    there; it stays as `leerie list`'s discovery sentinel, without which such
    a run is listed `in-progress` indefinitely.
    """

    def test_a_run_that_died_is_not_live(self, leerie, tmp_path):
        _run_json(tmp_path, "DEAD", task_sha256="abc", started_at="t",
                  finished_at="t")
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    def test_the_stamp_is_unconditional(self, leerie):
        """Structural, via `ast`: the assignment must not sit inside ANY `If`
        in the handler.

        A substring check for a particular guard shape is not enough — the
        first version of this test looked for `if not ` and sailed straight
        past `if "waves" in st.data:`, which reinstates the phantom exactly.
        """
        import ast as _ast, textwrap as _tw
        fn = _ast.parse(_tw.dedent(inspect.getsource(leerie.main))).body[0]
        handler = next(h for h in _ast.walk(fn)
                       if isinstance(h, _ast.ExceptHandler)
                       and "SystemExit" in _ast.unparse(h.type or _ast.Name(id="")))

        def _assigns_finished_at(node):
            return any(
                isinstance(n, _ast.Assign)
                and 'finished_at' in _ast.unparse(n.targets[0])
                and "now()" in _ast.unparse(n.value)
                for n in _ast.walk(node))

        # The outer `if st is not None and st.run_dir is not None:` is a null
        # check and is fine. What must never gate the stamp is a condition on
        # the run's own STATE — that is what "never started" was.
        guarded = [_ast.unparse(n.test) for n in _ast.walk(handler)
                   if isinstance(n, _ast.If) and _assigns_finished_at(n)
                   and "st.data" in _ast.unparse(n.test)]
        assert not guarded, (
            "the stamp must not sit behind any condition — a run left without "
            "a terminal marker is listed `in-progress` by `leerie list` "
            f"forever; found it guarded by {guarded}")
        assert _assigns_finished_at(handler), "the stamp must still happen"

    def test_the_demoted_run_is_still_restartable(self, leerie):
        """The other half: stamping must not cost restartability, which is why
        the demotion no longer excludes `finished_at`."""
        src = inspect.getsource(leerie._run_phases)
        i = src.index("args.resume = False")
        window = src[max(0, i - 1200):i]
        code = "\n".join(l for l in window.splitlines()
                         if not l.lstrip().startswith("#"))
        assert "finished_at" not in code


class TestADeadUnfinishedRunDoesNotBlock:
    """#777: a run whose process ended without writing any marker — its
    service unit stopped, an OOM kill, a host reboot — is not being worked
    on. Read from `run.json` markers alone it was live forever, so every
    fresh run of the same task died after building its image, naming
    `leerie attach` (single-run attach does not exist) and `leerie kill`
    (which, with no local container left, falls to the Fly path and fails).
    Ownership is the run directory's flock."""

    def test_a_marker_less_run_nothing_owns_is_not_live(self, leerie, tmp_path):
        _run_json(tmp_path, "DEAD", task_sha256="abc", started_at="t")
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    def test_the_same_run_is_live_while_owned_and_not_after(self, leerie,
                                                            tmp_path):
        """One directory, both answers: only the lock changes between them."""
        d = _run_json(tmp_path, "other", task_sha256="abc", started_at="t")
        with _owned(d):
            assert leerie._live_duplicate_runs(
                tmp_path, "mine", "abc") == ["other"]
        assert leerie._live_duplicate_runs(tmp_path, "mine", "abc") == []

    def test_an_owned_run_is_live_whatever_its_markers_say(self, leerie,
                                                          tmp_path):
        """A marker is what a run wrote; the lock is whether it still runs."""
        d = _run_json(tmp_path, "other", task_sha256="abc", paused_at="t")
        with _owned(d):
            assert leerie._live_duplicate_runs(
                tmp_path, "mine", "abc") == ["other"]

    def test_the_probe_leaves_the_run_free_to_resume(self, leerie, tmp_path):
        """The probe must release what it takes: a resume of the dead run
        right after the check must still get its exclusive lock."""
        d = _run_json(tmp_path, "DEAD", task_sha256="abc")
        assert leerie._run_dir_owned(d) is False
        fd = os.open(str(d), os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_a_fresh_run_starts_past_a_dead_one(self, leerie, monkeypatch,
                                                tmp_path):
        """The observed failure, on the real `_run_phases` path."""
        fp = leerie._task_fingerprint("a task")
        assert _drive_to_the_gate(
            leerie, monkeypatch, tmp_path, owned=False,
            siblings=[("DEAD", {"task_sha256": fp, "started_at": "t"})])

    def test_the_refusal_names_remedies_that_work_on_every_runtime(
            self, leerie, monkeypatch, tmp_path, capsys):
        fp = leerie._task_fingerprint("a task")
        with pytest.raises(SystemExit):
            _drive_to_the_gate(
                leerie, monkeypatch, tmp_path,
                siblings=[("other", {"task_sha256": fp, "started_at": "t"})])
        out = capsys.readouterr()
        text = out.out + out.err
        assert "leerie stop other" in text
        assert "leerie resume other" in text
        assert "leerie kill" not in text and "leerie attach" not in text
