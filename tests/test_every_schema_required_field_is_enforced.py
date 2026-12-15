"""Every required path of every worker schema is refused when missing.

`claude_p` validates nothing itself: it sends the schema inline as
`--json-schema`, and the CLI refuses an output that does not conform
(tests/claude_cli_stub.py stands in for that side, reading the schema out of
the argv `claude_p` built). Which paths are required is stated once,
independently of `SCHEMAS`, in docs/IMPLEMENTATION.md §9 *Every required
path, by schema*. For each schema, in a run of one repository and of
several, the real `claude_p` returns a payload synthesised from the schema
by value, refuses it with a required path removed, and the schema it sent
refuses the payload without each path the spec lists. A field made optional
in `SCHEMAS` alone therefore turns this red; so does a required field the
spec does not list (the converse test).
"""
from __future__ import annotations

import contextlib
import copy
import re
from pathlib import Path
from typing import Any

import pytest

import tests.claude_cli_stub as cli_stub
from tests.claude_cli_stub import ClaudeCliStub, run_claude_p
from tests.conftest import HAS_JSONSCHEMA

# A repo-wide guard (`pytest -m repo_guard`, CLAUDE.md *Testing*), over
# every worker schema.
pytestmark = [pytest.mark.skipif(
    not HAS_JSONSCHEMA, reason="the CLI stub validates with jsonschema"),
    pytest.mark.repo_guard]

IMPLEMENTATION_MD = (Path(__file__).resolve().parent.parent / "docs"
                     / "IMPLEMENTATION.md")
SECTION = "### Every required path, by schema"
ALIASES = ("svc-a", "svc-b")

# The keywords the synthesiser understands. Any other keyword in a schema
# stops the test rather than being ignored: an ignored keyword could make the
# "valid" payload invalid for a reason unrelated to the path removed.
_KEYWORDS = frozenset({
    "type", "items", "properties", "required", "enum",
    "additionalProperties", "$ref", "$defs", "minLength", "maxLength",
    "minItems", "maxItems", "minimum", "maximum", "pattern"})
# Strings tried, in order, against a `pattern`.
_PATTERN_CANDIDATES = ("x", "a1", "python3", "1.0.0", "a", "1", "x-y")


def spec_required_paths() -> dict[str, list[str]]:
    """The table under SECTION, read by its markdown delimiters only."""
    lines = IMPLEMENTATION_MD.read_text().splitlines()
    start = lines.index(SECTION)
    rows: dict[str, list[str]] = {}
    for line in lines[start + 1:]:
        if line.startswith("#"):
            break
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 2 or not cells[0].startswith("`"):
            continue
        key = cells[0].strip("`")
        assert key not in rows, f"{key} listed twice"
        rows[key] = re.findall(r"`([^`]+)`", cells[1])
    return rows


def _resolve(node: dict, root: dict) -> dict:
    while "$ref" in node:
        node = root["$defs"][node["$ref"].rsplit("/", 1)[1]]
    return node


def code_required_paths(schema: dict) -> list[str]:
    """Every required path of `schema`, in the spec's notation."""
    out: list[str] = []

    def walk(node: dict, prefix: str) -> None:
        node = _resolve(node, schema)
        for name, sub in node.get("properties", {}).items():
            path = prefix + name
            if name in node.get("required", []):
                out.append(path)
            sub = _resolve(sub, schema)
            while "properties" not in sub and (
                    sub.get("type") == "array" or "items" in sub):
                sub = _resolve(sub.get("items", {}), schema)
                path += "[]"
            if "properties" in sub:
                walk(sub, path + ".")

    walk(schema, "")
    return out


def synthesise(node: dict, root: dict) -> Any:
    """A value valid against `node`, with every property present so that a
    required path under an optional parent is reached too."""
    unknown = set(node) - _KEYWORDS
    if unknown:
        raise AssertionError(f"synthesiser does not know {sorted(unknown)}")
    if "$ref" in node:
        return synthesise(_resolve(node, root), root)
    if "enum" in node:
        return copy.deepcopy(node["enum"][0])
    kind = node.get("type")
    if isinstance(kind, list):
        kind = next(k for k in kind if k != "null")
    if kind == "object" or "properties" in node:
        return {name: synthesise(sub, root)
                for name, sub in node.get("properties", {}).items()}
    if kind == "array":
        return [synthesise(node.get("items", {}), root)
                for _ in range(max(node.get("minItems", 0), 1))]
    if kind == "string":
        if "pattern" in node:
            return next(c for c in _PATTERN_CANDIDATES
                        if re.search(node["pattern"], c))
        return "x" * max(node.get("minLength", 1), 1)
    if kind in ("integer", "number"):
        return node.get("minimum", 0)
    if kind == "boolean":
        return True
    raise AssertionError(f"synthesiser cannot build {node}")


def without(payload: Any, path: str) -> tuple[Any, int]:
    """`payload` with `path` removed wherever it occurs, and how often."""
    out = copy.deepcopy(payload)
    steps = path.split(".")
    removed = 0

    def walk(value: Any, i: int) -> None:
        nonlocal removed
        name = steps[i].rstrip("[]")
        depth = len(steps[i]) - len(name)
        if not isinstance(value, dict) or name not in value:
            return
        if i == len(steps) - 1:
            del value[name]
            removed += 1
            return
        found = [value[name]]
        for _ in range(depth // 2):
            found = [e for v in found if isinstance(v, list) for e in v]
        for v in found:
            walk(v, i + 1)

    walk(out, 0)
    return out, removed


def _is_valid(schema: dict, payload: Any) -> bool:
    import jsonschema  # type: ignore

    return jsonschema.validators.validator_for(schema)(schema).is_valid(
        payload)


def test_the_spec_lists_every_schema(leerie):
    assert sorted(spec_required_paths()) == sorted(leerie.SCHEMAS), (
        f"every SCHEMAS key needs one row in {IMPLEMENTATION_MD.name} "
        f"'{SECTION}', and every row a schema")


@pytest.mark.parametrize("key", sorted(spec_required_paths()))
def test_every_required_path_in_the_code_is_in_the_spec(leerie, key):
    """The converse: a field required in `SCHEMAS` but not in the spec."""
    # Property order is not part of the contract; the set of paths is.
    assert sorted(code_required_paths(leerie.SCHEMAS[key])) == sorted(
        spec_required_paths()[key]), (
        f"{key}: SCHEMAS and {IMPLEMENTATION_MD.name} '{SECTION}' disagree; "
        "change the spec's row first, then the schema")


@pytest.mark.parametrize("several", [False, True],
                         ids=["one-repository", "several-repositories"])
@pytest.mark.parametrize("key", sorted(spec_required_paths()))
def test_the_contract_refuses_each_required_path_missing(
        leerie, monkeypatch, tmp_path, key, several):
    with contextlib.ExitStack() as stack:
        _refuses_each_required_path_missing(
            leerie, monkeypatch, tmp_path, key, several, stack)


def _refuses_each_required_path_missing(
        leerie: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        key: str, several: bool, stack: contextlib.ExitStack) -> None:
    if several:
        monkeypatch.setenv("LEERIE_REPO_ALIASES", ",".join(ALIASES))
        sent = leerie._workspace_schema(key, ALIASES)
        # A worker of a run of several repositories runs bound to one,
        # whose root the run's state records.
        stack.enter_context(leerie._bound_repo(ALIASES[0]))
        roots = {a: tmp_path / "work" / a for a in ALIASES}
        for root in roots.values():
            root.mkdir(parents=True)
        bare_state = cli_stub._state

        def state_of_several(module: Any, state_root: Path) -> Any:
            st = bare_state(module, state_root)
            st.data["repos"] = {a: {"root": str(r)} for a, r in roots.items()}
            return st

        monkeypatch.setattr(cli_stub, "_state", state_of_several)
    else:
        monkeypatch.delenv("LEERIE_REPO_ALIASES", raising=False)
        sent = leerie.SCHEMAS[key]
    paths = spec_required_paths()[key]
    assert paths, f"{key} requires nothing"
    valid = synthesise(sent, sent)

    stub = ClaudeCliStub(valid)
    assert run_claude_p(leerie, monkeypatch, tmp_path, key, stub) == valid
    assert stub.invocations == 1
    contract = stub.schemas[0]

    # The real retry-then-raise path, for one missing path.
    first, removed = without(valid, paths[0])
    assert removed
    stub = ClaudeCliStub(first)
    with pytest.raises(leerie.WorkerError, match="no structured_output"):
        run_claude_p(leerie, monkeypatch, tmp_path, key, stub)
    assert stub.invocations == 2

    # Every path, against the schema `claude_p` sent.
    accepted = []
    for path in paths:
        missing, removed = without(valid, path)
        assert removed, f"{key}: {path} is absent from the payload"
        if _is_valid(contract, missing):
            accepted.append(path)
    assert accepted == []


@pytest.mark.parametrize("path, payload, expected, count", [
    ("a", {"a": 1, "b": 2}, {"b": 2}, 1),
    ("a.b", {"a": {"b": 1, "c": 2}}, {"a": {"c": 2}}, 1),
    ("a[].b", {"a": [{"b": 1}, {"b": 2, "c": 3}]}, {"a": [{}, {"c": 3}]}, 2),
    ("a[][].b", {"a": [[{"b": 1}], [{"b": 2}]]}, {"a": [[{}], [{}]]}, 2),
    ("a.z", {"a": {"b": 1}}, {"a": {"b": 1}}, 0),
])
def test_without_removes_the_path_everywhere(path, payload, expected, count):
    """Anti-vacuity for the remover the contract test relies on."""
    assert without(payload, path) == (expected, count)
