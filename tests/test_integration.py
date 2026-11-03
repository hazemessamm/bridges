"""Real runs in Docker: build, run, collect. Skipped when no daemon is running."""

import shutil
import subprocess

import pytest

import bridges
from tests.jobs import explode, word_count


def docker_is_running() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True).returncode == 0


pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not docker_is_running(), reason="needs a running Docker daemon"),
]


def test_a_run_returns_its_result_outputs_and_record(tmp_path):
    text = tmp_path / "text.txt"
    text.write_text("a b b c c c\n")

    run = bridges.call(word_count, {"text": text})

    assert run.ok, run.log
    assert run.result == {"c": 3, "b": 2}
    assert [p.name for p in run.outputs] == ["counts.txt"]
    assert "counted 6 words" in run.log
    assert run.provenance["image"]["tag"] == word_count.job.image.tag


def test_remote_raises_with_the_job_error():
    with pytest.raises(bridges.JobFailed, match="ValueError: kaboom"):
        explode.remote(reason="kaboom")
