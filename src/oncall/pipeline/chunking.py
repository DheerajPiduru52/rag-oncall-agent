"""Paragraph-aware character chunking.

Paragraphs are packed into chunks of at most chunk_size characters. A paragraph longer
than chunk_size is split on sentence ends, then on whitespace, then hard. Each chunk after
the first starts with up to chunk_overlap characters from the end of the previous chunk.
A trailing piece shorter than min_chunk_chars is merged into the previous chunk when that
keeps it within chunk_size, so chunk_size is a hard maximum.
"""

from __future__ import annotations

import re

from oncall.config import ChunkingConfig

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def validate(cfg: ChunkingConfig) -> None:
    """Reject only settings that would make the chunker loop forever or crash."""
    if cfg.chunk_size <= 0:
        raise ValueError(f"chunk_size must be positive, got {cfg.chunk_size}")
    if not 0 <= cfg.chunk_overlap < cfg.chunk_size:
        raise ValueError(
            f"chunk_overlap must be in [0, chunk_size), got {cfg.chunk_overlap} with chunk_size {cfg.chunk_size}")
    if cfg.chunk_overlap and cfg.chunk_overlap + 1 >= cfg.chunk_size:
        raise ValueError(  # the overlap prefix plus its newline must leave room for new text
            f"chunk_overlap {cfg.chunk_overlap} leaves no room in chunk_size {cfg.chunk_size}")
    if cfg.min_chunk_chars < 0:
        raise ValueError(f"min_chunk_chars must be >= 0, got {cfg.min_chunk_chars}")


def _split_long(text: str, size: int) -> list[str]:
    if len(text) <= size:
        return [text]
    pieces: list[str] = []
    current = ""
    for unit in _SENTENCE_END.split(text):
        while len(unit) > size:  # one sentence longer than size: split on whitespace, else hard
            cut = unit.rfind(" ", 0, size)
            cut = cut if cut > 0 else size
            if current:
                pieces.append(current)
                current = ""
            pieces.append(unit[:cut].strip())
            unit = unit[cut:].strip()
        candidate = f"{current} {unit}".strip() if current else unit
        if len(candidate) <= size:
            current = candidate
        else:
            pieces.append(current)
            current = unit
    if current:
        pieces.append(current)
    return [p for p in pieces if p]


def _tail(text: str, n: int) -> str:
    """Last n characters of text, starting at a word boundary when possible."""
    if n <= 0 or not text:
        return ""
    tail = text[-n:]
    space = tail.find(" ")
    return tail[space + 1:] if 0 <= space < len(tail) - 1 and len(text) > n else tail


def chunk_text(text: str, cfg: ChunkingConfig) -> list[str]:
    bodies = chunk_bodies(text, cfg)
    chunks: list[str] = []
    for i, body in enumerate(bodies):
        prefix = _tail(bodies[i - 1], cfg.chunk_overlap) if i > 0 else ""
        chunks.append(f"{prefix}\n{body}" if prefix else body)
    return chunks


def chunk_bodies(text: str, cfg: ChunkingConfig) -> list[str]:
    """The chunks without their overlap prefixes; joined, they hold the whole text in order."""
    validate(cfg)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    # Room left once the overlap prefix and its newline are added, so no chunk exceeds chunk_size.
    body_size = cfg.chunk_size - (cfg.chunk_overlap + 1 if cfg.chunk_overlap else 0)
    units: list[str] = []
    for para in paragraphs:
        units.extend(_split_long(para, body_size))

    bodies: list[str] = []
    current = ""
    for unit in units:
        candidate = f"{current}\n{unit}" if current else unit
        if len(candidate) <= body_size:
            current = candidate
        else:
            if current:
                bodies.append(current)
            current = unit
    if current:
        bodies.append(current)

    if (len(bodies) > 1 and len(bodies[-1]) < cfg.min_chunk_chars
            and len(bodies[-2]) + 1 + len(bodies[-1]) <= body_size):
        bodies[-2] = f"{bodies[-2]}\n{bodies[-1]}"
        bodies.pop()
    return bodies
