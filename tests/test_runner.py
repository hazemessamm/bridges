from bridges import runner


def test_file_arguments_become_paths_under_io():
    params = [
        {"name": "one", "kind": "file"},
        {"name": "many", "kind": "files"},
        {"name": "n", "kind": "integer"},
        {"name": "unset", "kind": "file"},
    ]
    arguments = {
        "one": "inputs/one/a.fa",
        "many": ["inputs/many/b.fa", "inputs/many/c.fa"],
        "n": 3,
        "unset": None,
    }
    assert runner._materialize(arguments, params) == {
        "one": runner.IO / "inputs/one/a.fa",
        "many": [runner.IO / "inputs/many/b.fa", runner.IO / "inputs/many/c.fa"],
        "n": 3,
        "unset": None,
    }
