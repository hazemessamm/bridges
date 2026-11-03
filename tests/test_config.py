import threading
import uuid
from pathlib import Path

import pytest

import bridges
from bridges import config


def unique_name() -> str:
    """A fresh top-level module name, so imports never hit a cached module."""
    return f"pkg_{uuid.uuid4().hex[:8]}"


def make_module(root: Path, dotted: str, package: bool = False) -> None:
    """Write an importable module, or a package if ``package``, at ``dotted`` under ``root``."""
    *parents, last = dotted.split(".")
    directory = root
    for part in parents:
        directory = directory / part
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").touch()
    if package:
        (directory / last).mkdir(parents=True, exist_ok=True)
        (directory / last / "__init__.py").write_text("def f(): pass\n")
    else:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{last}.py").write_text("def f(): pass\n")


@pytest.mark.parametrize("layout, package", [
    ("{top}", False),          # a top-level module
    ("{top}.sub.mod", False),  # a module two packages deep
    ("{top}", True),           # a package itself
    ("{top}.sub", True),       # a nested package
])
def test_import_root_climbs_out_of_the_package(tmp_path, monkeypatch, layout, package):
    dotted = layout.format(top=unique_name())
    make_module(tmp_path, dotted, package)
    monkeypatch.syspath_prepend(str(tmp_path))
    assert config.import_root(f"{dotted}:f") == tmp_path.resolve()


def test_import_root_of_a_src_layout(tmp_path, monkeypatch):
    dotted = f"{unique_name()}.mod"
    make_module(tmp_path / "src", dotted)
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    assert config.import_root(f"{dotted}:f") == (tmp_path / "src").resolve()


def test_import_root_reports_a_namespace_package(tmp_path, monkeypatch):
    name = unique_name()
    (tmp_path / name).mkdir()
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(RuntimeError, match="namespace package"):
        config.import_root(f"{name}:f")


def test_mount_widens_what_is_visible_but_not_where_imports_come_from(tmp_path, monkeypatch):
    project = tmp_path / "project"
    dotted = f"{unique_name()}.mod"
    make_module(project / "src", dotted)
    monkeypatch.syspath_prepend(str(project / "src"))
    ref = f"{dotted}:f"

    assert config.mount_root(ref) == config.import_root(ref)
    config.configure(mount=project)
    assert config.mount_root(ref) == project.resolve()
    assert config.import_root(ref) == (project / "src").resolve()


def test_runs_dir_precedence(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_OVERRIDES", {})
    monkeypatch.chdir(tmp_path)
    assert config.runs_dir() == (tmp_path / "runs").resolve()

    monkeypatch.setenv("BRIDGES_RUNS", str(tmp_path / "from-env"))
    assert config.runs_dir() == (tmp_path / "from-env").resolve()

    config.configure(runs=tmp_path / "from-configure")
    assert config.runs_dir() == (tmp_path / "from-configure").resolve()


def test_mirror_precedence(monkeypatch):
    assert config.mirror_url() is None

    monkeypatch.setenv("BRIDGES_MIRROR", "s3://env")
    assert config.mirror_url() == "s3://env"

    config.configure(mirror="s3://process")
    assert config.mirror_url() == "s3://process"

    with bridges.defaults(mirror="s3://block"):
        assert config.mirror_url() == "s3://block"
    assert config.mirror_url() == "s3://process"


def test_mirror_url_is_kept_as_written():
    # Path("s3://bucket/runs") would collapse the "//".
    config.configure(mirror="s3://bucket/runs")
    assert config.mirror_url() == "s3://bucket/runs"


def test_blocks_nest_and_restore_even_after_an_error():
    with bridges.defaults(mirror="s3://outer"):
        with bridges.defaults(mirror="s3://inner"):
            assert config.mirror_url() == "s3://inner"
        assert config.mirror_url() == "s3://outer"

    with pytest.raises(RuntimeError):
        with bridges.defaults(mirror="s3://failing"):
            raise RuntimeError
    assert config.mirror_url() is None


def test_defaults_needs_a_mirror():
    with pytest.raises(TypeError):
        with bridges.defaults():
            pass


def test_each_thread_sees_only_its_own_block():
    seen = {}
    both_inside = threading.Barrier(2)

    def worker(name):
        with bridges.defaults(mirror=f"s3://{name}"):
            both_inside.wait()
            seen[name] = config.mirror_url()

    threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert seen == {"a": "s3://a", "b": "s3://b"}
    assert config.mirror_url() is None
