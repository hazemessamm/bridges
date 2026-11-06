import hashlib
import importlib
import os
import time
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

import bridges
from bridges import api, caching, config, store


@bridges.function(image=bridges.Image())
def compare(fastas: bridges.Files, k: int = 3, options: dict = None):
    """Never run: only its signature is used."""


@bridges.function(image=bridges.Image())
def other(fastas: bridges.Files, k: int = 3, options: dict = None):
    """Same signature as compare, different job."""


def key(values: dict, files: dict | None = None, job=compare.job) -> str:
    return caching.key(job, values, files or {})


def write(path: Path, text: str, age_seconds: int = 3600) -> Path:
    """Write a file whose modification time is ``age_seconds`` in the past.

    Old by default, so the cache trusts and remembers it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    mtime_ns = time.time_ns() - age_seconds * 1_000_000_000
    os.utime(path, ns=(mtime_ns, mtime_ns))
    return path


def test_equal_inputs_give_equal_keys():
    assert key({"k": 2, "options": {"a": 1, "b": 2}}) == key({"options": {"b": 2, "a": 1}, "k": 2})


def test_leaving_an_argument_out_equals_passing_its_default():
    assert key({}) == key({"k": 3})


@pytest.mark.parametrize("left, right", [
    ({"k": 2}, {"k": 4}),
    ({"k": 1}, {"k": "1"}),
    ({"options": {"a": "x:y"}}, {"options": {"a": "x", "y": None}}),
])
def test_different_arguments_give_different_keys(left, right):
    assert key(left) != key(right)


def test_the_job_and_its_image_are_part_of_the_key():
    assert key({}) != key({}, job=other.job)
    newer_image = replace(compare.job, image=compare.job.image.pip_install("numpy"))
    assert key({}) != key({}, job=newer_image)


def test_files_are_keyed_by_name_and_contents_not_by_path(tmp_path):
    here = write(tmp_path / "laptop" / "a.fa", ">s\nACGT\n")
    elsewhere = write(tmp_path / "server" / "data" / "a.fa", ">s\nACGT\n")
    edited = write(tmp_path / "edited" / "a.fa", ">s\nACGA\n")
    renamed = write(tmp_path / "renamed" / "b.fa", ">s\nACGT\n")

    assert key({}, {"fastas": [here]}) == key({}, {"fastas": [elsewhere]})
    assert key({}, {"fastas": [here]}) != key({}, {"fastas": [edited]})
    # Jobs can depend on the name: kmer_profile labels sequences with it.
    assert key({}, {"fastas": [here]}) != key({}, {"fastas": [renamed]})
    assert key({}, {"fastas": [here, renamed]}) != key({}, {"fastas": [renamed, here]})


def test_a_large_file_is_hashed_whole(tmp_path):
    data = b"ACGT" * 1_000_000
    path = tmp_path / "big.fa"
    path.write_bytes(data)
    assert caching._read_sha256(path) == hashlib.sha256(data).hexdigest()


@pytest.fixture
def reads(monkeypatch, tmp_path) -> list:
    """Every input file a test wrote whose contents get read while computing a key.

    The project's own .py files are read too, as the job's code; they are left
    out, so these tests count only their own inputs.
    """
    seen = []
    real = caching._read_sha256

    def recording(path):
        if tmp_path in path.parents:
            seen.append(path)
        return real(path)

    monkeypatch.setattr(caching, "_read_sha256", recording)
    return seen


def test_an_unchanged_file_is_read_only_once(tmp_path, reads):
    path = write(tmp_path / "a.fa", ">s\nACGT\n")
    first = key({}, {"fastas": [path]})
    assert key({}, {"fastas": [path]}) == first
    assert reads == [path]


def test_an_edited_file_is_read_again(tmp_path, reads):
    path = write(tmp_path / "a.fa", ">s\nACGT\n")
    first = key({}, {"fastas": [path]})
    write(path, ">s\nACGTACGT\n")
    assert key({}, {"fastas": [path]}) != first
    assert reads == [path, path]


def test_touching_a_file_rereads_it_but_keeps_its_key(tmp_path, reads):
    path = write(tmp_path / "a.fa", ">s\nACGT\n")
    first = key({}, {"fastas": [path]})
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert key({}, {"fastas": [path]}) == first
    assert reads == [path, path]


def test_a_damaged_record_only_means_reading_again(tmp_path, reads):
    path = write(tmp_path / "a.fa", ">s\nACGT\n")
    first = key({}, {"fastas": [path]})
    (config.runs_dir() / caching._RECORD).write_text('{"half": ')
    assert key({}, {"fastas": [path]}) == first
    assert reads == [path, path]


def test_stage_records_the_key(tmp_path, monkeypatch):
    monkeypatch.setattr(api.executor, "require_docker", lambda: None)
    fasta = write(tmp_path / "a.fa", ">s\nACGT\n")

    first, _, _ = api.stage(compare.job, {"fastas": [fasta]}, cache=True)
    second, _, _ = api.stage(compare.job, {"fastas": [str(fasta)], "k": 3}, cache=True)

    assert store.get(first)["cache_key"] == store.get(second)["cache_key"]
    assert store.get(first)["cache_key"] == key({}, {"fastas": [fasta]})


def test_a_freshly_changed_file_is_not_remembered(tmp_path, reads):
    path = write(tmp_path / "a.fa", ">s\nACGT\n", age_seconds=0)
    first = key({}, {"fastas": [path]})
    assert key({}, {"fastas": [path]}) == first
    assert reads == [path, path]
    assert str(path) not in (store.read_json(config.runs_dir() / caching._RECORD) or {})


def test_a_rewrite_within_the_same_timestamp_tick_is_noticed(tmp_path):
    # On FAT's 2-second timestamps, two quick writes can share a modification time.
    path = write(tmp_path / "a.fa", ">s\nACGT\n", age_seconds=0)
    first = key({}, {"fastas": [path]})
    same_tick = path.stat().st_mtime_ns
    path.write_text(">s\nTTTT\n")
    os.utime(path, ns=(same_tick, same_tick))
    assert key({}, {"fastas": [path]}) != first


def test_without_cache_no_key_is_computed_or_recorded(tmp_path, monkeypatch, reads):
    monkeypatch.setattr(api.executor, "require_docker", lambda: None)
    fasta = write(tmp_path / "a.fa", ">s\nACGT\n")
    run_id, _, _ = api.stage(compare.job, {"fastas": [fasta]})
    assert "cache_key" not in store.get(run_id)
    assert reads == []


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A throwaway project: a job module that imports a helper module.

    The package name is fresh each time, so no earlier import is reused.
    """
    name = f"proj_{uuid.uuid4().hex[:8]}"
    root = tmp_path / "project"
    write(root / name / "__init__.py", "")
    write(root / name / "helpers.py", 'GREETING = "hello"\n')
    write(root / name / "jobs.py", (
        "import bridges\n"
        f"from {name}.helpers import GREETING\n\n\n"
        "@bridges.function(image=bridges.Image())\n"
        "def hello():\n"
        "    return GREETING\n"
    ))
    monkeypatch.syspath_prepend(str(root))
    job = importlib.import_module(f"{name}.jobs").hello.job
    return root, root / name, job


def test_editing_a_helper_module_changes_the_key(project):
    root, package, job = project
    before = caching.key(job, {}, {})
    write(package / "helpers.py", 'GREETING = "goodbye"\n')
    assert caching.key(job, {}, {}) != before


def test_a_new_python_file_changes_the_key(project):
    root, package, job = project
    before = caching.key(job, {}, {})
    write(package / "more.py", "x = 1\n")
    assert caching.key(job, {}, {}) != before


def test_files_that_are_not_python_do_not_change_the_key(project):
    root, package, job = project
    before = caching.key(job, {}, {})
    write(root / "notes.txt", "edited\n")
    assert caching.key(job, {}, {}) == before


def test_virtual_environments_and_hidden_directories_are_not_code(project):
    root, package, job = project
    before = caching.key(job, {}, {})
    write(root / ".venv" / "lib" / "installed.py", "x = 1\n")
    write(root / "env" / "pyvenv.cfg", "home = /usr/bin\n")
    write(root / "env" / "lib" / "installed.py", "x = 1\n")
    write(root / ".git" / "hooks" / "hook.py", "x = 1\n")

    assert caching.key(job, {}, {}) == before
    assert sorted(p.relative_to(root).as_posix() for p in caching._code_files(root)) == [
        f"{package.name}/__init__.py", f"{package.name}/helpers.py", f"{package.name}/jobs.py",
    ]
