"""Load the TOML config files under <root>/config. Python reads TOML with no extra dependency."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class CrawlConfig:
    user_agent: str
    min_delay_s: float
    timeout_s: float
    max_attempts: int


@dataclass(frozen=True)
class Source:
    name: str
    base_url: str
    license: str
    pages: tuple[str, ...]

    def urls(self) -> list[str]:
        return [self.base_url + page for page in self.pages]


@dataclass(frozen=True)
class ExtractConfig:
    include_tables: bool
    min_doc_chars: int


@dataclass(frozen=True)
class ChunkingConfig:
    chunk_size: int
    chunk_overlap: int
    min_chunk_chars: int


@dataclass(frozen=True)
class EmbeddingConfig:
    model: str
    dim: int
    batch_size: int
    normalize: bool


@dataclass(frozen=True)
class RetrievalConfig:
    top_k: int


@dataclass(frozen=True)
class Config:
    root: Path
    crawl: CrawlConfig
    sources: tuple[Source, ...]
    extract: ExtractConfig
    chunking: ChunkingConfig
    embedding: EmbeddingConfig
    retrieval: RetrievalConfig
    raw: dict[str, Any]
    sha256: str  # of the config files' bytes, recorded in every run's metadata

    def source(self, name: str) -> Source:
        return next(s for s in self.sources if s.name == name)


def load_config(root: Path | None = None) -> Config:
    root = Path(root) if root else REPO_ROOT
    files = [root / "config" / "sources.toml", root / "config" / "pipeline.toml"]
    digest = hashlib.sha256()
    parsed: list[dict[str, Any]] = []
    for path in files:
        data = path.read_bytes()
        digest.update(path.name.encode() + b"\0" + data)
        parsed.append(tomllib.loads(data.decode("utf-8")))
    sources_raw, pipeline_raw = parsed
    return Config(
        root=root,
        crawl=CrawlConfig(**sources_raw["crawl"]),
        sources=tuple(
            Source(s["name"], s["base_url"], s["license"], tuple(s["pages"]))
            for s in sources_raw["sources"]
        ),
        extract=ExtractConfig(**pipeline_raw["extract"]),
        chunking=ChunkingConfig(**pipeline_raw["chunking"]),
        embedding=EmbeddingConfig(**pipeline_raw["embedding"]),
        retrieval=RetrievalConfig(**pipeline_raw["retrieval"]),
        raw={"sources": sources_raw, "pipeline": pipeline_raw},
        sha256=digest.hexdigest(),
    )
