"""Run ONE heavy job (full test suite, media, geospatial processing, long scripts) under a periodic resource guard.

Usage:
  python -B -m agentops.machine_guard.guarded_run --name nightly-tests --budget-min 15 -- python -B -m pytest tests -q

What it enforces (defaults in brackets, all per job):
  * The job and every process it starts live in one Windows Job Object, with
      - CPU affinity limited to --cpus logical CPUs [2],
      - priority class BELOW_NORMAL for the whole tree,
      - a hard CPU-rate cap of --cpu-cap percent of the machine [25],
      - KILL_ON_JOB_CLOSE, so if the guard dies the job dies with it (no orphans).
    stdin is always closed (DEVNULL), so the job can never sit in an interactive REPL.
  * Periodic checks every --interval seconds [15] while the job runs, written to guarded_run.log:
    tree CPU % (job accounting), active processes, peak memory, output size and growth, free disk, runtime.
  * Stops the job (TerminateJobObject, so only this job's own processes) when:
      - the output log exceeds --max-log-mb [200];
      - runtime exceeds --budget-min (required);
      - free disk falls below --min-free-gb [5];
      - there is no output growth for --no-progress-min minutes, ONLY if that flag is given;
      - a required health signal can no longer be read.
  * Fail closed: the child is created SUSPENDED and resumed only after it is verified to be inside the Job Object.
    If a required limit cannot be set, nothing is launched.
  * One heavy job at a time: a named mutex held by the guard. A second guarded job is refused (exit 5).
    CPU above --warn-cpu percent [90] of the allowed CPUs for 3 checks is a warning, never a stop.
  * Optional --make-room: ask the RAM governor to free memory before the job and restore priorities afterwards.
    Off by default, because making room can close applications listed in your governor config.
  * Temperature is NOT measured. CPU % is not a temperature; the CPU caps are a conservative bound.

Exit codes: the job's own code, or 2 bad flags, 3 duplicate name, 4 no lock, 5 busy, 6 limits unavailable,
7 containment failed.
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

from agentops.machine_guard.paths import state_dir

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")
BELOW_NORMAL = 0x00004000
CREATE_NO_WINDOW = 0x08000000
CREATE_SUSPENDED = 0x00000004
JobObjectBasicAccountingInformation = 1
JobObjectExtendedLimitInformation = 9
JobObjectCpuRateControlInformation = 15
JOB_OBJECT_LIMIT_AFFINITY = 0x10
JOB_OBJECT_LIMIT_PRIORITY_CLASS = 0x20
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_CPU_RATE_CONTROL_ENABLE = 0x1
JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP = 0x4

# Upper (or, for free disk, lower) policy bounds. Flags may tighten these; parse() refuses anything looser.
POLICY = {"cpu_cap": 25, "cpus": 2, "interval": 15, "max_log_mb": 200, "budget_min": 480, "min_free_gb": 5}
GUARD_LOG_MAX = 5 * 1024 * 1024  # the guard's own log rotates to guarded_run.log.1 at this size
MUTEX_NAME = "Local\\MachineGuardHeavyJob"


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]


class BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wt.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wt.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wt.DWORD), ("SchedulingClass", wt.DWORD)]


class EXT_LIMIT(ctypes.Structure):
    _fields_ = [("Basic", BASIC_LIMIT), ("Io", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


class ACCOUNTING(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", wt.DWORD), ("TotalProcesses", wt.DWORD), ("ActiveProcesses", wt.DWORD),
                ("TotalTerminatedProcesses", wt.DWORD)]


class CPU_RATE(ctypes.Structure):
    _fields_ = [("ControlFlags", wt.DWORD), ("CpuRate", wt.DWORD)]


k32.CreateJobObjectW.restype = wt.HANDLE
k32.OpenProcess.restype = wt.HANDLE
k32.CreateMutexW.restype = wt.HANDLE


def jobs_dir():
    return state_dir() / "jobs"


def guard_log():
    return state_dir() / "guarded_run.log"


def now():
    return dt.datetime.now().isoformat(timespec="seconds")


def glog(msg):
    path = guard_log()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.exists() and path.stat().st_size > GUARD_LOG_MAX:
            os.replace(path, path.with_name(path.name + ".1"))  # keeps one previous file; older is dropped
    except OSError:
        pass
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{now()} {msg}\n")


def creation_time(handle):
    c, e, kk, u = (wt.FILETIME(), wt.FILETIME(), wt.FILETIME(), wt.FILETIME())
    if not k32.GetProcessTimes(wt.HANDLE(handle), ctypes.byref(c), ctypes.byref(e), ctypes.byref(kk), ctypes.byref(u)):
        return None
    return (c.dwHighDateTime << 32) | c.dwLowDateTime


def make_job(cpus, cpu_cap):
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(ctypes.get_last_error(), "CreateJobObject failed")
    lim = EXT_LIMIT()
    n = max(1, min(int(cpus), os.cpu_count() or 1))
    lim.Basic.LimitFlags = JOB_OBJECT_LIMIT_AFFINITY | JOB_OBJECT_LIMIT_PRIORITY_CLASS | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    lim.Basic.Affinity = (1 << n) - 1
    lim.Basic.PriorityClass = BELOW_NORMAL
    if not k32.SetInformationJobObject(wt.HANDLE(job), JobObjectExtendedLimitInformation, ctypes.byref(lim), ctypes.sizeof(lim)):
        raise OSError(ctypes.get_last_error(), "SetInformationJobObject(limits) failed")
    capped = False
    if cpu_cap and 0 < cpu_cap < 100:
        rate = CPU_RATE(JOB_OBJECT_CPU_RATE_CONTROL_ENABLE | JOB_OBJECT_CPU_RATE_CONTROL_HARD_CAP, int(cpu_cap * 100))
        capped = bool(k32.SetInformationJobObject(wt.HANDLE(job), JobObjectCpuRateControlInformation, ctypes.byref(rate), ctypes.sizeof(rate)))
    return job, n, capped


def accounting(job):
    a = ACCOUNTING()
    if not k32.QueryInformationJobObject(wt.HANDLE(job), JobObjectBasicAccountingInformation, ctypes.byref(a), ctypes.sizeof(a), None):
        return None
    return a


def peak_memory(job):
    lim = EXT_LIMIT()
    if not k32.QueryInformationJobObject(wt.HANDLE(job), JobObjectExtendedLimitInformation, ctypes.byref(lim), ctypes.sizeof(lim), None):
        return None
    return lim.PeakJobMemoryUsed


def decide(s, a):
    """Pure decision from one sample s (dict) and args a. Returns (action, reason); action in ok/warn/stop.

    The guard holds the child's process handle for the whole run, so Windows cannot reuse its PID, and the Job Object
    only ever contains the child and its descendants. Every stop and the final cleanup act on that Job Object alone.
    """
    # Fail closed on lost visibility: a required health signal that cannot be read stops the job.
    if s.get("blind"):
        return "stop", f"{s['blind']}; required health visibility lost"
    if s["free_gb"] is None:
        return "stop", "free disk unreadable; required health visibility lost"
    if s["log_bytes"] > a.max_log_mb * 1024 * 1024:
        return "stop", f"output log {s['log_bytes']} B exceeds {a.max_log_mb} MB cap"
    if s["runtime_s"] > a.budget_min * 60:
        return "stop", f"runtime {int(s['runtime_s'])} s exceeds budget {a.budget_min} min"
    if s["free_gb"] < a.min_free_gb:
        return "stop", f"free disk {s['free_gb']:.1f} GB below {a.min_free_gb} GB"
    if a.no_progress_min and s["quiet_s"] > a.no_progress_min * 60:
        return "stop", f"no output growth for {int(s['quiet_s'])} s (budget {a.no_progress_min} min)"
    if s["cpu_pct_of_allowed"] is not None and s["cpu_pct_of_allowed"] > a.warn_cpu and s.get("hot_checks", 0) >= 3:
        return "warn", f"tree CPU {s['cpu_pct_of_allowed']:.0f}% of the {s['cpus']} allowed CPUs for 3+ checks"
    return "ok", ""


def tail(path, n=4096):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def parse(argv):
    p = argparse.ArgumentParser(prog="guarded_run", description="Run one job under a periodic resource guard.")
    p.add_argument("--name", required=True)
    p.add_argument("--budget-min", type=float, required=True, help="explicit runtime budget, 0 < N <= 480 minutes")
    p.add_argument("--no-progress-min", type=float, default=0, help="stop after this long with no output growth (0 = never)")
    p.add_argument("--max-log-mb", type=float, default=200)
    p.add_argument("--min-free-gb", type=float, default=5)
    p.add_argument("--cpus", type=int, default=2)
    p.add_argument("--cpu-cap", type=float, default=25, help="hard cap, percent of the whole machine")
    p.add_argument("--warn-cpu", type=float, default=90)
    p.add_argument("--interval", type=float, default=15)
    p.add_argument("--log", type=pathlib.Path, help="job output file (default <state dir>/jobs/<name>.out)")
    p.add_argument("--make-room", action="store_true",
                   help="run the RAM governor first (may throttle or close apps listed in its config)")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    if a.cmd and a.cmd[0] == "--":
        a.cmd = a.cmd[1:]
    if not a.cmd:
        p.error("give the job command after --")
    # Policy bounds: flags may only TIGHTEN the defaults, never relax them. Checked before any job or child exists.
    ok = lambda v, lo, hi: v == v and lo <= v <= hi  # v == v rejects NaN
    bounds = [("--cpu-cap", a.cpu_cap, 1, POLICY["cpu_cap"]), ("--cpus", a.cpus, 1, POLICY["cpus"]),
              ("--interval", a.interval, 0.2, POLICY["interval"]), ("--max-log-mb", a.max_log_mb, 0.001, POLICY["max_log_mb"]),
              ("--budget-min", a.budget_min, 0.001, POLICY["budget_min"]), ("--min-free-gb", a.min_free_gb, POLICY["min_free_gb"], 10_000),
              ("--warn-cpu", a.warn_cpu, 1, 100), ("--no-progress-min", a.no_progress_min, 0, POLICY["budget_min"])]
    for flag, v, lo, hi in bounds:
        if not ok(v, lo, hi):
            p.error(f"{flag} must be between {lo} and {hi} (got {v}); the guard's limits can be tightened, not relaxed")
    return a


def alive_same_name(name):
    for f in jobs_dir().glob("*.json"):
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if r.get("name") == name and r.get("state") == "running":
            h = k32.OpenProcess(0x1000, False, int(r["pid"]))  # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                ok = creation_time(h) == r.get("creation")
                k32.CloseHandle(wt.HANDLE(h))
                if ok:
                    return r
    return None


def main(argv=None):
    a = parse(sys.argv[1:] if argv is None else argv)
    jobs_dir().mkdir(parents=True, exist_ok=True)
    other = alive_same_name(a.name)
    if other:
        print(f"guarded_run: refused, job '{a.name}' already running as pid {other['pid']}", file=sys.stderr)
        return 3
    # One heavy job at a time: a named mutex owned by THIS guard. Windows releases it if the guard dies.
    mutex = k32.CreateMutexW(None, False, MUTEX_NAME)
    if not mutex:
        print("guarded_run: refused, could not create the heavy-job lock", file=sys.stderr)
        return 4
    if k32.WaitForSingleObject(wt.HANDLE(mutex), 0) not in (0, 0x80):  # WAIT_OBJECT_0 or WAIT_ABANDONED
        k32.CloseHandle(wt.HANDLE(mutex))
        print("guarded_run: refused, another guarded heavy job is already running (one at a time)", file=sys.stderr)
        return 5
    governor = None
    try:
        if a.make_room:  # never blocks the job if it fails
            try:
                from agentops.machine_guard import ram_governor as governor
                governor.make_room(job_name=a.name, job_cmd=a.cmd)
            except Exception as e:
                glog(f"make-room failed for {a.name}: {e!r}")
                print(f"guarded_run: warning, make-room failed ({e}); running anyway", file=sys.stderr)
        return run_contained(a)
    finally:
        if governor is not None:
            try:
                governor.restore()
            except Exception as e:
                glog(f"restore failed for {a.name}: {e!r}")
        k32.ReleaseMutex(wt.HANDLE(mutex))
        k32.CloseHandle(wt.HANDLE(mutex))


def run_contained(a):
    out_path = a.log or (jobs_dir() / f"{a.name}.out")
    try:
        job, ncpu, capped = make_job(a.cpus, a.cpu_cap)
    except OSError as e:
        print(f"guarded_run: refused, required limits could not be set ({e}); nothing launched", file=sys.stderr)
        return 6
    if not capped:  # fail closed: the required hard cap could not be applied, so nothing is launched
        k32.CloseHandle(wt.HANDLE(job))
        print("guarded_run: refused, the CPU hard cap could not be applied; nothing launched", file=sys.stderr)
        return 6
    out = open(out_path, "ab", buffering=0)
    # Start SUSPENDED, put it in the job, verify, then resume: the child runs no code (and so can start no
    # descendant) until it is inside the limits. If assignment fails, terminate exactly this one suspended child.
    proc = subprocess.Popen(a.cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                            creationflags=BELOW_NORMAL | CREATE_NO_WINDOW | CREATE_SUSPENDED)
    ph = wt.HANDLE(int(proc._handle))
    inside = ctypes.c_int(0)
    ok = bool(k32.AssignProcessToJobObject(wt.HANDLE(job), ph)) and \
        bool(k32.IsProcessInJob(ph, wt.HANDLE(job), ctypes.byref(inside))) and bool(inside.value)
    if not ok:
        k32.TerminateProcess(ph, 1)  # the exact child we just created; still suspended, so it has no descendants
        proc.wait(timeout=30)
        out.close()
        k32.CloseHandle(wt.HANDLE(job))
        glog(f"REFUSED {a.name}: job assignment failed; suspended child pid={proc.pid} terminated before it ran")
        print("guarded_run: refused, could not place the job inside its limits; the child never ran", file=sys.stderr)
        return 7
    if ntdll.NtResumeProcess(ph) != 0:
        k32.TerminateJobObject(wt.HANDLE(job), 1)
        proc.wait(timeout=30)
        out.close()
        k32.CloseHandle(wt.HANDLE(job))
        print("guarded_run: refused, could not resume the contained child; it was ended", file=sys.stderr)
        return 7
    created = creation_time(int(proc._handle))
    rec_path = jobs_dir() / f"{proc.pid}-{created}.json"
    rec = {"name": a.name, "pid": proc.pid, "creation": created, "cmd": a.cmd, "started": now(), "state": "running",
           "cpus": ncpu, "cpu_cap_pct": a.cpu_cap, "interval_s": a.interval,
           "budget_min": a.budget_min, "max_log_mb": a.max_log_mb, "out": str(out_path)}
    rec_path.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    glog(f"START {a.name} pid={proc.pid} cpus={ncpu} cap={a.cpu_cap}% below-normal interval={a.interval}s cmd={a.cmd!r}")
    t0 = time.monotonic()
    last_cpu = 0
    last_t = t0
    last_size = out_path.stat().st_size
    last_growth = t0
    hot = 0
    reason, action = "exited", "ok"
    while True:
        try:
            proc.wait(timeout=a.interval)
            break
        except subprocess.TimeoutExpired:
            pass
        t = time.monotonic()
        acc = accounting(job)
        cpu = (acc.TotalUserTime + acc.TotalKernelTime) if acc else None  # 100 ns units
        pct = None
        if cpu is not None:
            pct = 100.0 * ((cpu - last_cpu) / 1e7) / max(1e-6, (t - last_t)) / ncpu
            last_cpu = cpu
        last_t = t
        try:
            size = out_path.stat().st_size
        except OSError:
            size = None
        if size is None:
            size = last_size
            blind = "output log size unreadable"
        elif acc is None:
            blind = "job CPU accounting unreadable"
        else:
            blind = ""
        if size > last_size:
            last_growth = t
        last_size = size
        hot = hot + 1 if (pct is not None and pct > a.warn_cpu) else 0
        try:
            free = shutil.disk_usage(out_path.anchor or str(out_path.parent)).free / 1e9
        except OSError:
            free = None
        s = {"runtime_s": t - t0, "log_bytes": size, "quiet_s": t - last_growth, "free_gb": free, "cpus": ncpu,
             "cpu_pct_of_allowed": pct, "hot_checks": hot, "blind": blind}
        action, why = decide(s, a)
        glog(f"CHECK {a.name} pid={proc.pid} cpu={pct if pct is None else round(pct)}% "
             f"procs={acc.ActiveProcesses if acc else '?'} peak_mem={peak_memory(job)} log={size}B "
             f"free={None if free is None else round(free, 1)}GB t={int(t - t0)}s -> {action} {why}")
        if action == "warn":
            hot = 0
        if action == "stop":
            k32.TerminateJobObject(wt.HANDLE(job), 1)  # only this job's own processes
            reason = why
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            break
    rc = proc.poll()
    out.close()
    # Give the tree up to 5 s to finish exiting, so a slow-exiting process is not cut off by KILL_ON_JOB_CLOSE.
    deadline = time.monotonic() + 5
    acc = accounting(job)
    while acc and acc.ActiveProcesses and time.monotonic() < deadline and action != "stop":
        time.sleep(0.2)
        acc = accounting(job)
    left = acc.ActiveProcesses if acc else None
    rec.update({"state": "stopped" if action == "stop" else "exited", "ended": now(), "returncode": rc,
                "reason": reason, "descendants_left_at_end": left, "tail": tail(out_path)})
    rec_path.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    glog(f"END {a.name} pid={proc.pid} state={rec['state']} rc={rc} reason={reason} descendants_left={left}")
    # Closing the job handle ends (KILL_ON_JOB_CLOSE) any descendants the child left running.
    k32.CloseHandle(wt.HANDLE(job))
    print(f"guarded_run: {a.name} {rec['state']} rc={rc} {reason}", file=sys.stderr)
    return rc if rc is not None else 1


if __name__ == "__main__":
    sys.exit(main())
