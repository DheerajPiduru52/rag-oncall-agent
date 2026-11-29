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

Root cause is a config-only regression: commit b747654 ("Config housekeeping") changed embedding.dim from 384 to 768 in config/pipeline.toml while the embedding model remained sentence-transformers/all-MiniLM-L6-v2, which emits 384-dim vectors. Gold uses embedding.dim as the fixed LanceDB vector width and correctly aborted on the mismatch, so no index was written and checks were skipped; the healthy bronze/silver metrics and zero warnings rule out upstream, extraction, chunking and retrieval-content causes. The patch restores dim = 384 to match the unchanged model. Sandbox run sbx-001 succeeded with gold loading all 541 chunks at 384 dims, all 21 health checks passing (retrieval standard 20/20 hits, MRR 1.0; hard 5/10 hits, MRR 0.3811), and the retrieval monitor at baseline with 27/30 hits and MRR 0.7236, above the 26-hit/0.6903-MRR floor. No protected paths were touched.

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces). The refs in parentheses name the results each quote was checked against before the report was accepted.

- `model sentence-transformers/all-MiniLM-L6-v2 produced 384-dim vectors but the table schema (embedding.dim) is 768` (t1)
- `-dim = 384                  # vector width of the LanceDB table; must match the model's output +dim = 768                  # vector width of the LanceDB table; must match the model's output` (t7)
- `model = "sentence-transformers/all-MiniLM-L6-v2" dim = 768` (t8)
- `if produced_dim != config.embedding.dim:         raise StepFailed(` (t9)
- `"configured_dim": 384,               "chunks_in": 541,               "produced_dim": 384,               "rows_loaded": 541` (t19)
- `"checks_passed": 21,   "checks_total": 21` (t20)
- `"hits": 27,   "queries": 30,   "mrr": 0.7236` (t21)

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
Opened automatically by the live-trial runner after the report passed validation and the patched sandbox run passed every health check (prompt v6, 11 model turns, 1 sandbox run, 130,250 tokens). Awaiting human review.

[README](https://github.com/DheerajPiduru52/rag-oncall-agent#readme) · [Scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/)
