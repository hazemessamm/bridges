import json
import re
import shutil
import sys
from dataclasses import replace

import pytest

from bridges import api, cli, config, executor, provenance, store
from examples.fasta_stats import fasta_stats


@pytest.mark.parametrize("kind, raw, expected", [
    ("integer", "3", 3),
    ("number", "0.5", 0.5),
    ("boolean", "yes", True),
    ("boolean", "Off", False),
    ("json", '{"a": [1]}', {"a": [1]}),
    ("files", "a.fa,b.fa", ["a.fa", "b.fa"]),
])
def test_flag_values_convert_to_the_parameter_kind(kind, raw, expected):
    assert cli._PARSERS[kind](raw) == expected


def run_cli(monkeypatch, *argv):
    """Run the CLI and return what it exited with."""
    monkeypatch.setattr(sys, "argv", ["bridges", *argv])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    return exited.value.code


@pytest.mark.parametrize("job, flags, message", [
    ("examples.fasta_stats:fasta_stats", ["--fasta", "a.fa", "--min-length", "abc"],
     "argument --min-length: invalid int value: 'abc'"),
    ("examples.kmer_profile:kmer_profile", ["--fastas", "a.fa", "--min-similarity", "high"],
     "argument --min-similarity: invalid float value: 'high'"),
    ("examples.kmer_profile:kmer_profile", ["--fastas", "a.fa", "--write-matrix", "ture"],
     "argument --write-matrix: invalid boolean value: 'ture'"),
])
def test_a_bad_flag_value_is_a_usage_error(monkeypatch, capsys, job, flags, message):
    assert run_cli(monkeypatch, "run", job, *flags) == 2
    assert message in capsys.readouterr().err
    assert store.recent() == []


def test_a_missing_required_flag_is_named_as_a_flag(monkeypatch):
    code = run_cli(monkeypatch, "run", "examples.fasta_stats:fasta_stats")
    assert code == "missing required argument: --fasta"


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs the docker command")
def test_run_with_the_daemon_down_says_so_and_creates_nothing(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "unix:///nonexistent/docker.sock")
    code = run_cli(monkeypatch, "run", "examples.fasta_stats:fasta_stats",
                   "--fasta", "examples/sample.fa")
    assert code == "cannot reach the Docker daemon; is Docker running?"
    assert store.recent() == []


def test_logs_of_an_unknown_run(monkeypatch):
    assert run_cli(monkeypatch, "logs", "nope") == "no such run: nope"


def provenance_output(monkeypatch, capsys, run_id) -> str:
    monkeypatch.setattr(sys, "argv", ["bridges", "provenance", run_id])
    cli.main()
    return capsys.readouterr().out


def shown(output: str, label: str) -> str:
    """The value `bridges provenance` prints beside ``label``."""
    return re.search(rf"^  {label}\s+(.+)$", output, re.MULTILINE).group(1)


def test_provenance_shows_the_limits_a_run_had(monkeypatch, capsys):
    job = replace(fasta_stats.job, cpus=2, memory="512m", timeout=60)
    run_id = store.create(job.ref, {})
    provenance.write(job, store.run_dir(run_id))

    output = provenance_output(monkeypatch, capsys, run_id)
    assert shown(output, "gpus") == "none"
    assert shown(output, "cpus") == "2"
    assert shown(output, "memory") == "512m"
    assert shown(output, "timeout") == "60s"


def test_provenance_of_a_run_recorded_before_limits_existed(monkeypatch, capsys):
    run_id = store.create(fasta_stats.job.ref, {})
    record = provenance.describe(fasta_stats.job)
    record["resources"] = {"gpu": "A100", "timeout": 600}
    (store.run_dir(run_id) / provenance.FILENAME).write_text(json.dumps(record))

    output = provenance_output(monkeypatch, capsys, run_id)
    assert shown(output, "gpus") == "A100"
    assert shown(output, "cpus") == "no limit"
    assert shown(output, "memory") == "no limit"
    assert shown(output, "timeout") == "600s"


def test_run_of_a_cached_job_says_so_and_needs_no_docker(monkeypatch, capsys):
    monkeypatch.setattr(executor, "require_docker", lambda: None)
    run_id, _, _ = api.stage(fasta_stats.job, {"fasta": "examples/sample.fa"}, cache=True)
    store.update(run_id, status="succeeded")
    store.cache_run(store.get(run_id)["cache_key"], run_id)
    (store.run_dir(run_id) / "result.json").write_text('{"alpha_1": {"length": 38}}')

    def docker_down():
        raise RuntimeError("cannot reach the Docker daemon; is Docker running?")

    monkeypatch.setattr(executor, "require_docker", docker_down)
    # --cache is global, so it goes before `run`, like --mirror.
    code = run_cli(monkeypatch, "--cache", "run", "examples.fasta_stats:fasta_stats",
                   "--fasta", "examples/sample.fa")

    output = capsys.readouterr().out
    assert code == 0
    assert f"[bridges] cached: run {run_id} from " in output
    assert '"alpha_1"' in output
