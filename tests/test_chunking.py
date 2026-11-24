import random
import re

import pytest

from oncall.config import ChunkingConfig
from oncall.pipeline.chunking import chunk_bodies, chunk_text, validate


def cfg(size=200, overlap=30, min_chars=40):
    return ChunkingConfig(chunk_size=size, chunk_overlap=overlap, min_chunk_chars=min_chars)


def nonspace(text):
    return re.sub(r"\s+", "", text)


def random_doc(rng: random.Random) -> str:
    vocab = ["duckdb", "parquet", "embedding", "index", "query", "the", "a", "vector",
             "chunk", "extract", "supercalifragilisticexpialidocious" * rng.randint(1, 4)]
    paras = []
    for _ in range(rng.randint(1, 12)):
        sentences = []
        for _ in range(rng.randint(1, 8)):
            sentences.append(" ".join(rng.choice(vocab) for _ in range(rng.randint(1, 40))) + ".")
        paras.append(" ".join(sentences))
    return "\n\n".join(paras)


@pytest.mark.parametrize("size,overlap,min_chars", [(200, 30, 40), (80, 0, 0), (1200, 150, 100), (50, 10, 5)])
def test_chunks_respect_size_and_cover_all_words(size, overlap, min_chars):
    rng = random.Random(size * 7 + overlap)
    c = cfg(size, overlap, min_chars)
    for _ in range(200):
        doc = random_doc(rng)
        chunks = chunk_text(doc, c)
        assert chunks and all(0 < len(ch) <= size for ch in chunks), [len(ch) for ch in chunks]
        bodies = chunk_bodies(doc, c)
        # No text lost, none duplicated, order kept: the bodies hold exactly the document's
        # non-whitespace characters in sequence (only whitespace may change at split points).
        assert nonspace("".join(bodies)) == nonspace(doc)
        # Each chunk is its body, prefixed (after the first) by the tail of the previous body.
        assert chunks[0] == bodies[0]
        for i in range(1, len(chunks)):
            assert chunks[i].endswith(bodies[i])
            prefix = chunks[i][: len(chunks[i]) - len(bodies[i])].rstrip("\n")
            assert len(prefix) <= overlap and bodies[i - 1].endswith(prefix)


def test_short_text_is_one_chunk():
    assert chunk_text("Hello world.", cfg()) == ["Hello world."]


def test_overlap_carries_tail_of_previous_chunk():
    text = "\n\n".join(f"Paragraph {i} " + "word " * 30 for i in range(6))
    chunks = chunk_text(text, cfg(200, 40, 0))
    assert len(chunks) > 2
    for prev, nxt in zip(chunks, chunks[1:], strict=False):
        first_line = nxt.split("\n", 1)[0]
        assert first_line and first_line in prev


def test_tiny_trailing_piece_is_merged_when_it_fits():
    text = "a" * 100 + "\n\n" + "tail."
    assert chunk_text(text, cfg(200, 0, 40)) == ["a" * 100 + "\ntail."]


def test_empty_text_gives_no_chunks():
    assert chunk_text("", cfg()) == []
    assert chunk_text("\n\n  \n", cfg()) == []


@pytest.mark.parametrize("bad", [cfg(0, 0, 0), cfg(-5, 0, 0), cfg(100, 100, 0), cfg(100, 99, 0), cfg(100, 10, -1)])
def test_validate_rejects_settings_that_cannot_work(bad):
    with pytest.raises(ValueError):
        validate(bad)
