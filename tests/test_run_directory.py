from datetime import datetime as real_datetime

from wra.cli import create_run_directory


class FrozenDatetime:
    @classmethod
    def now(cls):
        return real_datetime(2026, 12, 14, 0, 39, 44)


def test_create_run_directory_suffixes_on_collision(tmp_path, monkeypatch):
    monkeypatch.setattr("wra.cli.OUTPUT_ROOT", tmp_path / "output")
    monkeypatch.setattr("wra.cli.datetime", FrozenDatetime)

    run_dirs = [create_run_directory() for _ in range(3)]

    assert [path.name for path in run_dirs] == [
        "run_20261214_003944",
        "run_20261214_003944_1",
        "run_20261214_003944_2",
    ]
    assert all(path.is_dir() for path in run_dirs)
    assert all(path.parent == tmp_path / "output" for path in run_dirs)
