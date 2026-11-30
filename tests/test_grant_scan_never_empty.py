"""A grant scan that cannot read is never "nothing there" (DESIGN §6; #509).

A confined process cannot list `/`, so a grant it derives (a repository whose
own tests derive leerie's grants or nest the shim, inside a measurement or a
worker's Bash) used to come back empty, and every nested exec failed with
`EACCES` (exit 127). These pin, on real processes the real shim confines:

- a listing that cannot be made raises, naming the path, where there is no
  record (`_beside`), and so do the shim's root pivot and sandbox copy;
- with the record its unconfined spawner wrote (`_publish_grants_record`,
  `--grants-record`), a confined process derives what the unconfined
  derivation does, less only what its domain cannot reach, through a Python
  `subprocess` (`close_fds`), a Node `child_process` and pytest-xdist
  workers, and a grant it derives runs `bash` nested;
- no record a confined process could write or reach is accepted: one it
  wrote (whatever its digest), one it made read-only itself, another run's,
  one whose bytes are not what its name says;
- an unconfined process never reads a record: its grants are unchanged."""
from __future__ import annotations

import errno
import hashlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

SHIM = REPO_ROOT / "scripts" / "landlock_exec.py"
ORCH = REPO_ROOT / "orchestrator"
RUN_ID = "grantscan0001"


def _shim():
    spec = importlib.util.spec_from_file_location("lk_grant_scan", SHIM)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


pytestmark = pytest.mark.skipif(
    _shim().abi() < 3, reason="the host kernel has no Landlock ABI 3")

# A confined child's derivation: the grants a nested process would get for
# `root`, or the error it raised (type and message).
DERIVE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import leerie
from pathlib import Path
try:
    print(json.dumps({"reads": leerie._reads_outside(Path(sys.argv[2]),
                                                     tmp=False)}))
except OSError as e:
    print(json.dumps({"error": type(e).__name__, "errno": e.errno,
                      "message": str(e)}))
"""


@pytest.fixture()
def world(leerie, tmp_path, monkeypatch):
    """A run directory beneath a state root, a writable directory beside it,
    and the read grant a measurement there gets (`_reads_outside`, with
    leerie's code and this interpreter named, as `_measurement_grants`
    names them)."""
    state_root = tmp_path / "state"
    run_dir = state_root / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    w = tmp_path / "w"
    (w / "tmp").mkdir(parents=True)
    monkeypatch.delenv(leerie.GRANTS_RECORD_ENV, raising=False)
    return {"state_root": state_root, "run_dir": run_dir, "w": w,
            "grants": _world_grants(leerie, state_root, w)}


def _world_grants(leerie, state_root: Path, w: Path,
                  ro: list[str] | None = None):
    ro = list(leerie._reads_outside(state_root, tmp=False) if ro is None
              else ro)
    for p in (REPO_ROOT, Path(sys.prefix), Path(sys.base_prefix)):
        ro.append(os.path.realpath(p))
    return leerie.WorkerGrants(rw=(str(w), "/dev/null"), ro=tuple(ro))


def _on_a_still_host(leerie, world, monkeypatch, root: Path, body) -> None:
    """`body(record, outside)`: a record of the world's grants and the
    unconfined derivation for `root`, listed together while the host held
    still. A record is the listing at its spawn and a derivation from it is
    that listing, while the host's own entries come and go (a lock file an
    editor holds for a moment, in the home a `--basetemp` sits in): the two
    are taken back to back, again whenever the host listed differently
    across them, so the derivation is compared with the listing the record
    holds, never one made later."""
    for _ in range(50):
        first = leerie._reads_outside(world["state_root"], tmp=False)
        outside = leerie._reads_outside(root, tmp=False)
        if leerie._reads_outside(world["state_root"], tmp=False) == first:
            break
    else:
        pytest.fail("the host's listing never held still")
    world["grants"] = _world_grants(leerie, world["state_root"], world["w"],
                                    first)
    body(_publish(leerie, monkeypatch, world["run_dir"], world["grants"]),
         outside)


def _publish(leerie, monkeypatch, run_dir: Path, grants) -> str:
    """The record of `grants`, published as the entry has it once isolation
    is on (`_GRANTS_RECORD_RUN`, `_isolated()`)."""
    with monkeypatch.context() as m:
        m.setattr(leerie, "_GRANTS_RECORD_RUN", run_dir)
        m.setattr(leerie, "_isolated", lambda: True)
        path = leerie._publish_grants_record(list(grants.rw),
                                             list(grants.ro))
    assert path is not None
    return path


def _confined(leerie, grants, cmd: list[str], *, record: str | None = None,
              env: dict | None = None, cwd: Path | None = None
              ) -> subprocess.CompletedProcess:
    """`cmd` under the real shim with `grants` (not isolated: this host may
    not build a sandbox), passed `--grants-record` when `record` is."""
    argv = leerie._confined_argv(grants, cmd, refusal_fd=None)
    assert "--grants-record" not in argv
    if record is not None:
        i = argv.index("--rw")
        argv[i:i] = ["--grants-record", record]
    e = dict(os.environ if env is None else env)
    return subprocess.run(argv, env=e, cwd=str(cwd or REPO_ROOT),
                          capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)


def _derive(leerie, world, root: Path, **kw) -> dict:
    r = _confined(leerie, world["grants"],
                  [sys.executable, "-I", "-c", DERIVE, str(ORCH), str(root)],
                  **kw)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def _reachable(paths: list[str], state_root: Path) -> list[str]:
    """`paths` less what no grant of the world reaches: the state root."""
    return [p for p in paths if not Path(p).is_relative_to(state_root)]


# --- without a record: a scan that cannot read raises, naming the path ------

def test_a_confined_scan_without_a_record_raises_naming_the_directory(
        leerie, world):
    got = _derive(leerie, world, world["w"] / "st")
    assert got.get("error") == "GrantScanError", got
    assert got["errno"] == errno.EACCES
    assert "cannot list / for a grant" in got["message"]
    assert leerie.GRANTS_RECORD_ENV in got["message"]


def test_a_directory_that_does_not_exist_has_no_entries(leerie, tmp_path):
    missing = tmp_path / "gone"
    assert leerie._beside(missing, missing / "a" / "b") == []


def test_an_unlistable_directory_is_an_error_not_an_empty_one(leerie,
                                                              tmp_path):
    top = tmp_path / "top"
    (top / "sub").mkdir(parents=True)
    (top / "beside").mkdir()
    top.chmod(0o300)  # searchable, not listable
    try:
        if os.access(top, os.R_OK):
            pytest.skip("this user lists a 0300 directory (root)")
        with pytest.raises(leerie.GrantScanError) as e:
            leerie._beside(top, top / "sub" / "root")
    finally:
        top.chmod(0o700)
    assert e.value.filename == str(top)
    assert e.value.errno == errno.EACCES


# --- with its record: the derivation a nested process makes -----------------

def test_a_confined_scan_derives_what_the_unconfined_one_does(
        leerie, world, monkeypatch):
    root = world["w"] / "st"

    def body(record: str, outside: list[str]) -> None:
        got = _derive(leerie, world, root, record=record)
        assert "reads" in got, got
        # Exactly the unconfined derivation, less the state root, which no
        # grant reaches; never `/`.
        assert got["reads"] == _reachable(outside, world["state_root"])
        assert "/" not in got["reads"]
        assert "/usr" in got["reads"]
        assert not any(Path(p).is_relative_to(world["state_root"])
                       for p in got["reads"])
    _on_a_still_host(leerie, world, monkeypatch, root, body)


def test_a_grant_a_confined_process_derives_runs_bash_nested(
        leerie, world, monkeypatch):
    """#509's failure itself: the nested shim execs `bash` with the grant
    the confined process derived (exit 127 on an empty one)."""
    record = _publish(leerie, monkeypatch, world["run_dir"], world["grants"])
    nested = r"""
import os, subprocess, sys
sys.path.insert(0, sys.argv[1])
import leerie
from pathlib import Path
w = Path(sys.argv[2])
g = leerie.WorkerGrants(rw=(str(w / "inner"), "/dev/null"),
                        ro=tuple(leerie._reads_outside(w / "st", tmp=False)))
(w / "inner").mkdir(exist_ok=True)
argv = leerie._confined_argv(
    g, ["bash", "-c", "echo nested-ran > \"$0\"/ok; cat /etc/hostname >/dev/null",
        str(w / "inner")], refusal_fd=None)
r = subprocess.run(argv, capture_output=True, text=True)
sys.stdout.write(f"rc={r.returncode}\n{r.stderr}")
"""
    r = _confined(leerie, world["grants"],
                  [sys.executable, "-I", "-c", nested, str(ORCH),
                   str(world["w"])], record=record)
    assert r.returncode == 0, r.stderr
    assert "rc=0" in r.stdout, r.stdout
    assert (world["w"] / "inner" / "ok").read_text() == "nested-ran\n"


def test_the_record_reaches_grandchildren_that_close_or_reuse_descriptors(
        leerie, world, monkeypatch):
    """A path, not a descriptor: a Python `subprocess` with `close_fds`, one
    with an unrelated file at a low descriptor, and a Node `child_process`
    each derive the same grant."""
    root = world["w"] / "st"
    node = shutil.which("node")

    def body(record: str, outside: list[str]) -> None:
        want = _reachable(outside, world["state_root"])
        py = (f"import subprocess, sys, os\n"
              f"fd = os.open('/dev/null', os.O_RDONLY)\n"
              f"os.dup2(fd, 3); os.dup2(fd, 4)\n"
              f"r = subprocess.run([sys.executable, '-I', '-c', {DERIVE!r}, "
              f"{str(ORCH)!r}, {str(root)!r}], close_fds=True, "
              f"pass_fds=(3, 4), capture_output=True, text=True)\n"
              f"sys.stdout.write(r.stdout)\n")
        r = _confined(leerie, world["grants"],
                      [sys.executable, "-I", "-c", py], record=record)
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout.strip().splitlines()[-1])["reads"] == want
        if node is None:
            return
        js = ("const c=require('child_process');"
              "const r=c.spawnSync(process.argv[1],['-I','-c',process.argv[2],"
              "process.argv[3],process.argv[4]],{encoding:'utf8'});"
              "process.exitCode=r.status??1;"
              "process.stdout.write(r.stdout||'');")
        g = world["grants"]
        g = g._replace(ro=g.ro + (
            os.path.realpath(node),
            str(Path(os.path.realpath(node)).parent.parent)))
        r = _confined(leerie, g, [node, "-e", js, sys.executable, DERIVE,
                                  str(ORCH), str(root)], record=record)
        assert r.returncode == 0, r.stderr
        assert json.loads(r.stdout.strip().splitlines()[-1])["reads"] == want
    _on_a_still_host(leerie, world, monkeypatch, root, body)
    if node is None:
        pytest.skip("no node on this host")


def test_the_record_reaches_pytest_xdist_workers(leerie, world, monkeypatch):
    pytest.importorskip("xdist")
    w = world["w"]
    (w / "pytest.ini").write_text("[pytest]\n")
    (w / "test_inner.py").write_text(
        "import json, sys\n"
        f"sys.path.insert(0, {str(ORCH)!r})\n"
        "import leerie\n"
        "from pathlib import Path\n"
        f"W = Path({str(w)!r})\n"
        "def test_derives_a():\n"
        "    assert leerie._reads_outside(W / 'st', tmp=False) == "
        "json.loads((W / 'want.json').read_text())\n"
        "def test_derives_b():\n"
        "    test_derives_a()\n")
    # Every file of `w` in place first: the derivation lists `w` too.
    (w / "want.json").write_text("[]")
    env = {**os.environ, "TMPDIR": str(w / "tmp"),
           "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("PYTHONPATH", None)

    def body(record: str, outside: list[str]) -> None:
        want = _reachable(outside, world["state_root"])
        (w / "want.json").write_text(json.dumps(want))
        r = _confined(leerie, world["grants"],
                      [sys.executable, "-m", "pytest", "-q", "-p",
                       "no:cacheprovider", "-n", "2", "test_inner.py"],
                      record=record, env=env, cwd=w)
        assert r.returncode == 0, r.stdout + r.stderr
        assert "2 passed" in r.stdout
    _on_a_still_host(leerie, world, monkeypatch, w / "st", body)


# --- no record a confined process could make or reach is accepted -----------

def _forge(world, rw: list[str], ro: list[str], where: Path) -> Path:
    """A record with its own correct digest, at `<where>/<run>/grants/`."""
    data = json.dumps({"run": RUN_ID, "rw": rw, "ro": ro}, sort_keys=True,
                      separators=(",", ":")).encode()
    d = where / RUN_ID / "grants"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{hashlib.sha256(data).hexdigest()}.json"
    p.write_bytes(data)
    return p


def test_a_record_the_process_could_write_is_refused(leerie, world):
    forged = _forge(world, ["/"], ["/", "/usr"], world["w"] / "forged")
    got = _derive(leerie, world, world["w"] / "st",
                  env={**os.environ,
                       leerie.GRANTS_RECORD_ENV: str(forged)})
    assert got.get("error") == "GrantScanError", got
    assert "is writable by this process" in got["message"]
    assert str(forged) in got["message"]


def test_a_record_kept_only_by_its_own_mode_is_refused(leerie, world):
    forged = _forge(world, [], ["/usr"], world["w"] / "forged")
    forged.chmod(0o444)
    got = _derive(leerie, world, world["w"] / "st",
                  env={**os.environ,
                       leerie.GRANTS_RECORD_ENV: str(forged)})
    assert got.get("error") == "GrantScanError", got
    assert "only by its own mode" in got["message"]


def test_another_runs_record_is_refused(leerie, world, monkeypatch):
    other = world["state_root"] / "runs" / "otherrun0002"
    other.mkdir()
    theirs = _publish(leerie, monkeypatch, other, world["grants"])
    ours = _publish(leerie, monkeypatch, world["run_dir"], world["grants"])
    # Named in place of this run's: in a run directory no grant reads.
    got = _derive(leerie, world, world["w"] / "st", record=ours,
                  env={**os.environ, leerie.GRANTS_RECORD_ENV: theirs})
    # The shim names its own record over an inherited one.
    assert "reads" in got, got
    r = _confined(
        leerie, world["grants"],
        [sys.executable, "-I", "-c",
         f"import os; os.environ[{leerie.GRANTS_RECORD_ENV!r}] = {theirs!r}\n"
         + DERIVE, str(ORCH), str(world["w"] / "st")], record=ours)
    got = json.loads(r.stdout.strip().splitlines()[-1])
    assert got.get("error") == "GrantScanError", got
    assert "cannot be read" in got["message"] and theirs in got["message"]


def test_a_record_whose_bytes_are_not_its_name_is_refused(leerie, world,
                                                          monkeypatch):
    """Kept from writing by the domain itself (a grant that only reads it),
    yet not what its name says."""
    record = Path(_publish(leerie, monkeypatch, world["run_dir"],
                           world["grants"]))
    bad = record.with_name("0" * 64 + ".json")
    bad.write_bytes(record.read_bytes())
    got = _derive(leerie, world, world["w"] / "st", record=str(bad))
    assert got.get("error") == "GrantScanError", got
    assert "does not hold what its name says" in got["message"]


# --- an unconfined process never reads one ----------------------------------

def test_an_unconfined_derivation_never_reads_a_record(leerie, world,
                                                       monkeypatch):
    root = world["w"] / "st"
    before = leerie._reads_outside(root, tmp=False)
    monkeypatch.setenv(leerie.GRANTS_RECORD_ENV,
                       str(world["w"] / "no-such-record.json"))
    assert leerie._reads_outside(root, tmp=False) == before


# --- the spawner writes it once; the shim names it ---------------------------

def test_confined_argv_publishes_the_shims_grants_once_isolated(
        leerie, world, monkeypatch):
    g = world["grants"]
    assert "--grants-record" not in leerie._confined_argv(
        g, ["true"], refusal_fd=None)
    assert not (world["run_dir"] / "grants").exists()
    monkeypatch.setattr(leerie, "_GRANTS_RECORD_RUN", world["run_dir"])
    monkeypatch.setenv(leerie.ISOLATE_ENV, "1")
    monkeypatch.setattr(leerie, "_egress_server", lambda: None)
    g = g._replace(egress=False)
    argv = leerie._confined_argv(g, ["true"], refusal_fd=None)
    path = Path(argv[argv.index("--grants-record") + 1])
    assert argv.index("--grants-record") < argv.index("--rw")
    assert path.parent == world["run_dir"] / "grants"
    data = path.read_bytes()
    assert path.name == hashlib.sha256(data).hexdigest() + ".json"
    rec = json.loads(data)
    assert rec == {"run": RUN_ID,
                   "rw": list(g.rw) + list(_shim().PRIVATE),
                   "ro": list(g.ro)}
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    # The same grants, the same record: nothing written again.
    mtime = path.stat().st_mtime_ns
    again = leerie._confined_argv(g, ["true"], refusal_fd=None)
    assert again[again.index("--grants-record") + 1] == str(path)
    assert path.stat().st_mtime_ns == mtime
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]


def test_the_shim_grants_and_names_its_record_and_passes_an_inherited_one(
        leerie, world, monkeypatch):
    record = _publish(leerie, monkeypatch, world["run_dir"], world["grants"])
    show = ("import os; v = os.environ.get(%r); "
            "print(v, open(v).read()[:7] if v else '')"
            % leerie.GRANTS_RECORD_ENV)
    r = _confined(leerie, world["grants"], [sys.executable, "-I", "-c", show],
                  record=record)
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == [record, '{"ro":[']
    # Passed no record, a nested shim leaves the variable as it came.
    name = ("import os; print(os.environ.get(%r))"
            % leerie.GRANTS_RECORD_ENV)
    r = _confined(leerie, world["grants"], [sys.executable, "-I", "-c", name],
                  env={**os.environ, leerie.GRANTS_RECORD_ENV: "/x/y.json"})
    assert r.returncode == 0, r.stderr
    assert r.stdout.split() == ["/x/y.json"]
    assert _shim().GRANTS_RECORD_ENV == leerie.GRANTS_RECORD_ENV


# --- the shim's own listings ------------------------------------------------

def test_the_root_pivot_raises_naming_root_when_it_cannot_list_it(
        monkeypatch):
    lk = _shim()
    monkeypatch.setattr(lk, "_mount", lambda *a, **k: 0)

    def denied(path):
        raise PermissionError(errno.EACCES, "Permission denied", path)
    monkeypatch.setattr(lk.os, "listdir", denied)
    with pytest.raises(lk.IsolationError) as e:
        lk.pivot_to_owned_root([], [], sandbox=False)
    assert e.value.step.startswith("list / to stage the new root")
    assert e.value.err == errno.EACCES


def test_the_sandbox_copy_raises_naming_a_directory_it_cannot_list(
        tmp_path):
    lk = _shim()
    src = tmp_path / "src"
    (src / "a" / "deep").mkdir(parents=True)
    (src / "b").mkdir()
    (src / "a").chmod(0o300)
    try:
        if os.access(src / "a", os.R_OK):
            pytest.skip("this user lists a 0300 directory (root)")
        with pytest.raises(lk.IsolationError) as e:
            lk._skeleton(str(src), str(tmp_path / "dst"))
    finally:
        (src / "a").chmod(0o700)
    assert f"list {src / 'a'} to copy {src}" in e.value.step
    assert e.value.err == errno.EACCES
    # Listable, every directory is copied and no file is.
    lk._skeleton(str(src), str(tmp_path / "dst2"))
    assert sorted(str(p.relative_to(tmp_path / "dst2"))
                  for p in (tmp_path / "dst2").rglob("*")) == [
        "a", "a/deep", "b"]
