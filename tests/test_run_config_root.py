"""The run-config root and the repository are read separately.

DESIGN §6 *The workspace*; IMPLEMENTATION §0.5 *Stage 2: the bound
repository*.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from tests.source_calls import call_offsets


def test_no_site_takes_the_working_directory_as_a_repository(leerie):
    """The one `Path(os.getcwd())`-shaped read is `_run_config_root`."""
    src = Path(leerie.__file__).read_text()
    assert not call_offsets(src, "Path", "os.getcwd()")
    assert src.count("Path.cwd()") == 1
    assert "Path.cwd()" in inspect.getsource(leerie._run_config_root)


def test_with_one_repository_its_leerie_toml_sets_run_knobs(
        leerie, tmp_path, monkeypatch):
    monkeypatch.delenv("LEERIE_MAX_PARALLEL", raising=False)
    (tmp_path / "leerie.toml").write_text("max_parallel = 3\n")
    monkeypatch.chdir(tmp_path)
    assert leerie.resolve_max_parallel(leerie._run_config_root(), None) == 3


def test_with_several_a_repository_file_sets_only_its_own_commands(
        leerie, tmp_path, monkeypatch):
    monkeypatch.setenv("LEERIE_REPO_ALIASES", "svc-a,svc-b")
    monkeypatch.delenv("LEERIE_REPO_ALIAS", raising=False)
    monkeypatch.delenv("LEERIE_MAX_PARALLEL", raising=False)
    for alias, n in (("svc-a", 3), ("svc-b", 4)):
        (tmp_path / alias / ".leerie").mkdir(parents=True)
        (tmp_path / alias / "leerie.toml").write_text(f"max_parallel = {n}\n")
        (tmp_path / alias / ".leerie" / "config.toml").write_text(
            f'test = "make test-{alias}"\n')
    monkeypatch.chdir(tmp_path)
    assert (leerie.resolve_max_parallel(leerie._run_config_root(), None)
            == leerie.DEFAULT_CAPS["max_parallel"])
    st = leerie.State(tmp_path / "state", "r1",
                      repo_root=leerie._run_config_root())
    try:
        st.data = {"repos": {a: {"root": str(tmp_path / a)}
                             for a in ("svc-a", "svc-b")}}
        for alias in ("svc-a", "svc-b"):
            with leerie._bound_repo(alias):
                assert (leerie.resolve_blt(st.repo_root)["test"]
                        == f"make test-{alias}")
    finally:
        st.release_lock()


def test_a_declared_node_heap_is_read_from_every_repository(
        leerie, tmp_path, monkeypatch):
    """The heap is repository content: the directory holding several
    repositories declares none, so each root is scanned and the largest
    sizes the ceiling."""
    heaps = {"svc-a": 4096, "svc-b": 8192}
    for alias, mb in heaps.items():
        (tmp_path / alias).mkdir()
        (tmp_path / alias / "package.json").write_text(
            '{"scripts": {"test": "NODE_OPTIONS=--max-old-space-size='
            f'{mb} vitest run"}}}}')
        (tmp_path / alias / ".leerie").mkdir()
        (tmp_path / alias / ".leerie" / "config.toml").write_text(
            'test = "npm run test"\n')
    monkeypatch.delenv(leerie.WORKER_MEMORY_MAX_ENV, raising=False)
    monkeypatch.setattr(leerie, "_auto_worker_memory_max",
                        lambda *_a, **_k: 6 * 1024**3)
    monkeypatch.setattr(leerie, "_cgroup_slice_info", lambda: None)
    caps = {"max_parallel": 2}
    try:
        leerie._resolve_memory_caps(
            caps, tmp_path / "svc-b", tmp_path / "svc-a")
        assert caps["worker_memory_max_bytes"] == (
            8192 * 1024**2 + leerie._NODE_HEAP_HEADROOM_BYTES)
    finally:
        leerie._configure_cpu_share(1)
