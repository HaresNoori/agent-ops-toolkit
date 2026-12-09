"""Inbox triage: read exported messages offline and write a triage table.

    python -B -m agentops.triage --input examples/triage/inbox --rules examples/triage/rules.json
    python -B -m agentops.triage --input mail.mbox --out triage-out --json
    python -B -m agentops.triage --list-rules

Reads a folder of .eml files, an .mbox file or a JSON file. Never opens a network connection and never sends, moves,
deletes or marks a message; input files are opened read-only. Output goes to stdout, or to files in the one folder
named by --out. Exit status: 0 when the run completed (bad messages are listed in the Errors section and do not change
it), 2 when the input, the rules file or the output location cannot be used.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

from . import engine, render
from .reader import DEFAULT_MAX_BYTES, DEFAULT_MAX_MESSAGES, DEFAULT_MAX_TOTAL_BYTES, InputError, read_input
from .rules import ConfigError, load_config, ordered_rules

_STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$", re.I)


class OutputError(Exception):
    pass


def _positive(text: str) -> int:
    n = int(text)
    if n < 1:
        raise argparse.ArgumentTypeError("must be a positive whole number")
    return n


def _target(out_dir: Path, stem: str, ext: str, protected: list[Path]) -> Path:
    """The one path an output file may take: <out_dir>/<stem><ext>. Refuses anything that would land elsewhere."""
    if not _STEM.fullmatch(stem) or _RESERVED.fullmatch(stem.split(".")[0]):
        raise OutputError(f"--name must be 1 to 64 letters, digits, dot, hyphen or underscore, starting with a letter or digit "
                          f"(and not a reserved device name): {stem[:40]!r}")
    target = out_dir / f"{stem}{ext}"
    if os.path.realpath(target.parent) != os.path.realpath(out_dir):
        raise OutputError("output path leaves the --out folder")
    if target.is_symlink():
        raise OutputError(f"{target.name} is a link; it will not be followed or replaced")
    if target.exists() and not target.is_file():
        raise OutputError(f"{target.name} exists and is not a regular file")
    for path in protected:
        if path.exists() and target.exists() and os.path.samefile(target, path):
            raise OutputError("output would overwrite the input or the rules file")
    return target


def _write(target: Path, text: str) -> None:
    """Write bytes (UTF-8, LF line ends on every platform) to a temporary file in the same folder, then rename."""
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".triage-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text.encode("utf-8", "replace"))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _say(text: str, stream=None) -> None:
    """Print one line. Characters the stream's encoding cannot hold are written as backslash escapes, never as a crash."""
    stream = stream or sys.stdout
    enc = getattr(stream, "encoding", None) or "ascii"
    try:
        line = (text + "\n").encode(enc, "backslashreplace").decode(enc)
    except LookupError:
        line = (text + "\n").encode("ascii", "backslashreplace").decode("ascii")
    stream.write(line)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agentops-triage", description="Triage exported e-mail offline: ACTIONABLE or NOISE, with the rule that fired.")
    ap.add_argument("--input", help="folder of .eml files, an .mbox file or a .json file")
    ap.add_argument("--rules", help="optional rules file (JSON): who 'me' and the team are, extra rules")
    ap.add_argument("--out", help="folder for the output files; without it the Markdown table goes to stdout")
    ap.add_argument("--name", default="triage", help="output file name without extension (default: triage)")
    ap.add_argument("--json", action="store_true", help="also write <name>.json (needs --out)")
    ap.add_argument("--max-bytes", type=_positive, default=DEFAULT_MAX_BYTES, help=f"largest file read, in bytes (default {DEFAULT_MAX_BYTES})")
    ap.add_argument("--max-messages", type=_positive, default=DEFAULT_MAX_MESSAGES, help=f"most messages read (default {DEFAULT_MAX_MESSAGES})")
    ap.add_argument("--max-total-bytes", type=_positive, default=DEFAULT_MAX_TOTAL_BYTES, help=f"most bytes read from a folder in total (default {DEFAULT_MAX_TOTAL_BYTES})")
    ap.add_argument("--list-rules", action="store_true", help="print the rules in the order they are tried, then exit")
    o = ap.parse_args(argv)
    try:
        cfg = load_config(Path(o.rules) if o.rules else None)
        if o.list_rules:
            for rid, cls, reason in ordered_rules(cfg):
                _say(f"{rid:<18} {cls:<10} {reason}")
            return 0
        if not o.input:
            ap.error("--input is required")
        if o.json and not o.out:
            raise OutputError("--json needs --out (JSON is written to a file, not to stdout)")
        input_path = Path(o.input)
        out_dir = Path(o.out) if o.out else None
        targets = []
        protected = [input_path] + ([Path(o.rules)] if o.rules else [])
        if out_dir is not None:
            if input_path.is_dir() and os.path.realpath(out_dir) == os.path.realpath(input_path):
                raise OutputError("--out must not be the input folder")
            if not out_dir.exists():
                if not out_dir.parent.is_dir():
                    raise OutputError(f"the parent of --out does not exist: {out_dir.parent}")
            elif not out_dir.is_dir():
                raise OutputError("--out exists and is not a folder")
            targets = [(_target(out_dir, o.name, ".md", protected), "md")]
            if o.json:
                targets.append((_target(out_dir, o.name, ".json", protected), "json"))
        read = read_input(input_path, o.max_bytes, o.max_messages, o.max_total_bytes)
        report = engine.triage(read.messages, cfg)
        name = input_path.name
        md = render.to_markdown(report, read.errors, name, cfg.source)
        if out_dir is None:
            sys.stdout.flush()
            sys.stdout.buffer.write(md.encode("utf-8", "replace"))
            sys.stdout.buffer.flush()
        else:
            out_dir.mkdir(exist_ok=True)
            for target, kind in targets:
                _write(target, md if kind == "md" else render.to_json(report, read.errors, name, cfg.source))
                _say(f"wrote {target}", sys.stderr)
        s = render.summary(report, read.errors)
        _say(f"triaged: {s['actionable']} actionable, {s['noise']} noise, {s['errors']} errors, "
             f"{s['duplicates_dropped']} duplicates dropped", sys.stderr)
        return 0
    except (InputError, ConfigError, OutputError) as e:
        _say(f"REFUSED: {e}", sys.stderr)
        return 2
    except OSError as e:
        _say(f"REFUSED: {e.strerror or type(e).__name__}: {getattr(e, 'filename', '') or ''}", sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
