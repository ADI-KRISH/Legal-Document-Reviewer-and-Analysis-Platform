"""
_heading.py — Legal heading detection.

Contracts almost never parse into markdown headings. PyMuPDF renders
"ARTICLE 1: DEFINITION OF CONFIDENTIAL INFORMATION" as a bare line, so a
chunker that only understands "#" finds no structure at all and every citation
degrades to a character offset. These patterns recover the section structure
that the document actually uses.
"""

import re

_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*$")

_LABELLED = re.compile(
    r"^\s*(ARTICLE|SECTION|CLAUSE|SCHEDULE|EXHIBIT|ANNEX|APPENDIX|PART)\s+"
    r"([0-9]+(?:\.[0-9]+)*|[IVXLC]+)\s*[:.\-\u2013\u2014]?\s*(.*)$",
    re.IGNORECASE,
)

#: "7.1 Governing Law" on its own line, or "7.1 Governing Law. This Agreement..."
_NUMBERED = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)*)\s+([A-Z][A-Za-z /&'-]{2,60})(\.|\s*$)")

_CAPS = re.compile(r"^\s*([A-Z][A-Z0-9 ,'&./()\u2013\u2014-]{3,79})\s*$")

_NOT_A_HEADING = {"IN WITNESS WHEREOF", "AND"}


def detect_heading(line: str):
    """
    Return (level, title) when `line` starts a section, else None.

    level 1 is the outermost heading. Sub-clause numbering ("8.2") nests one
    level deeper per dot so a chunk inherits its nearest enclosing heading.
    """
    raw = line.rstrip("\n")
    if not raw.strip():
        return None

    m = _MD.match(raw)
    if m:
        return len(m.group(1)), " ".join(m.group(2).split())

    m = _LABELLED.match(raw)
    if m:
        kind, num, rest = m.group(1).upper(), m.group(2), (m.group(3) or "").strip()
        title = (kind.title() + " " + num + (": " + rest if rest else "")).strip()
        return 1, " ".join(title.split())

    m = _NUMBERED.match(raw)
    if m:
        num, title = m.group(1), m.group(2).strip()
        return 1 + num.count("."), " ".join((num + " " + title).split())

    m = _CAPS.match(raw)
    if m:
        title = " ".join(m.group(1).split())
        if title in _NOT_A_HEADING or len(title.split()) > 12:
            return None
        # A line of prose that happens to be uppercase is not a heading.
        if title.endswith((".", ";", ",")):
            return None
        return 1, title

    return None
