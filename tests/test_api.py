import sys
import types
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
    run_id, arguments, _ = api.stage(align.job, {"reads": reads})

    assert arguments == {"reads": "inputs/reads/reads.fa", "references": None, "min_score": 30}
    assert (store.run_dir(run_id) / arguments["reads"]).read_text() == reads.read_text()


def test_stage_takes_a_list_for_many_files(reads, tmp_path):
    other = tmp_path / "other.fa"
    other.write_text(">o\nAAAA\n")

    _, arguments, _ = api.stage(align.job, {"reads": reads, "references": [reads, other]})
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


def test_remote_refuses_a_job_with_no_file_to_import(monkeypatch):
    # A REPL, notebook or `python -c`: __main__ has no spec and no file.
    monkeypatch.setitem(sys.modules, "__main__", types.ModuleType("__main__"))

    def add(a: int, b: int):
        return a + b

    add.__module__ = "__main__"
    add = bridges.function(image=bridges.Image())(add)

    with pytest.raises(RuntimeError, match="no file for the container to import"):
        add.remote(a=1, b=2)
    assert no_run_was_created()


def test_get_run_of_an_unknown_id_is_none():
    assert bridges.get_run("nope") is None


def test_run_lists_its_outputs_and_refuses_to_escape_them(reads):
    run_id, _, _ = api.stage(align.job, {"reads": reads})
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


def docker_down():
    raise RuntimeError("cannot reach the Docker daemon; is Docker running?")


def test_a_cached_run_is_returned_without_creating_anything(reads, monkeypatch):
    run_id, _, from_cache = api.stage(align.job, {"reads": reads}, cache=True)
    assert not from_cache
    store.update(run_id, status="succeeded")
    store.cache_run(store.get(run_id)["cache_key"], run_id)

    # A hit needs no Docker: its result is already on disk.
    monkeypatch.setattr(api.executor, "require_docker", docker_down)
    assert api.stage(align.job, {"reads": reads}, cache=True) == (run_id, None, True)
    assert [record["id"] for record in store.recent()] == [run_id]


def test_a_run_that_did_not_succeed_is_not_reused(reads):
    first, _, _ = api.stage(align.job, {"reads": reads}, cache=True)
    second, _, from_cache = api.stage(align.job, {"reads": reads}, cache=True)
    assert not from_cache
    assert second != first


def test_without_cache_a_finished_run_is_not_reused(reads):
    first, _, _ = api.stage(align.job, {"reads": reads})
    store.update(first, status="succeeded")
    second, _, from_cache = api.stage(align.job, {"reads": reads})
    assert not from_cache
    assert second != first
