"""`_check_run_layout` refuses a resume of an old flat-layout run dir."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "orchestrator"))
import leerie  # noqa: E402
import pytest  # noqa: E402


def test_flat_layout_dies_naming_version(tmp_path):
    (tmp_path / "worktrees").mkdir()
    with pytest.raises(SystemExit):
        leerie._check_run_layout(tmp_path, {"leerie_version": "1.2.3"})


def test_new_layout_and_empty_pass(tmp_path):
    leerie._check_run_layout(tmp_path, {})
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo.a").mkdir()
    leerie._check_run_layout(tmp_path, {})
