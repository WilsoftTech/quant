"""Reproducible hashes of tariff evidence.

A web page's raw bytes change on every request (script nonces, bot-protection tokens), so their
hash proves nothing later. HTML evidence is therefore identified by the hash of its *visible
text*; any other file (a PDF tariff guide, a screenshot) by the hash of its bytes.
"""

from __future__ import annotations

import hashlib
from html.parser import HTMLParser
from pathlib import Path


class _VisibleText(HTMLParser):
    _HIDDEN = frozenset({"script", "style", "noscript", "template", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._HIDDEN:
            self._hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._HIDDEN and self._hidden:
            self._hidden -= 1

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if text and not self._hidden:
            self.parts.append(text)


def visible_text(html: str) -> str:
    parser = _VisibleText()
    parser.feed(html)
    parser.close()
    return "\n".join(parser.parts)


def evidence_sha256(path: str | Path) -> str:
    file = Path(path)
    content = file.read_bytes()
    if file.suffix.lower() in {".html", ".htm"}:
        content = visible_text(content.decode("utf-8", errors="replace")).encode("utf-8")
    return hashlib.sha256(content).hexdigest()
