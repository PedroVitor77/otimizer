"""The installer that runs must be exactly the one that was checked."""

import hashlib
import os
import shutil
import subprocess
from unittest.mock import patch

import pytest

from core import updater


@pytest.fixture
def ready(tmp_path):
    """A downloaded and verified "installer": a harmless Windows program that exits by itself."""
    path = tmp_path / "PulsePC_Setup.exe"
    shutil.copyfile(os.path.join(os.environ["SystemRoot"], "System32", "whoami.exe"), path)
    state = dict(
        updater._download_state, status="ready", verified=True, file_path=str(path),
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    with patch.object(updater, "_download_state", state), \
         patch.object(updater, "_installer_lock", None), \
         patch.object(updater, "shutdown_runtime"), \
         patch.object(updater.threading, "Timer") as timer:
        yield path, state, timer
        if updater._installer_lock:
            updater._installer_lock.close()


def test_intact_installer_runs_and_stays_locked(ready):
    path, _, timer = ready
    started = []
    real_popen = subprocess.Popen

    def popen(cmd, **kwargs):
        # At launch time nobody can change, replace or remove the checked file
        for attack in (lambda: open(path, "r+b"), lambda: os.remove(path), lambda: os.replace(path, f"{path}.x"),
                       lambda: os.rename(path.parent, f"{path.parent}_x")):
            with pytest.raises(OSError):
                attack()
        started.append(real_popen([cmd[0]], stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW))
        return started[0]

    with patch.object(updater.subprocess, "Popen", side_effect=popen):
        assert updater.apply_update()["success"] is True
    assert started[0].wait(timeout=10) == 0  # Windows really runs it while it is locked
    timer.return_value.start.assert_called_once()
    with pytest.raises(OSError):
        open(path, "r+b")


def test_installer_changed_after_the_download_does_not_run(ready):
    path, state, timer = ready
    with open(path, "ab") as f:
        f.write(b"x")
    with patch.object(updater.subprocess, "Popen") as popen:
        res = updater.apply_update()
    assert res["success"] is False and "alterado" in res["message"]
    popen.assert_not_called()
    timer.assert_not_called()
    assert not path.exists()
    assert state["status"] == "error" and state["verified"] is False


def test_installer_open_for_writing_elsewhere_does_not_run(ready):
    path, _, _ = ready
    with open(path, "r+b"), patch.object(updater.subprocess, "Popen") as popen:
        assert updater.apply_update()["success"] is False
    popen.assert_not_called()


def test_missing_hash_does_not_run(ready):
    _, state, _ = ready
    state["sha256"] = None
    with patch.object(updater.subprocess, "Popen") as popen:
        assert updater.apply_update()["success"] is False
    popen.assert_not_called()


def test_failed_launch_releases_the_file(ready):
    path, _, timer = ready
    with patch.object(updater.subprocess, "Popen", side_effect=OSError("negado")):
        assert updater.apply_update()["success"] is False
    timer.assert_not_called()
    with open(path, "r+b"):
        pass


def test_download_keeps_the_published_hash(tmp_path):
    import io
    import time

    data = b"instalador" * 1000
    release = {"download_url": "https://github.com/x.exe", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "tag": "v9"}

    class Resp(io.BytesIO):
        headers = {"Content-Length": str(len(data))}

    state = dict(updater._download_state, status="idle")
    with patch.object(updater, "_pending_release", release), patch.object(updater, "_download_state", state), \
         patch.object(updater, "_get_auth_token", return_value=None), \
         patch.object(updater.tempfile, "mkdtemp", return_value=str(tmp_path)), \
         patch.object(updater._opener, "open", return_value=Resp(data)):
        assert updater.start_download_update(release["download_url"])["success"]
        for _ in range(100):
            if state["status"] != "downloading":
                break
            time.sleep(0.02)
    assert state["status"] == "ready" and state["sha256"] == release["sha256"]
