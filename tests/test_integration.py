"""Real runs in Docker: build, run, collect. Skipped when no daemon is running."""

import shutil
import subprocess
import threading
import time

import pytest

import bridges
from tests.jobs import explode, hog, limits, slow, word_count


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


def test_limits_reach_the_container():
    # cgroup v2: cpu.max is "<quota> <period>", so half a CPU is half the period.
    assert limits.remote() == {"cpu.max": "50000 100000", "memory.max": str(256 * 1024 * 1024)}


def container_exists(run_id: str) -> bool:
    found = subprocess.run(["docker", "ps", "-aq", "--filter", f"name=bridges-{run_id}"],
                           capture_output=True, text=True)
    return bool(found.stdout.strip())


def test_a_job_over_its_memory_limit_is_killed():
    run = bridges.call(hog, {})
    assert run.status == "failed"
    # 128 + SIGKILL: the kernel killed it, so the job itself reported nothing.
    assert run.exit_code == 137
    assert run.error == "ran out of memory (limit 64m)"
    assert not container_exists(run.run_id)


def test_remote_says_why_a_job_was_killed():
    with pytest.raises(bridges.JobFailed, match="ran out of memory"):
        hog.remote()


def test_a_job_past_its_timeout_is_killed():
    run = bridges.call(slow, {})
    assert run.exit_code == 137
    assert run.error == "timed out after 5s"
    assert "[bridges] container killed: timed out after 5s" in run.log
    assert not container_exists(run.run_id)


def test_a_container_killed_from_outside():
    runs = []
    caller = threading.Thread(target=lambda: runs.append(bridges.call(slow, {})))
    caller.start()

    # Kill it as soon as it is running, well inside its 5s timeout.
    deadline = time.time() + 60
    while time.time() < deadline:
        running = subprocess.run(["docker", "ps", "-q", "--filter", "name=bridges-"],
                                 capture_output=True, text=True).stdout.split()
        if running:
            subprocess.run(["docker", "kill", *running], capture_output=True)
            break
        time.sleep(0.1)
    caller.join()

    assert runs[0].exit_code == 137
    assert runs[0].error == "killed from outside bridges, e.g. by docker kill"
