"""Gold: embed the run's chunks and load them into a LanceDB table.

The table schema has a fixed vector width taken from embedding.dim in config/pipeline.toml.
If the model produces vectors of another width (for example after a model swap), the step
fails with code embedding_dimension_mismatch instead of loading anything.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pyarrow as pa

from oncall.config import Config
from oncall.pipeline.embed import Embedder
from oncall.pipeline.runlog import RunContext, StepFailed
from oncall.pipeline.store import Store

TABLE = "chunks"


def lance_dir(data_dir: Path, run_id: str) -> Path:
    return data_dir / "runs" / run_id / "lancedb"


def schema(dim: int) -> pa.Schema:
    return pa.schema([
        pa.field("chunk_id", pa.string()),
        pa.field("source", pa.string()),
        pa.field("url", pa.string()),
        pa.field("chunk_index", pa.int32()),
        pa.field("text", pa.string()),
        pa.field("vector", pa.list_(pa.float32(), dim)),
    ])


def run(ctx: RunContext, config: Config, store: Store, embedder: Embedder, data_dir: Path) -> dict[str, Any]:
    import lancedb  # imported here so bronze/silver-only runs stay light

    rows = store.query("SELECT chunk_id, source, url, chunk_index, text FROM silver_chunks "
                       "WHERE run_id = ? ORDER BY source, url, chunk_index", [ctx.run_id])
    if not rows:
        raise StepFailed("no chunks to embed", code="no_input")
    metrics: dict[str, Any] = {"model": embedder.name, "configured_dim": config.embedding.dim,
                               "chunks_in": len(rows)}
    try:
        vectors = embedder.encode([r["text"] for r in rows])
    except Exception as exc:
        raise StepFailed(f"embedding model unavailable: {type(exc).__name__}: {exc}"[:1000],
                         code="embedding_unavailable", metrics=metrics) from exc
    produced_dim = int(vectors.shape[1]) if vectors.ndim == 2 else None
    metrics["produced_dim"] = produced_dim
    if produced_dim != config.embedding.dim:
        raise StepFailed(
            f"model {embedder.name} produced {produced_dim}-dim vectors but the table schema "
            f"(embedding.dim) is {config.embedding.dim}",
            code="embedding_dimension_mismatch", metrics=metrics)
    if not np.isfinite(vectors).all():
        raise StepFailed("embeddings contain NaN or infinite values", code="invalid_embeddings", metrics=metrics)

    db = lancedb.connect(str(lance_dir(data_dir, ctx.run_id)))
    table = db.create_table(TABLE, schema=schema(config.embedding.dim), mode="overwrite")
    table.add([{**r, "vector": v.tolist()} for r, v in zip(rows, vectors, strict=True)])
    metrics["rows_loaded"] = table.count_rows()
    ctx.info("vectors_loaded", rows=metrics["rows_loaded"], dim=produced_dim)
    return metrics


def search(data_dir: Path, run_id: str, vector: np.ndarray, k: int) -> list[dict[str, Any]]:
    import lancedb

    table = lancedb.connect(str(lance_dir(data_dir, run_id))).open_table(TABLE)
    return (table.search(vector.tolist()).distance_type("cosine").limit(k)
            .select(["chunk_id", "source", "url", "chunk_index", "_distance"]).to_list())
