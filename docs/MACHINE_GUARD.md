# machine_guard

**Run several AI coding agents and heavy jobs on one Windows PC without taking it down.**

Agents start processes freely. Put a few of them on one workstation next to a geospatial export, a full test suite or a media job, and the machine runs out of memory or sits at full CPU. One badly formed command can leave an interpreter looping and filling the disk. These are four small, separate tools for that, in plain Python.

| Tool | What it does | What it can touch |
|---|---|---|
| **RAM floor governor** (`ram_governor`) | Keeps a set share of RAM free: trims working sets, then lowers priority and requests Efficiency Mode, then closes apps you have marked closeable | Only processes your config lists. Unlisted processes are left alone |
| **Heavy-job wrapper** (`guarded_run`) | Runs one heavy job inside a Windows Job Object with a CPU cap, a runtime budget, log and disk limits | Only the job it started and that job's children |
| **Runaway watchdog** (`runaway_watchdog`) | Reports Python processes that look like a stuck REPL, and very large growing logs | Nothing. Alert only |
| **Stdin-heredoc blocker** (`block_python_stdin`) | A pre-tool hook that refuses `python -` heredocs, bulk Python kills and unwrapped heavy jobs | Only the command the agent is about to run |

## Requirements and install

Windows 10 or 11 and Python 3.10+. Run the commands below from the repository root, or put the repository on `PYTHONPATH` (a hook or a guarded job started from another folder needs this). `pip install .` also works and makes `agentops` importable from anywhere in that environment.

`psutil` (5.9 or later) is an optional dependency, used only by the RAM governor:

```bash
pip install psutil
```

The wrapper, watchdog and hook use the standard library only. Without `psutil`, `guarded_run --make-room` warns and runs the job anyway.

Logs, job records and state go to `~/.machine-guard`, or to `MACHINE_GUARD_HOME` if you set it. The governor config path can be set with `MACHINE_GUARD_CONFIG`.

## Heavy-job wrapper

```bash
python -B -m agentops.machine_guard.guarded_run --name nightly-tests --budget-min 15 -- python -B -m pytest tests -q
```

`--budget-min` is required. Flags can tighten the limits but not relax them.

| Limit | Default and bound |
|---|---|
| Logical CPUs (`--cpus`) | at most 2 |
| Hard CPU-rate cap, share of the whole machine (`--cpu-cap`) | 25 %, cannot be disabled |
| Check interval (`--interval`) | at most 15 s |
| Output log (`--max-log-mb`) | at most 200 MB |
| Runtime (`--budget-min`) | at most 480 min |
| Free disk (`--min-free-gb`) | at least 5 GB |

The child starts suspended and runs only once it is confirmed inside the Job Object. If the limits cannot be applied, nothing is launched. One guarded job runs at a time. These bounds suit a shared workstation; to change them, edit `POLICY` in the source.

Add `--make-room` to run the RAM governor before the job and restore priorities afterwards. It is off by default because it can close applications.

## RAM floor governor

Copy [examples/machine_guard/ram_governor.example.json](../examples/machine_guard/ram_governor.example.json) to `~/.machine-guard/ram_governor.json` and replace the fictional `Example*` names with your own. Then look before you let it act:

```bash
python -B -m agentops.machine_guard.ram_governor status
python -B -m agentops.machine_guard.ram_governor make-room --dry-run --force
python -B -m agentops.machine_guard.ram_governor make-room --need-gb 4
python -B -m agentops.machine_guard.ram_governor restore
python -B -m agentops.machine_guard.ram_governor watch --dry-run
```

| Class | Treatment |
|---|---|
| `protected` | Never touched. Put your agent CLIs, mail client and anything holding unsaved work here |
| `browser` | Never closed. Renderer working sets are trimmed and priority lowered |
| `throttle` | Trimmed and lowered, never closed |
| `close_allowed` | Sent a close request, then **killed** after `close_grace_s` seconds. Unsaved work can be lost |
| not listed | Never touched |

`restore` resets priority and Efficiency Mode on processes that are still running. It does not relaunch anything.

## Runaway watchdog

```bash
python -B -m agentops.machine_guard.runaway_watchdog --root "<folder where your agent CLI writes task output>"
```

## Pre-tool hook

For any AI coding-agent CLI that can run a command before a shell tool call. The hook reads JSON with `tool_input.command` on stdin and prints a `permissionDecision: "deny"` object to block. See [examples/machine_guard/agent_hook_settings.example.json](../examples/machine_guard/agent_hook_settings.example.json). If your CLI uses another payload or reply format, wrap `check(command)` in a short adapter.

## Tests

```bash
pip install pytest psutil
python -B -m pytest tests/machine_guard -q
```

The governor tests use mocked process lists. The wrapper tests start tiny real child processes that last seconds. The watchdog tests mock the process query. These tests use pytest and are not collected by the toolkit's `unittest` discovery. On other platforms the wrapper and governor tests are not collected.

## Limitations

These tools reduce the chance of common accidents. They are not a sandbox and not a security boundary.

### Not covered

- **Platform.** The wrapper and governor use Windows APIs. They do not run on Linux or macOS.
- **Jobs that bypass the tools.** Anything started outside the hooked shell tools, in a command shape the patterns do not recognise, or by a process without the hook, is not guarded.
- **The one-job lock** is per Windows logon session and only sees jobs launched through the wrapper. It is not a machine-wide lock.
- **Temperature** is not measured. CPU percentage is not a temperature.
- **Memory** of a guarded job is recorded but not capped.
- **Device health** is not guaranteed. The wrapper bounds CPU, runtime, log size and free disk for the jobs it wraps, and nothing more.

### Untested or only partly tested

- The test suite has been run on one machine: Windows 11 with Python 3.14. Other versions, including the stated 3.10 minimum, and installing `psutil` or `pytest` into a clean environment, have not been verified.
- The governor's real working-set trim, priority change, Efficiency Mode call, window-close request and forced kill are exercised only through mocks in the test suite.
- **Efficiency Mode (EcoQoS)** depends on the Windows build and hardware. Where the call is reported as unsupported it is logged once and skipped; where it is accepted it may still make little difference.
- The watchdog's process query goes through PowerShell and is mocked in the tests.
- The hook has been tested against one payload and reply format. Other agent CLIs need checking.
- No testing has been done on servers, multi-user machines or locked-down corporate builds.

### Risks to weigh

- `close_allowed` processes are killed if they do not close in time. Unsaved work can be lost. Start with `--dry-run`.
- Name-based rules can match more than you intend. Check `status` output and prefer narrow rules (`name` plus `exe_contains`).
- The hook matches text. It will sometimes block a harmless command or allow a harmful one written differently, and a guarded script path containing spaces is not recognised (use `-m agentops.machine_guard.guarded_run`).

## Prior art

The ideas are not new: priority demotion as in Process Lasso's ProBalance, working-set emptying as in Sysinternals RAMMap, Windows Efficiency Mode (EcoQoS), and Windows Job Objects. This puts them together for a PC shared by AI agents.
