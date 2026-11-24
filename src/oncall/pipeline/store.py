"""DuckDB storage for the pipeline's tabular data. One database file; every table is keyed by run_id."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import duckdb

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS runs (
        run_id VARCHAR PRIMARY KEY, mode VARCHAR, status VARCHAR,
        started_utc VARCHAR, finished_utc VARCHAR, git_commit VARCHAR,
        config_sha256 VARCHAR, run_dir VARCHAR, steps_json VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS bronze_pages (
        run_id VARCHAR, source VARCHAR, url VARCHAR, final_url VARCHAR,
        http_status INTEGER, ok BOOLEAN, bytes BIGINT, sha256 VARCHAR,
        raw_path VARCHAR, fetched_utc VARCHAR, attempts INTEGER, error VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS silver_docs (
        run_id VARCHAR, source VARCHAR, url VARCHAR, title VARCHAR,
        chars INTEGER, text VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS silver_chunks (
        run_id VARCHAR, chunk_id VARCHAR, source VARCHAR, url VARCHAR,
        chunk_index INTEGER, chars INTEGER, text VARCHAR)""",
    """CREATE TABLE IF NOT EXISTS check_results (
        run_id VARCHAR, "check" VARCHAR, scope VARCHAR, value DOUBLE, op VARCHAR,
        threshold DOUBLE, passed BOOLEAN)""",
]
RUN_TABLES = ("bronze_pages", "silver_docs", "silver_chunks", "check_results")


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.con = duckdb.connect(str(path))
        for ddl in SCHEMA:
            self.con.execute(ddl)

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> Store:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def clear_run(self, run_id: str, tables: tuple[str, ...] = RUN_TABLES) -> None:
        """Make a re-run of the same run_id replace its rows instead of duplicating them."""
        for table in tables:
            self.con.execute(f"DELETE FROM {table} WHERE run_id = ?", [run_id])

    def insert(self, table: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        cols = list(rows[0])
        placeholders = ", ".join("?" for _ in cols)
        quoted = ", ".join(f'"{c}"' for c in cols)  # "check" is a reserved word
        self.con.executemany(
            f"INSERT INTO {table} ({quoted}) VALUES ({placeholders})",
            [[row[c] for c in cols] for row in rows],
        )

    def record_run(self, meta: dict[str, Any], run_dir: Path) -> None:
        self.con.execute("DELETE FROM runs WHERE run_id = ?", [meta["run_id"]])
        self.con.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [meta["run_id"], meta["mode"], meta["status"], meta["started_utc"],
             meta["finished_utc"], meta["git_commit"], meta["config_sha256"], str(run_dir),
             json.dumps(meta["steps"], default=str)],
        )

    def query(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        cur = self.con.execute(sql, params or [])
        names = [d[0] for d in cur.description]
        return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
