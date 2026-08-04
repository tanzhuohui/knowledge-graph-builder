# RAG Index Gotchas — Root Cause & Fixes

Detailed diagnosis for each non-obvious failure mode in `knowledge-graph-builder` RAG indexing.

---

## Gotcha 1 — DeepSeek has no `/embeddings` endpoint

**Symptom:** `call_embedding_api` targets `api.deepseek.com/embeddings` → 404 (empty body). `chat/completions` works fine (200), so the key is valid.

**Root cause:** DeepSeek exposes chat only; no embedding route (neither `/embeddings` nor `/v1/embeddings`).

**Fix:** Route embeddings to DashScope `text-embedding-v3` (OpenAI-compatible, 1024-dim). In `config/llm_config.yaml`:
```yaml
llm:
  provider: "DeepSeek"
  base_url: "https://api.deepseek.com"
  api_key: "sk-..."            # DeepSeek chat
  vision_base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1"
  vision_api_key: "sk-..."     # DashScope (reuse for embeddings)
  embedding:
    base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1"
    api_key: "sk-..."          # same as vision_api_key
    model: "text-embedding-v3"
```
In `vector_store.py`, `_has_embedding_support()` must return True for `dashscope`/`deepseek`/`openai` providers or base_urls containing `dashscope`/`openai`/`deepseek`. `call_embedding_api()` should prefer `embedding.base_url`/`embedding.api_key`, then fall back to `vision_*`, then `llm.*`.

**Verify:** `curl` the DashScope `/embeddings` with `text-embedding-v3` → HTTP 200 + 1024-dim.

---

## Gotcha 2 — DashScope per-request item limit (~10)

**Symptom:** Full `--rebuild` returns `400 Bad Request` on batches; small 2-item probe succeeds. Single 13k-char item also succeeds.

**Root cause:** DashScope `/embeddings` caps the **number of items per request** at ~10. A batch of 128 → 400. It is a *count* limit, not a token/length limit (verified: 60×30-char string = 600 chars also 400; 10-item succeeds, 11 fails).

**Fix:** Lower the batch size constant in `call_embedding_api`:
```python
EMBED_MAX_ITEMS_PER_REQUEST = 8   # safe margin under the ~10 DashScope limit
```
Also sanitize empty/whitespace-only texts to a placeholder so a single bad chunk can't 400 a whole batch:
```python
def _sanitize(t):
    t = t if isinstance(t, str) else str(t)
    return t if t.strip() else "（无内容）"
texts = [_sanitize(t) for t in texts]
```
Total batches ≈ `ceil(6873 / 8) = 966`.

---

## Gotcha 3 — Silent TF-IDF fallback produces a fake "API" index

**Symptom:** Build finishes, `vector_index.json` exists, but it is actually TF-IDF (dim 7914) despite config targeting API.

**Root cause:** `build_index()` wrapped the API call in a bare `try/except` that swallowed *any* exception and silently fell through to TF-IDF + `save()`. Combined with Gotcha 2, the 400s caused a silent downgrade.

**Fix:** Make it loud and explicit:
```python
EMBED_MAX_RETRIES = 3

# in call_embedding_api: per-batch exponential backoff
for attempt in range(1, EMBED_MAX_RETRIES + 1):
    try:
        resp = requests.post(url, headers=headers, json={...}, timeout=60)
        resp.raise_for_status()
        ...
        break
    except Exception as e:
        if attempt < EMBED_MAX_RETRIES:
            time.sleep(2 ** attempt)   # 2s, 4s
        else:
            raise

# in build_index: whole-process retry, then LOUD fallback
for attempt in range(1, EMBED_MAX_RETRIES + 1):
    try:
        self.vectors = call_embedding_api(texts, cfg)
        self.backend = "api"
        return
    except Exception as e:
        if attempt < EMBED_MAX_RETRIES:
            time.sleep(2 ** attempt)
# after all retries fail:
print("=" * 64)
print("  [WARNING] API embedding failed after N retries, falling back to TF-IDF.")
print("=" * 64)
self.backend = "tfidf-fallback"
```
Persist `backend` in `save()`/`load()` so the index file always discloses its true backend.

---

## Gotcha 4 — Query path returns 0 results on a good API index

**Symptom:** `run_rag_search.py "电力市场 现货结算"` → `(no results)`, even though `--rebuild` produced `backend=api`.

**Root cause:** `VectorStore.load(path)` was called **without `llm_config`** in the query path → `use_api=False` → `_query_vector()` enters the TF-IDF branch. For an API-built index, `_tfidf_vocab` is `None`, so it returns a **zero vector** → cosine sim 0 for everything → filtered out by `sims[i] > 0.01`.

**Fix:** Pass config on load, and make `_query_vector` prefer API when the index itself is an API index:
```python
# run_rag_search.py
vs = VectorStore.load(vs_path, load_llm_config())
```
```python
# vector_store.py
def _query_vector(self, text):
    if (self.use_api or self.backend == "api") and self.llm_config:
        return call_embedding_api([text], self.llm_config)
    # ... TF-IDF branch (only valid for tfidf-built indexes)
```

---

## Gotcha 5 — No live progress in foreground; tooling gaps

**Symptom:** Foreground Bash shows no incremental output; `nohup`/`tee`/`sleep`/`seq` commands fail or are absent.

**Root cause:** Platform foreground Bash only returns output at completion; the Git-Bash environment here lacks `nohup`/`tee`/`sleep`/`seq`.

**Fix:**
- Run with `python -u` (unbuffered) so prints hit the log immediately.
- Launch via `run_in_background` with `> logs/rebuild_api.log 2>&1`.
- Monitor with `tail`/`grep -c "done ("` on the log; do not use `sleep`.

---

## Gotcha 6 — Generic-query drift (retrieval quality)

**Symptom:** Query `"llama.cpp 模型量化 部署推理"` returns power-system PDFs at ~0.59, but `"RK3588 llama.cpp Qwen 量化部署"` nails the right chunk at 0.76.

**Root cause:** `text-embedding-v3` pools the whole query into one vector. Mixing a specific token (`llama.cpp`) with generic ML terms (`模型量化/部署推理`) lets the generic terms dominate and pull the vector toward the largest corpus cluster (power-system computation docs).

**Guidance:** For best precision, write queries that are **specific** (named entities, model names, file hints). Single-vector retrieval is inherently weaker on broad/generic queries; future improvement = query decomposition or vector+BM25 hybrid reranking.
