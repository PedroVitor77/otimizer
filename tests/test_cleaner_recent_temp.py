"""The temporary folders are cleaned without touching what programs put there in the last 24 hours."""

import os
import time

import pytest

from core import cleaner

DAY = 24 * 3600


@pytest.fixture
def temp_dir(tmp_path, monkeypatch):
    """Creation dates cannot be set from Python, so the clock moves instead: "old" files are
    created now, and recent ones get a modification date close to the clock two days ahead."""
    now = time.time() + 2 * DAY
    monkeypatch.setattr(cleaner.time, "time", lambda: now)

    def add(name, age_s=None):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 100)
        if age_s is not None:
            os.utime(path, (now - age_s, now - age_s))
        return path

    monkeypatch.setattr(cleaner, "get_junk_categories", lambda: [{
        "id": "user_temp", "name": "Temp", "description": "", "safe": True, "requires_admin": False,
        "default_checked": True, "paths": [tmp_path], "patterns": [], "min_age_s": cleaner.RECENT_TEMP_SECONDS,
    }])
    return tmp_path, add


def test_scan_and_clean_keep_recent_files_and_agree(temp_dir):
    _, add = temp_dir
    old, old_nested = add("old.tmp"), add("old_app/cache.tmp")
    recent, recent_nested = add("recent.tmp", 60), add("setup/part.tmp", DAY - 60)

    scan = cleaner.scan_junk()
    assert (scan["total_files"], scan["total_bytes"]) == (2, 200)

    result = cleaner.clean_junk(["user_temp"], record_in_history=False)
    assert (result["files_removed"], result["bytes_freed"]) == (2, 200)
    assert result["kept_recent"] == 2 and result["skipped_in_use"] == 0
    assert not old.exists() and not old_nested.parent.exists()
    assert recent.exists() and recent_nested.exists()


def test_file_just_extracted_with_an_old_date_is_kept(tmp_path):
    path = tmp_path / "from_installer.dll"
    path.write_bytes(b"x")
    os.utime(path, (time.time() - 900 * DAY,) * 2)
    assert cleaner._clean_directory_contents(tmp_path, DAY) == (0, 0, 0, 1)
    assert path.exists()


def test_empty_folder_just_created_is_kept(tmp_path):
    (tmp_path / "waiting_for_files").mkdir()
    cleaner._clean_directory_contents(tmp_path, DAY)
    assert (tmp_path / "waiting_for_files").is_dir()


def test_only_the_temporary_folders_have_the_age_rule():
    ages = {c["id"]: c.get("min_age_s", 0) for c in cleaner.get_junk_categories()}
    assert {k for k, v in ages.items() if v} == {"user_temp", "win_temp"}
    assert ages["user_temp"] == DAY
