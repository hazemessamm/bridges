import subprocess
import sys
import types
from typing import Literal

import pytest

import bridges
from bridges.core import describe_signature


def test_same_spec_gives_same_tag():
    assert bridges.Image().pip_install("numpy").tag == bridges.Image().pip_install("numpy").tag


def test_known_specs_keep_their_tags():
    # If this fails, every user's images rebuild. Update it only on purpose.
    assert bridges.Image(base="python:3.10-slim").tag == "bridges/img:468fafec2a0b"
    biopython = bridges.Image(base="python:3.10-slim").pip_install("biopython")
    assert biopython.tag == "bridges/img:76ce28f10374"


def test_platform_changes_the_tag():
    assert bridges.Image().tag != bridges.Image(platform="linux/amd64").tag


def test_builder_methods_return_a_new_image():
    base = bridges.Image()
    extended = base.pip_install("numpy")
    assert base.steps == ()
    assert extended.steps == ("RUN pip install --no-cache-dir numpy",)


def test_dockerfile_never_copies_code_in():
    dockerfile = bridges.Image().apt_install("git").pip_install("numpy").env(A="1").dockerfile()
    assert "COPY" not in dockerfile
    assert "ADD" not in dockerfile


def test_signature_kinds():
    def job(a: bridges.File, b: bridges.Files, c: Literal["x", "y"],
            d: int, e: float, f: bool, g: str, h):
        pass

    params = {p["name"]: p for p in describe_signature(job)}
    assert {name: p["kind"] for name, p in params.items()} == {
        "a": "file", "b": "files", "c": "enum", "d": "integer",
        "e": "number", "f": "boolean", "g": "string", "h": "json",
    }
    assert params["c"]["choices"] == ["x", "y"]


def test_required_unless_defaulted_or_optional():
    def job(a: int, b: int = 2, c: int | None = None):
        pass

    params = {p["name"]: p for p in describe_signature(job)}
    assert params["a"]["required"]
    assert not params["b"]["required"] and params["b"]["default"] == 2
    assert not params["c"]["required"] and params["c"]["kind"] == "integer"


def test_unresolvable_annotation_says_why():
    def job(x: "torch.Tensor"):  # noqa: F821 -- torch is deliberately not importable
        pass

    with pytest.raises(TypeError, match="cannot resolve a parameter annotation"):
        describe_signature(job)


def test_limits_are_kept_on_the_job_and_leave_the_tag_alone():
    image = bridges.Image(base="python:3.10-slim")

    @bridges.function(image=image, num_gpus=1, cpus=0.5, memory="2g", timeout=60)
    def job():
        pass

    assert job.job.resources == {"num_gpus": 1, "cpus": 0.5, "memory": "2g", "timeout": 60}
    # Limits apply at `docker run`, so they must not change what gets built.
    assert job.job.image.tag == "bridges/img:468fafec2a0b"


def test_negative_gpu_count_is_rejected():
    with pytest.raises(ValueError, match="num_gpus"):
        bridges.function(image=bridges.Image(), num_gpus=-1)


def test_remote_and_options_hand_their_settings_to_call(monkeypatch):
    import bridges.api

    seen = []

    def fake_call(fn, arguments, **settings):
        seen.append((fn.__name__, arguments, settings))
        return types.SimpleNamespace(result="done")

    monkeypatch.setattr(bridges.api, "call", fake_call)

    @bridges.function(image=bridges.Image())
    def job(n: int = 1):
        pass

    assert job.remote(n=2) == "done"
    assert job.options(mirror="s3://bucket/runs", cache=True).remote(n=3) == "done"
    assert seen == [
        ("job", {"n": 2}, {"check": True, "mirror": None, "cache": False}),
        ("job", {"n": 3}, {"check": True, "mirror": "s3://bucket/runs", "cache": True}),
    ]


def test_calling_the_function_still_runs_it_here():
    @bridges.function(image=bridges.Image())
    def double(n: int):
        return n * 2

    assert double(4) == 8


JOB_IN_MAIN = """
import bridges

@bridges.function(image=bridges.Image())
def add(a: int, b: int):
    return a + b

print(add.job.ref, add(1, 2))
"""


# A real interpreter per case: what Python sets on __main__ depends on how it
# was started, and that is the thing under test.
@pytest.mark.parametrize(
    "args, ref",
    [
        (["-m", "pkg.mod"], "pkg.mod:add"),
        (["pkg/mod.py"], "mod:add"),
        (["-c", JOB_IN_MAIN], "__main__:add"),
    ],
    ids=["python -m", "python script.py", "python -c"],
)
def test_a_job_in_the_file_python_runs_gets_a_ref_the_container_can_import(
    tmp_path, args, ref
):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").touch()
    (tmp_path / "pkg" / "mod.py").write_text(JOB_IN_MAIN)

    result = subprocess.run(
        [sys.executable, *args], cwd=tmp_path, capture_output=True, text=True
    )

    # The 3 shows decorating and calling it here work in every case, -c included.
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"{ref} 3"
