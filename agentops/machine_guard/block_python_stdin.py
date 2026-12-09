"""Pre-tool hook for AI coding agents: refuse shell commands that are known to hurt a shared PC.

The failure it was written for: a `python -` stdin heredoc run by an agent can reach Python with no usable stdin.
Python then drops into the interactive REPL, which can loop on console errors and write gigabytes of log at full CPU.

It blocks a command before it runs when it:
  * runs Python with stdin as the program: `python -`, `python <<EOF`, `... | python`, or a bare `python`;
  * bulk-kills Python: `taskkill /IM python.exe`, `Stop-Process -Name python`, `pkill python`, `killall python`;
  * starts a heavy job (full test suite, media or speech-to-text work) without guarded_run.

Protocol: reads a JSON payload on stdin containing `tool_input.command`. To deny, it prints a JSON object with
`hookSpecificOutput.permissionDecision = "deny"` and exits 0. To allow, it prints nothing. An agent CLI with a
different pre-tool hook format needs a small adapter around check().

It is a pattern matcher, not a sandbox: it catches common accidents, not a determined bypass.
"""
import json
import re
import sys

EXE = r"(?:py|python(?:3(?:\.\d+)?)?)(?:\.exe)?[\"']?"
PY = r"(?:^|[\s;&|(/\\])" + EXE
FLAGS = r"(?:\s+-[BIOsuEqVv]+|\s+-[XW]\s*[^\s-]\S*)*"  # flags that take no program; -X/-W carry a value
RULES = [
    (re.compile(PY + FLAGS + r"\s+-(?:\s|$|<)", re.I | re.M), "python reading its program from stdin (`python -`)"),
    (re.compile(PY + FLAGS + r"\s*<<", re.I), "a heredoc piped into python"),
    (re.compile(r"\|\s*" + EXE + FLAGS + r"\s*(?:$|[;&|)])", re.I | re.M), "a pipe into bare python"),
    (re.compile(PY + FLAGS + r"\s*(?:$|[;&|)]|2?>)", re.I | re.M), "bare python with no script, -c or -m"),
    (re.compile(r"taskkill\b[^\n]*?/IM\s+\"?python", re.I), "a bulk kill of every python.exe"),
    (re.compile(r"Stop-Process\b[^\n]*?-Name\s+\"?python", re.I), "a bulk kill of every python process"),
    (re.compile(r"\b(?:pkill|killall)\b[^\n]*python", re.I), "a bulk kill of every python process"),
]

# Heavy jobs must run under guarded_run. Edit this list to match your own heavy work.
HEAVY = [
    (re.compile(r"\bpytest\b(?:\s+-\S+)*(?:\s+\S+)*?\s+tests(?:[/\\](?:integration|e2e))?[/\\]?(?:\s|$)", re.I),
     "a full test-suite run"),
    (re.compile(r"\bunittest\s+discover\b", re.I), "a full test-suite run (unittest discover)"),
    (re.compile(r"\bnode\s+--test\b(?![^\n]*\.test\.js)", re.I), "a full frontend test run"),
    (re.compile(r"\bffmpeg\b|\bwhisper\b", re.I), "a media or speech-to-text job"),
]

# A heavy job is exempt only when guarded_run is the program actually being run, the heavy command sits after its
# "--", and nothing else is chained on. An incidental mention of guarded_run is not enough.
WRAPPED = re.compile(
    r'^\s*(?:cd\s+(?:"[^"]*"|\'[^\']*\'|[^;&|\s]+)\s*(?:;|&&)\s*)?'      # optional single leading cd
    r'(?:"[^"]*[\\/])?(?:py|python(?:3(?:\.\d+)?)?)(?:\.exe)?"?'         # the python executable
    r'(?:\s+-[BIOsuEqVv]+)*'
    r'\s+(?:-m\s+agentops\.machine_guard\.guarded_run|"?[^\s"]*[\\/]?guarded_run\.py"?)'  # running the guard itself
    r'(?:\s+--?[\w-]+(?:\s+(?!--)[^\s;&|]+)?)*\s+--\s+[^;&|]+$', re.I)   # its flags, then -- and the job, unchained


def wrapped(cmd: str) -> bool:
    return bool(WRAPPED.match(cmd.strip()))


def check(cmd: str):
    """Return the reason to block, or None to allow."""
    for rx, why in RULES:
        if rx.search(cmd):
            return why
    if not wrapped(cmd):
        for rx, why in HEAVY:
            if rx.search(cmd):
                return why + " not launched through guarded_run"
    return None


def deny_message(why: str) -> str:
    if "guarded_run" in why:
        return (f"Blocked: {why}. Run heavy jobs under the resource guard: "
                "python -B -m agentops.machine_guard.guarded_run --name <job> --budget-min <N> -- <command>. "
                "It caps the job tree's CPU, checks it periodically, and stops only that job at its limits.")
    return (f"Blocked: {why}. This kind of command can leave a runaway REPL or stop other people's processes. "
            "Write the code to a .py file and run `python -B file.py`, or use `python -c` with non-empty code, "
            "or `python -m module`. To stop a process, use its verified PID only.")


def main() -> int:
    try:
        data = json.load(sys.stdin)
        cmd = str((data.get("tool_input") or {}).get("command") or "")
    except Exception:
        return 0  # never block on a malformed payload
    why = check(cmd)
    if why:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": deny_message(why)}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
