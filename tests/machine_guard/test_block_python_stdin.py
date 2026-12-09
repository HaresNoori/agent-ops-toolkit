"""Hook tests: commands that must be blocked, commands that must pass, and the payload round trip."""
import io
import json

import pytest

from agentops.machine_guard import block_python_stdin as hook

GUARD = "python -B -m agentops.machine_guard.guarded_run"


@pytest.mark.parametrize("cmd", [
    "python - <<'EOF'\nprint(1)\nEOF",
    "python -B - <<EOF\nEOF",
    "cd x; python -",
    "python <<'EOF'\nprint(1)\nEOF",
    "cat a.py | python",
    "echo x | python -B",
    "python",
    "python -B",
    "python 2>/dev/null",
    "taskkill /F /IM python.exe",
    "Stop-Process -Name python -Force",
    "pkill -f python",
    '"C:/Python/python.exe" -',
    "python -B -m pytest tests/integration -q",
    "cd repo; python -m pytest -q tests",
    "python -B -m unittest discover -s tests",
    "ffmpeg -i a.mp4 b.wav",
    "echo guarded_run.py; python -B -m pytest tests -q",
    "python -B -m pytest tests -q # guarded_run.py",
    f"{GUARD} --name s --budget-min 5 -- echo hi; python -B -m pytest tests -q",
    f"{GUARD} --name s --budget-min 5 -- echo hi && ffmpeg -i a b",
    "python -B -m pytest tests -q | tee guarded_run.py.log",
])
def test_blocked(cmd):
    assert hook.check(cmd)


@pytest.mark.parametrize("cmd", [
    "python -B tools/seed.py --help",
    "python -B -m pytest tests/test_one.py -q",
    f"{GUARD} --name s --budget-min 20 -- python -B -m pytest tests -q",
    "python -B C:/tools/machine_guard/guarded_run.py --name s --budget-min 20 -- python -B -m pytest tests -q",
    f'cd "C:/My Work/repo" && {GUARD} --name s --budget-min 20 --cpus 1 -- python -B -m pytest tests -q',
    'python -B -c "import sys; print(sys.version)"',
    "node --test tests/frontend/a.test.js",
    "git commit -m 'python - notes'",
    "Stop-Process -Id 1234 -Confirm:$false",
    "python -X utf8 script.py",
    "grep -n python file.txt",
])
def test_allowed(cmd):
    assert hook.check(cmd) is None


def run_hook(monkeypatch, capsys, payload):
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    assert hook.main() == 0
    return capsys.readouterr().out


def test_payload_denied(monkeypatch, capsys):
    out = run_hook(monkeypatch, capsys, json.dumps({"tool_input": {"command": "python -"}}))
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("payload", [
    json.dumps({"tool_input": {"command": "git status"}}), "not json", "[1, 2]", "{}",
])
def test_payload_allowed_or_malformed_is_silent(monkeypatch, capsys, payload):
    assert run_hook(monkeypatch, capsys, payload) == ""
