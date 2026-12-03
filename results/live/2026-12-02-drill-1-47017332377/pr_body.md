> **Drill 1 of 4, opened by the on-call agent, awaiting human review.** The failure was **injected on purpose** into a copy of the pipeline for a weekly drill of the live trial started 30 November 2026. It is not a real incident, and drills are reported apart from real failures and from the evaluation numbers. The agent cannot merge, approve or close this pull request: a human decides.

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

The gold step failed with embedding_dimension_mismatch: the embedder (sentence-transformers/all-MiniLM-L6-v2, unchanged in code) produces 384-dim vectors, but config/pipeline.toml declared embedding.dim = 768, so gold.run raised before loading the LanceDB table. The cause is a repo change: commit b747654 "Config housekeeping" changed embedding.dim from 384 to 768 while the model stayed the same, so the table schema no longer matched the model output. The smallest correct patch reverts that single config value back to 384 (gold.py compares produced_dim to config.embedding.dim and builds the schema from it, so no code needs touching). Sandbox run sbx-001 applied only that change: pipeline succeeded, all 21 checks passed, and the retrieval monitor scored 27/30 hits, MRR 0.7236 against a floor of 26 hits / 0.6903 — at baseline, not below floor.

## Evidence

Quotes from tool results the agent read, verbatim (line breaks inside a quote are shown as spaces). The refs in parentheses name the results each quote was checked against before the report was accepted.

- `model sentence-transformers/all-MiniLM-L6-v2 produced 384-dim vectors but the table schema (embedding.dim) is 768` (t1)
- `dim = 768                  # vector width of the LanceDB table; must match the model's output` (t3)
- `"configured_dim": 768,` (t2)
- `if produced_dim != config.embedding.dim:` (t6)
- `"status": "success",  "failed_step": null,` (t11)
- `"checks_passed": 21,` (t13)
- `"mrr_min": 0.6903` (t12)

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
Opened automatically by the live-trial runner after the report passed validation and the patched sandbox run passed every health check (prompt v6, 8 model turns, 1 sandbox run, 71,295 tokens). Awaiting human review.

[README](https://github.com/DheerajPiduru52/rag-oncall-agent#readme) · [Scoreboard](https://dheerajpiduru52.github.io/rag-oncall-agent/)
