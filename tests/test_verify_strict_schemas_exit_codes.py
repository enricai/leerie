"""`scripts/verify-strict-schemas.py` reads a busy server as no verdict (3).

The script talks to the live API, so the suite never runs it for real; this
drives its `main()` offline with `token`, `send` and `time.sleep` stubbed. The
defect it pins: "no verdict" was hard-coded as status 0 or 429 at both the
control and the sweep, so a 5xx or an overloaded 529 on the control exited 2
("the probe is broken") and on a schema exited 1 ("rejected") — a busy server
reported as a defect in leerie.
"""
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify-strict-schemas.py"

_REJECTION = json.dumps({"error": {"message": "schema rejected"}})


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_strict_schemas", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    mod = _load()
    monkeypatch.setattr(mod, "token", lambda: "tok")
    monkeypatch.setattr(mod.time, "sleep", lambda _s: None)
    return mod


def _answer(mod: ModuleType, monkeypatch: pytest.MonkeyPatch,
            control: int, sweep: dict[str, int] | None = None) -> list[str]:
    """Answer the control with `control`, each schema with `sweep[name]` (200
    by default). Returns the schema names the sweep sent, in order."""
    sent: list[str] = []
    sweep = sweep or {}
    calls: list[dict] = []

    def send(tool: dict, _tok: str) -> tuple[int, str, float]:
        calls.append(tool)
        if len(calls) == 1:  # the first request is always the control
            return control, _REJECTION, 0.0
        name = tool["name"].removeprefix("probe_")
        sent.append(name)
        return sweep.get(name, 200), _REJECTION, 0.0

    monkeypatch.setattr(mod, "send", send)
    return sent


@pytest.mark.parametrize("status", [500, 503, 529])
def test_control_server_error_is_inconclusive(script, monkeypatch, status):
    sent = _answer(script, monkeypatch, control=status)
    assert script.main() == 3
    assert sent == [], "no sweep may run without a control verdict"


@pytest.mark.parametrize("status", [0, 429])
def test_control_throttle_or_transport_failure_is_inconclusive(
        script, monkeypatch, status):
    _answer(script, monkeypatch, control=status)
    assert script.main() == 3


@pytest.mark.parametrize("status", [200, 401, 404])
def test_control_accepted_or_refused_for_another_reason_is_broken_probe(
        script, monkeypatch, status):
    sent = _answer(script, monkeypatch, control=status)
    assert script.main() == 2
    assert sent == []


@pytest.mark.parametrize("status", [503, 529])
def test_schema_server_error_is_unchecked_not_rejected(
        script, monkeypatch, capsys, status):
    names = sorted(script.leerie.SCHEMAS)
    busy = names[len(names) // 2]
    sent = _answer(script, monkeypatch, control=400, sweep={busy: status})
    assert script.main() == 3
    assert sent == names, "a busy server must not stop the sweep"
    out = capsys.readouterr().out
    assert "REJECTED" not in out
    assert f"never got a verdict: {busy}" in out


def test_schema_rejection_still_exits_1(script, monkeypatch, capsys):
    names = sorted(script.leerie.SCHEMAS)
    _answer(script, monkeypatch, control=400,
            sweep={names[0]: 400, names[1]: 529})
    assert script.main() == 1
    assert f"  {names[0]}: schema rejected" in capsys.readouterr().out


def test_every_schema_compiling_exits_0(script, monkeypatch):
    _answer(script, monkeypatch, control=400)
    assert script.main() == 0
