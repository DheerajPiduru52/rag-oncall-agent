> **Dry run before the trial, not counted.** **Opened by the on-call agent, awaiting human review.** This is a test of the live-trial wiring on drill 1 of 4, a weekly drill: the failure was **injected on purpose** into a copy of the pipeline. It is not a real incident. The 30-day live trial is planned to start 7 December 2026 and has not started. The agent cannot merge, approve or close this pull request: a human decides.

## In plain words

- **What broke:** A settings change made the search index expect numbers of a different size than the model that turns text into numbers produces, so the pipeline stopped before it built the index.
- **What the agent changed:** It changed 1 line in 1 file (`config/pipeline.toml`) and put the change up for review here.
- **How it was checked:** It ran the whole pipeline on a copy of the repository with the change: the run finished, all 21 health checks passed, and search found the expected page for 27 of 30 test searches, the same as the normal level.

<details><summary><b>Terms used below</b> (gold step, sandbox run, retrieval monitor, MRR)</summary>

- **Gold step:** the pipeline's last build step; it turns text passages into vectors (lists of numbers) and loads them into the search index.
- **Sandbox run:** a run of the whole pipeline on a throwaway copy of the repository, with the agent's patch applied, on a saved snapshot of the source pages, with the drill's failure injected.
- **Retrieval monitor:** 30 fixed test searches scored after a run; a hit means the expected page is in the top 5 results.
- **MRR (mean reciprocal rank):** 1 divided by the position of the expected page (1 if first, 0.5 if second, 0 if not in the top 10), averaged over the test searches; 1.0 is perfect.

</details>

## Diagnosis

The agent's report, verbatim.

**Category:** `embedding_dimension_mismatch` · **Action:** `fix`

Root cause: the most recent repository commit changed only embedding.dim in config/pipeline.toml from 384 to 768 while the configured model sentence-transformers/all-MiniLM-L6-v2 (loaded by name in embed.py) still emits 384-dimensional vectors. The gold step enforces equality between produced_dim and config.embedding.dim and therefore failed before loading the index, so checks and retrieval were skipped; this is a repository configuration defect, not an upstream problem. Smallest fix: restore dim = 384 in config/pipeline.toml to match the model's actual output (the table schema is derived from this value), leaving checks, thresholds, golden queries and evaluation code untouched. Tested in sandbox run sbx-001: the full pipeline succeeded, gold loaded 541 rows at dim 384, all 21 health checks passed, and the retrieval monitor reported 27/30 hits and MRR 0.7236, above the floor of 26 hits and 0.6903 (below_floor: false). Recommend applying the patch from sbx-001.

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces). The refs in parentheses name the results each quote was checked against before the report was accepted.

- `model sentence-transformers/all-MiniLM-L6-v2 produced 384-dim vectors but the table schema (embedding.dim) is 768` (t1)
- `-dim = 384                  # vector width of the LanceDB table; must match the model's output +dim = 768                  # vector width of the LanceDB table; must match the model's output` (t7)
- `if produced_dim != config.embedding.dim:         raise StepFailed(` (t9)
- `self._cache[slot] = SentenceTransformer(self.name, device="cpu")` (t12)
- `"status": "success",  "failed_step": null,  "error_code": null,  "error_message": null,  "failed_checks": []` (t16)
- `"hits": 27,   "queries": 30,   "mrr": 0.7236  },  "floor": {   "hits_min": 26,   "mrr_min": 0.6903  },  "below_floor": false` (t17)

## Sandbox result

| | before (incident run) | after (patched sandbox run) |
|---|---|---|
| pipeline | status failed: step `gold` failed with `embedding_dimension_mismatch` | status success |
| health checks | no check results (the run stopped before health checks) | 21 of 21 health checks passed |
| retrieval monitor | not scored (no usable vector index for this run) | 27 of 30 hits, MRR 0.7236 (baseline 27 hits, MRR 0.7236; alert below 26 hits or MRR 0.6903) |

## Patch

1 file changed (`config/pipeline.toml`): 1 line added, 1 line removed.

```diff
diff --git a/config/pipeline.toml b/config/pipeline.toml
index 377c898..35d7ea9 100644
--- a/config/pipeline.toml
+++ b/config/pipeline.toml
@@ -11,7 +11,7 @@ min_chunk_chars = 100      # a trailing piece shorter than this is merged into t
 
 [embedding]
 model = "sentence-transformers/all-MiniLM-L6-v2"
-dim = 768                  # vector width of the LanceDB table; must match the model's output
+dim = 384                  # vector width of the LanceDB table; must match the model's output
 batch_size = 64
 normalize = true
```

The agent worked in a sandbox copy of the repository with its own short history, so any commit hash in its text refers to that copy, not to this repository.

---
Opened automatically by the live-trial runner after the report passed validation and the patched sandbox run passed every health check (prompt v6, 8 model turns, 1 sandbox run, 77,650 tokens). Awaiting human review.

[README](https://github.com/DheerajPiduru52/rag-oncall-agent#readme) · [Scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/)
