"""What a tree's install makes, and the programs the run's toolchain
provides, reach every process a repository command starts (DESIGN §6 *Every
confined process has its own home*, 4 and 5; #1183).

A tree's install wrote only its home: with the toolchain's own directory
(`MISE_DATA_DIR`) read-only to it, a package manager fell back to its per-user
location beneath `~` (pip: "Defaulting to user installation because normal
site-packages is not writeable"), so any process the repository's own suite
started with another `HOME` — a test's temp home, a child's fresh home, a
nested measurement — found neither its runner nor its requirements. And a
toolchain's programs were reachable only through the mise shims on the `PATH`
leerie hands the command, so a test that ran a shell with the system `PATH`
(`/usr/bin:/bin`, where a CI runner has its tools) found none.
Measured on a Python repository: 100 `No module named pytest` and 124 `jq:
command not found` failures of one whole-suite pass, every one failing alike
on the base.

Now the tree layer has the run layer's shape: the install writes `home/` and
`mise/` (an overlay on `MISE_DATA_DIR`), so packages land where the
interpreter itself looks; every later command in the tree reads both. And
every repository command but the toolchain install has a read-only overlay on
`/usr/bin` of links to the programs in the provision's `bin_paths`, as the
command sees them, but none the command's root already has on a system
directory.

The grant-shape tests run anywhere. The real-path test mounts the overlays,
which needs a user namespace, so it runs in a leerie container
(LEERIE_TEST_CONTAINER_IMAGE, as `tests/test_run_layer.py` does), driving
leerie's real `_require_confinement`, `_measurement_grants` and
`_run_streaming`, with a real `pip install` into a toolchain interpreter.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import (  # noqa: F401
    REAL_HOME, XDG_BASE_DIRS, leerie_container_drop)
from tests.test_worker_confinement import (  # noqa: F401  (fixture)
    _St, pytestmark, run)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _st(run, bin_paths: list[str] | None = None) -> _St:
    st = _St(run["user"], run["run_dir"])
    if bin_paths is not None:
        st.data["provision"] = {"bin_paths": bin_paths}
    return st


def _view(run) -> Path:
    return run["wts"][f"{run['run_dir'].name}-view-staging"]


@pytest.fixture()
def homes(leerie, tmp_path, monkeypatch) -> tuple[Path, Path, Path]:
    """A home, a toolchain home layer and a `MISE_DATA_DIR`, with `/tmp`
    named elsewhere (`_confined_home` answers "" for a home beneath it)."""
    h, layer, mise = tmp_path / "home", tmp_path / "layer", tmp_path / "mise"
    for d in (h, layer, mise):
        d.mkdir()
    monkeypatch.setattr(leerie, "SHARED_TMP", tmp_path / "no-shared-tmp")
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("MISE_DATA_DIR", str(mise))
    monkeypatch.setenv("LEERIE_TOOLCHAIN_HOME", str(layer))
    return h, layer, mise.resolve()


def _on(g, target) -> list:
    return [o for o in g.overlays if o.target == str(target)]


def _program(d: Path, name: str) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text("#!/bin/sh\n")
    p.chmod(0o755)
    return p


# ------------------------------------------------------------ grant shape


def test_the_install_writes_the_toolchain_through_its_tree_layer(
        leerie, run, homes):
    h, layer, mise = homes
    view = _view(run)
    tree = leerie._tree_layer(view)
    rl = run["run_dir"].resolve() / leerie.RUN_LAYER_NAME
    (rl / "mise").mkdir(parents=True)
    i = leerie._measurement_grants(_st(run), view, leerie.INSTALL_KIND)
    assert _on(i, mise) == [leerie.Overlay(
        str(mise), (str(rl / "mise"),), str(tree / "mise"))]
    assert leerie._home_work(tree / "mise").is_dir()
    assert next(o for o in i.overlays if o.home).upper == str(tree / "home")
    # Every later command in the tree reads it, above the run layer's.
    m = leerie._measurement_grants(_st(run), view, leerie.MEASURE_KIND)
    assert _on(m, mise) == [leerie.Overlay(
        str(mise), (str(tree / "mise"), str(rl / "mise")))]
    # The toolchain install reads none of it; another tree none either.
    t = leerie._measurement_grants(_st(run), view, leerie.TOOLCHAIN_KIND)
    assert _on(t, mise) == []
    o = leerie._measurement_grants(_st(run), run["wts"]["wt-a"],
                                   leerie.MEASURE_KIND)
    assert str(tree / "mise") not in [p for ov in o.overlays
                                      for p in ov.lowers]
    argv = leerie._overlay_argv(i)
    k = argv.index("--overlay")
    assert argv[k:k + 6] == ["--overlay", str(mise), "--lower",
                             str(rl / "mise"), "--upper", str(tree / "mise")]


def test_a_worker_in_an_installed_tree_reads_its_toolchain_layer(
        leerie, run, homes, monkeypatch):
    h, layer, mise = homes
    wt = run["wts"]["wt-a"]
    tree = leerie._tree_layer(wt)
    (tree / "mise").mkdir(parents=True)
    monkeypatch.setattr(leerie, "_installed_tree_stores", lambda cwd: tree)
    g = leerie._worker_grants(
        run_dir=run["run_dir"],
        state_root=Path(run["run_dir"]).resolve().parent.parent, state={},
        schema_key="implementer", cwd=wt, allowed_tools=leerie.ACT_TOOLS,
        env={**run["env"], "HOME": str(h)})
    assert _on(g, mise) == [leerie.Overlay(str(mise), (str(tree / "mise"),))]


def test_the_toolchains_programs_are_linked_onto_the_system_path(
        leerie, run, homes, tmp_path, monkeypatch):
    """Each program of `bin_paths` as the command sees it: the tree layer's
    above the directory, the first directory that names a program winning,
    none the command's root already has on a system directory; each link
    the program's absolute path."""
    h, layer, mise = homes
    # The root the command runs in has its own `python3` and `sh`, on two
    # of the system directories.
    root = tmp_path / "root"
    _program(root / "usr" / "bin", "python3")
    _program(root / "bin", "sh")
    monkeypatch.setattr(leerie, "_worker_root", lambda: str(root))
    view = _view(run)
    tree = leerie._tree_layer(view)
    py = mise / "installs" / "python" / "3" / "bin"
    tool = mise / "installs" / "tool" / "1"
    other = tmp_path / "sys-bin"
    _program(py, "python3")                # the root's: never linked
    _program(py, "pyrun")
    _program(py, "sh")                     # the root's: never linked
    _program(tool, "tool")
    _program(tool, "pyrun")                # shadowed: `py` comes first
    _program(other, "outside")
    (py / "lib").mkdir()                   # a directory is no program
    # The tree's install added a console script (after the view's first
    # grant, which starts its stores afresh).
    leerie._measurement_grants(_st(run), view, leerie.INSTALL_KIND)
    _program(tree / "mise" / py.relative_to(mise), "runner")
    bins = [str(py), str(tool), str(other)]
    m = leerie._measurement_grants(_st(run, bins), view, leerie.MEASURE_KIND)
    (sys_bin,) = _on(m, leerie.SYSTEM_BIN_DIR)
    (links,) = sys_bin.lowers
    got = {n: os.readlink(Path(links) / n) for n in os.listdir(links)}
    assert got == {"pyrun": f"{py}/pyrun", "runner": f"{py}/runner",
                   "tool": f"{tool}/tool",
                   "outside": f"{other}/outside"}
    assert Path(links).parent == (run["run_dir"].resolve()
                                  / leerie.PATH_LINKS_NAME)
    # The same links are the same directory, never rewritten.
    again = leerie._measurement_grants(_st(run, bins), view,
                                       leerie.MEASURE_KIND)
    assert _on(again, leerie.SYSTEM_BIN_DIR) == [sys_bin]
    # The toolchain install has none, and without `bin_paths` nothing is
    # mounted.
    t = leerie._measurement_grants(_st(run, bins), view,
                                   leerie.TOOLCHAIN_KIND)
    assert _on(t, leerie.SYSTEM_BIN_DIR) == []
    n = leerie._measurement_grants(_st(run), view, leerie.MEASURE_KIND)
    assert _on(n, leerie.SYSTEM_BIN_DIR) == []


def test_the_bin_paths_are_the_trees_own_repositorys(leerie, run,
                                                     monkeypatch):
    """At several repositories the provision is each repository's
    (`repos[<alias>].provision`), never the flat key; at one, the flat key.
    The two disagree, so a read of the wrong one cannot pass."""
    view = _view(run)
    st = _st(run, ["/flat/bin", "relative/bin"])
    alias = leerie._tree_alias(view)
    st.data.setdefault("repos", {}).setdefault(alias, {})["provision"] = {
        "bin_paths": ["/own/bin"]}
    st.data["repos"]["other"] = {"provision": {"bin_paths": ["/other/bin"]}}
    monkeypatch.setattr(leerie, "_multi_repo", lambda: False)
    assert leerie._bin_paths(st, view) == ["/flat/bin"]
    monkeypatch.setattr(leerie, "_multi_repo", lambda: True)
    assert leerie._bin_paths(st, view) == ["/own/bin"]
    del st.data["repos"][alias]["provision"]
    assert leerie._bin_paths(st, view) == []


def test_a_whiteout_in_the_tree_layer_hides_the_program(leerie, tmp_path,
                                                        monkeypatch):
    """overlayfs's whiteout is a character device; one in a layer hides the
    name beneath it, so it is not linked (made with `mknod` where the host
    lets an unprivileged user, else read through a stand-in `scandir`)."""
    mise = tmp_path / "mise"
    monkeypatch.setenv("MISE_DATA_DIR", str(mise))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    py = mise / "installs" / "py" / "bin"
    _program(py, "kept")
    _program(py, "gone")
    up = tmp_path / "layer" / "installs" / "py" / "bin"
    up.mkdir(parents=True)
    real = os.scandir

    class _White:
        name = "gone"

        def stat(self, follow_symlinks=True):
            return os.stat_result((0o020000, 0, 0, 0, 0, 0, 0, 0, 0, 0))

        def is_dir(self):
            return False

    def scandir(p):
        return ([_White()] if Path(p) == up else list(real(p)))

    monkeypatch.setattr(leerie.os, "scandir", scandir)
    links = leerie._system_path_links(run_dir, [str(py)],
                                      [str(tmp_path / "layer")],
                                      tmp_path / "root")
    assert sorted(os.listdir(links)) == ["kept"]


def test_the_profile_allows_the_overlay_on_the_system_bin_dir(leerie):
    rules = {ln.strip() for ln in (REPO_ROOT / "scripts" / "apparmor" /
                                   "leerie-container").read_text()
             .splitlines()}
    assert (f"mount fstype=overlay overlay -> {leerie.SYSTEM_BIN_DIR}/,"
            in rules)


# ------------------------------------------------------ the real container

_DRIVER = r'''
import asyncio, base64, hashlib, importlib.util, json, os, subprocess, sys
import zipfile
from pathlib import Path

os.environ.setdefault("LEERIE_REPO_ALIAS", "reach")
spec = importlib.util.spec_from_file_location("leerie", sys.argv[1])
leerie = importlib.util.module_from_spec(spec)
spec.loader.exec_module(leerie)
RUN = "reach0"
MISE = Path(os.environ["MISE_DATA_DIR"])
ALIAS = os.environ["LEERIE_REPO_ALIAS"]


class _St:
    def __init__(s, user, run_dir, bins):
        s.repo_root, s.run_id, s.run_dir = user, RUN, run_dir
        s.state_root = run_dir.parent.parent
        s.data = {"repos": {ALIAS: {"working_branch": "main"}},
                  "verbosity": "quiet", "provision": {"bin_paths": bins}}

    def repo_get(s, key, alias=None):
        return s.data["repos"][alias or ALIAS].get(key)

    def repo_set(s, key, value, alias=None):
        s.data["repos"].setdefault(alias or ALIAS, {})[key] = value

    def save(s):
        pass


base = Path(sys.argv[2])
user = base / "user"
user.mkdir(parents=True)


def g(*a, cwd=user):
    return subprocess.run(["git", *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


g("init", "-q", "-b", "main")
(user / "README").write_text("x\n")
g("add", "-A")
g("-c", "user.email=t@x", "-c", "user.name=t", "commit", "-qm", "base")
# The toolchain: an interpreter in `MISE_DATA_DIR` whose own prefix holds
# its packages (a venv borrowing the image's pip), and a program of its own.
py = MISE / "installs" / "python" / "reach"
subprocess.run(["/usr/bin/python3", "-m", "venv", "--without-pip",
                "--system-site-packages",
                str(py)], check=True)
tool = MISE / "installs" / "reachtool" / "1" / "bin"
tool.mkdir(parents=True)
(tool / "reachtool").write_text("#!/bin/sh\necho REACHTOOL\n")
(tool / "reachtool").chmod(0o755)
host_before = sorted(str(p) for p in MISE.rglob("*"))
state_root = base / "state"
run_dir = state_root / "runs" / RUN
run_dir.mkdir(parents=True)
st = _St(user, run_dir, [str(py / "bin"), str(tool)])
repo = leerie._ensure_run_repo(st)
wt = leerie._run_worktrees(run_dir) / f"{RUN}-view"
g("worktree", "add", "-q", str(wt), "main", cwd=repo)
leerie._require_confinement(run_dir, state_root, user)
out = {"isolated": leerie._isolated()}

# A wheel, by hand: module `reachpkg`, console script `reachpkg`.
whl = wt / "reachpkg-1.0-py3-none-any.whl"
files = {
    "reachpkg/__init__.py": b"V = 'REACHPKG'\ndef main():\n    print(V)\n",
    "reachpkg-1.0.dist-info/METADATA":
        b"Metadata-Version: 2.1\nName: reachpkg\nVersion: 1.0\n",
    "reachpkg-1.0.dist-info/WHEEL":
        b"Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\n"
        b"Tag: py3-none-any\n",
    "reachpkg-1.0.dist-info/entry_points.txt":
        b"[console_scripts]\nreachpkg = reachpkg:main\n",
}
rec = []
with zipfile.ZipFile(whl, "w") as z:
    for n, b in files.items():
        z.writestr(n, b)
        h = base64.urlsafe_b64encode(hashlib.sha256(b).digest()).rstrip(b"=")
        rec.append(f"{n},sha256={h.decode()},{len(b)}")
    rec.append("reachpkg-1.0.dist-info/RECORD,,")
    z.writestr("reachpkg-1.0.dist-info/RECORD", "\n".join(rec) + "\n")


def cmd(script, kind=leerie.MEASURE_KIND):
    return asyncio.run(leerie._run_streaming(
        ["bash", "-c", script], grants=leerie._measurement_grants(
            st, wt, kind), cwd=str(wt), timeout=180, verbosity="quiet",
        tail_lines=40))


rc, tail = cmd(f"{py}/bin/python -m pip install --no-index --no-cache-dir "
               f"--disable-pip-version-check {whl.name}", leerie.INSTALL_KIND)
out["install"] = {"rc": rc, "tail": tail[-2000:]}
layer = (leerie._run_worktrees(run_dir) / ".stores" / "tree-stores"
         / wt.name / "mise")
out["layer"] = sorted(str(p.relative_to(layer)) for p in layer.rglob("*")
                      if "reachpkg" in p.name) if layer.is_dir() else []
out["host_unchanged"] = sorted(str(p) for p in MISE.rglob("*")) \
    == host_before
# A process with another HOME imports what the install made.
rc, tail = cmd(f'export HOME=$(mktemp -d); {py}/bin/python -c '
               '"import reachpkg; print(reachpkg.V)"')
out["other_home"] = {"rc": rc, "tail": tail[-1000:]}
# A process with the system PATH runs the toolchain's programs.
rc, tail = cmd('env PATH=/usr/bin:/bin sh -c "reachtool; reachpkg; '
               'python3 -c \'import sys; print(sys.prefix)\'"')
out["system_path"] = {"rc": rc, "tail": tail[-1000:]}
print("RESULT " + json.dumps(out), flush=True)
'''


def _users_env() -> dict[str, str]:
    env = {**os.environ, "HOME": REAL_HOME}
    for var in XDG_BASE_DIRS:
        real = os.environ.get(f"PYTEST_LEERIE_REAL_{var}", "")
        if real:
            env[var] = real
        else:
            env.pop(var, None)
    return env


@pytest.mark.skipif(not os.environ.get("LEERIE_TEST_CONTAINER_IMAGE")
                    or shutil.which("nerdctl") is None,
                    reason="set LEERIE_TEST_CONTAINER_IMAGE to a leerie image")
def test_the_real_container_reaches_another_home_and_the_system_path(
        tmp_path):
    image = os.environ["LEERIE_TEST_CONTAINER_IMAGE"]
    (tmp_path / "driver.py").write_text(_DRIVER)
    for p in (tmp_path, tmp_path / "driver.py"):     # read as `leerie`
        p.chmod(p.stat().st_mode | 0o055)
    rootless = Path(f"/run/user/{os.getuid()}/containerd-rootless/child_pid")
    sec = (["--security-opt", "seccomp=unconfined"]
           if rootless.is_file() else [])
    profile = os.environ.get("LEERIE_TEST_APPARMOR_PROFILE",
                             "leerie-container")
    if Path("/etc/apparmor.d/leerie-container").is_file():
        sec += ["--security-opt", f"apparmor={profile}"]
    drop, owner = leerie_container_drop()
    tmpfs = f"rw,exec,size=1g,{owner}"
    r = subprocess.run(
        ["nerdctl", "run", "--rm", *sec, "--user", "0",
         "--entrypoint", "bash",
         "-v", f"{REPO_ROOT}:/src:ro", "-v", f"{tmp_path}:/out:ro",
         "--tmpfs", f"/leerie-state:{tmpfs}",
         image, "-c",
         f"{drop} env HOME=/home/leerie "
         "LEERIE_TOOLCHAIN_HOME=/leerie-toolchains/home "
         "MISE_DATA_DIR=/leerie-toolchains/mise "
         "/usr/bin/python3 /out/driver.py "
         "/src/orchestrator/leerie.py /leerie-state/w"],
        capture_output=True, text=True, timeout=600, env=_users_env())
    line = [ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")]
    assert line, r.stdout[-4000:] + r.stderr[-4000:]
    got = json.loads(line[0][len("RESULT "):])
    print("RESULT", json.dumps(got))
    assert got["isolated"] is True, got
    # The install wrote the interpreter's own prefix, through the tree
    # layer, never the host's toolchains, and fell back to no user site.
    assert got["install"]["rc"] == 0, got
    assert "Defaulting to user installation" not in got["install"]["tail"]
    assert "bin/reachpkg" in "\n".join(got["layer"]), got
    assert any(p.endswith("site-packages/reachpkg") for p in got["layer"]), \
        got
    assert got["host_unchanged"] is True, got
    assert got["other_home"]["rc"] == 0, got
    assert got["other_home"]["tail"].strip().endswith("REACHPKG"), got
    s = got["system_path"]
    assert s["rc"] == 0, got
    # The venv's `python3` is no link: the image's own stays the system's.
    assert s["tail"].split() == ["REACHTOOL", "REACHPKG", "/usr"], got
