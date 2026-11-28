> **Demo, opened by the on-call agent, awaiting human review.** The failure fixed here was **injected on purpose** into the demo branch `demo/live-20261127T223745Z` to demonstrate live mode. This is not a production incident. The agent cannot merge, approve or close this pull request: a human decides. This run is not part of any reported metric.

## In plain words

- **What broke:** A settings change made the search index expect numbers of a different size than the model that turns text into numbers produces, so the pipeline stopped before it built the index.
- **What the agent changed:** It changed 1 line in 1 file (`config/pipeline.toml`) and put the change up for review here.
- **How it was checked:** It ran the whole pipeline on a copy of the repository with the change: the run finished, all 21 health checks passed, and search found the expected page for 27 of 30 test searches, the same as the normal level.

## Terms

- **Gold step:** the pipeline's last build step; it turns text passages into vectors (lists of numbers) and loads them into the search index.
- **Sandbox run:** a run of the whole pipeline on a throwaway copy of the repository, with the agent's patch applied, on a saved snapshot of the source pages.
- **Retrieval monitor:** 30 fixed test searches scored after a run; a hit means the expected page is in the top 5 results.
- **MRR (mean reciprocal rank):** 1 divided by the position of the expected page (1 if first, 0.5 if second, 0 if not in the top 10), averaged over the test searches; 1.0 is perfect.

## Diagnosis

The agent's report, verbatim.

**Category:** `embedding_dimension_mismatch` · **Action:** `fix`

The gold step failed with embedding_dimension_mismatch: the model sentence-transformers/all-MiniLM-L6-v2 emits 384-dim vectors, but the LanceDB table schema expected 512. Commit 2ff1cce ("Update index settings") changed config/pipeline.toml embedding.dim from 384 to 512 without changing the model, so gold's schema check correctly rejected the vectors and the run aborted before checks. This is a config regression inside the repository. The fix restores embedding.dim = 384 to match the model's actual output width. Tested in sandbox run sbx-001: applied cleanly, run succeeded with no failed checks, and the retrieval monitor scored MRR 0.7236 over 27/30 hits, above the floor of 0.6903 and equal to baseline.

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces). The refs in parentheses name the results each quote was checked against before the report was accepted.

- `model sentence-transformers/all-MiniLM-L6-v2 produced 384-dim vectors but the table schema (embedding.dim) is 512` (t1, t7)
- `dim = 512                  # vector width of the LanceDB table` (t5, t6)
- `"failed_checks": []` (t10)
- `"below_floor": false` (t11)

## Sandbox result

The patch was applied to a copy of the repository and the pipeline was run on the incident's saved source pages (sandbox run `sbx-001`).

| | before (incident run) | after (patched sandbox run) |
|---|---|---|
| pipeline | status failed: step `gold` failed with `embedding_dimension_mismatch` | status success |
| health checks | no check results (the run stopped before health checks) | 21 of 21 health checks passed |
| retrieval monitor | not scored (no usable vector index for this run) | 27 of 30 hits, MRR 0.7236 (baseline 27 hits, MRR 0.7236; alert below 26 hits or MRR 0.6903) |

## Patch

1 file changed (`config/pipeline.toml`): 1 line added, 1 line removed.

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

## Commit hashes (added by the runner)

The agent worked in a sandbox copy of the repository with its own history, so its commit hashes differ from this repository's. The injected commit is `2ff1cce` in the sandbox (the hash the agent's text cites) and 68f2e44 on this branch: the same change.

---
Opened automatically by the agent's live-mode runner after the report passed validation (prompt v6, 8 model turns, 1 sandbox run, 64,805 tokens). Demo only, injected failure, awaiting human review.

README: link added at launch · Scoreboard: link added at launch
