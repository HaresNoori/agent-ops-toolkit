"""Watchdog matcher and scan tests. The process list is mocked; nothing on the machine is queried."""
import pytest

from agentops.machine_guard import runaway_watchdog as w


@pytest.mark.parametrize("cmd", [
    r"C:\Apps\Python\python.exe -",
    r'"C:\Program Files\Python\python.exe" -B -',
    "python",
    "python.exe -B",
])
def test_looks_stuck(cmd):
    assert w.BARE.match(cmd)


@pytest.mark.parametrize("cmd", [
    r"C:\Apps\Python\python.exe -B C:/work/wake.py",
    r'"C:\Apps\runtime\python.exe" C:\work\server.py',
    r'"C:\venv\Scripts\python.exe" -m some_package.bench',
    "python -B -m server.main --port 8790",
    'python -c "print(1)"',
])
def test_looks_legitimate(cmd):
    assert not w.BARE.match(cmd)


def test_scan_alerts_on_old_repl_and_big_log_without_touching_them(tmp_path):
    big = tmp_path / "task.output"
    big.write_bytes(b"x" * 200)
    procs = [{"ProcessId": 1, "CommandLine": "python -", "Age": 600},
             {"ProcessId": 2, "CommandLine": "python -", "Age": 5}]
    alerts = w.scan(procs, [tmp_path], big=100)
    assert len(alerts) == 2
    assert "pid=1 " in alerts[0] and "task.output" in alerts[1]
    assert big.read_bytes() == b"x" * 200


def test_main_logs_alerts(monkeypatch, isolated_state):
    monkeypatch.setattr(w, "processes", lambda: [{"ProcessId": 7, "CommandLine": "python", "Age": 999}])
    assert w.main([]) == 0
    assert "pid=7" in (isolated_state / "watchdog.log").read_text(encoding="utf-8")
