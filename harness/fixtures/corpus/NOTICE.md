# Fixture corpus: attribution

These HTML files are snapshots of public documentation pages, captured by
`python -m oncall.pipeline.snapshot` from a live bronze run (see `manifest.json` for the
run id, capture time and the exact URL of every file). They exist so evaluation runs are
deterministic and need no network access. They are not maintained copies of the docs.

Modification: the bodies of `<svg>` and `<script>` elements were emptied to reduce size.
The snapshot tool checks that this leaves the text extracted by trafilatura unchanged.

| Directory | Source | Licence of the source repository |
|---|---|---|
| `trafilatura/` | https://trafilatura.readthedocs.io/en/latest/ (Adrien Barbaresi and contributors) | Apache License 2.0 |
| `txtai/` | https://neuml.github.io/txtai/ (NeuML LLC) | Apache License 2.0 |
| `duckdb/` | https://duckdb.org/docs/2.0/ (Stichting DuckDB Foundation) | MIT License |

None of these licence files mentions the documentation text explicitly; each covers
the repository the documentation is built from. Copyright stays with the original authors.
