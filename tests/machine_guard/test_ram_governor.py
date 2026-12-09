"""RAM governor tests with mocked operations and fictional process lists. No real process is touched."""
import pathlib

import pytest

from agentops.machine_guard import ram_governor as rg

CFG = rg.load_config(pathlib.Path(__file__).resolve().parents[2] / "examples" / "machine_guard" / "ram_governor.example.json")
APPS = r"C:\Apps"


def P(pid, name, exe="", cmd=(), ct=1000.0):
    return {"pid": pid, "ppid": 0, "name": name, "exe": exe, "cmdline": list(cmd), "create_time": ct, "rss": 10 ** 8}


PROCS = [
    P(100, "ExampleAgentCLI.exe", APPS + r"\ExampleAgentCLI.exe"),
    P(102, "node.exe", APPS + r"\node.exe", ["node", "example-message-broker/index.js"]),
    P(103, "node.exe", APPS + r"\node.exe", ["node", "something-else.js"]),
    P(105, "examplemail.exe", APPS + r"\examplemail.exe"),
    P(106, "svchost.exe", r"C:\Windows\System32\svchost.exe"),
    P(107, "explorer.exe", r"C:\Windows\explorer.exe"),
    P(110, "msedge.exe", APPS + r"\msedge.exe", ["msedge.exe"]),
    P(111, "msedge.exe", APPS + r"\msedge.exe", ["msedge.exe", "--type=renderer"]),
    P(112, "chrome.exe", APPS + r"\chrome.exe", ["chrome.exe", "--type=renderer"]),
    P(120, "ExampleChat.exe", APPS + r"\ExampleChat.exe"),
    P(121, "examplegis.exe", APPS + r"\examplegis.exe"),
    P(122, "exampleoffice.bin", APPS + r"\exampleoffice.bin"),
    P(130, "ExampleAssistant.exe", APPS + r"\ExampleAssistant.exe"),
    P(140, "mystery.exe", APPS + r"\mystery.exe"),
    P(141, "python.exe", APPS + r"\python.exe"),  # stands for the governor itself
]


class FakeOps:
    def __init__(self, free_seq, procs=PROCS, idle=True):
        self.total = 32.0
        self.free_seq = list(free_seq)  # popped on each mem() call; the last value repeats
        self.pr = procs
        self.calls = []
        self.prio = {}
        self.idle = idle

    def mem(self):
        v = self.free_seq.pop(0) if len(self.free_seq) > 1 else self.free_seq[0]
        return self.total, v

    def settle(self):
        pass

    def procs(self):
        return [dict(p) for p in self.pr]

    def protected_pids(self):
        return {141, 999}

    def is_idle(self, pid):
        return self.idle

    def trim(self, pid):
        self.calls.append(("trim", pid))

    def get_prio(self, pid):
        return self.prio.get(pid, 32)

    def set_prio(self, pid, pr):
        self.calls.append(("prio", pid, pr))
        self.prio[pid] = pr

    def eco(self, pid, on):
        self.calls.append(("eco", pid, on))

    def close(self, p, grace):
        self.calls.append(("close", p["pid"]))
        return "closed"

    def pids(self, kind):
        return [c[1] for c in self.calls if c[0] == kind]


@pytest.mark.parametrize("pids,expected", [
    ((100, 102, 105, 106, 107, 141), rg.PROTECTED),
    ((110, 111, 112), rg.BROWSER),
    ((120, 121, 122), rg.THROTTLE),
    ((130,), rg.CLOSE),
    ((103, 140), rg.UNKNOWN),
])
def test_classification(pids, expected):
    for pid in pids:
        p = next(x for x in PROCS if x["pid"] == pid)
        assert rg.classify(p, CFG, frozenset({141})) == expected, pid


def test_target():
    assert rg.target_gb(32, CFG) == pytest.approx(8.0)
    assert rg.target_gb(32, CFG, 3) == pytest.approx(11.0)


def test_noop_when_enough_free():
    o = FakeOps([12.0])
    assert rg.make_room(ops=o, cfg=CFG)["ok"]
    assert o.calls == []


def test_stops_after_step_1_when_enough():
    o = FakeOps([5.0, 5.0, 9.0])  # initial, before step 1, after step 1
    assert rg.make_room(ops=o, cfg=CFG)["ok"]
    assert set(o.pids("trim")) == {111, 112, 120, 121, 122}
    assert o.pids("prio") == [] and o.pids("close") == []


def test_escalates_to_close():
    o = FakeOps([5.0])  # never recovers
    assert not rg.make_room(ops=o, cfg=CFG)["ok"]
    assert o.pids("close") == [130]
    assert set(o.pids("prio")) >= {110, 111, 112, 120}
    assert all(c[2] is True for c in o.calls if c[0] == "eco")


def test_browser_never_closed_and_protected_untouched():
    o = FakeOps([5.0])
    rg.make_room(ops=o, cfg=CFG)
    assert not set(o.pids("close")) & {110, 111, 112}
    assert not {c[1] for c in o.calls} & {100, 102, 103, 105, 106, 107, 140, 141}
    assert 110 not in o.pids("trim")  # the browser's main process is never trimmed


def test_job_match_and_busy_process_skipped():
    o = FakeOps([5.0, 5.0, 9.0], idle=False)
    rg.make_room(ops=o, cfg=CFG, job_name="gis-run", max_step=1)
    assert 121 not in o.pids("trim") and 122 not in o.pids("trim")
    assert 120 in o.pids("trim")


def test_max_step_and_need_gb():
    o = FakeOps([9.0])
    assert not rg.make_room(need_gb=3, ops=o, cfg=CFG, max_step=1)["ok"]  # target 11, step 1 only
    assert o.pids("close") == [] and o.pids("prio") == []


def test_dry_run_changes_nothing():
    o = FakeOps([5.0])
    r = rg.make_room(ops=o, cfg=CFG, dry_run=True)
    assert o.calls == []
    assert any("close" in a for a in r["actions"])
    assert not rg.state_file().exists()


def test_restore():
    o = FakeOps([5.0])
    rg.make_room(ops=o, cfg=CFG, max_step=2)
    assert rg.load_state()["changed"]["120:1000.0"]["orig_prio"] == 32
    o2 = FakeOps([9.0], procs=[p for p in PROCS if p["pid"] != 121])  # 121 has exited
    assert rg.restore(ops=o2, cfg=CFG) > 0
    restored = {c[1]: c[2] for c in o2.calls if c[0] == "prio"}
    assert restored[120] == 32 and 121 not in restored
    assert all(c[2] is False for c in o2.calls if c[0] == "eco")
    assert rg.load_state()["changed"] == {}


def test_restore_ignores_reused_pid():
    rg.save_state({"changed": {"120:1000.0": {"pid": 120, "create_time": 1000.0, "name": "x", "orig_prio": 32}}})
    o = FakeOps([9.0], procs=[P(120, "other.exe", ct=5000.0)])
    assert rg.restore(ops=o, cfg=CFG) == 0


def test_watch_needs_two_low_checks_and_does_not_close_above_close_floor():
    o = FakeOps([7.0])  # 22 %: below 25 but above 15
    rg.watch(interval=0, iterations=3, cfg=CFG, ops=o, sleep=lambda s: None)
    assert o.pids("trim") and o.pids("close") == []
    once = FakeOps([7.0])
    rg.watch(interval=0, iterations=1, cfg=CFG, ops=once, sleep=lambda s: None)
    assert once.calls == []


def test_watch_closes_below_close_floor():
    o = FakeOps([4.0])  # 12.5 %
    rg.watch(interval=0, iterations=2, cfg=CFG, ops=o, sleep=lambda s: None)
    assert o.pids("close")


def test_cli_without_config_refuses(capsys):
    assert rg.main(["status"]) == 2
    assert "no config" in capsys.readouterr().err
