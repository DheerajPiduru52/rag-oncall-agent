"""Freeze a live bronze run into the committed fixture corpus.

    uv run python -m oncall.pipeline.snapshot --run-id <live run id>

Copies that run's raw pages into harness/fixtures/corpus/<source>/ and writes manifest.json,
which FixtureFetcher serves in eval and sandbox mode.

To keep the repo small, the bodies of <svg> and <script> elements are emptied (the tags stay,
so the HTML structure is unchanged). The snapshot refuses to write if this changes the text
trafilatura extracts from any page.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from oncall.config import load_config
from oncall.pipeline.bronze import slug
from oncall.pipeline.runlog import utc_now
from oncall.pipeline.silver import extract
from oncall.pipeline.store import Store


# (?![\w-]) keeps custom elements such as <svg-icon> out; (?<!/) skips self-closing <svg ... />.
_STRIP = re.compile(rb"(<(svg|script)(?![\w-])[^>]*(?<!/)>).*?(</\2\s*>)", re.S | re.I)
TRANSFORM = "bodies of <svg> and <script> elements emptied; extracted text verified unchanged"


def slim(html: bytes) -> bytes:
    return _STRIP.sub(rb"\1\3", html)


def snapshot(*, root: Path, data_dir: Path, run_id: str, corpus_dir: Path) -> dict:
    config = load_config(root)
    with Store(data_dir / "pipeline.duckdb") as store:
        rows = store.query("SELECT source, url, final_url, raw_path FROM bronze_pages "
                           "WHERE run_id = ? AND ok ORDER BY source, url", [run_id])
    if not rows:
        raise SystemExit(f"no successful bronze pages for run {run_id}")
    # Build and verify everything in a temporary folder first; the committed corpus is only
    # touched once every page has passed, so a failed snapshot leaves it as it was.
    corpus_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=corpus_dir.parent))
    try:
        pages = []
        for row in rows:
            rel = Path(row["source"]) / slug(row["url"])
            (staging / rel).parent.mkdir(parents=True, exist_ok=True)
            original = Path(row["raw_path"]).read_bytes()
            slimmed = slim(original)
            for include_tables in (True, False):
                if extract(original, row["url"], include_tables) != extract(slimmed, row["url"], include_tables):
                    raise SystemExit(f"slimming changed the extracted text of {row['url']}; aborting")
            (staging / rel).write_bytes(slimmed)
            pages.append({"source": row["source"], "url": row["url"], "final_url": row["final_url"],
                          "path": rel.as_posix(), "sha256": hashlib.sha256(slimmed).hexdigest()})
        manifest = {
            "captured_from_run": run_id,
            "captured_utc": utc_now(),
            "transform": TRANSFORM,
            "licenses": {s.name: {"license": s.license, "base_url": s.base_url} for s in config.sources},
            "pages": pages,
        }
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        # Swap: replace page folders and the manifest; keep anything else (e.g. NOTICE.md).
        for source in {row["source"] for row in rows} | {s.name for s in config.sources}:
            if (corpus_dir / source).is_dir():
                shutil.rmtree(corpus_dir / source)
        for item in staging.iterdir():
            target = corpus_dir / item.name
            if target.is_file():
                target.unlink()
            shutil.move(str(item), str(target))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--corpus-dir", type=Path, default=Path("harness/fixtures/corpus"))
    args = parser.parse_args(argv)
    manifest = snapshot(root=args.root, data_dir=args.data_dir, run_id=args.run_id,
                        corpus_dir=args.corpus_dir)
    print(f"snapshot: {len(manifest['pages'])} pages -> {args.corpus_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
