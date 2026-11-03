import sys

import pytest

from bridges import cli, config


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
    assert not config.runs_dir().exists()


def test_a_missing_required_flag_is_named_as_a_flag(monkeypatch):
    code = run_cli(monkeypatch, "run", "examples.fasta_stats:fasta_stats")
    assert code == "missing required argument: --fasta"


def test_logs_of_an_unknown_run(monkeypatch):
    assert run_cli(monkeypatch, "logs", "nope") == "no such run: nope"
