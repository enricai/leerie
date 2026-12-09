"""A prompt states a field's value-when-it-does-not-apply only in a form its
schema accepts (DESIGN §7 *A prompt describes a field only as its schema
does*; IMPLEMENTATION §3 *A prompt's stated empty forms match its schema*).

`claude -p --json-schema` validates after generation, so a prompt that tells a
worker to leave an object-typed field "as an empty string" makes every worker
that follows it submit a rejected result and pay a re-prompt (#974: the set
auditor's `test_quote`/`prod_quote`, four of six audit sessions in one run).
The check is derived from `SCHEMAS`: every empty form a prompt states is
resolved to the field it is about, and that field's schema must accept it.
"""
from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

REPO = Path(__file__).resolve().parent.parent
PROMPTS = REPO / "prompts"
LEERIE_PY = REPO / "orchestrator" / "leerie.py"

# Empty forms stated in prose; "non-empty" states the opposite.
_PROSE_FORMS = ((re.compile(r"(?<!non-)\bempty strings?\b", re.I), ""),
                (re.compile(r"(?<!non-)\bempty (?:array|list)s?\b", re.I), []))
_TICK = re.compile(r"`([^`\n]+)`")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
_ITEM = re.compile(r"\s*(?:[-*]|\d+\.)\s")
_ITEM_LEAD = re.compile(r"\s*(?:[-*]|\d+\.)\s+`([A-Za-z_][A-Za-z0-9_]*)`")
_JSON_KEY = re.compile(r'^\s*"([A-Za-z_][A-Za-z0-9_]*)"\s*:')
_SENTENCE_END = re.compile(r"(?<=[.;!?])\s+")


def _prompt_schema_pairs(schemas: dict) -> dict[str, str]:
    """`{prompt stem: schema key}`: a prompt named for a `SCHEMAS` key, and
    every `_load_prompt("<stem>")` call passed a constant `schema_key=`."""
    pairs = {p.stem: p.stem for p in PROMPTS.glob("*.md") if p.stem in schemas}
    for node in ast.walk(ast.parse(LEERIE_PY.read_text())):
        if not isinstance(node, ast.Call):
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        prompt, key = kw.get("system_prompt"), kw.get("schema_key")
        if prompt is None or not isinstance(key, ast.Constant):
            continue
        for call in ast.walk(prompt):
            if (isinstance(call, ast.Call)
                    and getattr(call.func, "id", "") == "_load_prompt"
                    and call.args and isinstance(call.args[0], ast.Constant)
                    and (PROMPTS / f"{call.args[0].value}.md").is_file()):
                pairs.setdefault(call.args[0].value, key.value)
    return pairs


def _field_schemas(schema: object, out: dict[str, list[dict]]) -> dict:
    """Every property schema in `schema`, by property name, at any depth."""
    if isinstance(schema, dict):
        for name, sub in (schema.get("properties") or {}).items():
            out.setdefault(name, []).append(sub)
            _field_schemas(sub, out)
        for key in ("items", "additionalProperties"):
            _field_schemas(schema.get(key), out)
        for key in ("anyOf", "oneOf", "allOf"):
            for sub in schema.get(key) or ():
                _field_schemas(sub, out)
        for sub in (schema.get("$defs") or {}).values():
            _field_schemas(sub, out)
    return out


def _is_empty(value: object) -> bool:
    return value in ("", []) or (isinstance(value, dict) and bool(value)
                                 and all(_is_empty(v) for v in value.values()))


def _forms(text: str) -> list[tuple[int, object]]:
    """`(offset, value)` of each empty form `text` states."""
    out = [(m.start(), value) for rx, value in _PROSE_FORMS
           for m in rx.finditer(text)]
    for m in _TICK.finditer(text):
        literal = m.group(1).strip()
        if literal[:1] not in '{["':
            continue
        try:
            value = json.loads(literal)
        except ValueError:
            continue
        if _is_empty(value):
            out.append((m.start(), value))
    return out


def _stated_empty_forms(text: str, fields: set[str]
                        ) -> Iterator[tuple[str, object, str]]:
    """Yield `(field, value, where)` for each empty form `text` states whose
    field resolves: the last schema field named in backticks before it in its
    sentence, else the field its list item opens with, else the key of its
    JSON line in a fenced block. A form naming no field is not yielded."""
    in_code, unit, lead = False, [], None

    def flush() -> Iterator[tuple[str, object, str]]:
        for sentence in _SENTENCE_END.split(" ".join(unit)):
            for offset, value in _forms(sentence):
                before = [m.group(1) for m in _TICK.finditer(sentence[:offset])
                          if _IDENT.match(m.group(1)) and m.group(1) in fields]
                field = before[-1] if before else lead
                if field in fields:
                    yield field, value, sentence.strip()

    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            yield from flush()
            unit, lead, in_code = [], None, not in_code
            continue
        if in_code:
            m = _JSON_KEY.match(line)
            if m and m.group(1) in fields:
                for _, value in _forms(line[m.end():]):
                    yield m.group(1), value, line.strip()
            continue
        if not line.strip() or _ITEM.match(line) or line.startswith("#"):
            yield from flush()
            m = _ITEM_LEAD.match(line)
            unit, lead = [], (m.group(1) if m else None)
        if line.strip():
            unit.append(line.strip())
    yield from flush()


def _rejections(schema: dict, text: str) -> list[str]:
    """Each stated empty form in `text` that no schema of its field accepts."""
    fields = _field_schemas(schema, {})
    defs = schema.get("$defs") or {}
    bad = []
    for field, value, where in _stated_empty_forms(text, set(fields)):
        if not any(jsonschema.Draft202012Validator({**sub, "$defs": defs})
                   .is_valid(value) for sub in fields[field]):
            bad.append(f"`{field}` stated as {json.dumps(value)}: {where[:120]}")
    return bad


def test_every_stated_empty_form_is_one_its_schema_accepts(leerie) -> None:
    pairs = _prompt_schema_pairs(leerie.SCHEMAS)
    assert "set_auditor" in pairs
    checked = 0
    problems = []
    for stem, key in sorted(pairs.items()):
        text = (PROMPTS / f"{stem}.md").read_text()
        schema = leerie.SCHEMAS[key]
        checked += sum(1 for _ in _stated_empty_forms(
            text, set(_field_schemas(schema, {}))))
        problems += [f"prompts/{stem}.md ({key}): {p}"
                     for p in _rejections(schema, text)]
    assert checked >= 30, f"only {checked} stated empty forms resolved"
    assert problems == [], "\n".join(problems)


def test_set_auditor_states_each_quotes_empty_form_in_its_schema_shape(
        leerie) -> None:
    schema = leerie.SCHEMAS["set_auditor"]
    case = schema["properties"]["cases"]["items"]["properties"]
    text = (PROMPTS / "set_auditor.md").read_text()
    stated: dict[str, list] = {}
    for field, value, _ in _stated_empty_forms(text, set(_field_schemas(
            schema, {}))):
        stated.setdefault(field, []).append(value)
    quotes = ("test_quote", "prod_quote", "task_quote", "failure_quote")
    assert {q: stated.get(q) for q in quotes} == {
        "test_quote": [{"file": "", "quote": ""}],
        "prod_quote": [{"file": "", "quote": ""}],
        "task_quote": [""],
        "failure_quote": [""],
    }
    for q in quotes:
        jsonschema.validate(stated[q][0], case[q])


@pytest.mark.parametrize("text, expected", [
    # The #974 shape: a named object field told to be an empty string.
    ("- `test_quote` — the lines. Leave it as an empty string otherwise.\n",
     ['`test_quote` stated as "": Leave it as an empty string otherwise.']),
    ("Set `test_quote` to `\"\"` when it does not apply.\n",
     ['`test_quote` stated as "": Set `test_quote` to `""` when it does not apply.']),
    # The object's own empty form, and a string field's, are accepted.
    ("- `test_quote` — the lines. Otherwise `{\"file\": \"\", \"quote\": \"\"}`.\n"
     "- `task_quote` — the text. Otherwise an empty string.\n", []),
    # The subject is the field named nearest before the form.
    ("`task_quote` (`\"\"` unless needed) and `test_quote` (an empty string"
     " otherwise).\n",
     ['`test_quote` stated as "": `task_quote` (`""` unless needed) and'
      ' `test_quote` (an empty string otherwise).']),
    # "non-empty" states no empty form.
    ("- `test_quote` — a non-empty string is never valid here.\n", []),
])
def test_resolution_reads_the_field_the_form_is_about(leerie, text,
                                                      expected) -> None:
    assert _rejections(leerie.SCHEMAS["set_auditor"], text) == expected
