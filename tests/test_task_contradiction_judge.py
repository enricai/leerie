"""Every broken pinned case is judged against the task before anything
restores it (DESIGN §8 *Every broken pinned case is judged against the task
before anything restores it*; issue #478).

A wave that changes behaviour the task explicitly asks to change breaks the
base's own test cases pinning the old behaviour (`existing_behaviour_changed`).
Before this rule those cases got no task-required judgement unless a delivery
re-drive round broke them while making a shown probe pass, so the re-drive
spent base-form rounds (up to opus) trying to restore the old behaviour and the
run ended `unconverged` on them.

The real-path tests here run the real `_check_existing_behaviour` (real
`_base_form_regressions`, real git, real pytest confined as a measurement is,
through the suite's sandbox emulator), the real `_redrive_base_form_notes`,
`_decide_outcome`, `_ratchet_exec` and `_delivery_ratchet`, and the real PR
section. Only `claude_p` is stubbed: the stub answers as the worker would, and
an adversarial answer (a verbatim task sentence that is no evidence) is what
the code's checks must reject.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from tests.conftest import run_git_cwd_first_stdout as _git
from tests.test_acceptance_gate import _st, _staging

CLIENT = ("def should_retry(status):\n    return False\n\n"
          "def max_attempts():\n    return 3\n")
CLIENT_TESTS = (
    "from client import should_retry, max_attempts\n\n"
    "def test_does_not_retry_a_500():\n"
    "    assert should_retry(500) is False\n\n"
    "def test_does_not_retry_a_404():\n"
    "    assert should_retry(404) is False\n\n"
    "def test_gives_up_after_three_attempts():\n"
    "    assert max_attempts() == 3\n")
PARSE = "def clean(s):\n    return s.strip()\n"
PARSE_TESTS = ("from parse import clean\n\n"
               "def test_strips_whitespace():\n"
               "    assert clean(' a ') == 'a'\n")
TASK = ("Retry every request that fails with a 5xx status, up to 3 attempts "
        "in total. Keep never retrying a 4xx status.")
SENTENCE = ("Retry every request that fails with a 5xx status, up to 3 "
            "attempts in total.")
RETRY_500 = CLIENT.replace("def should_retry(status):\n    return False",
                           "def should_retry(status):\n"
                           "    return status >= 500")
REWRITTEN_500 = CLIENT_TESTS.replace(
    "def test_does_not_retry_a_500():\n    assert should_retry(500) is False",
    "def test_retries_a_500():\n    assert should_retry(500) is True")
NO_STRIP_TESTS = PARSE_TESTS.replace(
    "def test_strips_whitespace():\n    assert clean(' a ') == 'a'",
    "def test_keeps_whitespace():\n    assert clean(' a ') == ' a '")


def _rollback_words(leerie, rat):
    """The words of the rollback a ratchet verdict gives, or None
    (`_ratchet_rollback_why`, the builder the rollback reads)."""
    why = leerie._ratchet_rollback_why(rat)
    return why[1] if why else None


@pytest.fixture(autouse=True)
def _quiet(leerie, monkeypatch):
    monkeypatch.setattr(leerie, "_host_cpu_psi", lambda *a, **k: 0.0)
    leerie._DEPS_INSTALLED.clear()
    yield
    leerie._DEPS_INSTALLED.clear()


class World:
    """A base with a retrying client and a parser, each with its existing
    tests, and a run whose staging is on its own branch."""

    def __init__(self, leerie, tmp_path, task: str = TASK,
                 client: str = CLIENT, client_tests: str = CLIENT_TESTS,
                 test_file: str = "test_client.py"):
        self.leerie = leerie
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@x")
        _git(repo, "config", "user.name", "t")
        (repo / "client.py").write_text(client)
        (repo / "parse.py").write_text(PARSE)
        (repo / "conftest.py").write_text(
            "import sys, pathlib\n"
            "sys.path.insert(0, str(pathlib.Path(__file__).parent))\n")
        (repo / ".leerie").mkdir()
        (repo / ".leerie" / "config.toml").write_text(
            'test = "python3 -m pytest -q -p no:cacheprovider tests"\n'
            'test_scoped = "python3 -m pytest -q -p no:cacheprovider'
            ' {test_files}"\n')
        (repo / ".gitignore").write_text("__pycache__/\n.leerie/\n")
        (repo / "tests").mkdir()
        (repo / "tests" / test_file).write_text(client_tests)
        (repo / "tests" / "test_parse.py").write_text(PARSE_TESTS)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "base")
        self.base = _git(repo, "rev-parse", "HEAD")
        self.st = _st(leerie, tmp_path, repo, self.base,
                      working_branch="main", base_sha=self.base)
        self.st.data["task"] = task
        self.st.data["required_items"] = [
            {"item": "Retry every request that fails with a 5xx status"},
            {"item": "Keep never retrying a 4xx status"}]
        self.st.save()
        self.staging = _staging(self.st, repo)
        caps = dict(leerie.DEFAULT_CAPS)
        caps.update(worker_timeout_sec=120, confirm_pairs=2,
                    confirm_intermittent_repeats=0)
        self.caps = caps

    def commit(self, files: dict[str, str], msg: str = "run") -> str:
        for rel, text in files.items():
            (self.staging / rel).write_text(text)
        _git(self.staging, "add", "-A")
        _git(self.staging, "commit", "-qm", msg)
        return _git(self.staging, "rev-parse", "HEAD")

    def check(self) -> dict:
        asyncio.run(self.leerie._check_existing_behaviour(
            self.st.run_dir, self.st, self.caps, {}, {}))
        return self.st.data["existing_behaviour"]


class Judge:
    """The stub worker: answers every `task_contradiction_judge` call with
    `answer` (a dict, or a callable of the call's user prompt), records the
    call, and refuses every other worker."""

    def __init__(self, leerie, answer):
        self.leerie = leerie
        self.answer = answer
        self.calls: list[dict] = []

    async def __call__(self, **kw):
        if kw.get("schema_key") != "task_contradiction_judge":
            raise self.leerie.WorkerError(f"unexpected {kw.get('schema_key')}")
        self.calls.append(kw)
        a = self.answer(kw["user_prompt"]) if callable(self.answer) else (
            self.answer)
        if isinstance(a, BaseException):
            raise a
        return dict(a)


def _answer(exclusive: bool = True, quote: str = SENTENCE,
            term: str = "retry") -> dict:
    return {"same_behaviour": True, "mutually_exclusive": exclusive,
            "task_quote": quote, "term": term,
            "explanation": "the sentence asks to retry a 500; the case "
                           "asserts it is not retried"}


def _names(rows) -> list[str]:
    return sorted(str(r["id"]).rsplit(".", 1)[-1] for r in rows or [])


def _notes(leerie, w) -> list[str]:
    notes = asyncio.run(leerie._redrive_base_form_notes(w.st, w.staging))
    return sorted(c.rsplit(".", 1)[-1] for n in notes for c in n["cases"])


# --- the positive: a wave's change the task asks for -------------------------

def test_a_wave_broken_case_the_task_contradicts_is_never_offered_a_restore(
        leerie, tmp_path, monkeypatch):
    """The wave retried a 500, as the task asks, and rewrote the case that
    pinned "does not retry a 500". The base form of that case fails on the
    run's tree; it is judged once, at the point phase 5 first finds it
    broken, and no re-drive note offers a round that would restore it."""
    w = World(leerie, tmp_path)
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500})
    judge = Judge(leerie, _answer())
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = w.check()
    assert _names(rec["task_required"]) == ["test_does_not_retry_a_500"]
    assert rec["changed"] == []
    (row,) = rec["task_required"]
    assert row["task_quote"] == SENTENCE and row["term"] == "retry"
    # The failing line is the runner's, of the base form: the assertion.
    assert row["line"] == 4
    assert len(judge.calls) == 1
    prompt = judge.calls[0]["user_prompt"]
    assert "Failing line (line 4): assert should_retry(500) is False" in prompt
    assert TASK in prompt
    # The pinned file the judge reads is the base's, never the run's rewrite.
    assert "def test_does_not_retry_a_500" in prompt
    assert "def test_retries_a_500" not in prompt
    assert judge.calls[0]["allowed_tools"] == leerie.PAYLOAD_ONLY_TOOLS
    # No round restores it, and it is no reason of the outcome.
    assert _notes(leerie, w) == []
    assert not _base_form_reasons(leerie, w)


CAMEL_CLIENT = "def shouldRetry(status):\n    return False\n"
CAMEL_TESTS = ("from client import shouldRetry\n\n"
               "def test_a_500_is_final():\n"
               "    assert shouldRetry(500) is False\n")
CAMEL_RETRY = CAMEL_CLIENT.replace("return False", "return status >= 500")
CAMEL_REWRITTEN = CAMEL_TESTS.replace(
    "def test_a_500_is_final():\n    assert shouldRetry(500) is False",
    "def test_a_500_is_retried():\n    assert shouldRetry(500) is True")


def test_a_term_ties_through_a_camel_case_identifier_of_the_failing_line(
        leerie, tmp_path, monkeypatch):
    """The case's name says nothing of retrying; its failing line names the
    behaviour in an identifier whose words are joined by a capital, as many
    languages write them. `retry` is a word of `shouldRetry` exactly as of
    `should_retry`, so the same judged contradiction excuses the case."""
    w = World(leerie, tmp_path, client=CAMEL_CLIENT,
              client_tests=CAMEL_TESTS)
    w.commit({"client.py": CAMEL_RETRY,
              "tests/test_client.py": CAMEL_REWRITTEN})
    judge = Judge(leerie, _answer())
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = w.check()
    assert _names(rec["task_required"]) == ["test_a_500_is_final"]
    assert rec["changed"] == []
    (row,) = rec["task_required"]
    assert (row["term"], row["line"]) == ("retry", 4)
    (v,) = w.st.data["task_contradiction_verdicts"]
    assert (v["status"], v["failures"]) == ("exclusive", [])
    assert v["line_text"] == "assert shouldRetry(500) is False"
    assert len(judge.calls) == 1
    assert _notes(leerie, w) == []
    assert not _base_form_reasons(leerie, w)


@pytest.mark.parametrize("term,fails", [
    ("retry", []),
    ("should", []),
    # Inside a word of the identifier, not a word of it.
    ("etry", ["the term 'etry' is not in the task quote",
              "the term 'etry' is neither in the failing line nor in "
              "the case's name"]),
])
def test_the_check_reads_a_camel_case_line_by_its_words(leerie, term, fails):
    quote = "Should retry every request that fails with a 5xx status."
    got = leerie._task_contradiction_check(
        {"task_quote": quote, "term": term}, task=quote,
        line="expect(shouldRetry(500)).toBe(false);",
        case="a 500 is final", rel="test/send.test.ts")
    assert got == fails


def test_a_file_named_after_the_behaviour_takes_no_tie_away(leerie):
    """#1113: a repository names a test file after the behaviour it pins, so
    the word naming that behaviour in the failing line or the case's own
    name is in the file's path too. That is no failure: the tie is what the
    case states."""
    quote = "Retry every request that fails with a 5xx status."
    for line, case, rel in (
            ("expect(shouldRetry(500)).toBe(false);", "a 500 is final",
             "test/httpRetryPolicy.test.ts"),
            # The issue's shape: the failing line names no retry, the
            # case's name does, and so does the file's.
            ("  expect(output).toMatch(/gave up/);", "does not retry a 502",
             "test/retry-policy.test.ts"),
            ("    assert decide(500) is False",
             "tests.test_retry.test_does_not_retry_a_500",
             "tests/test_retry.py")):
        assert leerie._task_contradiction_check(
            {"task_quote": quote, "term": "retry"}, task=quote, line=line,
            case=case, rel=rel) == [], (case, rel)


@pytest.mark.parametrize("case,rel,own", [
    ("tests.test_client.test_does_not_retry_a_500", "tests/test_client.py",
     "test_does_not_retry_a_500"),
    # A class named after the file is the file's, however the words join.
    ("tests.test_client.TestClient.test_x", "tests/test_client.py",
     "test_x"),
    ("com.example.HttpClientTest.testRetries",
     "src/test/java/com/example/HttpClientTest.java", "testRetries"),
    ("ClientTest#test_retries_a_500", "test/client_test.rb",
     "test_retries_a_500"),
    ("tests::client::retries", "tests/client.rs", "retries"),
    # The last segment is always the case's.
    ("tests.test_retry.test_retry", "tests/test_retry.py", "test_retry"),
    # A class not named after the file is the case's.
    ("tests.test_client.TestRetries.test_x", "tests/test_client.py",
     "TestRetries.test_x"),
    # A title carries no path: nothing is dropped, whatever the file is named.
    ("does not retry a 502", "test/retry-policy.test.ts",
     "does not retry a 502"),
    ("parses foo.json", "test/foo.test.ts", "parses foo.json"),
])
def test_the_case_own_name_drops_only_the_path_its_id_repeats(
        leerie, case, rel, own):
    assert leerie._case_own_name(case, rel) == own


@pytest.mark.parametrize("case,rel", [
    ("tests.test_client.test_does_not_retry_a_500", "tests/test_client.py"),
    ("com.example.HttpClientTest.testRetries",
     "src/test/java/com/example/HttpClientTest.java"),
    ("ClientTest#test_retries_a_500", "test/client_test.rb"),
])
def test_a_word_the_case_id_has_only_from_its_path_ties_nothing(
        leerie, case, rel):
    """The vague-task control: "client" is in the id only through the path
    a JUnit-style id repeats, not in the failing line or the case's own
    name, so it ties no sentence to the case."""
    quote = "Make the HTTP client more robust."
    assert leerie._task_contradiction_check(
        {"task_quote": quote, "term": "client"}, task=quote,
        line="    assert send() == 1", case=case, rel=rel) == [
        "the term 'client' is neither in the failing line nor in the "
        "case's name"]


RETRY_TESTS = (
    "from client import should_retry as decide\n\n"
    "def test_does_not_retry_a_500():\n"
    "    assert decide(500) is False\n")
RETRY_REWRITTEN = RETRY_TESTS.replace(
    "def test_does_not_retry_a_500():\n    assert decide(500) is False",
    "def test_retries_a_500():\n    assert decide(500) is True")


def test_a_case_in_a_file_named_after_its_behaviour_is_excused(
        leerie, tmp_path, monkeypatch):
    """#1113: the pinned file is named after the behaviour it pins
    (`tests/test_retry.py`), its failing line names no retry, and the case's
    own name does. The judge's verified contradiction excuses the case: it
    is task-required, gets no base-form note and is no `unconverged`
    reason, where it used to stay a regression the re-drive restored
    against the required item."""
    w = World(leerie, tmp_path, client_tests=RETRY_TESTS,
              test_file="test_retry.py")
    w.commit({"client.py": RETRY_500, "tests/test_retry.py": RETRY_REWRITTEN})
    judge = Judge(leerie, _answer())
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = w.check()
    (v,) = w.st.data["task_contradiction_verdicts"]
    assert v["file"] == "tests/test_retry.py"
    assert v["line_text"] == "assert decide(500) is False"
    assert (v["status"], v["failures"]) == ("exclusive", [])
    assert _names(rec["task_required"]) == ["test_does_not_retry_a_500"]
    assert rec["changed"] == []
    assert _notes(leerie, w) == []
    assert not _base_form_reasons(leerie, w)


def test_the_same_case_on_the_tree_that_ships_is_not_judged_again(
        leerie, tmp_path, monkeypatch):
    """Phase 5 measures twice — the tree the re-drive starts from and the
    tree that ships. One judge call per broken case per run."""
    w = World(leerie, tmp_path)
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500})
    judge = Judge(leerie, _answer())
    monkeypatch.setattr(leerie, "claude_p", judge)
    w.check()
    # A later commit (a re-drive round) moves the tree; the case still fails.
    w.commit({"parse.py": PARSE + "\n# touched\n"}, "round")
    rec = w.check()
    assert _names(rec["task_required"]) == ["test_does_not_retry_a_500"]
    assert len(judge.calls) == 1
    assert len(w.st.data["task_contradiction_verdicts"]) == 1


def test_the_pr_names_the_case_and_the_task_sentence(leerie, tmp_path,
                                                     monkeypatch):
    w = World(leerie, tmp_path)
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500})
    monkeypatch.setattr(leerie, "claude_p", Judge(leerie, _answer()))
    w.check()
    w.st.data["tracked_test_report"] = {"files": [
        {"file": "tests/test_client.py", "assertions_removed": []}]}
    text = "\n".join(leerie._pr_tracked_test_lines(w.st.data))
    assert "existing test changed because the task asks for what it " \
        "contradicts" in text
    assert "test_does_not_retry_a_500" in text and SENTENCE in text
    assert "fails in its base form on this tree" not in text


# --- what stays a regression, restored as before -----------------------------

def _broken_500(leerie, tmp_path, monkeypatch, answer, task: str = TASK):
    w = World(leerie, tmp_path, task=task)
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500})
    judge = Judge(leerie, answer)
    monkeypatch.setattr(leerie, "claude_p", judge)
    return w, judge, w.check()


def _base_form_reasons(leerie, w) -> list[str]:
    """The outcome's reasons that are base-form cases failing."""
    assert leerie._decide_outcome(w.st, any_commits=True) == "unconverged"
    return [r for r in w.st.data.get("outcome_reasons") or []
            if "existing_behaviour_changed" in r]


def _still_a_regression(leerie, w, rec, name: str) -> None:
    assert name in _names(rec["changed"])
    assert name not in _names(rec.get("task_required"))
    assert name in _notes(leerie, w)
    (reason,) = _base_form_reasons(leerie, w)
    assert name in reason


@pytest.mark.parametrize("answer,why", [
    (_answer(exclusive=False), "both_can_hold"),
    ({**_answer(), "same_behaviour": False}, "same_behaviour false"),
    (_answer(quote="Retry every request that fails with a 5xx error."),
     "task quote not found"),
    (_answer(quote=TASK + " " + TASK), "longer than one sentence"),
    (_answer(term="re"), "term too short"),
    (_answer(term="status"), "term in neither the failing line nor the name"),
    (_answer(term="client"), "term not in the task quote"),
    (_answer(term="retr"), "term not a whole word"),
])
def test_an_answer_code_cannot_verify_leaves_a_regression(
        leerie, tmp_path, monkeypatch, answer, why):
    w, judge, rec = _broken_500(leerie, tmp_path, monkeypatch, answer)
    assert len(judge.calls) == 1, why
    _still_a_regression(leerie, w, rec, "test_does_not_retry_a_500")
    (v,) = w.st.data["task_contradiction_verdicts"]
    assert v["status"] != "exclusive", why


def test_a_failed_judge_is_a_regression_and_no_operator_stop(
        leerie, tmp_path, monkeypatch):
    w, judge, rec = _broken_500(leerie, tmp_path, monkeypatch,
                                leerie.WorkerError("boom"))
    _still_a_regression(leerie, w, rec, "test_does_not_retry_a_500")
    assert not w.st.data.get("intent_questions")
    # A call that failed is asked again next time.
    monkeypatch.setattr(leerie, "claude_p", Judge(leerie, _answer()))
    w.commit({"parse.py": PARSE + "\n# touched\n"}, "round")
    rec = w.check()
    assert _names(rec["task_required"]) == ["test_does_not_retry_a_500"]


def test_a_pinned_behaviour_the_task_never_mentions_is_not_excused(
        leerie, tmp_path, monkeypatch):
    """The run also stopped stripping whitespace and rewrote that test. An
    adversarial judge quotes a real task sentence and its word "retry": the
    word is in neither the failing assertion nor the case's name."""
    w = World(leerie, tmp_path)
    w.commit({"client.py": RETRY_500, "tests/test_client.py": REWRITTEN_500,
              "parse.py": "def clean(s):\n    return s\n",
              "tests/test_parse.py": NO_STRIP_TESTS})
    judge = Judge(leerie, _answer())
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = w.check()
    assert _names(rec["task_required"]) == ["test_does_not_retry_a_500"]
    _still_a_regression(leerie, w, rec, "test_strips_whitespace")
    v = next(v for v in w.st.data["task_contradiction_verdicts"]
             if "strips" in v["case"])
    assert v["line_text"] == "assert clean(' a ') == 'a'"
    assert any("neither in the failing line" in f for f in v["failures"])


def test_a_vague_task_ties_no_sentence_to_the_case(leerie, tmp_path,
                                                   monkeypatch):
    task = "Make the HTTP client more robust."
    for i, term in enumerate(("client", "robust")):
        d = tmp_path / str(i)
        d.mkdir()
        w, _, rec = _broken_500(leerie, d, monkeypatch,
                                _answer(quote=task, term=term), task=task)
        _still_a_regression(leerie, w, rec, "test_does_not_retry_a_500")


@pytest.mark.parametrize("line", [None, 2, 99])
def test_a_case_whose_failure_names_no_assertion_line_makes_no_call(
        leerie, tmp_path, monkeypatch, line):
    """No line in the failure, a blank line, a line past the file: there is no assertion to tie a sentence to, so no
    judge is asked and the case stays a regression."""
    w = World(leerie, tmp_path)
    judge = Judge(leerie, _answer())
    monkeypatch.setattr(leerie, "claude_p", judge)
    rec = {"base": w.base, "after": w.base, "changed": [{
        "id": "tests/test_client.py :: tests.test_client."
              "test_does_not_retry_a_500",
        "file": "tests/test_client.py", "message": "boom", "line": line}]}
    moved = asyncio.run(leerie._task_required_broken_cases(
        w.st, w.caps, {}, {}, rec, "t"))
    assert moved == 0 and len(rec["changed"]) == 1
    assert judge.calls == []
    assert not w.st.data.get("task_contradiction_verdicts")


# --- a round that breaks a pinned case ----------------------------------------

@pytest.mark.parametrize("exclusive", [True, False])
def test_a_round_breaking_a_case_is_judged_before_it_is_rolled_back(
        leerie, tmp_path, monkeypatch, exclusive):
    """An acceptance repair round (the ratchet's execution route) retries a
    500 and rewrites the case: judged task-required, the case is not the
    round's change and the round is not rolled back for it; any other
    verdict rolls it back as before."""
    w = World(leerie, tmp_path)
    head = w.commit({"client.py": RETRY_500,
                     "tests/test_client.py": REWRITTEN_500}, "round")
    judge = Judge(leerie, _answer(exclusive=exclusive))
    monkeypatch.setattr(leerie, "claude_p", judge)
    ex = asyncio.run(leerie._ratchet_exec(
        w.st, w.caps, w.staging, w.base, None, None, label="acceptance-r1",
        log_path=w.st.run_dir / "logs" / "a.log", base_form=True,
        models={}, efforts={}))
    rat = asyncio.run(leerie._delivery_ratchet(
        w.st, w.caps, {}, {}, w.staging, w.base, head, exec_result=ex,
        label="acceptance-r1"))
    reason = _rollback_words(leerie, rat) or ""
    assert len(judge.calls) == 1
    if exclusive:
        assert ex["base_form_changed"] == []
        assert _names(ex["base_form"]["task_required"]) == [
            "test_does_not_retry_a_500"]
        assert "existing test pinned" not in reason
    else:
        assert _names([{"id": c} for c in ex["base_form_changed"]]) == [
            "test_does_not_retry_a_500"]
        assert reason.startswith(
            "changed what an existing test pinned on the base")


# --- the check itself ----------------------------------------------------------

@pytest.mark.parametrize("term,text,hit", [
    ("retry", "assert should_retry(500) is False", True),
    ("retry", "Retry every request", True),
    ("retry", "Keep never retrying a 4xx", False),
    ("303", "degrades a 303 to GET", True),
    ("303", "degrades a 3030 to GET", False),
    ("attempts", "up to 3 attempts.", True),
    # An identifier's words, however the language joins them.
    ("retry", "expect(shouldRetry(500)).toBe(false)", True),
    ("retry", "Assert.False(ShouldRetry(500))", True),
    ("should", "Assert.False(ShouldRetry(500))", True),
    ("duration", "expect(job.durationSeconds).toBe(0)", True),
    ("seconds", "durationSeconds", True),
    ("http", "new HTTPRetryPolicy()", True),
    ("retry", "new HTTPRetryPolicy()", True),
    ("policy", "new HTTPRetryPolicy()", True),
    ("client", "http2Client", True),
    # Not a word of it: inside a word, or a capital that ends no run.
    ("retry", "shouldRetrying(500)", False),
    ("url", "parseURLs(text)", False),
    ("try", "shouldRetry(500)", False),
    ("ttpr", "new HTTPRetryPolicy()", False),
])
def test_a_term_is_a_whole_word(leerie, term, text, hit):
    assert leerie._bounded_occurs(term, text) is hit


def test_the_case_id_leerie_writes_names_the_case_for_every_runner(leerie):
    """The id after ` :: ` is the runner's own case name, whatever the
    language: a JUnit module path, a jest/vitest title."""
    ok = {"task_quote": "Retry a 502.", "term": "retry"}
    for case, line in (
            ("tests.test_client.test_does_not_retry_a_502",
             "    assert send() == 1"),
            ("send does not retry a 502",
             "  expect(fetchMock).toHaveBeenCalledTimes(1);")):
        assert leerie._task_contradiction_check(
            ok, task="Retry a 502.", line=line, case=case,
            rel="test/send.test.ts") == []


def test_the_failing_line_is_read_from_every_runners_location(leerie):
    """`_evidence_line` over fixed runner output: pytest's `file:N:` and a
    JS stack frame's absolute path, the base form at its own path."""
    py = ("def test_x():\n>       assert f(500) is False\nE  assert 500\n\n"
          "tests/test_c.py:6: AssertionError")
    js = ("AssertionError: expected 3 to be 1\n"
          "    at /w/test/send.test.ts:7:21")
    assert leerie._evidence_line(py, "tests/test_c.py") == 6
    assert leerie._evidence_line(js, "test/send.test.ts") == 7


def test_the_prompt_is_the_benched_one(leerie):
    """What ships is what was measured (DESIGN §8): the prompt benched on
    2026-11-29 (opus high, 10 scenarios x 6 samples)."""
    import hashlib
    from pathlib import Path
    text = (Path(leerie.__file__).resolve().parent.parent / "prompts"
            / "task_contradiction_judge.md").read_bytes()
    assert hashlib.sha256(text).hexdigest() == PROMPT_SHA256


PROMPT_SHA256 = (
    "23fb1ae77858e20d651885494777336923171b402f0fa1553d9b90b71ad65c50")


def test_the_schema_is_the_checked_one(leerie):
    s = leerie.SCHEMAS["task_contradiction_judge"]
    assert set(s["required"]) == {"same_behaviour", "mutually_exclusive",
                                  "task_quote", "term", "explanation"}
    assert json.dumps(s)  # serialisable for --json-schema
    assert leerie.MODEL_DEFAULT_PER_WORKER["task_contradiction_judge"] == \
        "opus"
    assert leerie.EFFORT_DEFAULT_PER_WORKER["task_contradiction_judge"] == \
        "high"
