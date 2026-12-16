from pathlib import Path

import pytest

fsspec = pytest.importorskip("fsspec")
from fsspec.implementations.local import LocalFileSystem  # noqa: E402

from bridges import mirror, store  # noqa: E402


@pytest.fixture
def finished_run():
    run_id = store.create("pkg.mod:fn", {})
    store.update(run_id, status="succeeded")
    outputs = store.run_dir(run_id) / "outputs"
    (outputs / "nested").mkdir()
    (outputs / "nested" / "model.bin").write_bytes(b"weights")
    # An output that happens to share the record's name.
    (outputs / "run.json").write_text("{}")
    return run_id


def files_under(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_push_copies_the_whole_run(finished_run, tmp_path):
    assert mirror.push(finished_run, str(tmp_path / "mirror"), on_log=lambda line: None)

    copy = tmp_path / "mirror" / finished_run
    assert files_under(copy) == files_under(store.run_dir(finished_run))
    assert store.get(finished_run)["mirror"] == str(copy)


def test_the_record_is_uploaded_last(finished_run, tmp_path, monkeypatch):
    uploaded = []

    class RecordingFileSystem(LocalFileSystem):
        def put_file(self, lpath, rpath, **kwargs):
            uploaded.append(Path(rpath).relative_to(tmp_path).as_posix())
            return super().put_file(lpath, rpath, **kwargs)

    monkeypatch.setattr(
        fsspec.core, "url_to_fs", lambda url: (RecordingFileSystem(skip_instance_cache=True), url)
    )
    mirror.upload(store.run_dir(finished_run), str(tmp_path / finished_run))

    # run.json goes last: copied earlier, it would mark a half-finished upload complete.
    assert uploaded[-1] == f"{finished_run}/run.json"
    assert f"{finished_run}/run.json" not in uploaded[:-1]
    assert f"{finished_run}/outputs/run.json" in uploaded[:-1]


def test_a_failed_upload_is_recorded_without_failing_the_run(finished_run):
    messages = []
    assert not mirror.push(finished_run, "nosuchprotocol://bucket", on_log=messages.append)

    record = store.get(finished_run)
    assert record["status"] == "succeeded"
    assert record["mirror"] == f"nosuchprotocol://bucket/{finished_run}"
    assert "nosuchprotocol" in record["mirror_error"]
    assert messages[-1].startswith("mirror failed")
