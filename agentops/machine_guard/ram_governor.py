"""RAM governor: keep a floor of free RAM by making room before heavy jobs. Uses no AI model and no network.

Commands: status | make-room [--need-gb N] [--max-step 1..3] [--force] [--dry-run] | restore | watch [--dry-run]

Every process falls into one class, decided by your config file:
  PROTECTED      never touched
  BROWSER        never closed or killed (priority, Efficiency Mode and renderer working-set trim only)
  THROTTLE       trimmed and demoted, never closed
  CLOSE_ALLOWED  last resort: asked to close, then killed after a grace period
  UNKNOWN        anything not listed; never touched

Run it on demand. It installs no service and no scheduled task.
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import os
import pathlib
import sys
import time

import psutil

from agentops.machine_guard.paths import state_dir

GB = 1024 ** 3
PROTECTED, BROWSER, THROTTLE, CLOSE, UNKNOWN = "PROTECTED", "BROWSER", "THROTTLE", "CLOSE_ALLOWED", "UNKNOWN"


def log_dir():
    return state_dir() / "logs"


def state_file():
    return log_dir() / "ram_governor_state.json"


def config_path():
    return pathlib.Path(os.environ.get("MACHINE_GUARD_CONFIG") or state_dir() / "ram_governor.json")


def log(msg):
    try:
        path = log_dir() / "ram_governor.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 2 * 1024 * 1024:
            os.replace(path, path.with_name(path.name + ".1"))
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}\n")
    except OSError:
        pass


def load_config(path=None):
    return json.loads(pathlib.Path(path or config_path()).read_text(encoding="utf-8"))


# ---------- classification (pure) ----------
def rule_match(rule, p):
    name, exe, cmd = p["name"].lower(), (p.get("exe") or "").lower(), " ".join(p.get("cmdline") or []).lower()
    checks = {
        "name": lambda v: name == v.lower(),
        "name_contains": lambda v: v.lower() in name,
        "exe_contains": lambda v: v.lower() in exe,
        "exe_startswith": lambda v: exe.startswith(v.lower()),
        "cmd_contains": lambda v: v.lower() in cmd,
    }
    seen = False
    for k, fn in checks.items():
        if k in rule:
            seen = True
            if not any(fn(v) for v in rule[k]):
                return False
    return seen


def classify(p, cfg, protected_pids=frozenset()):
    """Order: governor/parent chain, protected, browser, close_allowed, throttle. Anything else is UNKNOWN."""
    if p["pid"] in protected_pids:
        return PROTECTED
    if not p.get("exe") and not p.get("cmdline") and p["pid"] <= 4:
        return PROTECTED
    for cls, key in ((PROTECTED, "protected"), (BROWSER, "browser"), (CLOSE, "close_allowed"), (THROTTLE, "throttle")):
        if any(rule_match(r, p) for r in cfg.get(key, [])):
            return cls
    return UNKNOWN


def is_browser_renderer(p, cfg):
    return cfg.get("browser_renderer_cmd", "--type=renderer") in " ".join(p.get("cmdline") or [])


def target_gb(total_gb, cfg, need_gb=0.0):
    floor = total_gb * cfg["target_free_pct"] / 100.0
    return max(floor, need_gb + floor)


# ---------- real operations ----------
ProcessPowerThrottling = 4
PROCESS_SET_INFORMATION, PROCESS_SET_QUOTA, PROCESS_QUERY_LIMITED = 0x200, 0x100, 0x1000


class POWER_THROTTLING(ctypes.Structure):
    _fields_ = [("Version", wt.ULONG), ("ControlMask", wt.ULONG), ("StateMask", wt.ULONG)]


class RealOps:
    def __init__(self, cfg):
        self.cfg = cfg
        self.skipped = set()  # APIs that failed on this build: logged once, then skipped
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.psapi = ctypes.WinDLL("psapi", use_last_error=True)
        self.u32 = ctypes.WinDLL("user32", use_last_error=True)
        self.k32.OpenProcess.restype = wt.HANDLE

    def mem(self):
        vm = psutil.virtual_memory()
        return vm.total / GB, vm.available / GB

    def settle(self):
        time.sleep(1.0)

    def procs(self):
        out = []
        for q in psutil.process_iter(["pid", "ppid", "name", "exe", "cmdline", "create_time", "memory_info"]):
            try:
                i = q.info
                out.append({"pid": i["pid"], "ppid": i["ppid"], "name": i["name"] or "", "exe": i["exe"] or "",
                            "cmdline": i["cmdline"] or [], "create_time": i["create_time"],
                            "rss": i["memory_info"].rss if i["memory_info"] else 0})
            except (psutil.Error, OSError):
                continue
        return out

    def protected_pids(self):
        s = {os.getpid()}
        try:
            for a in psutil.Process().parents():
                s.add(a.pid)
        except psutil.Error:
            pass
        return s

    def is_idle(self, pid):
        try:
            return psutil.Process(pid).cpu_percent(interval=0.3) < self.cfg.get("idle_cpu_pct", 5)
        except psutil.Error:
            return False

    def trim(self, pid):
        h = self.k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_QUERY_LIMITED, False, pid)
        if not h:
            return False
        try:
            return bool(self.psapi.EmptyWorkingSet(wt.HANDLE(h)))
        finally:
            self.k32.CloseHandle(wt.HANDLE(h))

    def get_prio(self, pid):
        try:
            return int(psutil.Process(pid).nice())
        except psutil.Error:
            return None

    def set_prio(self, pid, prio):
        try:
            psutil.Process(pid).nice(prio)
            return True
        except psutil.Error:
            return False

    def eco(self, pid, on):
        if "ecoqos" in self.skipped:
            return False
        h = self.k32.OpenProcess(PROCESS_SET_INFORMATION, False, pid)
        if not h:
            return False
        try:
            st = POWER_THROTTLING(1, 1, 1 if on else 0)  # ControlMask=1 owns the flag
            ok = self.k32.SetProcessInformation(wt.HANDLE(h), ProcessPowerThrottling, ctypes.byref(st), ctypes.sizeof(st))
            if not ok and ctypes.get_last_error() in (1, 50, 87, 120):  # API absent/unsupported on this build
                self.skipped.add("ecoqos")
                log(f"SKIP EcoQoS: SetProcessInformation unsupported (err {ctypes.get_last_error()})")
            return bool(ok)
        finally:
            self.k32.CloseHandle(wt.HANDLE(h))

    def close(self, p, grace):
        """WM_CLOSE to the process's top-level windows, then kill after grace seconds. Identity is rechecked."""
        try:
            q = psutil.Process(p["pid"])
            if abs(q.create_time() - p["create_time"]) > 1:
                return "gone"
        except psutil.Error:
            return "gone"
        pid = p["pid"]
        cb_t = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(hwnd, _):
            owner = wt.DWORD()
            self.u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            if owner.value == pid:
                self.u32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
            return True
        self.u32.EnumWindows(cb_t(cb), 0)
        try:
            q.wait(timeout=grace)
            return "closed"
        except psutil.TimeoutExpired:
            pass
        except psutil.Error:
            return "gone"
        try:
            q.kill()
            return "killed"
        except psutil.Error:
            return "gone"


# ---------- state ----------
def load_state():
    try:
        return json.loads(state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"changed": {}}


def save_state(st):
    log_dir().mkdir(parents=True, exist_ok=True)
    state_file().write_text(json.dumps(st, indent=1), encoding="utf-8")


# ---------- make-room ----------
def make_room(need_gb=0.0, job_name="", job_cmd=None, dry_run=False, max_step=3, force=False, cfg=None, ops=None):
    """Escalate until free >= target. Returns dict(actions, free_before, free_after, target, ok)."""
    cfg = cfg or load_config()
    ops = ops or RealOps(cfg)
    total, free0 = ops.mem()
    target = target_gb(total, cfg, need_gb)
    res = {"actions": [], "free_before": free0, "free_after": free0, "target": target, "ok": free0 >= target}
    if free0 >= target and not force:
        log(f"make-room {job_name}: free {free0:.2f} GB >= target {target:.2f} GB, nothing to do")
        return res
    prot = ops.protected_pids()
    procs = ops.procs()
    job_txt = (job_name + " " + " ".join(job_cmd or [])).lower()
    for p in procs:
        p["cls"] = classify(p, cfg, prot)
    state = load_state() if not dry_run else {"changed": {}}

    def act(desc):
        res["actions"].append(desc)
        if dry_run:
            print("DRY-RUN:", desc)

    def throttle_targets():
        out = []
        for p in procs:
            if p["cls"] == BROWSER and is_browser_renderer(p, cfg):
                out.append(p)
            elif p["cls"] == THROTTLE:
                skip = False
                for r in cfg.get("throttle", []):
                    if rule_match(r, p):
                        if r.get("_unless_job_matches") and r["_unless_job_matches"].lower() in job_txt:
                            skip = True
                        if r.get("_only_when_idle") and not ops.is_idle(p["pid"]):
                            skip = True
                        break
                if not skip:
                    out.append(p)
        return out

    def step1():
        for p in throttle_targets():
            act(f"trim working set {p['name']} pid={p['pid']} ({p['cls']})")
            if not dry_run:
                ops.trim(p["pid"])

    def step2():
        seen = set()
        for p in throttle_targets() + [q for q in procs if q["cls"] == BROWSER]:
            if p["pid"] in seen:
                continue
            seen.add(p["pid"])
            act(f"BELOW_NORMAL + EcoQoS {p['name']} pid={p['pid']} ({p['cls']})")
            if dry_run:
                continue
            key = f"{p['pid']}:{p['create_time']}"
            orig = ops.get_prio(p["pid"])
            if key not in state["changed"] and orig is not None:
                state["changed"][key] = {"pid": p["pid"], "create_time": p["create_time"], "name": p["name"], "orig_prio": orig}
            ops.set_prio(p["pid"], psutil.BELOW_NORMAL_PRIORITY_CLASS)
            ops.eco(p["pid"], True)

    def step3():
        for p in procs:
            if p["cls"] != CLOSE:  # browser, protected, unknown and throttle processes never reach here
                continue
            act(f"close (WM_CLOSE, kill after {cfg['close_grace_s']}s) {p['name']} pid={p['pid']}")
            if not dry_run:
                r = ops.close(p, cfg["close_grace_s"])
                log(f"  close {p['name']} pid={p['pid']} -> {r}")

    steps = [(1, "trim", step1), (2, "priority+EcoQoS", step2), (3, "close allowed apps", step3)]
    for n, label, fn in steps:
        if n > max_step:
            break
        before = ops.mem()[1]
        fn()
        if not dry_run:
            ops.settle()
        after = ops.mem()[1] if not dry_run else before
        log(f"make-room {job_name} step {n} ({label}): free {before:.2f} -> {after:.2f} GB (target {target:.2f})")
        res["free_after"] = after
        if not dry_run:
            save_state(state)
            if after >= target:
                break
    res["ok"] = res["free_after"] >= target
    return res


def restore(ops=None, cfg=None):
    """Restore priority and Efficiency Mode of still-alive recorded PIDs (pid + create time). Never relaunches."""
    if ops is None:
        ops = RealOps(cfg if cfg is not None else (load_config() if config_path().exists() else {}))
    st = load_state()
    done = 0
    alive = {p["pid"]: p["create_time"] for p in ops.procs()}
    for e in st.get("changed", {}).values():
        ct = alive.get(e["pid"])
        if ct is not None and abs(ct - e["create_time"]) < 1:
            ops.set_prio(e["pid"], e["orig_prio"])
            ops.eco(e["pid"], False)
            done += 1
    if st.get("changed"):
        log(f"restore: {done} of {len(st['changed'])} recorded processes restored")
    if state_file().exists():
        save_state({"changed": {}})
    return done


def status(cfg=None, ops=None):
    cfg = cfg or load_config()
    ops = ops or RealOps(cfg)
    total, free = ops.mem()
    target = target_gb(total, cfg)
    prot = ops.protected_pids()
    groups = {}
    for p in ops.procs():
        g = groups.setdefault(p["name"], {"rss": 0, "n": 0, "cls": set()})
        g["rss"] += p["rss"]
        g["n"] += 1
        g["cls"].add(classify(p, cfg, prot))
    lines = [f"RAM total {total:.1f} GB, used {total - free:.1f} GB ({(total - free) / total * 100:.0f}%), "
             f"free {free:.1f} GB ({free / total * 100:.0f}%), target >= {target:.1f} GB ({cfg['target_free_pct']}%): "
             f"{'OK' if free >= target else 'BELOW TARGET'}"]
    for name, g in sorted(groups.items(), key=lambda kv: -kv[1]["rss"])[:10]:
        lines.append(f"  {name:32s} {g['rss'] / GB:6.2f} GB  x{g['n']:<3d} {'/'.join(sorted(g['cls']))}")
    return "\n".join(lines)


def watch(interval=60, dry_run=False, iterations=None, cfg=None, ops=None, sleep=time.sleep):
    cfg = cfg or load_config()
    ops = ops or RealOps(cfg)
    below, last_state, i = 0, None, 0
    log(f"watch start interval={interval}s dry_run={dry_run}")
    while iterations is None or i < iterations:
        i += 1
        total, free = ops.mem()
        pct = free / total * 100
        below = below + 1 if pct < cfg["target_free_pct"] else 0
        state = "below" if below else "ok"
        if state != last_state:
            log(f"watch state {state}: free {free:.2f} GB ({pct:.0f}%)")
            last_state = state
        if below >= 2:
            deep = pct < cfg["watch_close_below_pct"]
            make_room(job_name="watch", dry_run=dry_run, max_step=3 if deep else 2, cfg=cfg, ops=ops)
        if iterations is None or i < iterations:
            sleep(interval)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ram_governor", description="Keep a floor of free RAM")
    ap.add_argument("--config", help="path to the JSON config (default: $MACHINE_GUARD_CONFIG or <state dir>)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    m = sub.add_parser("make-room")
    m.add_argument("--need-gb", type=float, default=0.0)
    m.add_argument("--max-step", type=int, default=3, choices=[1, 2, 3])
    m.add_argument("--force", action="store_true", help="act even if free RAM is already at target")
    m.add_argument("--dry-run", action="store_true")
    sub.add_parser("restore")
    w = sub.add_parser("watch")
    w.add_argument("--interval", type=float, default=60)
    w.add_argument("--dry-run", action="store_true")
    w.add_argument("--iterations", type=int, default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.cmd == "restore":
        print(f"restored {restore()} process(es)")
        return 0
    path = pathlib.Path(a.config) if a.config else config_path()
    if not path.is_file():
        print(f"ram_governor: no config at {path}. "
              "Copy examples/machine_guard/ram_governor.example.json there and edit it.",
              file=sys.stderr)
        return 2
    cfg = load_config(path)
    if a.cmd == "status":
        print(status(cfg=cfg))
    elif a.cmd == "make-room":
        r = make_room(a.need_gb, dry_run=a.dry_run, max_step=a.max_step, force=a.force, cfg=cfg)
        print(f"free before {r['free_before']:.2f} GB, after {r['free_after']:.2f} GB, target {r['target']:.2f} GB, "
              f"{'OK' if r['ok'] else 'BELOW TARGET'}, {len(r['actions'])} actions")
        if not a.dry_run:
            for x in r["actions"]:
                print(" ", x)
    elif a.cmd == "watch":
        try:
            watch(a.interval, a.dry_run, a.iterations, cfg=cfg)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
