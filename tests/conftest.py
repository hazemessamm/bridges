import pytest

from bridges import config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Each test gets its own runs directory and no BRIDGES_* settings from the shell."""
    for var in ("BRIDGES_RUNS", "BRIDGES_MOUNT", "BRIDGES_MIRROR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(config, "_OVERRIDES", {})
    config.configure(runs=tmp_path / "runs")
