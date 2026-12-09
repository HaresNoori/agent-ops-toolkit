"""Text helpers: HTML to text, quoted-reply stripping, sentence splitting, request and question detection.

Pure functions. Nothing here touches the file system or the network.
"""
from __future__ import annotations

import html.parser
import re

BODY_CHAR_CAP = 200_000

_BLOCK_TAGS = {"p", "div", "br", "tr", "li", "ul", "ol", "table", "h1", "h2", "h3", "h4", "h5", "h6",
               "blockquote", "section", "article", "header", "footer", "hr", "pre"}
_SKIP_TAGS = {"script", "style", "head", "title"}


class _HtmlText(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Visible text of an HTML body. Scripts and styles are dropped; links and images are not followed."""
    parser = _HtmlText()
    try:
        parser.feed(markup)
        parser.close()
        text = "".join(parser.parts)
    except Exception:  # malformed markup: fall back to removing anything that looks like a tag
        text = re.sub(r"<[^<>]*>", " ", markup)
    return re.sub(r"[ \t\xa0]+", " ", text)


# ---------- quoted replies, signatures, sentences ----------

_CUT = re.compile(r"^\s*(?:-{2,}\s*(?:original message|forwarded message)\b.*|_{10,})\s*$", re.I)
_ON_WROTE = re.compile(r"^On .{3,300}\bwrote:\s*$", re.I)
_BULLET = re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+")
_SALUTATION = re.compile(r"^\s*(?:hi|hello|hey|dear|good (?:morning|afternoon|evening))\b[^.?!\n]{0,60}[,:]?\s*$", re.I)
_ABBREV = ("e.g.", "i.e.", "mr.", "mrs.", "ms.", "dr.", "no.", "approx.", "etc.", "vs.", "inc.", "ltd.")
_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9\"“‘(\[])")


def own_text(body: str) -> list[str]:
    """Lines the sender wrote: quoted lines (starting with '>'), anything after a reply marker, and the signature are removed."""
    out: list[str] = []
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for i, line in enumerate(lines):
        if _CUT.match(line) or line.rstrip() in ("--", "-- "):
            break
        if _ON_WROTE.match(line) or (line.startswith("On ") and i + 1 < len(lines) and lines[i + 1].strip().lower() == "wrote:"):
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return out


def sentences(body: str) -> tuple[list[str], str | None]:
    """The sender's own sentences, whitespace collapsed (words are never changed), and the salutation line if any."""
    paragraphs: list[list[str]] = [[]]
    salutation = None
    for line in own_text(body):
        stripped = line.strip()
        if not stripped:
            paragraphs.append([])
        elif _SALUTATION.match(stripped) and salutation is None and not any(paragraphs):
            salutation = stripped
            paragraphs.append([])
        elif _BULLET.match(stripped):
            paragraphs.append([_BULLET.sub("", stripped, count=1)])
        else:
            paragraphs[-1].append(stripped)
    out: list[str] = []
    for para in paragraphs:
        text = re.sub(r"\s+", " ", " ".join(para)).strip()
        if not text:
            continue
        pieces = _SPLIT.split(text)
        merged: list[list[str]] = []
        joins_next = False   # the previous piece ended with an abbreviation, so the next piece continues it
        for piece in pieces:
            if joins_next:
                merged[-1].append(piece)
            else:
                merged.append([piece])
            joins_next = piece.lower().endswith(_ABBREV)
        out.extend(s for s in (" ".join(parts).strip() for parts in merged) if s)
    return out, salutation


# ---------- request and question detection ----------

_REQUEST = re.compile(
    r"\b(?:please(?!\s+(?:find|see|note|do not reply|don't reply|be advised|unsubscribe))|kindly|"
    r"could you|can you|would you|will you|could we|can we|need you to|i need|we need|you need to|"
    r"let me know|let us know|send (?:me|us|over)|remind me|make sure|don't forget|do not forget|"
    r"action required|must be (?:returned|sent|signed|paid|filed)|confirm (?:that|whether|if|by)|"
    r"i(?:'| wi)ll need|we(?:'| wi)ll need)\b", re.I)


def is_question(sentence: str) -> bool:
    return sentence.rstrip("\"')]”’ ").endswith("?")


def has_request_language(sentence: str) -> bool:
    return bool(_REQUEST.search(sentence))
