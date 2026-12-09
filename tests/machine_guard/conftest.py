import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

if sys.platform != "win32":  # the guard and the governor use Windows APIs
    collect_ignore = ["test_guarded_run.py", "test_ram_governor.py"]


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Logs, job records and state go to a temporary folder, never into the repo or the user's profile."""
    home = tmp_path / "state"
    monkeypatch.setenv("MACHINE_GUARD_HOME", str(home))
    monkeypatch.delenv("MACHINE_GUARD_CONFIG", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    return home
