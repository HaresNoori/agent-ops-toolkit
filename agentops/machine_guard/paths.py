"""Where logs, job records, state and config live. Resolved on each call so tests and users can redirect it."""
import os
import pathlib


def state_dir() -> pathlib.Path:
    """$MACHINE_GUARD_HOME if set, else ~/.machine-guard."""
    return pathlib.Path(os.environ.get("MACHINE_GUARD_HOME") or pathlib.Path.home() / ".machine-guard")
