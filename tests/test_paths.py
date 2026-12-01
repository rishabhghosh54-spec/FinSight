"""Verify that FinSight paths point to the checkout from any working directory."""

from importlib import reload
from pathlib import Path

from finsight import paths


def test_project_paths_resolve_from_another_working_directory(monkeypatch):
    repository = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(repository / "tests")
    reload(paths)

    assert paths.PROJECT_ROOT == repository
    assert paths.DATA_DIR == repository / "data"
    assert paths.RAW_DATA_DIR == repository / "data" / "raw"
    assert paths.PROCESSED_DATA_DIR == repository / "data" / "processed"
    assert paths.CONFIG_DIR == repository / "config"
    assert paths.REPORTS_DIR == repository / "reports"

    for directory in (
        paths.RAW_DATA_DIR,
        paths.PROCESSED_DATA_DIR,
        paths.CONFIG_DIR,
        paths.REPORTS_DIR,
    ):
        assert directory.is_dir()
