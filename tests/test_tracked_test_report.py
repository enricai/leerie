"""Existing tests the run changed are listed in the PR (DESIGN §8 *Existing
tests the run changed are listed in the PR*): report-only.

Every test runs the real consumer on a real git repository: a base commit
holding tracked tests, a run branch in the run's own repository with real
commits on it, `phase_finalize` measuring base to final tree, and the PR
text rendered from what it stored. Assertions are on values and on order,
not on key presence.
"""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from tests.conftest import HAS_TREESITTER, run_git_cwd_first_stdout

JS_BASE = """\
describe("pay", () => {
  it("totals the cart", () => {
    expect(total(cart)).toBe(10);
    expect(tax(cart)).toBe(2);
  });
  it("rounds", () => {
    expect(round(1.5)).toBe(2);
  });
});
"""
PY_BASE = """\
def test_parse():
    assert parse("a") == 1
    assert parse("b") == 2
"""


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "src").mkdir()
    run_git_cwd_first_stdout(root, "init", "-q", "-b", "main")
    run_git_cwd_first_stdout(root, "config", "user.email", "t@t")
    run_git_cwd_first_stdout(root, "config", "user.name", "t")
    (root / "tests" / "pay.test.ts").write_text(JS_BASE)
    (root / "tests" / "test_parse.py").write_text(PY_BASE)
    (root / "src" / "pay.ts").write_text("export const total = 1;\n")
    run_git_cwd_first_stdout(root, "add", "-A")
    run_git_cwd_first_stdout(root, "commit", "-qm", "init")
    return root


@pytest.fixture
def st(leerie, repo, tmp_path):
    root = tmp_path / ".leerie"
    (root / "runs" / "r1").mkdir(parents=True)
    s = leerie.State(root, "r1", repo_root=repo)
    yield s
    s.release_lock()


@pytest.fixture(autouse=True)
def _real_git_stub_scripts(leerie, monkeypatch, repo):
    async def _script(name, *args, **_kw):
        return subprocess.CompletedProcess(["bash", name], 0, "", "")

    async def _compose(*a, **k):
        return None

    async def _capture(*a, **k):
        return None

    monkeypatch.chdir(repo)
    monkeypatch.setattr(leerie, "_run_script", _script)
    monkeypatch.setattr(leerie, "_compose_pr_via_llm", _compose)
    monkeypatch.setattr(leerie, "capture_repo_deps", _capture)


class Run:
    """A run branch in the run's own repository, committed to in a worktree."""

    def __init__(self, leerie, st):
        st.repo_set("working_branch", "main")
        self.repo = leerie._ensure_run_repo(st)
        self.wt = leerie._staging_path(st.run_dir)
        run_git_cwd_first_stdout(self.repo, "worktree", "add", "-q", "-b", "leerie/runs/r1",
             str(self.wt), "main")
        run_git_cwd_first_stdout(self.wt, "config", "user.email", "t@t")
        run_git_cwd_first_stdout(self.wt, "config", "user.name", "t")
        st.repo_set("base_sha", run_git_cwd_first_stdout(self.repo, "rev-parse", "main"))
        st.data.update({"waves": [["feat-001"]], "completed_waves": 1,
                        "worker_count": 1,
                        "subtask_status": {"feat-001": "complete"}})
        self.st = st

    def commit(self, **files):
        for rel, text in files.items():
            p = self.wt / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        run_git_cwd_first_stdout(self.wt, "add", "-A")
        run_git_cwd_first_stdout(self.wt, "commit", "-qm", "work")

    def remove(self, rel):
        run_git_cwd_first_stdout(self.wt, "rm", "-q", rel)
        run_git_cwd_first_stdout(self.wt, "commit", "-qm", "rm")

    def finalize(self, leerie):
        asyncio.run(leerie.phase_finalize(
            self.st.leerie_root, self.st, no_push=True, no_verify=False,
            caps=dict(leerie.DEFAULT_CAPS), models={}, efforts={}))
        return leerie._format_pr_end_state_section(self.st.data)


HEADING = "## Existing tests changed by this run"


def test_changed_expected_value_lists_old_then_new(leerie, st):
    run = Run(leerie, st)
    run.commit(**{"tests/pay.test.ts": JS_BASE.replace(
        "toBe(10)", "toBe(12)")})
    sec = run.finalize(leerie)
    assert HEADING in sec
    old, new = "expect(total(cart)).toBe(10)", "expect(total(cart)).toBe(12)"
    assert sec.index("`tests/pay.test.ts`") < sec.index(old) < sec.index(new)
    assert f"- removed assertion: `{old}`" in sec
    assert f"- added assertion: `{new}`" in sec
    assert "Nothing verified" in sec
    # The untouched assertions are not listed.
    assert "tax(cart)" not in sec
    # The run.json sidecar the launcher's fallback appends carries it.
    sidecar = json.loads((st.run_dir / "run.json").read_text())
    assert new in sidecar["pr_end_state"]


def test_python_assertion_and_dropped_case(leerie, st):
    run = Run(leerie, st)
    run.commit(**{
        "tests/test_parse.py": 'def test_parse():\n    assert parse("a") == 1\n',
        "tests/pay.test.ts": JS_BASE.replace(
            '  it("rounds", () => {\n    expect(round(1.5)).toBe(2);\n  });\n',
            "")})
    sec = run.finalize(leerie)
    assert '- removed assertion: `assert parse("b")==2`' in sec
    assert "- removed case:" in sec and "rounds" in sec
    assert "- removed assertion: `expect(round(1.5)).toBe(2)`" in sec


def test_flagging_changes_no_outcome(leerie, st, tmp_path, repo):
    run = Run(leerie, st)
    run.commit(**{"src/pay.ts": "export const total = 5;\n"})
    quiet = run.finalize(leerie)
    assert quiet == ""
    assert st.data["outcome"] == "done"
    clean = (st.data["outcome"], list(st.data.get("outcome_reasons") or []))

    run.commit(**{"tests/pay.test.ts": JS_BASE.replace("toBe(10)",
                                                       "toBe(12)")})
    st.data.pop("finished_at", None)
    sec = run.finalize(leerie)
    assert HEADING in sec
    assert (st.data["outcome"],
            list(st.data.get("outcome_reasons") or [])) == clean
    assert st.data["subtask_status"] == {"feat-001": "complete"}


def test_a_change_reverted_within_the_run_is_not_listed(leerie, st):
    run = Run(leerie, st)
    run.commit(**{"tests/pay.test.ts": JS_BASE.replace("toBe(10)",
                                                       "toBe(99)")})
    run.commit(**{"tests/pay.test.ts": JS_BASE})
    assert run.finalize(leerie) == ""
    assert st.data["tracked_test_report"] == {"files": [],
                                             "files_omitted": 0}


def test_a_deleted_test_file_is_listed(leerie, st):
    run = Run(leerie, st)
    run.remove("tests/test_parse.py")
    sec = run.finalize(leerie)
    assert HEADING in sec
    assert sec.index("`tests/test_parse.py`") < sec.index("- file deleted")


@pytest.mark.parametrize("path,text,marker", [
    ("tests/pay.test.ts", JS_BASE.replace('it("rounds"', 'it.skip("rounds"'),
     "- skip markers added: 1"),
    ("tests/test_parse.py",
     "import pytest\n\n@pytest.mark.skip\n" + PY_BASE,
     "- skip markers added: 1"),
])
def test_a_skip_marker_is_listed(leerie, st, path, text, marker):
    run = Run(leerie, st)
    run.commit(**{path: text})
    sec = run.finalize(leerie)
    assert HEADING in sec
    assert marker in sec


def test_only_additions_and_new_files_list_nothing(leerie, st):
    run = Run(leerie, st)
    run.commit(**{
        "tests/pay.test.ts": JS_BASE.replace(
            "});\n});", "});\n  it(\"new\", () => { expect(1).toBe(1); });\n});"),
        "tests/new.test.ts": "it('x', () => { expect(1).toBe(2); });\n",
        "src/pay.ts": "export const total = 2;\n"})
    assert run.finalize(leerie) == ""
    assert HEADING not in json.dumps(st.data.get("tracked_test_report"))


def test_no_test_change_renders_no_section(leerie, st):
    run = Run(leerie, st)
    run.commit(**{"src/pay.ts": "export const total = 3;\n"})
    assert HEADING not in run.finalize(leerie)


def test_a_draft_pr_carries_the_section(leerie, st):
    report = {"files": [{"file": "tests/pay.test.ts",
                         "removed": ["expect(a).toBe(1)"],
                         "added": ["expect(a).toBe(2)"]}], "files_omitted": 0}
    state = {"outcome": "unconverged", "outcome_reasons": ["1 unconverged"],
             "tracked_test_report": report}
    sec = leerie._format_pr_end_state_section(state)
    assert sec.index("## Unconverged") < sec.index(HEADING)
    assert "expect(a).toBe(1)" in sec and "expect(a).toBe(2)" in sec
    assert HEADING in leerie.compose_pr_body(state, "r1")


def test_the_listing_is_bounded_and_counts_the_rest(leerie):
    n = leerie._PR_TRACKED_TEST_SHOWN
    report = {"files": [{"file": "tests/a.test.ts",
                         "removed": [f"expect(x{i}).toBe(1)"
                                     for i in range(n + 10)]}],
              "files_omitted": 3}
    sec = leerie._format_pr_end_state_section({"tracked_test_report": report})
    assert sec.count("- removed assertion:") == n
    assert "expect(x0)" in sec and f"expect(x{n})" not in sec
    assert "(13 more changed assertions, cases or files" in sec


def test_the_stored_report_is_bounded(leerie, repo):
    k = leerie._TRACKED_TEST_ITEMS_MAX
    body = "".join(f"expect(v{i}).toBe({i});\n" for i in range(k + 5))
    (repo / "tests" / "big.test.ts").write_text(body)
    run_git_cwd_first_stdout(repo, "add", "-A")
    run_git_cwd_first_stdout(repo, "commit", "-qm", "big")
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "tests" / "big.test.ts").write_text("")
    run_git_cwd_first_stdout(repo, "commit", "-qam", "gut")
    rec = leerie._tracked_test_report(
        repo, base, run_git_cwd_first_stdout(repo, "rev-parse", "HEAD"))["files"][0]
    assert len(rec["removed"]) == k
    assert rec["removed"][0] == "expect(v0).toBe(0)"
    assert rec["omitted"] == 5


def test_a_failing_measurement_does_not_stop_finalize(leerie, st,
                                                      monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("git gone")

    monkeypatch.setattr(leerie, "_tracked_test_report", boom)
    run = Run(leerie, st)
    run.commit(**{"src/pay.ts": "export const total = 4;\n"})
    run.finalize(leerie)
    assert st.data["current_phase"] == "phase 6: finalize"
    assert "tracked_test_report" not in st.data


def test_worker_copy_of_the_heading_is_stripped(leerie):
    body = f"## Summary\n\nwork\n\n{HEADING}\n\n- invented\n\n## Other\n\nx"
    out, stripped = leerie._strip_worker_risk_sections(body)
    assert stripped and "invented" not in out and "## Other" in out


def test_escalation_gate_b_is_unchanged_in_what_it_counts(leerie, repo):
    """Gate (b) stays a count check: a changed expected value, same number
    of call sites, is invisible to it; the report is a separate path."""
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "tests" / "pay.test.ts").write_text(
        JS_BASE.replace("toBe(10)", "toBe(12)"))
    run_git_cwd_first_stdout(repo, "commit", "-qam", "edit")
    head = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    assert leerie._redrive_weakened_tests(repo, base, head) == []
    rep = leerie._tracked_test_report(repo, base, head)
    assert rep["files"][0]["removed"] == ["expect(total(cart)).toBe(10)"]


SETUP_BASE = """\
function drive() {
  const io = {
    settle: async (): Promise<void> => {
      const pre = await snapshot();
      await settleAfterClick(
        page,
        { n: 0 },
        0,
        true,
        read,
        pre.visibleTextSignature,
        idleQuiescence
      );
    },
    snapshot,
  };
  return io;
}
describe("report contract", () => {
  it("is credited", async () => {
    const r = await readAdvance(drive());
    expect(r.pageAdvanced).toBe(true);
  });
});
"""
SETUP_HEAD = """\
function drive() {
  const io = {
    settle: async (...args: unknown[]): Promise<void> => {
      const baseline = args[5] as string;
      await settleAfterClick(page, { n: 0 }, 0, true, read, baseline, idleQuiescence);
    },
    snapshot,
  };
  return io;
}
describe("report contract", () => {
  it("is credited", async () => {
    const r = await readAdvance(drive());
    expect(r.pageAdvanced).toBe(true);
    expect(r.post.networkCount).toBe(0);
  });
});
"""


def _setup_repo(repo):
    (repo / "tests" / "settle.test.ts").write_text(SETUP_BASE)
    run_git_cwd_first_stdout(repo, "add", "-A")
    run_git_cwd_first_stdout(repo, "commit", "-qm", "settle test")


def test_a_rewritten_setup_with_no_assertion_change_is_listed(leerie, st,
                                                              repo):
    _setup_repo(repo)
    run = Run(leerie, st)
    run.commit(**{"tests/settle.test.ts": SETUP_HEAD})
    sec = run.finalize(leerie)
    assert "**`tests/settle.test.ts`**" in sec
    # 11 base lines are gone (the `settle:` header, `const pre` and the
    # nine lines of the call); 4 are new (the header, `const baseline`, the
    # one-line call and the added assertion). No assertion string went.
    assert "- setup or other lines changed: 11 removed, 4 added" in sec, sec
    assert "- removed assertion" not in sec
    assert "- added assertion: `expect(r.post.networkCount).toBe(0)`" in sec
    assert sec.index("setup or other") > sec.index("**`tests/settle")


def test_blank_comment_reindent_and_moved_lines_count_nothing(leerie, repo):
    _setup_repo(repo)
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    text = SETUP_BASE.replace("    snapshot,\n", "\n    // note\n    snapshot,\n")
    text = text.replace("  return io;", "      return   io;")
    (repo / "tests" / "settle.test.ts").write_text(text)
    run_git_cwd_first_stdout(repo, "commit", "-qam", "noise")
    rep = leerie._tracked_test_report(repo, base, run_git_cwd_first_stdout(repo, "rev-parse",
                                                       "HEAD"))
    assert rep["files"] == []
    # Deleting a blank line and a comment from a file that has them.
    (repo / "tests" / "settle.test.ts").write_text(text)
    base2 = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "tests" / "settle.test.ts").write_text(SETUP_BASE)
    run_git_cwd_first_stdout(repo, "commit", "-qam", "denoise")
    assert leerie._tracked_test_report(
        repo, base2, run_git_cwd_first_stdout(repo, "rev-parse", "HEAD"))["files"] == []


def test_a_removed_assertion_alone_does_not_add_a_line_count(leerie, repo):
    _setup_repo(repo)
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "tests" / "settle.test.ts").write_text(SETUP_BASE.replace(
        "    expect(r.pageAdvanced).toBe(true);\n", ""))
    run_git_cwd_first_stdout(repo, "commit", "-qam", "drop")
    rec = leerie._tracked_test_report(
        repo, base, run_git_cwd_first_stdout(repo, "rev-parse", "HEAD"))["files"][0]
    assert rec["removed"] == ["expect(r.pageAdvanced).toBe(true)"]
    assert "lines_removed" not in rec


# --- Any language (#1216): one reader of a test file's facts ----------------
# A test file in any language is read by `_test_file_facts` from one
# tree-sitter parse: a test file the old JS/Python path regex never matched
# (a Go file beside its package), or whose assertions no JS/Python regex
# read, lists the assertion it lost, the case it dropped and the skip
# marker it gained.


needs_parser = pytest.mark.skipif(not HAS_TREESITTER,
                                  reason="no working tree-sitter parser")

ANY_LANGUAGE = [
    ("pay/pay_test.go",
     'package pay\n\nimport (\n\t"testing"\n\n'
     '\t"github.com/stretchr/testify/assert"\n)\n\n'
     'func TestTotal(t *testing.T) {\n'
     '\tassert.Equal(t, 10, Total(cart))\n'
     '\tassert.Equal(t, 2, Tax(cart))\n}\n\n'
     'func TestRound(t *testing.T) {\n\tassert.Equal(t, 2, Round(1.5))\n}\n',
     lambda b: b.replace("\tassert.Equal(t, 2, Tax(cart))\n", "")
     .replace("func TestRound(t *testing.T) {\n\tassert.Equal(t, 2, "
              "Round(1.5))\n}\n", "")
     .replace("func TestTotal(t *testing.T) {\n",
              "func TestTotal(t *testing.T) {\n\tt.Skip()\n"),
     ["assert.Equal(t,2,Tax(cart))", "assert.Equal(t,2,Round(1.5))"],
     ["TestRound"]),
    ("tests/pay.rs",
     '#[test]\nfn totals() {\n    assert_eq!(total(&cart), 10);\n'
     '    assert_eq!(tax(&cart), 2);\n}\n\n'
     '#[test]\nfn rounds() {\n    assert_eq!(round(1.5), 2);\n}\n',
     lambda b: b.replace("    assert_eq!(tax(&cart), 2);\n", "")
     .replace("#[test]\nfn rounds() {\n    assert_eq!(round(1.5), 2);\n}\n",
              "")
     .replace("#[test]\nfn totals", "#[test]\n#[ignore]\nfn totals"),
     ["assert_eq!(tax(&cart),2)", "assert_eq!(round(1.5),2)"],
     ["rounds"]),
    ("spec/pay_spec.rb",
     'describe "pay" do\n  it "totals the cart" do\n'
     '    expect(total(cart)).to eq(10)\n    expect(tax(cart)).to eq(2)\n'
     '  end\n\n  it "rounds" do\n    expect(round(1.5)).to eq(2)\n  end\n'
     'end\n',
     lambda b: b.replace("    expect(tax(cart)).to eq(2)\n", "")
     .replace('\n  it "rounds" do\n    expect(round(1.5)).to eq(2)\n  end\n',
              "")
     .replace('  it "totals the cart" do\n',
              '  it "totals the cart" do\n    pending\n'),
     ["expect(tax(cart)).to eq(2)", "expect(round(1.5)).to eq(2)"],
     ["rounds"]),
    ("src/test/java/PayTest.java",
     'class PayTest {\n  @Test\n  void totals() {\n'
     '    assertEquals(10, total(cart));\n    assertEquals(2, tax(cart));\n'
     '  }\n\n  @Test\n  void rounds() {\n    assertEquals(2, round(1.5));\n'
     '  }\n}\n',
     lambda b: b.replace("    assertEquals(2, tax(cart));\n", "")
     .replace("\n  @Test\n  void rounds() {\n    assertEquals(2, round(1.5));"
              "\n  }\n", "")
     .replace("  @Test\n  void totals", "  @Test\n  @Disabled\n  void totals"),
     ["assertEquals(2,tax(cart))", "assertEquals(2,round(1.5))"],
     ["rounds"]),
    ("test/pay_test.exs",
     'defmodule PayTest do\n  use ExUnit.Case\n\n  test "totals" do\n'
     '    assert total(cart) == 10\n    assert tax(cart) == 2\n  end\n\n'
     '  test "rounds" do\n    assert round(1.5) == 2\n  end\nend\n',
     lambda b: b.replace("    assert tax(cart) == 2\n", "")
     .replace('\n  test "rounds" do\n    assert round(1.5) == 2\n  end\n', "")
     .replace('  test "totals" do', '  @tag :skip\n  test "totals" do'),
     ["assert tax(cart)==2", "assert round(1.5)==2"],
     ["rounds"]),
]


@needs_parser
@pytest.mark.parametrize("path,base_text,weaken,removed,cases_removed",
                         ANY_LANGUAGE, ids=[x[0] for x in ANY_LANGUAGE])
def test_a_weakened_test_in_any_language_is_listed(
        leerie, repo, path, base_text, weaken, removed, cases_removed):
    p = repo / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(base_text)
    run_git_cwd_first_stdout(repo, "add", "-A")
    run_git_cwd_first_stdout(repo, "commit", "-qm", "base")
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    head_text = weaken(base_text)
    assert head_text != base_text
    p.write_text(head_text)
    run_git_cwd_first_stdout(repo, "commit", "-qam", "weaken")
    head = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    rep = leerie._tracked_test_report(repo, base, head)
    assert [r["file"] for r in rep["files"]] == [path]
    rec = rep["files"][0]
    assert rec["removed"] == removed
    assert rec["cases_removed"] == cases_removed
    assert rec["skips_added"] == 1
    assert rec["added"] == [] and rec["cases_added"] == []
    # Gate (b) reads the same facts: fewer assertions, fewer cases, a skip.
    (why,) = [w["why"] for w in leerie._redrive_weakened_tests(
        repo, base, head) if w["file"] == path]
    # rspec's `describe "pay" do` is a titled call given a body too.
    n = 3 if path.endswith(".rb") else 2
    assert why == ["fewer_expect 3->1", f"fewer_cases {n}->{n - 1}",
                   "added_skip_only 0->1"]


@needs_parser
def test_a_name_that_only_reads_like_a_marker_is_no_skip(leerie, repo):
    """An object key, a bound name and a member read are not markers; the
    called `it.skip` is, and the case it marks is still a case."""
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "tests" / "pay.test.ts").write_text(JS_BASE.replace(
        "    expect(tax(cart)).toBe(2);\n",
        "    expect(tax(cart)).toBe(2);\n"
        "    const rows = find({ skip: 10, only: true });\n"
        "    const skip = 3;\n"
        "    expect(button.disabled).toBe(true);\n"))
    run_git_cwd_first_stdout(repo, "commit", "-qam", "noise")
    mid = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    rec = leerie._tracked_test_report(repo, base, mid)["files"]
    assert rec == []
    (repo / "tests" / "pay.test.ts").write_text(
        (repo / "tests" / "pay.test.ts").read_text().replace(
            'it("rounds"', 'it.skip("rounds"'))
    run_git_cwd_first_stdout(repo, "commit", "-qam", "skip")
    head = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (rec,) = leerie._tracked_test_report(repo, mid, head)["files"]
    assert rec["skips_added"] == 1
    assert rec["cases_removed"] == [] and rec["removed"] == []
    assert leerie._redrive_weakened_tests(repo, mid, head) == [
        {"file": "tests/pay.test.ts", "why": ["added_skip_only 0->1"]}]


@needs_parser
def test_a_reformatted_assertion_reads_the_same(leerie, repo):
    """Tokens, not layout: a reflowed call with a trailing comma and a
    comment inside it is the same assertion."""
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    (repo / "tests" / "test_parse.py").write_text(PY_BASE.replace(
        'assert parse("b") == 2',
        'assert parse(\n        "b",  # the second\n    ) == 2'))
    run_git_cwd_first_stdout(repo, "commit", "-qam", "reflow")
    head = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    assert leerie._test_file_facts("tests/test_parse.py", PY_BASE)[
        "asserts"] == leerie._test_file_facts(
            "tests/test_parse.py",
            (repo / "tests" / "test_parse.py").read_text())["asserts"]
    files = leerie._tracked_test_report(repo, base, head)["files"]
    assert all(not f.get("removed") for f in files)


def test_a_helper_under_a_tests_directory_is_a_test_file(leerie, repo):
    """`__tests__` is a test directory like `tests`: deleting a helper there
    is a deleted test file to gate (b) and to the report."""
    helper = repo / "src" / "__tests__" / "fixtures.ts"
    helper.parent.mkdir(parents=True)
    helper.write_text("export const cart = [1, 2];\n")
    run_git_cwd_first_stdout(repo, "add", "-A")
    run_git_cwd_first_stdout(repo, "commit", "-qm", "helper")
    base = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    run_git_cwd_first_stdout(repo, "rm", "-q", "src/__tests__/fixtures.ts")
    run_git_cwd_first_stdout(repo, "commit", "-qm", "drop")
    head = run_git_cwd_first_stdout(repo, "rev-parse", "HEAD")
    assert leerie._redrive_weakened_tests(repo, base, head) == [
        {"file": "src/__tests__/fixtures.ts", "why": ["deleted"]}]
    assert leerie._tracked_test_report(repo, base, head)["files"] == [
        {"file": "src/__tests__/fixtures.ts", "deleted": True}]
