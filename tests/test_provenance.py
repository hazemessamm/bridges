import shutil
import subprocess

import pytest

from bridges import config, provenance


def test_changed_paths_names_renames_by_new_path_and_skips_our_runs(tmp_path):
    root = tmp_path.resolve()
    config.configure(runs=root / "runs")
    porcelain = "\n".join([
        " M a.py",
        "R  old.py -> new.py",
        "?? untracked.py",
        '?? "with space.py"',
        "?? runs/",
        "?? runs/abc/run.json",
    ])
    assert provenance._changed_paths(porcelain, root) == [
        "a.py", "new.py", "untracked.py", "with space.py",
    ]


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_git_records_the_commit_and_what_differs_from_it(tmp_path):
    root = tmp_path.resolve()

    def git(*args):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)

    git("init", "-q")
    (root / "a.py").write_text("a\n")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
        "commit", "-qm", "init")
    clean = provenance._git(root)
    assert len(clean["sha"]) == 40
    assert clean["dirty"] is False

    (root / "a.py").write_text("changed\n")
    dirty = provenance._git(root)
    assert dirty["dirty"] is True
    assert dirty["dirty_paths"] == ["a.py"]


def test_git_outside_a_checkout_is_none(tmp_path):
    assert provenance._git(tmp_path) is None
