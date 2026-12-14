"""Every launcher-only flag does its launcher's work and never reaches the
orchestrator (IMPLEMENTATION §2½ *CLI flags*: launcher-only inputs are
"stripped from `REWRITTEN_ARGS`").

The flags are derived, not listed: every flag the configuration reference's
flag tables name that the orchestrator's own parser (`_leerie_arg_parser`)
does not declare. Each runs through the real launcher, on a stub `nerdctl`,
from a subdirectory with a task file given relative to it, in each of its
forms. The launch must reach the container, the flag must not be among the
container's arguments, and the task must still be the task: a flag whose
value the launcher's task-positional walk does not know takes the task's
place, and the task file reaches the container unrewritten.

The defect this pins (#1201): `--fly-disk-gb` was in neither of the
launcher's two hand-kept lists, so every launch naming it died in the
orchestrator's strict `parse_args()` ("unrecognized arguments"), and
`--fly-app`, `--state-dir` and `--ec2-*` were missing from the task walk.
The launcher now keeps one list, `_LAUNCHER_VALUE_FLAGS`.

The Fly flags' values are also followed to the program that consumes them
(a stub `flyctl` on a `--runtime fly` launch), and `--no-runtime-install`
to the runtime preflight it switches.
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
from pathlib import Path

import pytest

from tests.launcher_stub_run import make_world, run_argv, run_to_end

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"),
                                reason="the stub world reads /proc")

REPO_ROOT = Path(__file__).resolve().parent.parent
IMPL = REPO_ROOT / "docs" / "IMPLEMENTATION.md"

# A value for each placeholder the reference's flag column uses. A flag
# whose placeholder is not here fails `test_every_placeholder_has_a_value`,
# naming it, rather than being skipped.
_PLACEHOLDER_VALUES = {
    "N": lambda w: "37",
    "NAME": lambda w: "app-1201",
    "VALUE": lambda w: "value-1201",
    "PATH": lambda w: str(w["state"]),
    "FILE": lambda w: str(w["world"] / "launcher.log"),
    "UUID": lambda w: "0b9e6d3c-1201-4c1a-9b8e-000000001201",
    "[<alias>=]<path>": lambda w: str(w["repo"]),
}


def _reference_flags() -> dict[str, str | None]:
    """Every flag the reference's flag tables name (between `### CLI flags`
    and `### Environment variables`), with its value placeholder or None."""
    text = IMPL.read_text()
    section = text[text.index("### CLI flags"):
                   text.index("### Environment variables")]
    out: dict[str, str | None] = {}
    for m in re.finditer(r"^\|\s*`(--[a-z0-9][a-z0-9-]*)( [^`]+)?`",
                         section, re.M):
        flag, ph = m.group(1), m.group(2)
        out.setdefault(flag, ph.strip() if ph else None)
    return out


def _launcher_only_flags() -> dict[str, str | None]:
    # Parametrization needs the list at collection, before any fixture.
    spec = importlib.util.spec_from_file_location(
        "leerie_launcher_only_flags", REPO_ROOT / "orchestrator" / "leerie.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ap = mod._leerie_arg_parser()
    orch = {s for a in ap._actions for s in a.option_strings}
    return {f: ph for f, ph in _reference_flags().items()
            # `--model-<W>` / `--effort-<W>` are the orchestrator's,
            # by prefix.
            if f not in orch and not f.endswith("-")}


LAUNCHER_ONLY = _launcher_only_flags()


def test_the_reference_names_launcher_only_flags():
    """The derivation reads something: the flags this file was written
    against are among them (a moved heading would otherwise empty it)."""
    assert {"--fly-disk-gb", "--fly-app", "--state-dir", "--repo",
            "--no-auto-publish", "--no-runtime-install", "--log-file",
            "--seed-depth", "--chain-id"} <= set(LAUNCHER_ONLY)


def test_every_placeholder_has_a_value():
    missing = {f: ph for f, ph in LAUNCHER_ONLY.items()
               if ph is not None and ph not in _PLACEHOLDER_VALUES}
    assert not missing, (
        f"add a value for these placeholders to _PLACEHOLDER_VALUES: "
        f"{missing}")


def _forms(flag: str, ph: str | None, w: dict) -> list[list[str]]:
    if ph is None:
        return [[flag]]
    v = _PLACEHOLDER_VALUES[ph](w)
    return [[flag, v], [f"{flag}={v}"]]


@pytest.mark.parametrize("flag", sorted(LAUNCHER_ONLY))
def test_a_launcher_only_flag_never_reaches_the_orchestrator(tmp_path, flag):
    ph = LAUNCHER_ONLY[flag]
    if ph is not None and ph not in _PLACEHOLDER_VALUES:
        pytest.fail(f"no value for {flag}'s placeholder {ph!r}")
    for i, form in enumerate(_forms(flag, ph, {"state": tmp_path / "s",
                                               "repo": tmp_path / "r",
                                               "world": tmp_path / "w"})):
        w = make_world(tmp_path / f"form{i}")
        # The form's value names this world's paths.
        form = _forms(flag, ph, w)[i]
        (w["repo"] / "sub" / "task.md").write_text("do the thing\n")
        rc, out = run_to_end(w, [*form, "task.md", "--no-push"],
                             cwd=w["repo"] / "sub")
        argv = run_argv(w)
        assert rc == 0 and argv, f"{form}: the launch stopped:\n{out}"
        leaked = [a for a in argv if a == flag or a.startswith(flag + "=")]
        assert not leaked, f"{form} reached the orchestrator: {argv}"
        if len(form) == 2:
            assert form[1] not in argv, (
                f"{form}: its value reached the orchestrator: {argv}")
        # The task is still the task, rewritten to where the operator stood.
        assert "sub/task.md" in argv, (
            f"{form}: the task positional was taken from the flag's value: "
            f"{argv}")


# --- the Fly flags reach `flyctl` ------------------------------------------

def _fly_world(tmp_path: Path) -> dict:
    """A stub world whose `flyctl` records every call with the Fly settings
    it sees, answers `auth` and fails everything else (so the launch stops
    at the first real Fly call), and whose `ssh-agent` succeeds (the real
    one cannot bind a socket under a path this long)."""
    w = make_world(tmp_path)
    calls = w["world"] / "flyctl.calls"
    fc = w["bin"] / "flyctl"
    fc.write_text(
        "#!/bin/bash\n"
        "printf '%s|app=%s|disk=%s\\n' \"$*\" \"${LEERIE_FLY_APP:-}\" "
        f"\"${{FLY_VM_DISK_GB:-}}\" >> '{calls}'\n"
        'case "$1" in auth) exit 0 ;; esac\n'
        "exit 1\n")
    fc.chmod(0o755)
    sa = w["bin"] / "ssh-agent"
    sa.write_text("#!/bin/bash\nexit 0\n")
    sa.chmod(0o755)
    w["calls"] = calls
    return w


def _fly_calls(w: dict) -> list[str]:
    return (w["calls"].read_text().splitlines()
            if w["calls"].exists() else [])


@pytest.mark.parametrize("form", [
    ["--fly-app", "app-1201", "--fly-disk-gb", "37"],
    ["--fly-app=app-1201", "--fly-disk-gb=37"],
])
def test_the_fly_flags_reach_the_volume_flyctl_creates(tmp_path, form):
    """`--fly-app` names the app and `--fly-disk-gb` sizes the volume that
    `provision.sh` asks `flyctl` for; `--no-auto-publish` skips
    `ensure_image`, so that is the first call after `auth`."""
    w = _fly_world(tmp_path)
    rc, out = run_to_end(w, ["a task", "--runtime", "fly", *form,
                             "--no-auto-publish", "--no-push"])
    calls = _fly_calls(w)
    creates = [c for c in calls if c.startswith("volumes create ")]
    assert creates, f"no volume was asked for:\n{calls}\n{out}"
    args = creates[0].split("|")[0].split()
    assert args[args.index("--app") + 1] == "app-1201", creates[0]
    assert args[args.index("--size") + 1] == "37", creates[0]
    assert creates[0].endswith("|app=app-1201|disk=37"), creates[0]
    assert rc != 0          # the stub refuses the volume


def test_no_auto_publish_skips_publishing_the_image(tmp_path):
    """Without the flag, `ensure_image` runs first: its `apps list` is the
    call after `auth`. With it, nothing of `ensure_image` runs."""
    seen = {}
    for name, extra in (("default", []),
                        ("no_auto_publish", ["--no-auto-publish"])):
        w = _fly_world(tmp_path / name)
        run_to_end(w, ["a task", "--runtime", "fly", "--fly-app", "app-1201",
                       "--no-push", *extra])
        seen[name] = [c.split("|")[0] for c in _fly_calls(w)
                      if not c.startswith("auth ")]
    assert seen["default"][:1] == ["apps list --json"], seen
    assert seen["no_auto_publish"], seen
    assert not any(c.startswith("apps ") for c in seen["no_auto_publish"]), (
        seen)
    assert seen["no_auto_publish"][0].startswith("volumes create "), seen


@pytest.mark.parametrize("value,said", [
    ("0", "FLY_VM_DISK_GB=0 is invalid"),
    ("lots", "FLY_VM_DISK_GB='lots' is not a positive integer"),
])
def test_a_disk_size_that_is_no_size_is_refused(tmp_path, value, said):
    w = _fly_world(tmp_path)
    rc, out = run_to_end(w, ["a task", "--runtime", "fly", "--fly-app",
                             "app-1201", "--fly-disk-gb", value, "--no-push"])
    assert rc == 1 and said in out, out
    assert _fly_calls(w) == [], "a refused size still reached flyctl"


def test_fly_requires_an_app_and_the_flag_names_it(tmp_path):
    w = _fly_world(tmp_path / "none")
    rc, out = run_to_end(w, ["a task", "--runtime", "fly", "--no-push"])
    assert rc == 1 and "LEERIE_FLY_APP is required" in out, out
    w = _fly_world(tmp_path / "flag")
    run_to_end(w, ["a task", "--runtime", "fly", "--fly-app", "app-1201",
                   "--no-push", "--no-auto-publish"])
    assert _fly_calls(w) and all(c.endswith("|app=app-1201|disk=8")
                                 for c in _fly_calls(w)), _fly_calls(w)


# --- --no-runtime-install reaches the runtime preflight ----------------------

def _path_without_nerdctl(w: dict) -> str:
    keep = [d for d in os.environ["PATH"].split(os.pathsep)
            if d and not (Path(d) / "nerdctl").exists()]
    return os.pathsep.join([str(w["bin"]), *keep])


def test_no_runtime_install_skips_installing_a_missing_runtime(tmp_path):
    """With no `nerdctl` and no terminal, the launcher stops either way; the
    flag decides why: it never considers installing."""
    out = {}
    for name, extra in (("default", []),
                        ("flag", ["--no-runtime-install"])):
        w = make_world(tmp_path / name)
        (w["bin"] / "nerdctl").unlink()
        rc, out[name] = run_to_end(
            w, ["a task", "--no-push", *extra],
            env_extra={"PATH": _path_without_nerdctl(w)})
        assert rc == 1, out[name]
    assert "auto-install skipped via --no-runtime-install" in out["flag"]
    assert "auto-install skipped" not in out["default"]
    assert "no terminal" in out["default"], out["default"]
