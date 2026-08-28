"""
chunking.py — Structure-preserving chunking.

Chunking quality bounds retrieval quality, which bounds answer quality. A clause
split across two chunks, or merged with an unrelated one, produces wrong
retrieval no matter how good the model is.

So we split on structural boundaries (headings / clause sections) and split
*within* a section only when it is too long — never by blind fixed-size windows
across the whole document. Each chunk keeps:

    section_ref  — e.g. "8.2 Cap on Damages"
    char_start / char_end — its exact span in the parsed markdown

Those are what make a later citation checkable and human-verifiable: a user can
click a claim and land on the exact contract text. We walk the markdown source
directly rather than using MarkdownHeaderTextSplitter, because that splitter
reflows the text it returns — which destroys the offsets we need.
"""

import hashlib
import re
from typing import Optional

from langchain_text_splitters import RecursiveCharacterTextSplitter

from Database.vector_db import Chunk
from system._heading import detect_heading
from system.config import CHUNK_OVERLAP, CHUNK_SIZE


#: "8.2", "8.2.1", "Section 8", "ARTICLE IV", "12." at the start of a heading.
_SECTION_NUM = re.compile(
    r"^\s*(?:(?:section|clause|article|art\.?)\s+)?"
    r"(\d+(?:\.\d+)*|[IVXLC]+)\s*[.):-]?\s+",
    re.IGNORECASE,
)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def has_section_number(section_ref: str) -> Optional[str]:
    m = _SECTION_NUM.match(section_ref or "")
    return m.group(1) if m else None


def _split_sections(markdown: str) -> list:
    """
    Walk the markdown line by line, tracking byte offsets, and cut a new section
    at every heading. Returns (section_ref, start, end) with exact spans.
    """
    lines = markdown.splitlines(keepends=True)
    stack: dict = {}
    sections: list = []
    cur_ref, cur_start = "", 0
    offset = 0
    seen_any = False

    for line in lines:
        found = detect_heading(line)
        if found:
            level, title = found
            if seen_any and offset > cur_start:
                sections.append((cur_ref, cur_start, offset))
            # a heading replaces its level and invalidates everything deeper
            stack = {k: v for k, v in stack.items() if k < level}
            stack[level] = title
            cur_ref = stack[max(stack)] if stack else title
            cur_start = offset
            seen_any = True
        offset += len(line)

    if offset > cur_start:
        sections.append((cur_ref, cur_start, offset))
    return sections or [("", 0, len(markdown))]


def _locate(haystack: str, needle: str, cursor: int) -> int:
    """Find `needle`'s offset, tolerating whitespace the splitter trimmed."""
    for probe in (needle, needle.strip(), needle.strip()[:80]):
        if not probe:
            continue
        idx = haystack.find(probe, cursor)
        if idx != -1:
            return idx
        idx = haystack.find(probe)
        if idx != -1:
            return idx
    return -1


def chunk_markdown(markdown: str, *, document_id: str, source: str = "") -> list:
    """
    Split parsed markdown into chunks that each carry a section_ref and a span.

    Returns Chunk objects ready for VectorDB.add_chunks(). Every returned chunk
    satisfies `markdown[c.char_start:c.char_end] == c.text`.
    """
    if not markdown or not markdown.strip():
        return []

    within_section = RecursiveCharacterTextSplitter(
        separators=["\n\n", "\n", ". ", " "],
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        length_function=len,
    )

    chunks: list = []
    index = 0

    for section_ref, sec_start, sec_end in _split_sections(markdown):
        body = markdown[sec_start:sec_end]
        if not body.strip():
            continue

        pieces = within_section.split_text(body) if len(body) > CHUNK_SIZE else [body]
        cursor = 0

        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue

            local = _locate(body, piece, cursor)
            if local == -1:
                continue
            # Re-slice from the source so text and span always agree exactly.
            start = sec_start + local
            end = start + len(piece)
            text = markdown[start:end]
            cursor = local + 1

            chunks.append(
                Chunk(
                    chunk_id=f"{document_id[:12]}_{index:04d}",
                    document_id=document_id,
                    text=text,
                    section_ref=section_ref or f"chars {start}-{end}",
                    chunk_index=index,
                    char_start=start,
                    char_end=end,
                    source=source,
                    content_hash=content_hash(text),
                )
            )
            index += 1

    return chunks
