---
name: rag-vector-index-tuning
description: This skill should be used when building, rebuilding, verifying, or debugging a vector index / RAG retrieval subsystem in the `knowledge-graph-builder` project (H:\Work\knowledge-graph-builder) or any OpenAI-compatible embedding setup. It covers routing embeddings to DashScope when the primary LLM (DeepSeek) has no `/embeddings` endpoint, respecting per-request batch/length limits, eliminating silent TF-IDF fallback, ensuring the query path passes config to the loaded index, and tuning queries to avoid generic-term drift. Trigger phrases include "rebuild vector index", "RAG 索引", "embeddings 超时/400", "查询返回 no results", "向量检索不准".
agent_created: true
---

# RAG Vector Index Tuning

## Overview

Build, verify, and debug the hybrid RAG index (dense vector + knowledge-graph) for `knowledge-graph-builder`. The core lesson: a high-precision API embedding index is easy to *think* you built but easy to silently get wrong (TF-IDF fallback, 0-result queries, per-request 400s). This skill captures the non-obvious gotchas so the index is correct, visible, and queryable.

## When to Use

- User asks to build/rebuild the vector index (`run_rag_search.py --rebuild`).
- RAG queries return `(no results)`, irrelevant chunks, or unexpectedly low scores.
- Switching embedding provider (DeepSeek has no `/embeddings`; must use DashScope `text-embedding-v3`).
- Diagnosing 400/timeout errors during index build.
- Tuning retrieval quality (specific vs generic queries).

## Architecture (knowledge-graph-builder)

| File | Role |
|------|------|
| `src/vector_store.py` | `VectorStore` class. `VectorStore(cfg)` with config → `use_api` property drives API vs TF-IDF. `call_embedding_api()` does the HTTP `/embeddings` call (batched). `save()`/`load()` persist a `backend` field (`api`\|`tfidf`\|`tfidf-fallback`). |
| `scripts/run_rag_search.py` | CLI hybrid search. `--rebuild` builds+saves; positional query or `-i` interactive; `--graph` adds graph match. `build_vector_store()` and `do_search()` MUST pass config to `VectorStore.load()`. |
| `src/extractor.py` (`--rag`) | RAG context augmentation during extraction. |
| `data/chunks/*_chunks.json` | Source chunks (build input). |
| `data/chunks/vector_index.json` | The index (vectors + chunks + backend flag). |

## Workflow

### 1. Decide backend & config
DeepSeek (`api.deepseek.com`) exposes **no** `/embeddings` route (returns 404; chat works). Therefore route embeddings to **DashScope** `text-embedding-v3` (port 1024-dim). Verify the endpoint with a 2-item probe before any full build:
```bash
curl -s -X POST "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings" \
  -H "Authorization: Bearer $DASHSCOPE_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"text-embedding-v3","input":["测试","hello"],"dimensions":1024}'
```
Expect HTTP 200 + 1024-dim vectors. Reuse the existing `vision_api_key` from `config/llm_config.yaml`.

In `config/llm_config.yaml`, the `llm` section needs `embedding:` pointing at DashScope, and `vector_store.py` must recognize `dashscope`/`deepseek` in `_has_embedding_support()`. See `references/rag_gotchas.md`.

### 2. Build / rebuild the index
Run **unbuffered + background + log** (critical for visibility — see Gotcha 5):
```bash
cd H:/Work/knowledge-graph-builder
./.venv/Scripts/python.exe -u scripts/run_rag_search.py --rebuild > logs/rebuild_api.log 2>&1
```
Launch via the tool's `run_in_background`. Poll `logs/rebuild_api.log` (tail + count `done (` lines). Total batches ≈ `ceil(chunks / 8)` (NOT 128 — see Gotcha 2). A successful run ends with `Embedding dim: 1024` and `backend=api`.

### 3. Verify the index is real API, not TF-IDF fallback
```python
import json, numpy as np
d = json.load(open('data/chunks/vector_index.json', encoding='utf-8'))
print(d['backend'])                       # MUST be "api"
arr = np.array(d['vectors'])
print(arr.shape)                          # MUST be (N, 1024), NOT (N, 7914)
```
If `backend` is `tfidf-fallback` or dim is 7914, the build silently fell back — re-run after fixing Gotcha 2/3.

### 4. Verify queries return results (Gotcha 4)
`VectorStore.load(path)` with **no config** → `use_api=False` → query vector becomes a zero vector against an API index → `(no results)`. Always pass config on load. Then test:
```bash
./.venv/Scripts/python.exe scripts/run_rag_search.py "RK3588 llama.cpp Qwen 量化部署" -k 3
```
Expect top score ≥ 0.7 for the matching chunk. If low, the query is too generic (Gotcha 6).

## Critical Gotchas (read references/rag_gotchas.md for full detail)

1. **DeepSeek has no `/embeddings`** — route to DashScope `text-embedding-v3`; reuse `vision_api_key`.
2. **DashScope per-request item limit ~10** — batch size MUST be ≤ 8; 128 triggers 400 → fallback. Length is NOT the limit (13k-char single item OK).
3. **Silent TF-IDF fallback** — if `build_index` catches any API error and quietly falls back, `backend` ends up `tfidf-fallback`. Make it loud: retry N×, then print a `WARNING` banner, set `backend="tfidf-fallback"`, and persist `backend` in the saved index.
4. **Query path needs config** — `VectorStore.load(path)` without `llm_config` yields 0 results on an API index. Pass config on load.
5. **No live progress in foreground** — platform foreground Bash does not stream; use `python -u` + `run_in_background` + read the log. `nohup`/`tee`/`sleep`/`seq` are unavailable in the Git-Bash environment here.
6. **Generic-query drift** — single-vector pooled embeddings drift toward the largest corpus cluster when the query mixes specific + generic terms (e.g. "llama.cpp 模型量化 部署推理" → power-system docs). Make queries specific ("RK3588 llama.cpp Qwen 量化部署") for precision.

## Resources

- `references/rag_gotchas.md` — detailed root-cause + fix snippets for each gotcha above.
