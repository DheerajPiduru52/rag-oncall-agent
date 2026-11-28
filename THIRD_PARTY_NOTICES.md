# Third-party notices

This repository is MIT-licensed (see [LICENSE](LICENSE)), except for the fixture corpus below.

## Fixture corpus: `harness/fixtures/corpus/`

The HTML files there are snapshots of public documentation pages, captured from a live run of
the pipeline (`harness/fixtures/corpus/manifest.json` gives the run id, capture time and the exact
URL of every file). The bodies of `<svg>` and `<script>` elements were emptied to reduce size; see
`harness/fixtures/corpus/NOTICE.md`.

That folder is part of the frozen evaluation harness and is copied into every incident sandbox, so
these notices and the licence texts are kept here at the repository root instead.

| Directory | Pages from | Source repository | Licence | Licence text here |
|---|---|---|---|---|
| `trafilatura/` | https://trafilatura.readthedocs.io/en/latest/ | [adbar/trafilatura](https://github.com/adbar/trafilatura) ([LICENSE](https://github.com/adbar/trafilatura/blob/master/LICENSE)) | Apache License 2.0 | [LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt) |
| `txtai/` | https://neuml.github.io/txtai/ | [neuml/txtai](https://github.com/neuml/txtai) ([LICENSE](https://github.com/neuml/txtai/blob/master/LICENSE)) | Apache License 2.0 | [LICENSES/Apache-2.0.txt](LICENSES/Apache-2.0.txt) |
| `duckdb/` | https://duckdb.org/docs/2.0/ | [duckdb/duckdb-web](https://github.com/duckdb/duckdb-web) ([LICENSE](https://github.com/duckdb/duckdb-web/blob/main/LICENSE)) | MIT License | [LICENSES/MIT-duckdb-web.txt](LICENSES/MIT-duckdb-web.txt) |

Copyright stays with the original authors:
- txtai's licence file carries the notice "Copyright 2020- NeuML LLC".
- duckdb-web's carries "Copyright 2018-2025 Stichting DuckDB Foundation".
- trafilatura's licence file is the Apache 2.0 text with no copyright line filled in.

## What was verified in each repository

The check was made on 2026-11-28 through the GitHub API, at these commits of each default branch:
- adbar/trafilatura `f2345ea79039` (master);
- neuml/txtai `95409a29342a` (master);
- duckdb/duckdb-web `b3883987cca5` (main).

Findings:
- **adbar/trafilatura.** The repository licence is Apache-2.0 (`LICENSE` at the root; GitHub reports
  SPDX `Apache-2.0`). The documentation sources are in the same repository, under `docs/`. The
  README says the package is distributed under the Apache 2.0 licence and that versions before
  v1.8.0 were under GPLv3+. The pages here were captured on 2026-11-24 from `/en/latest/`.
- **neuml/txtai.** The repository licence is Apache-2.0 (`LICENSE` at the root, with the appendix
  filled in as above). The documentation sources are in the same repository, under `docs/`. The
  README says txtai is open-source under an Apache 2.0 licence.
- **duckdb/duckdb-web.** The repository licence is MIT (`LICENSE` at the root). Its grant covers
  "this software and associated documentation files". The documentation sources are in the same
  repository, under `docs/`, which has a `2.0` version directory.
- **Upstream NOTICE files.** None of the three repositories has a NOTICE file at its root, so
  there is none to copy.
- **What was not found.** None of the three repositories states a separate licence for its
  documentation in its root `LICENSE` or README. The licences above are the repository licences
  that the documentation sources are published under.

## Licence texts

The licence texts in [LICENSES/](LICENSES/) are verbatim copies of the upstream files:
- `Apache-2.0.txt` is from adbar/trafilatura. It is the same Apache 2.0 text as neuml/txtai's,
  without the appendix.
- `MIT-duckdb-web.txt` is from duckdb/duckdb-web.
