"""Deterministic HTML email builder.

The body is plain text: the first block is the greeting, the remaining blocks
(separated by blank lines) are paragraphs. The builder escapes HTML, gives every
paragraph an inline margin (Outlook resets ``p { margin: 0 }``, which makes
paragraphs run together), and adds the sign-off and signature itself, dropping
any the author already typed so it never appears twice.

Because the output is a pure function of (body, signature, optout), the pre-send
guard can rebuild it and byte-compare. A hand-edited or pasted HTML body fails.

    python -m agentops.mail.builder body.txt out.html [--optout]
"""
from __future__ import annotations

import html
import re
import sys
from dataclasses import dataclass
from pathlib import Path

TEMPLATE_PATH = Path(__file__).with_name("template.html")
PARA = '<p style="margin:0 0 14px 0;">{}</p>'
OPTOUT = ('<p style="margin:14px 0 0 0;font-size:8pt;color:#555555;">To stop future emails, '
          'reply &ldquo;no thanks&rdquo; and you will not be contacted again.</p>\n')
_SIGNOFF = re.compile(r"^((kind|best|warm)\s+)?regards,?$|^many thanks,?$|^thanks,?$", re.I)


@dataclass(frozen=True)
class Signature:
    name: str
    title: str
    org: str


def _template() -> str:
    return TEMPLATE_PATH.read_text(encoding="utf-8").replace("\r\n", "\n")


def parse_body(text: str) -> tuple[str, list[str]]:
    blocks = [b.strip() for b in text.replace("\r", "").split("\n\n") if b.strip()]
    if not blocks:
        raise ValueError("empty body")
    return blocks[0], blocks[1:]


def build_html(body_text: str, signature: Signature, optout: bool = False) -> str:
    greeting, paras = parse_body(body_text)
    sig_lines = {signature.name.lower(), signature.title.lower(), signature.org.lower()}
    # Drop a trailing sign-off or signature the author typed; the template adds both.
    while paras:
        lines = [ln.strip() for ln in paras[-1].splitlines() if ln.strip()]
        while lines and (_SIGNOFF.match(lines[-1]) or lines[-1].lower() in sig_lines):
            lines.pop()
        if lines and len(lines) == len([ln for ln in paras[-1].splitlines() if ln.strip()]):
            break  # last block is real content
        if lines:
            paras[-1] = "\n".join(lines)
            break
        paras.pop()
    esc = lambda s: html.escape(" ".join(s.split()), quote=False)  # noqa: E731  (unwraps hard line breaks)
    out = _template()
    out = out.replace("{{GREETING}}", esc(greeting))
    out = out.replace("{{PARAGRAPHS}}", "\n".join(PARA.format(esc(p)) for p in paras))
    out = out.replace("{{SIG_NAME}}", esc(signature.name))
    out = out.replace("{{SIG_TITLE}}", esc(signature.title))
    out = out.replace("{{SIG_ORG}}", esc(signature.org))
    out = out.replace("{{OPTOUT}}", OPTOUT if optout else "")
    return out


def html_to_text(html_body: str) -> str:
    """Plain-text alternative part, one paragraph per <p>, no hard wraps."""
    paras = re.findall(r"<p\b[^>]*>(.*?)</p>", html_body, re.S | re.I)
    return "\n\n".join(html.unescape(re.sub(r"<[^>]+>", "", p)).strip() for p in paras) + "\n"


DEMO_SIGNATURE = Signature("Alex Example", "Operations Lead (demo)", "Example Advisory Ltd (fictional)")


def main(argv: list[str] | None = None) -> int:
    from .lint import lint_html

    argv = list(sys.argv[1:] if argv is None else argv)
    optout = "--optout" in argv
    src, out = [a for a in argv if not a.startswith("--")][:2]
    built = build_html(Path(src).read_text(encoding="utf-8"), DEMO_SIGNATURE, optout)
    Path(out).write_text(built, encoding="utf-8", newline="\n")
    probs = lint_html(built)
    print("PASS" if not probs else "FAIL", out, "|", "; ".join(probs))
    return 1 if probs else 0


if __name__ == "__main__":
    raise SystemExit(main())
