"""A required item whose whole content is that a command it names succeeds
is settled by that command's exit code on the commit, never by a judge
reading a record of it (DESIGN §8 *Code settles what code can*; #677).

Measured on 0.113.76: "`<lint-fix>` passes", "`<typecheck>` passes" and
"`<build>` passes" were unmet 3 of 3 judge samples on "the record has no …
run" while the commands exited 0 on the same commit; the run ended
unconverged on a correct tree.

The real path is driven: `_delivery_judge_unmet` → `_passing_command_verdict`
→ `_ci_run`, over a real git repository. Only the workers (`claude_p`), the
process boundary (`_run_contained`, which here runs the argv for real, so
the exit codes are real) and the measurement-pool tree (`_ci_worktree` →
the repository at its HEAD, held until `_release_measurement_tree`;
`_ci_prepare` → nothing to install) are stubbed.
"""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from tests.conftest import run_repo_copy_of
from tests.stub_helpers import (_delivery_tree, _judge_verdict,
                                _prompt_checklists)
from tests.test_requirement_coverage import EFFORTS, MODELS, _repo, _state


NO_RECORD = "The record has no run of it"

# Every measurement-pool tree the stubbed `_ci_worktree` handed out (#1107).
_LEASES: list[dict] = []


@pytest.fixture(autouse=True)
def _every_tree_given_back():
    """A command's run gives its pool tree back once it ran — the tree is
    kept for the next measurement, never held past its use (#1107; it was
    the kept `item-commands` checkout)."""
    _LEASES.clear()
    yield
    assert [e["held"] for e in _LEASES] == [False] * len(_LEASES)


def _lease(repo) -> dict:
    e = {"path": repo, "held": True}
    _LEASES.append(e)
    return e


def _give_back(e: dict) -> None:
    assert e["held"]                # never given back twice
    e["held"] = False


def _items(cmd_item: dict) -> list[dict]:
    # A second, ordinary item keeps the judge in the pass: the command item
    # must be settled beside a judge that runs, not because none did.
    return [cmd_item, {"item": "req other", "span": "S1",
                       "verifiability": "tree"}]


def _setup(leerie, tmp_path, monkeypatch, *, contained=None, data=None):
    repo, base = _repo(tmp_path)
    _delivery_tree(repo)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    st = _state(leerie, tmp_path, repo_state_before_planning={"head": base},
                requirement_coverage={"spans": [{"id": "S1",
                                                 "parent": None}]},
                **(data or {}))
    # The run's own repository holds the commit, as in a run: the record
    # is read by its tree (`_ci_tree`).
    run_repo_copy_of(leerie, st, repo)
    prompts: list[str] = []
    runs: list[list[str]] = []

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "delivery_enumerator":
            return {"sets": []}
        prompts.append(kw["user_prompt"])
        # The judge calls every item unmet for want of a record: what the
        # live run's judge did.
        return {"verdicts": [
            _judge_verdict(i, False, NO_RECORD)
            for i in _prompt_checklists(kw["user_prompt"])]}

    async def real_contained(argv, **kw):
        runs.append(list(argv))
        p = subprocess.run(argv, cwd=kw["cwd"], capture_output=True,
                           text=True, env=kw.get("env"))
        out = (p.stdout or "") + (p.stderr or "")
        kw["log_path"].parent.mkdir(parents=True, exist_ok=True)
        kw["log_path"].write_text(out)
        return {"rc": p.returncode, "timed_out": False, "tail": out}

    async def wt(st_, name, sha):
        assert name == "item-commands" and sha == head
        return _lease(repo)

    async def prepare(*a, **k):
        return None

    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_run_contained", contained or real_contained)
    monkeypatch.setattr(leerie, "_ci_worktree", wt)
    monkeypatch.setattr(leerie, "_release_measurement_tree", _give_back)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    return st, repo, head, prompts, runs


def _tree(repo, sha: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse",
                           f"{sha}^{{tree}}"], capture_output=True, text=True,
                          check=True).stdout.strip()


def _judge(leerie, st, repo, items):
    routing: dict = {}
    unmet, _n, _c = asyncio.run(leerie._delivery_judge_unmet(
        "task", items, repo, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS,
        phase_label="final", routing=routing))
    return {u["item_index"]: u for u in unmet}, routing


def test_a_command_that_exits_0_is_met_and_never_shown_to_the_judge(
        leerie, tmp_path, monkeypatch):
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    item = {"item": "`test -f src.py` passes", "span": "S1",
            "verifiability": "tree", "passing_command": [
                {"command": "test -f src.py"}]}
    unmet, routing = _judge(leerie, st, repo, _items(item))
    assert 0 not in unmet
    # The judge still ran for the other item, and called it unmet.
    assert unmet[1]["evidence"] == NO_RECORD
    assert prompts and not any("test -f src.py" in p for p in prompts)
    assert routing["commands"] == [{"item_index": 0, "met": True, "runs": [
        {"command": "test -f src.py", "rc": 0, "source": "run"}]}]
    assert runs == [["bash", "-c", "test -f src.py"]]
    assert st.data["passing_command_runs"][head]["test -f src.py"][
        "met"] is True


def test_a_command_that_fails_is_unmet_on_its_exit_code(
        leerie, tmp_path, monkeypatch):
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    item = {"item": "`test -f missing.txt` passes", "span": "S1",
            "verifiability": "tree",
            "passing_command": [{"command": "test -f missing.txt"}]}
    unmet, routing = _judge(leerie, st, repo, _items(item))
    assert unmet[0]["settled_by"] == "passing_command"
    assert unmet[0]["evidence"] == f"`test -f missing.txt` exits 1 on {head[:12]}"
    assert routing["commands"][0]["met"] is False
    assert routing["commands"][0]["runs"][-1]["rc"] == 1
    assert not any("test -f missing.txt" in p for p in prompts)


def test_one_run_per_commit_and_command(leerie, tmp_path, monkeypatch):
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    item = {"item": "`test -f src.py` passes", "span": "S1",
            "verifiability": "tree", "passing_command": [
                {"command": "test -f src.py"}]}
    _judge(leerie, st, repo, _items(item))
    unmet, routing = _judge(leerie, st, repo, _items(item))
    assert 0 not in unmet and routing["commands"][0]["met"] is True
    assert len(runs) == 1


def test_leeries_own_measurement_of_the_same_argv_is_reused(
        leerie, tmp_path, monkeypatch):
    async def never(argv, **kw):
        raise AssertionError(f"ran {argv}: the CI measurement settles it")

    st, repo, head, prompts, runs = _setup(
        leerie, tmp_path, monkeypatch, contained=never)
    st.data["ci_parity"] = {
        "checks": [{"id": "typecheck", "selected": True, "gate": "plain",
                    "argv": ["make", "typecheck"]}],
        "measured": {_tree(repo, head): {"label": "the final pass",
                                         "results": {
            "typecheck": {"rc": 0, "passed": True, "timed_out": False}}}}}
    st.save()
    item = {"item": "`make typecheck` passes", "span": "S1",
            "verifiability": "tree",
            "passing_command": [{"command": "make typecheck"}]}
    unmet, routing = _judge(leerie, st, repo, _items(item))
    assert 0 not in unmet
    assert routing["commands"] == [{"item_index": 0, "met": True, "runs": [
        {"command": "make typecheck", "rc": 0, "source": "ci_parity"}]}]


def test_a_timeout_is_no_verdict_and_the_item_is_judged(
        leerie, tmp_path, monkeypatch):
    calls: list = []

    async def timed_out(argv, **kw):
        calls.append(argv)
        return {"rc": None, "timed_out": True, "tail": ""}

    st, repo, head, prompts, runs = _setup(
        leerie, tmp_path, monkeypatch, contained=timed_out)
    item = {"item": "`test -f src.py` passes", "span": "S1",
            "verifiability": "tree", "passing_command": [
                {"command": "test -f src.py"}]}
    unmet, routing = _judge(leerie, st, repo, _items(item))
    # Never recorded as a failure: the judge decides, as before.
    assert unmet[0]["evidence"] == NO_RECORD
    assert unmet[0].get("settled_by") != "passing_command"
    assert "commands" not in routing
    assert st.data["passing_command_runs"][head]["test -f src.py"] == {
        "met": None, "why": "timed out"}
    # And never re-run unchanged on the same commit.
    _judge(leerie, st, repo, _items(item))
    assert len(calls) == 1


def test_a_command_neither_the_item_nor_the_commit_holds_is_not_run(
        leerie, tmp_path, monkeypatch):
    """The command need not be quoted (#1177), but it must be the
    repository's: its words in the item or in a file of the commit."""
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    item = {"item": "the lint passes", "span": "S1",
            "verifiability": "tree", "passing_command": [
                {"command": "test -f src.py"}]}
    assert leerie._item_passing_commands(item) == [("test -f src.py", ".")]
    unmet, routing = _judge(leerie, st, repo, _items(item))
    assert unmet[0]["evidence"] == NO_RECORD
    assert runs == [] and "commands" not in routing
    assert st.data["passing_command_runs"][head]["test -f src.py"] == {
        "met": None, "why": "neither the item's words nor a file of the "
        "commit hold the command"}


def test_the_commands_are_read_whitespace_normalised_from_the_items_words(
        leerie):
    item = {"item": "x", "parts": ["`make   lint` exits 0"],
            "passing_command": [{"command": " make  lint "},
                                {"command": "make build", "dir": "web/"}]}
    assert leerie._item_passing_commands(item) == [("make lint", "."),
                                                   ("make build", "web")]
    assert leerie._item_passing_commands(
        {"item": "`make lint` passes", "passing_command": [
            {"command": ""}]}) == []
    # An entry that is no command leaves the item none: a list missing one
    # of its commands is not the item's whole content.
    assert leerie._item_passing_commands(
        {"item": "lint and build pass", "passing_command": [
            {"command": "make lint"}, {"command": " "}]}) == []
    # A state written before the list form: no commands, the item judged.
    assert leerie._item_passing_commands(
        {"item": "`make lint` passes", "passing_command": "make lint"}) == []


def test_the_falsifier_is_not_asked_about_a_command_item(leerie):
    item = {"item": "`make lint` passes", "verifiability": "tree",
            "passing_command": [{"command": "make lint"}]}
    assert leerie._falsifier_item(item) is False
    # Whatever command it is typed with: code settles it (#1177).
    assert leerie._falsifier_item(
        {**item, "passing_command": [{"command": "make x"}]}) is False
    assert leerie._falsifier_item(
        {**item, "passing_command": [{"command": ""}]}) is True
    # Typed by the verifiability classifier on the tree read, never by the
    # classifier from the base.
    props = leerie.SCHEMAS["verifiability_classifier"]["properties"][
        "items"]["items"]["properties"]
    assert props["commands"]["type"] == "array"
    assert props["commands"]["items"]["required"] == ["command"]
    assert "command" not in props and "command_dir" not in props
    assert "passing_command" not in leerie.SCHEMAS["classifier"][
        "properties"]["required_items"]["items"]["properties"]


# --- the other passes that read the item ------------------------------------

OK_ITEM = {"item": "`test -f src.py` passes", "span": "S1",
           "verifiability": "tree", "passing_command": [
                {"command": "test -f src.py"}]}
BAD_ITEM = {"item": "`test -f missing.txt` passes", "span": "S1",
            "verifiability": "tree",
            "passing_command": [{"command": "test -f missing.txt"}]}


def test_the_ratchet_settles_prior_met_command_items_by_exit_code(
        leerie, tmp_path, monkeypatch):
    """A kept repair re-reads every item met before it (DESIGN §8 *A repair
    that regresses met work is rolled back*): a command item by its exit
    code on the repair's commit — one that now fails is regressed, one that
    passes was read there and is not left unverified. No worker is asked."""
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    st.data["required_items"] = [OK_ITEM, BAD_ITEM]
    st.data["delivery_gate"] = {"items": [
        {"item_index": 0, "item": OK_ITEM["item"], "verdict": "met",
         "by": []},
        {"item_index": 1, "item": BAD_ITEM["item"], "verdict": "met",
         "by": []}]}
    st.save()

    async def no_merge_checks(*a, **k):
        return {}
    monkeypatch.setattr(leerie, "_ci_round_regressions", no_merge_checks)
    rat = asyncio.run(leerie._delivery_ratchet(
        st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, repo, head, head,
        exec_result={"new": []}, label="t"))
    assert rat["commands"] == [
        {"item_index": 0, "met": True,
         "runs": [{"command": "test -f src.py", "rc": 0}]},
        {"item_index": 1, "met": False,
         "runs": [{"command": "test -f missing.txt", "rc": 1}]}]
    assert rat["regressed"] == [1]
    assert rat["unverified"] == []
    assert prompts == []
    assert sorted(runs) == [["bash", "-c", "test -f missing.txt"],
                            ["bash", "-c", "test -f src.py"]]


def test_the_redrive_recheck_resettles_a_command_unmet_item(
        leerie, tmp_path, monkeypatch):
    """An item unmet on its exit code is re-read after a re-drive round on
    the round's commit, by its exit code there (`_redrive_recheck_items`)."""
    st, repo, head, prompts, runs = _setup(leerie, tmp_path, monkeypatch)
    st.data["required_items"] = [OK_ITEM]
    st.data["delivery_gate"] = {
        "unmet_final": [{"item_index": 0, "item": OK_ITEM["item"],
                         "evidence": "`test -f src.py` exits 1 on 0123",
                         "by": ["passing_command"]}],
        "items": [{"item_index": 0, "item": OK_ITEM["item"],
                   "verdict": "unmet", "by": ["passing_command"]}]}
    st.save()
    out = asyncio.run(leerie._redrive_recheck_items(
        st.run_dir, st, dict(leerie.DEFAULT_CAPS), MODELS, EFFORTS, repo,
        [0]))
    assert out[0]["unmet"] is False and out[0]["by"] == []
    assert runs == [["bash", "-c", "test -f src.py"]]
    assert prompts == []


def test_a_crashed_final_judge_leaves_command_items_settled_not_unknown(
        leerie, tmp_path, monkeypatch):
    """Every final judge attempt crashes: an item nothing read is unknown,
    but a command item was read — by its exit code — and is met or unmet by
    it (`_run_delivery_detection`'s crash path)."""
    from tests.test_delivery_detection import (EFFORTS as D_EFFORTS,
                                               MODELS as D_MODELS,
                                               _demonstrate, _detection_env)
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          judged=False, k=1)
    st.data["repo_state_before_planning"] = {"head": head}
    base_items = list(st.data["required_items"])
    ok = {"item": "`test -f calc.py` passes", "span": "S5",
          "verifiability": "tree",
          "passing_command": [{"command": "test -f calc.py"}]}
    bad = {"item": "`test -f missing.txt` passes", "span": "S5",
           "verifiability": "tree",
           "passing_command": [{"command": "test -f missing.txt"}]}
    st.data["required_items"] = base_items + [ok, bad]
    st.save()
    i_ok, i_bad = len(base_items), len(base_items) + 1

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "delivery_judge":
            raise leerie.WorkerError("boom")
        return _demonstrate(kw, 0) if "i0" in kw["sid"] else {
            "status": "no_probe"}

    ran: list = []

    async def ci_run(argv, *, tree, rec, st, caps, label, kind=None):
        ran.append(argv)
        p = subprocess.run(["bash", "-c", argv] if isinstance(argv, str)
                           else argv, cwd=tree, capture_output=True)
        return {"rc": p.returncode, "passed": p.returncode == 0,
                "timed_out": False, "dirty": False, "log": ""}

    async def wt(st_, name, sha):
        assert name == "item-commands" and sha == head
        return _lease(repo)

    async def prepare(*a, **k):
        return None
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_ci_run", ci_run)
    monkeypatch.setattr(leerie, "_ci_worktree", wt)
    monkeypatch.setattr(leerie, "_release_measurement_tree", _give_back)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, D_MODELS, D_EFFORTS))
    gate = st.data["delivery_gate"]
    assert gate["final_judge"]["error"]
    rows = {r["item_index"]: r for r in gate["items"]}
    assert rows[i_ok]["verdict"] == "met" and rows[i_ok]["by"] == []
    assert rows[i_bad]["verdict"] == "unmet"
    assert rows[i_bad]["by"] == ["passing_command"]
    (u,) = [u for u in gate["unmet_final"] if u["item_index"] == i_bad]
    assert u["evidence"] == f"`test -f missing.txt` exits 1 on {head[:12]}"
    # One run per command on the commit: the crash path read the exit codes
    # the crashed judge's routing recorded.
    assert sorted(ran) == ["test -f calc.py", "test -f missing.txt"]


def test_detection_reads_the_commands_its_judge_typed_on_the_commit(
        leerie, tmp_path, monkeypatch):
    """The judge types each item's command on the commit it reads
    (`_type_item_commands`, DESIGN §8 *The command an item needs is the
    repository's, however the item names it*); detection then reads the
    items as typed: the falsifier is not asked about a typed item, and a
    crashed judge's items are settled by their typed commands, not left
    unknown — on the first read of the commit, when no command was on the
    items before it."""
    from tests.test_delivery_detection import (EFFORTS as D_EFFORTS,
                                               MODELS as D_MODELS,
                                               _demonstrate, _detection_env)
    repo, head, st, caps = _detection_env(leerie, tmp_path, monkeypatch,
                                          judged=False, k=1)
    st.data["repo_state_before_planning"] = {"head": head}
    base_items = list(st.data["required_items"])
    ok = {"item": "the calculator module exists", "span": "S5",
          "verifiability": "tree"}
    bad = {"item": "the fixture file exists", "span": "S5",
           "verifiability": "tree"}
    st.data["required_items"] = base_items + [ok, bad]
    st.save()
    i_ok, i_bad = len(base_items), len(base_items) + 1
    typed = {i_ok: "test -f calc.py", i_bad: "test -f missing.txt"}

    async def type_item_commands(st_, caps_, models_, efforts_, staging,
                                 normalized):
        for i, cmd in typed.items():
            st_.data["required_items"][i]["passing_command"] = [
                {"command": cmd}]
        return head

    falsified: list[list[int]] = []
    real_falsify = leerie._falsify_workspace

    async def falsify(st_, caps_, models_, efforts_, **kw):
        falsified.append(list(kw["indices"]))
        return await real_falsify(st_, caps_, models_, efforts_, **kw)

    async def fake_claude_p(**kw):
        if kw["schema_key"] == "delivery_judge":
            raise leerie.WorkerError("boom")
        return _demonstrate(kw, 0) if "i0" in kw["sid"] else {
            "status": "no_probe"}

    async def ci_run(argv, *, tree, rec, st, caps, label, kind=None):
        p = subprocess.run(["bash", "-c", argv], cwd=tree,
                           capture_output=True)
        return {"rc": p.returncode, "passed": p.returncode == 0,
                "timed_out": False, "dirty": False, "log": ""}

    async def wt(st_, name, sha):
        assert name == "item-commands" and sha == head
        return _lease(repo)

    async def prepare(*a, **k):
        return None
    monkeypatch.setattr(leerie, "_type_item_commands", type_item_commands)
    monkeypatch.setattr(leerie, "_quote_in_tree", lambda st_, rev, q: True)
    monkeypatch.setattr(leerie, "_falsify_workspace", falsify)
    monkeypatch.setattr(leerie, "claude_p", fake_claude_p)
    monkeypatch.setattr(leerie, "_ci_run", ci_run)
    monkeypatch.setattr(leerie, "_ci_worktree", wt)
    monkeypatch.setattr(leerie, "_release_measurement_tree", _give_back)
    monkeypatch.setattr(leerie, "_ci_prepare", prepare)
    asyncio.run(leerie._run_delivery_detection(
        st.run_dir, st, caps, D_MODELS, D_EFFORTS))
    assert falsified and all(i_ok not in f and i_bad not in f
                             for f in falsified)
    gate = st.data["delivery_gate"]
    rows = {r["item_index"]: r for r in gate["items"]}
    assert rows[i_ok]["verdict"] == "met" and rows[i_ok]["by"] == []
    assert rows[i_bad]["verdict"] == "unmet"
    assert rows[i_bad]["by"] == ["passing_command"]
