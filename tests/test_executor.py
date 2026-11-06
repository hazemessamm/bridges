import shutil
from dataclasses import replace

import pytest

import bridges
from bridges import config, executor, store
from examples.fasta_stats import fasta_stats

needs_docker_command = pytest.mark.skipif(
    shutil.which("docker") is None, reason="needs the docker command"
)


def flags(job) -> list:
    """The resource flags in the `docker run` line for ``job``."""
    command = executor._docker_command(job, "abc123", gpu_ids=[])
    return [arg for arg in command if arg.startswith(("--cpus", "--memory"))]


def test_limits_become_docker_flags():
    job = replace(fasta_stats.job, cpus=2, memory="512m")
    assert flags(job) == ["--cpus=2", "--memory=512m"]


def test_no_limits_means_no_flags():
    assert flags(fasta_stats.job) == []


def test_fractional_cpus():
    assert flags(replace(fasta_stats.job, cpus=0.5)) == ["--cpus=0.5"]


def test_require_docker_without_docker(monkeypatch):
    monkeypatch.setattr(executor.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="no `docker` on PATH"):
        executor.require_docker()


@needs_docker_command
def test_require_docker_with_the_daemon_down(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent/docker.sock")
    with pytest.raises(RuntimeError, match="is Docker running"):
        executor.require_docker()


@needs_docker_command
def test_no_run_is_created_while_the_daemon_is_down(monkeypatch, tmp_path):
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent/docker.sock")
    fasta = tmp_path / "in.fa"
    fasta.write_text(">a\nMKV\n")

    with pytest.raises(RuntimeError, match="is Docker running"):
        bridges.call(fasta_stats, {"fasta": fasta})
    assert store.recent() == []


def test_a_timeout_is_named_without_asking_docker():
    assert executor._why_killed(fasta_stats.job, "abc123", timed_out=True) == "timed out after 300s"


@needs_docker_command
def test_an_unconfirmed_kill_names_the_likely_cause():
    # No such container, so Docker confirms nothing: the case CI hits.
    with_limit = replace(fasta_stats.job, memory="64m")
    assert (executor._why_killed(with_limit, "no-such-run", timed_out=False)
            == "ran out of memory (limit 64m), or was stopped by docker kill")
    assert (executor._why_killed(fasta_stats.job, "no-such-run", timed_out=False)
            == "killed from outside bridges, e.g. by docker kill")
