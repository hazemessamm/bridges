from pathlib import Path

import pytest

import bridges
from bridges import api, config, store


@bridges.function(image=bridges.Image())
def align(reads: bridges.File, references: bridges.Files = None, min_score: int = 30):
    """Never run: only its signature is used."""


@pytest.fixture(autouse=True)
def docker_is_available(monkeypatch):
    """These tests are about staging; test_executor checks the Docker check."""
    monkeypatch.setattr(api.executor, "require_docker", lambda: None)


@pytest.fixture
def reads(tmp_path):
    path = tmp_path / "reads.fa"
    path.write_text(">r\nACGT\n")
    return path


def no_run_was_created() -> bool:
    runs = config.runs_dir()
    return not runs.exists() or not any(runs.iterdir())


def test_stage_copies_files_and_fills_in_defaults(reads):
    run_id, arguments = api.stage(align.job, {"reads": reads})

    assert arguments == {"reads": "inputs/reads/reads.fa", "references": None, "min_score": 30}
    assert (store.run_dir(run_id) / arguments["reads"]).read_text() == reads.read_text()


def test_stage_takes_a_list_for_many_files(reads, tmp_path):
    other = tmp_path / "other.fa"
    other.write_text(">o\nAAAA\n")

    _, arguments = api.stage(align.job, {"reads": reads, "references": [reads, other]})
    assert arguments["references"] == ["inputs/references/reads.fa", "inputs/references/other.fa"]


def test_missing_required_argument():
    with pytest.raises(api.ArgumentError, match="missing required argument: reads") as caught:
        api.stage(align.job, {})
    # The CLI names the flag instead of the parameter.
    assert caught.value.render("--reads") == "missing required argument: --reads"
    assert no_run_was_created()


def test_missing_file():
    with pytest.raises(FileNotFoundError, match="no such file"):
        api.stage(align.job, {"reads": "does-not-exist.fa"})
    assert no_run_was_created()


def test_unknown_argument(reads):
    with pytest.raises(TypeError, match="unexpected argument.*colour"):
        api.stage(align.job, {"reads": reads, "colour": "red"})
    assert no_run_was_created()


def test_two_files_for_a_single_file_parameter(reads):
    with pytest.raises(api.ArgumentError, match="takes one file, got 2"):
        api.stage(align.job, {"reads": [reads, reads]})
    assert no_run_was_created()


def test_get_run_of_an_unknown_id_is_none():
    assert bridges.get_run("nope") is None


def test_run_lists_its_outputs_and_refuses_to_escape_them(reads):
    run_id, _ = api.stage(align.job, {"reads": reads})
    outputs = store.run_dir(run_id) / "outputs"
    (outputs / "sub").mkdir()
    (outputs / "sub" / "a.txt").write_text("a")
    (outputs / "b.txt").write_text("b")

    run = bridges.get_run(run_id)
    assert [p.relative_to(outputs).as_posix() for p in run.outputs] == ["b.txt", "sub/a.txt"]
    assert run.output("sub/a.txt").read_text() == "a"
    assert run.output("../run.json") is None


def test_job_failed_with_a_blank_error_still_has_a_message():
    run = api.Run(run_id="r1", job_ref="m:f", status="failed", result=None,
                  error="  \n", directory=Path("."))
    assert str(api.JobFailed(run)) == "m:f failed (run r1)"
