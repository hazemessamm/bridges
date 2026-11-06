import shutil

from bridges import config, store


def test_create_then_get_round_trips():
    run_id = store.create("pkg.mod:fn", {"n": 1})

    record = store.get(run_id)
    assert record["id"] == run_id
    assert record["job_ref"] == "pkg.mod:fn"
    assert record["status"] == "queued"
    assert record["arguments"] == {"n": 1}

    directory = store.run_dir(run_id)
    assert (directory / "inputs").is_dir()
    assert (directory / "outputs").is_dir()
    assert (directory / "log.txt").is_file()


def test_update_merges_and_leaves_no_temp_file():
    run_id = store.create("pkg.mod:fn", {})
    store.update(run_id, status="running", exit_code=0)

    record = store.get(run_id)
    assert record["status"] == "running"
    assert record["exit_code"] == 0
    assert record["job_ref"] == "pkg.mod:fn"
    assert not list(store.run_dir(run_id).glob("*.tmp"))


def test_update_of_an_unknown_run_is_a_no_op():
    store.update("nope", status="failed")
    assert store.get("nope") is None


def test_a_truncated_record_reads_as_missing():
    run_id = store.create("pkg.mod:fn", {})
    (store.run_dir(run_id) / store.RECORD).write_text('{"id": ')
    assert store.get(run_id) is None


def test_recent_is_newest_first_and_skips_directories_without_a_record():
    first = store.create("pkg.mod:a", {})
    second = store.create("pkg.mod:b", {})
    store.update(first, created_at=1.0)
    store.update(second, created_at=2.0)
    (config.runs_dir() / "half-uploaded").mkdir()

    assert [record["id"] for record in store.recent()] == [second, first]
    assert [record["id"] for record in store.recent(limit=1)] == [second]


def test_recent_without_a_runs_directory_is_empty():
    assert not config.runs_dir().exists()
    assert store.recent() == []


def test_append_log_writes_one_line_per_call():
    run_id = store.create("pkg.mod:fn", {})
    store.append_log(run_id, "first\n")
    store.append_log(run_id, "second")
    assert (store.run_dir(run_id) / "log.txt").read_text() == "first\nsecond\n"


def test_create_keeps_its_own_id_and_records_the_cache_key():
    first = store.create("pkg.mod:fn", {}, cache_key="abc")
    second = store.create("pkg.mod:fn", {}, cache_key="abc")
    assert first != second
    assert store.get(first)["cache_key"] == "abc"


def test_the_latest_success_is_found_by_its_key():
    older = store.create("pkg.mod:fn", {}, cache_key="abc")
    newer = store.create("pkg.mod:fn", {}, cache_key="abc")
    for run_id in (older, newer):
        store.update(run_id, status="succeeded")
        store.cache_run("abc", run_id)
    assert store.find_cached("abc") == newer


def test_an_unknown_key_is_a_miss():
    assert store.find_cached("never-seen") is None


def test_a_run_deleted_after_it_was_cached_is_a_miss():
    run_id = store.create("pkg.mod:fn", {}, cache_key="abc")
    store.update(run_id, status="succeeded")
    store.cache_run("abc", run_id)
    assert store.find_cached("abc") == run_id

    shutil.rmtree(store.run_dir(run_id))
    assert store.find_cached("abc") is None


def test_the_index_does_not_show_up_as_a_run():
    run_id = store.create("pkg.mod:fn", {}, cache_key="abc")
    store.update(run_id, status="succeeded")
    store.cache_run("abc", run_id)
    assert [record["id"] for record in store.recent()] == [run_id]
