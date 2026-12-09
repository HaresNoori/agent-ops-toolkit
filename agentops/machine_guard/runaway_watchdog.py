"""Runaway watchdog: ALERT ONLY. It never stops, deletes or truncates anything.

  python -B -m agentops.machine_guard.runaway_watchdog [--root DIR ...] [--pattern GLOB]

It logs:
  1. Python processes whose command line looks like a bare REPL and that are older than 3 minutes;
  2. files under each --root (for example an agent CLI's task-output folder) that are over 300 MB and changed in
     the last 10 minutes.

A command line's shape and age are not proof of a runaway, and this scan covers the whole machine with no ownership
check, so it must never terminate anything. Stopping a job you own is guarded_run's job.
"""
import argparse
import datetime as dt
import json
import pathlib
import re
import subprocess
import sys

from agentops.machine_guard.paths import state_dir

_EXE = r'(?:py|python(?:3(?:\.\d+)?)?)(?:\.exe)?'
# The executable alone (bare, an unquoted path without spaces, or a quoted path), then only no-program flags, then "-".
BARE = re.compile(r'^\s*(?:"[^"]*[\\/]' + _EXE + r'"|(?:[^\s"]*[\\/])?' + _EXE + r')(?:\s+-[BIOsuEqVv]+)*(?:\s+-)?\s*$', re.I)
MIN_AGE_S = 180
BIG = 300 * 1024 * 1024


def log(msg):
    path = state_dir() / "watchdog.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}\n")


def processes():
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'py%'\" | "
          "Select-Object ProcessId,CommandLine,@{n='Age';e={[int]((Get-Date)-$_.CreationDate).TotalSeconds}} | ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True, text=True, timeout=60).stdout
    if not out.strip():
        return []
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def scan(procs, roots, pattern="*.output", big=BIG):
    """Return alert strings. Read-only."""
    alerts = []
    for p in procs:
        cmd = (p.get("CommandLine") or "").strip()
        if cmd and BARE.match(cmd) and int(p.get("Age") or 0) >= MIN_AGE_S:
            alerts.append(f"ALERT possible stuck REPL python pid={p.get('ProcessId')} age={p.get('Age')}s "
                          "(alert only, nothing stopped)")
    cutoff = dt.datetime.now().timestamp() - 600
    for root in map(pathlib.Path, roots):
        if not root.is_dir():
            continue
        for f in root.rglob(pattern):
            try:
                st = f.stat()
            except OSError:
                continue
            if st.st_size > big and st.st_mtime > cutoff:
                alerts.append(f"ALERT growing task log {f} size={st.st_size} bytes (not deleted)")
    return alerts


def main(argv=None):
    ap = argparse.ArgumentParser(prog="runaway_watchdog", description="Alert-only scan for runaway processes and logs")
    ap.add_argument("--root", action="append", default=[], help="folder to scan for oversized, growing logs")
    ap.add_argument("--pattern", default="*.output")
    a = ap.parse_args(argv)
    try:
        for alert in scan(processes(), a.root, a.pattern):
            log(alert)
            print(alert)
    except Exception as e:  # a watchdog must never crash loudly
        log(f"watchdog error: {e!r}")
        print(f"watchdog error: {e!r}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
