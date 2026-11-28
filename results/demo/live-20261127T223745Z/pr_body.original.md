> **Demo, opened by the on-call agent, awaiting human review.** The failure fixed here was
> **injected on purpose** into the demo branch `demo/live-20261127T223745Z` to demonstrate live mode. This is not a
> production incident. The agent cannot merge, approve or close this pull request: a human decides.
> This run is not part of any reported metric.

## Diagnosis

**Category:** `embedding_dimension_mismatch` · **Action:** `fix`

The gold step failed with embedding_dimension_mismatch: the model sentence-transformers/all-MiniLM-L6-v2 emits 384-dim vectors, but the LanceDB table schema expected 512. Commit 2ff1cce ("Update index settings") changed config/pipeline.toml embedding.dim from 384 to 512 without changing the model, so gold's schema check correctly rejected the vectors and the run aborted before checks. This is a config regression inside the repository. The fix restores embedding.dim = 384 to match the model's actual output width. Tested in sandbox run sbx-001: applied cleanly, run succeeded with no failed checks, and the retrieval monitor scored MRR 0.7236 over 27/30 hits, above the floor of 0.6903 and equal to baseline.

## Evidence

Quotes from tool results the agent read; each ref names the result it was checked against before the
report was accepted.

- `t1`: "model sentence-transformers/all-MiniLM-L6-v2 produced 384-dim vectors but the table schema (embedding.dim) is 512"
- `t5`: "dim = 512                  # vector width of the LanceDB table"
- `t6`: "dim = 512                  # vector width of the LanceDB table"
- `t7`: "model sentence-transformers/all-MiniLM-L6-v2 produced 384-dim vectors but the table schema (embedding.dim) is 512"
- `t10`: ""failed_checks": []"
- `t11`: ""below_floor": false"

## Sandbox result

The patch was applied to a copy of the repository and the pipeline was run on the incident's fixture
corpus (sandbox run `sbx-001`).

| | before (incident run) | after (patched sandbox run) |
|---|---|---|
| pipeline | status failed: step `gold` failed with `embedding_dimension_mismatch` | status success |
| health checks | no check results (the run stopped before health checks) | 21 of 21 health checks passed |
| retrieval monitor | not scored (no usable vector index for this run) | 27 of 30 hits, MRR 0.7236 (baseline 27 hits, MRR 0.7236; alert below 26 hits or MRR 0.6903) |

## Patch

1 file(s) changed (`config/pipeline.toml`): 1 line(s) added, 1 removed.

```diff
diff --git a/config/pipeline.toml b/config/pipeline.toml
index 440ad80..35d7ea9 100644
--- a/config/pipeline.toml
+++ b/config/pipeline.toml
@@ -11,7 +11,7 @@ min_chunk_chars = 100      # a trailing piece shorter than this is merged into t
 
 [embedding]
 model = "sentence-transformers/all-MiniLM-L6-v2"
-dim = 512                  # vector width of the LanceDB table
+dim = 384                  # vector width of the LanceDB table; must match the model's output
 batch_size = 64
 normalize = true
```

---
Opened automatically by the agent's live-mode runner after the report passed validation (prompt
v6, 8 model turns, 1 sandbox
run(s), 64805 tokens). Demo only, injected failure, awaiting
human review.
