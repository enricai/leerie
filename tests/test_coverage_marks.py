"""The `covers` marker, its AST collector and the entry derivation."""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tests import coverage_marks


def _collect(tmp_path: Path, source: str) -> dict[str, list[str]]:
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_synthetic.py").write_text(textwrap.dedent(source))
    return coverage_marks.collect(tests_dir)


_ID = "tests/test_synthetic.py"


def test_covers_marker_is_registered(pytestconfig):
    names = {line.split(":")[0].split("(")[0]
             for line in pytestconfig.getini("markers")}
    assert "covers" in names


def test_collects_function_marks(tmp_path):
    found = _collect(tmp_path, """
        import pytest

        @pytest.mark.covers("cap:a", "schema:b")
        def test_one():
            pass

        @pytest.mark.covers("cap:a")
        async def test_two():
            pass

        def test_unmarked():
            pass
    """)
    assert found == {"cap:a": [f"{_ID}::test_one", f"{_ID}::test_two"],
                     "schema:b": [f"{_ID}::test_one"]}


def test_collects_class_and_module_marks(tmp_path):
    found = _collect(tmp_path, """
        import pytest

        pytestmark = [pytest.mark.covers("check:module")]

        @pytest.mark.covers("cap:outer")
        class TestOuter:
            def test_a(self):
                pass

            class TestInner:
                pytestmark = pytest.mark.covers("cap:inner")

                def test_b(self):
                    pass

            def helper(self):
                pass

        def test_free():
            pass
    """)
    a = f"{_ID}::TestOuter::test_a"
    b = f"{_ID}::TestOuter::TestInner::test_b"
    assert found == {"cap:inner": [b], "cap:outer": [b, a],
                     "check:module": [b, a, f"{_ID}::test_free"]}


def test_collects_parametrized_marks(tmp_path):
    found = _collect(tmp_path, """
        import pytest

        @pytest.mark.covers("cap:whole")
        @pytest.mark.parametrize("v", [
            pytest.param(1, marks=pytest.mark.covers("schema:one")),
            pytest.param(2, marks=[pytest.mark.covers("schema:two")]),
            3,
        ])
        def test_p(v):
            pass
    """)
    assert found == {entry: [f"{_ID}::test_p"]
                     for entry in ("cap:whole", "schema:one", "schema:two")}


@pytest.mark.parametrize("source", [
    'import pytest\nshared = pytest.mark.covers("cap:a")\n',
    'import pytest\n@pytest.mark.covers("cap:a")\ndef helper():\n    pass\n',
    'import pytest\n@pytest.mark.covers\ndef test_a():\n    pass\n',
    'import pytest\n@pytest.mark.covers()\ndef test_a():\n    pass\n',
    'import pytest\nK = "cap:a"\n@pytest.mark.covers(K)\n'
    'def test_a():\n    pass\n',
    # no test of its own to attribute to: inherited methods, or none
    'import pytest\n@pytest.mark.covers("cap:a")\n'
    'class TestSub(Base):\n    pass\n',
    'import pytest\nclass TestSub(Base):\n'
    '    pytestmark = pytest.mark.covers("cap:a")\n',
    'import pytest\npytestmark = pytest.mark.covers("cap:a")\n',
])
def test_a_mark_it_cannot_read_raises(tmp_path, source):
    with pytest.raises(ValueError, match="covers"):
        _collect(tmp_path, source)


@pytest.mark.parametrize("source, live", [
    ("@pytest.mark.skip", False),
    ("@pytest.mark.skip(reason='later')", False),
    ("@pytest.mark.skipif(True, reason='x')", False),
    ("@pytest.mark.skipif(sys.platform == 'x', reason='x')", True),
    ("@pytest.mark.xfail", False),
    ("@pytest.mark.xfail(strict=True)", False),
    ("@pytest.mark.xfail(reason='')", False),
    ("@pytest.mark.xfail(reason='x', run=False)", False),
    ("@pytest.mark.xfail(strict=True, reason='a real defect')", True),
])
def test_live_only_drops_disabled_tests(tmp_path, source, live):
    (tmp_path / "test_synthetic.py").write_text(
        f"import pytest, sys\n{source}\n"
        "@pytest.mark.covers('cap:a')\ndef test_a():\n    pass\n")
    assert set(coverage_marks.collect(tmp_path)) == {"cap:a"}
    assert set(coverage_marks.collect(tmp_path, live_only=True)) == (
        {"cap:a"} if live else set())


def test_live_only_follows_module_class_param_and_body_skips(tmp_path):
    (tmp_path / "test_module.py").write_text(textwrap.dedent("""
        import pytest
        pytestmark = pytest.mark.skip
        @pytest.mark.covers("cap:module")
        def test_a():
            pass
    """))
    (tmp_path / "test_rest.py").write_text(textwrap.dedent("""
        import pytest
        @pytest.mark.skip
        class TestOff:
            @pytest.mark.covers("cap:class")
            def test_a(self):
                pass

        @pytest.mark.covers("cap:body")
        def test_b():
            pytest.skip("x")

        @pytest.mark.parametrize("v", [
            pytest.param(1, marks=[pytest.mark.skip,
                                   pytest.mark.covers("cap:off-case")]),
            pytest.param(2, marks=pytest.mark.covers("cap:on-case")),
        ])
        def test_c(v):
            pass
    """))
    assert set(coverage_marks.collect(tmp_path, live_only=True)) == {
        "cap:on-case"}


@pytest.mark.parametrize("source", [
    "pytest.skip('x', allow_module_level=True)\n@pytest.mark.covers('cap:a')",
    "off = pytest.mark.skip(reason='x')\n@off\n@pytest.mark.covers('cap:a')",
    "off = pytest.mark.skip\npytestmark = [off]\n@pytest.mark.covers('cap:a')",
])
def test_live_only_drops_indirectly_skipped_tests(tmp_path, source):
    (tmp_path / "test_synthetic.py").write_text(
        f"import pytest\n{source}\ndef test_a():\n    pass\n")
    assert set(coverage_marks.collect(tmp_path)) == {"cap:a"}
    assert coverage_marks.collect(tmp_path, live_only=True) == {}


def test_doc_rows_reads_only_the_map_section():
    text = ("x\n## Entry-to-test map\n\n| `cap:a` | `t::b`<br>`t::a` |\n"
            "## Later\n| `cap:z` | `t::z` |\n")
    assert coverage_marks.doc_rows(text) == {"cap:a": ["t::a", "t::b"]}


@pytest.mark.parametrize("text, message", [
    ("## Other\n", "no '## Entry-to-test map'"),
    ("\n## Entry-to-test map\n| `cap:a` | `t` |\n| `cap:a` | `t` |\n",
     "two rows"),
])
def test_unusable_map_raises(text, message):
    with pytest.raises(ValueError, match=message):
        coverage_marks.doc_rows(text)


def test_the_real_tests_dir_is_readable():
    coverage_marks.collect()


_DESIGN = """\
## 11. Before

- not a key

## 12. Deterministic enforcement

Prose.

- The scheduler does not trust a planner's ordering; it computes
  the wave order itself.
- Every `worker` result is **schema-validated** before use.

```
- fenced, not a key
### nor this
```

### Judgment-worker isolation

**L1 — the flag never reaches a worker.** Text.
**L1 is not a lead-in** because it has no dash.

#### A tool surface is its grant

### Opus-judgment, sonnet-workhorse (historical) — now sonnet for both

## 13. Caps

- not a key either
"""

_KEYS = [
    "the-scheduler-does-not-trust-a-planner-s-ordering-it-computes",
    "every-worker-result-is-schema-validated-before-use",
    "judgment-worker-isolation",
    "l1-the-flag-never-reaches-a-worker",
    "a-tool-surface-is-its-grant",
    "opus-judgment-sonnet-workhorse-historical-now-sonnet-for-both",
]


def test_section12_keys_are_cut_by_delimiters():
    assert coverage_marks.section12_keys(_DESIGN) == _KEYS
    assert coverage_marks.check_keys(_DESIGN) == _KEYS[:-1]


@pytest.mark.parametrize("added, key", [
    ("- A new check fires here.", "a-new-check-fires-here"),
    ("### A new subsection", "a-new-subsection"),
    ("#### A new sub-subsection", "a-new-sub-subsection"),
])
def test_an_added_bullet_or_subsection_adds_a_key(added, key):
    grown = _DESIGN.replace("## 13.", f"{added}\n\n## 13.")
    assert coverage_marks.check_keys(grown) == _KEYS[:-1] + [key]


def test_a_wrapped_layer_lead_in_is_still_a_key():
    text = "## 12. X\n\n**L5 — a long\nlead-in.** Text.\n"
    assert coverage_marks.section12_keys(text) == ["l5-a-long-lead-in"]


@pytest.mark.parametrize("text, message", [
    ("## 13. Caps\n", "no '## 12.'"),
    ("## 12. X\n\n- same\n- same\n", "not unique"),
])
def test_unusable_design_text_raises(text, message):
    with pytest.raises(ValueError, match=message):
        coverage_marks.section12_keys(text)


def test_expected_entries_are_exactly_the_code_and_the_design(leerie):
    assert coverage_marks.expected_entries(leerie, _DESIGN) == (
        {f"cap:{n}" for n in set(leerie.DEFAULT_CAPS)}
        | {f"schema:{n}" for n in set(leerie.SCHEMAS)}
        | {f"check:{k}" for k in _KEYS[:-1]})


def test_every_exemption_names_a_real_section_and_gives_a_reason():
    keys = coverage_marks.section12_keys(
        coverage_marks.DESIGN_MD.read_text(encoding="utf-8"))
    assert set(coverage_marks.CHECK_EXEMPTIONS) <= set(keys)
    assert all(coverage_marks.CHECK_EXEMPTIONS.values())
