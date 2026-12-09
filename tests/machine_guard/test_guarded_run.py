"""Low-load tests: mocked signals plus tiny bounded child jobs (seconds, at most two CPUs, kilobytes).

The RAM governor is never run for real here: no test passes --make-room without replacing it.
"""
import ctypes
import json
import os
import subprocess
import sys
import time
import types

import pytest

from agentops.machine_guard import guarded_run as g
from agentops.machine_guard import ram_governor

PY = sys.executable
ARGS = types.SimpleNamespace(max_log_mb=1, budget_min=1, min_free_gb=5, no_progress_min=0, warn_cpu=90)
BASE = {"runtime_s": 10, "log_bytes": 10, "quiet_s": 10, "free_gb": 50, "cpus": 2, "cpu_pct_of_allowed": 20,
        "hot_checks": 0}


def run(args, timeout=60, add_budget=True):
    if add_budget and "--budget-min" not in args:
        i = args.index("--")
        args = args[:i] + ["--budget-min", "1"] + args[i:]
    t = time.monotonic()
    p = subprocess.run([PY, "-B", "-m", "agentops.machine_guard.guarded_run"] + args, capture_output=True, text=True,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return p, time.monotonic() - t


def writes(marker):
    return [PY, "-c", f"open(r'{marker}','w').write('x')"]


# ---------- decision rules on mocked signals ----------
@pytest.mark.parametrize("change,expected", [
    ({}, "ok"),
    ({"log_bytes": 2 * 1024 * 1024}, "stop"),
    ({"runtime_s": 61}, "stop"),
    ({"free_gb": 1}, "stop"),
    ({"quiet_s": 9999}, "ok"),  # quiet is not failure by default
    ({"cpu_pct_of_allowed": 99, "hot_checks": 3}, "warn"),  # high CPU warns, never stops
    ({"free_gb": None}, "stop"),  # lost visibility fails closed
    ({"blind": "job CPU accounting unreadable"}, "stop"),
])
def test_decide(change, expected):
    assert g.decide({**BASE, **change}, ARGS)[0] == expected


def test_quiet_stops_only_when_budgeted():
    args = types.SimpleNamespace(**{**vars(ARGS), "no_progress_min": 1})
    assert g.decide({**BASE, "quiet_s": 9999}, args)[0] == "stop"


# ---------- real bounded children ----------
def test_normal_job_exits_and_is_checked(isolated_state):
    p, _ = run(["--name", "probe-ok", "--interval", "0.5", "--", PY, "-c",
                "import time\nfor i in range(6):\n print(i, flush=True); time.sleep(0.4)"])
    assert p.returncode == 0, p.stderr
    log = (isolated_state / "guarded_run.log").read_text(encoding="utf-8")
    assert log.count("CHECK probe-ok") >= 2


def test_log_cap_stops_the_job():
    p, elapsed = run(["--name", "probe-log", "--interval", "0.5", "--max-log-mb", "0.05", "--", PY, "-c",
                      "import sys,time\nsys.stdout.write('x'*200000); sys.stdout.flush(); time.sleep(20)"])
    assert "exceeds" in p.stderr and elapsed < 15, p.stderr


def test_runtime_budget_stops_the_job():
    p, elapsed = run(["--name", "probe-time", "--interval", "0.5", "--budget-min", "0.02", "--", PY, "-c",
                      "import time; time.sleep(20)"])
    assert "budget" in p.stderr and elapsed < 15, p.stderr


def test_duplicate_name_refused():
    g.jobs_dir().mkdir(parents=True, exist_ok=True)
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, os.getpid())
    (g.jobs_dir() / "dup.json").write_text(json.dumps(
        {"name": "dup", "pid": os.getpid(), "creation": g.creation_time(handle), "state": "running"}))
    p, _ = run(["--name", "dup", "--", PY, "-c", "print(1)"])
    assert p.returncode == 3


def test_affinity_and_priority_enforced_on_child(tmp_path):
    code = ("import ctypes\nk=ctypes.windll.kernel32\nk.GetCurrentProcess.restype=ctypes.c_void_p\n"
            "h=ctypes.c_void_p(k.GetCurrentProcess())\npm=ctypes.c_size_t();sm=ctypes.c_size_t()\n"
            "k.GetProcessAffinityMask(h,ctypes.byref(pm),ctypes.byref(sm))\n"
            "print('AFF',pm.value,'PRI',hex(k.GetPriorityClass(h)),flush=True)")
    out = tmp_path / "limits.out"
    p, _ = run(["--name", "probe-limits", "--cpus", "1", "--log", str(out), "--", PY, "-c", code])
    assert p.returncode == 0, p.stderr
    text = out.read_text(errors="replace")
    assert "AFF 1 " in text and "0x4000" in text, text


def test_one_heavy_job_at_a_time():
    first = subprocess.Popen([PY, "-B", "-m", "agentops.machine_guard.guarded_run", "--name", "lock-a", "--interval", "0.5",
                              "--budget-min", "1", "--", PY, "-c", "import time; time.sleep(3)"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        time.sleep(1.0)
        p, _ = run(["--name", "lock-b", "--", PY, "-c", "print(1)"])
        assert p.returncode == 5, p.stderr
    finally:
        first.wait(timeout=30)
    p, _ = run(["--name", "lock-c", "--", PY, "-c", "print(1)"])
    assert p.returncode == 0, p.stderr


# ---------- fail closed ----------
def test_cap_failure_launches_nothing(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    monkeypatch.setattr(g, "make_job", lambda c, cap: (g.k32.CreateJobObjectW(None, None), 2, False))
    assert g.main(["--name", "cap", "--budget-min", "1", "--"] + writes(marker)) == 6
    time.sleep(0.5)
    assert not marker.exists()


def test_assignment_failure_child_never_runs(tmp_path, monkeypatch):
    marker = tmp_path / "ran.txt"
    monkeypatch.setattr(g.k32, "AssignProcessToJobObject", lambda *a: 0)
    assert g.main(["--name", "assign", "--budget-min", "1", "--"] + writes(marker)) == 7
    time.sleep(0.5)
    assert not marker.exists()


@pytest.mark.parametrize("extra", [
    ["--cpu-cap", "0"], ["--cpu-cap", "-5"], ["--cpu-cap", "100"], ["--cpu-cap", "150"], ["--cpu-cap", "nan"],
    ["--cpu-cap", "50"], ["--cpus", "4"], ["--interval", "30"], ["--max-log-mb", "500"], ["--min-free-gb", "1"],
    ["--budget-min", "600"],
])
def test_invalid_or_relaxing_flags_refused(extra, tmp_path):
    marker = tmp_path / "ran.txt"
    p, _ = run(["--name", "relax"] + extra + ["--"] + writes(marker))
    assert p.returncode == 2 and not marker.exists(), p.stderr


def test_budget_is_mandatory(tmp_path):
    marker = tmp_path / "ran.txt"
    p, _ = run(["--name", "nobudget", "--"] + writes(marker), add_budget=False)
    assert p.returncode == 2 and not marker.exists()


# ---------- governor is opt-in ----------
def test_governor_runs_only_with_make_room(monkeypatch):
    calls = []
    monkeypatch.setattr(ram_governor, "make_room", lambda **kw: calls.append("make_room"))
    monkeypatch.setattr(ram_governor, "restore", lambda: calls.append("restore"))
    assert g.main(["--name", "plain", "--budget-min", "1", "--", PY, "-c", "print(1)"]) == 0
    assert calls == []
    assert g.main(["--name", "room", "--budget-min", "1", "--make-room", "--", PY, "-c", "print(1)"]) == 0
    assert calls == ["make_room", "restore"]


def test_guard_log_rotates(monkeypatch):
    monkeypatch.setattr(g, "GUARD_LOG_MAX", 200)
    for _ in range(40):
        g.glog("x" * 40)
    log = g.guard_log()
    assert log.with_name(log.name + ".1").exists()
    assert log.stat().st_size <= 300
