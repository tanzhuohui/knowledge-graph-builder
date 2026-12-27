"""向量存储模块 — 文档分块的语义索引与检索

提供两套后端：
1. API Embedding：通过 LLM provider 的 embedding API（OpenAI 兼容）
2. 基于分词频率的统计相似度降级方案
"""

import os
import json
import re
import math
import pickle
import time
import numpy as np
from collections import Counter

# API embedding 调用失败时的最大重试次数（指数退避）
EMBED_MAX_RETRIES = 3


# ---------- 简单中文分词 (无需外部依赖) ----------

_CHINESE_RE = re.compile(r'[\u4e00-\u9fff]')
_WORD_RE = re.compile(r'[a-zA-Z_][a-zA-Z0-9_]{1,}')

def tokenize(text):
    """拆分为 tokens：中文单字 + 英文词"""
    tokens = []
    for ch in text:
        if _CHINESE_RE.match(ch):
            tokens.append(ch)
    for m in _WORD_RE.finditer(text):
        tokens.append(m.group().lower())
    return tokens


def compute_tfidf_vectors(texts):
    """基于词频-逆文档频率构建稀疏向量矩阵 (返回 numpy 矩阵 + idf 权重)"""
    doc_freq = Counter()
    doc_tokens = []

    for text in texts:
        tokens = tokenize(text)
        doc_tokens.append(tokens)
        doc_freq.update(set(tokens))

    n_docs = len(texts)
    idf = {w: math.log((n_docs + 1) / (df + 1)) + 1 for w, df in doc_freq.items()}
    vocab = {w: i for i, w in enumerate(idf.keys())}
    n_dim = len(vocab)

    if n_dim == 0:
        return np.zeros((n_docs, 1)), vocab, idf

    matrix = np.zeros((n_docs, n_dim), dtype=np.float32)
    for i, tokens in enumerate(doc_tokens):
        tf = Counter(tokens)
        max_tf = max(tf.values()) if tf else 1
        for w, c in tf.items():
            if w in vocab:
                matrix[i, vocab[w]] = (c / max_tf) * idf[w]

    return matrix, vocab, idf


def cosine_similarity(a, b):
    dots = np.dot(a, b.T)
    na = np.linalg.norm(a, axis=1, keepdims=True).clip(min=1e-10)
    nb = np.linalg.norm(b, axis=1, keepdims=True).clip(min=1e-10)
    return dots / (na * nb.T)


# ---------- LLM API Embedding ----------

def call_embedding_api(texts, llm_config, batch_size=128):
    """通过 OpenAI 兼容的 embedding API 获取向量（自动分批，避免单次请求体过大）

    支持的端点：LMStudio / OpenAI / DashScope / DeepSeek 等 OpenAI 兼容实现。
    Ollama 走原生 /api/embed 接口。
    每个批次在瞬时错误（网络抖动 / 限流 / 5xx）时按 EMBED_MAX_RETRIES 自动重试，
    避免满量重建因个别批次偶发失败而整体回退。
    """
    import requests

    if isinstance(texts, str):
        texts = [texts]

    llm = llm_config.get("llm", {})
    emb = llm.get("embedding", {}) or {}
    # embedding 可走独立端点（与 vision 端点分离机制一致）；否则回退主端点
    base_url = (emb.get("base_url") or llm.get("base_url", "")).rstrip("/")
    api_key = emb.get("api_key") or llm.get("vision_api_key") or llm.get("api_key", "")
    model = emb.get("model", "text-embedding-v3")
    provider = llm.get("provider", "")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    # Ollama 原生接口
    if provider == "ollama" or "ollama" in base_url:
        url = f"{base_url}/api/embed"
        resp = requests.post(url, headers=headers, json={
            "model": model,
            "input": texts,
        }, timeout=60)
        resp.raise_for_status()
        return np.array(resp.json()["embeddings"], dtype=np.float32)

    # 其余（LMStudio / OpenAI / DashScope / DeepSeek 等）走 OpenAI 兼容 /embeddings
    url = f"{base_url}/embeddings"

    # DashScope 兼容端点的单次请求输入条数存在硬上限（实测约 10 条/请求，
    # 11 条即 400，与文本长度无关）。采用「条数上限 + 估计 token 上限」双约束分批，
    # 留安全余量，避免整批 400 后静默回退 TF-IDF。
    MAX_ITEMS = 8
    MAX_TOKENS = 6000  # 估计 token 软上限，正常 chunk 下极少触发（防极端长文本堆叠）

    def _est_tokens(t):
        # 中文约 1.5 token/字，略向上估计以保证不超限
        return max(1, (len(t) * 3 + 1) // 2)

    # 1) 无害化：确保字符串；空白/空文本填充占位串（空串会触发 400）
    clean = []
    for t in texts:
        t = t if isinstance(t, str) else str(t)
        if not t.strip():
            t = "（无内容）"
        clean.append(t)

    # 2) 分批（条数优先，token 为辅）
    batches, cur, cur_tok = [], [], 0
    for t in clean:
        et = _est_tokens(t)
        if cur and (len(cur) >= MAX_ITEMS or cur_tok + et > MAX_TOKENS):
            batches.append(cur)
            cur, cur_tok = [], 0
        cur.append(t)
        cur_tok += et
    if cur:
        batches.append(cur)

    all_embeddings = []
    total_batches = len(batches)
    for b_idx, batch in enumerate(batches):
        last_err = None
        for attempt in range(1, EMBED_MAX_RETRIES + 1):
            try:
                resp = requests.post(url, headers=headers, json={
                    "model": model,
                    "input": batch,
                }, timeout=60)
                resp.raise_for_status()
                data = resp.json()["data"]
                data.sort(key=lambda x: x["index"])
                all_embeddings.extend(d["embedding"] for d in data)
                print(f"    batch {b_idx + 1}/{total_batches} done ({len(batch)} texts)")
                break
            except Exception as e:
                last_err = e
                if attempt < EMBED_MAX_RETRIES:
                    wait = 2 ** attempt
                    print(f"    [retry {attempt}/{EMBED_MAX_RETRIES}] batch {b_idx + 1}/{total_batches} failed: {e}; retry in {wait}s")
                    time.sleep(wait)
                else:
                    # 该批次所有重试均失败，向上抛出，由 build_index 决定最终行为
                    raise
    return np.array(all_embeddings, dtype=np.float32)


# ---------- VectorStore ----------

def embedding_signature(llm_config):
    """索引所用 embedding 端点/模型指纹（不包含密钥）。"""
    if not llm_config:
        return None
    llm = llm_config.get("llm", {}) or {}
    emb = llm.get("embedding", {}) or {}
    base_url = (emb.get("base_url") or llm.get("base_url", "")).rstrip("/")
    payload = {
        "provider": llm.get("provider", ""),
        "base_url": base_url,
        "main_model": llm.get("model", ""),
        "embedding_model": emb.get("model", "text-embedding-v3"),
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


class VectorStore:
    """文档分块的向量索引"""

    def __init__(self, llm_config=None):
        self.llm_config = llm_config
        self.chunks = []
        self.vectors = None
        self._tfidf_vocab = None
        self._tfidf_idf = None
        self.index_path = None
        self.backend = None  # "api" | "tfidf" | "tfidf-fallback"
        self._embedding_signature = None

    @property
    def use_api(self):
        return self.llm_config and self._has_embedding_support()

    def _has_embedding_support(self):
        provider = self.llm_config.get("llm", {}).get("provider", "")
        base_url = self.llm_config["llm"]["base_url"].lower()
        # DeepSeek 等 OpenAI 兼容端点同样支持 /embeddings
        return (
            provider in ("lmstudio", "openai", "deepseek")
            or "dashscope" in base_url
            or "openai" in base_url
            or "deepseek" in base_url
        )

    def build_index(self, chunks):
        """为 chunk 列表构建向量索引"""
        self.chunks = chunks
        texts = [c["text"] for c in chunks]

        if not texts:
            self.vectors = np.zeros((0, 1))
            self.backend = "tfidf"
            return

        self._embedding_signature = embedding_signature(self.llm_config)
        if self.use_api:
            last_err = None
            for attempt in range(1, EMBED_MAX_RETRIES + 1):
                try:
                    print(f"  Building API embeddings for {len(chunks)} chunks (attempt {attempt}/{EMBED_MAX_RETRIES})...")
                    self.vectors = call_embedding_api(texts, self.llm_config)
                    print(f"  Embedding dim: {self.vectors.shape[1]}")
                    self.backend = "api"
                    return
                except Exception as e:
                    last_err = e
                    if attempt < EMBED_MAX_RETRIES:
                        wait = 2 ** attempt
                        print(f"  [retry {attempt}/{EMBED_MAX_RETRIES}] API embedding failed: {e}; retry in {wait}s")
                        time.sleep(wait)
            # 多次重试后仍失败：不再静默回退，明确告警并标记，再回退 TF-IDF
            print("=" * 64)
            print("  [WARNING] API embedding 在 %d 次重试后仍失败，回退到本地 TF-IDF。" % EMBED_MAX_RETRIES)
            print("  生成的索引为 TF-IDF（非 API 语义向量），检索精度与语义匹配能力与 API 不同。")
            print("  请检查 embedding 端点 / 网络 / API 配额后重新运行 --rebuild。")
            print("=" * 64)
            self.backend = "tfidf-fallback"

        # TF-IDF fallback
        if self.backend != "tfidf-fallback":
            self.backend = "tfidf"
        print(f"  Building TF-IDF vectors for {len(chunks)} chunks...")
        self.vectors, self._tfidf_vocab, self._tfidf_idf = compute_tfidf_vectors(texts)
        print(f"  TF-IDF dim: {self.vectors.shape[1]}")
        return self

    def _query_vector(self, text):
        """将查询文本转为与索引相同维度的向量"""
        # 查询模式必须与实际索引后端一致，而不是看当前配置“是否支持 API”。
        if self.backend == "api":
            if not self.llm_config:
                raise RuntimeError("该索引由 API embedding 构建，查询时必须提供 llm_config")
            current_sig = embedding_signature(self.llm_config)
            if (self._embedding_signature is not None
                    and current_sig != self._embedding_signature):
                raise RuntimeError("embedding 配置与索引构建时不一致，请重建向量索引")
            return call_embedding_api([text], self.llm_config)

        if self.backend not in ("tfidf", "tfidf-fallback"):
            raise RuntimeError(f"未知的向量索引后端: {self.backend}")

        # TF-IDF / tfidf-fallback: 始终使用索引内保存的词汇表和 idf。
        if self._tfidf_vocab is None or self._tfidf_idf is None:
            raise RuntimeError("TF-IDF 索引缺少 vocab/idf，请重建向量索引")

        tokens = tokenize(text)
        tf = Counter(tokens)
        max_tf = max(tf.values()) if tf else 1
        n_dim = len(self._tfidf_vocab)
        qv = np.zeros((1, n_dim), dtype=np.float32)
        for w, c in tf.items():
            if w in self._tfidf_vocab:
                qv[0, self._tfidf_vocab[w]] = (c / max_tf) * self._tfidf_idf[w]
        return qv

    def query(self, text, k=5):
        """查询与 text 最相似的 k 个 chunk"""
        if len(self.chunks) == 0 or self.vectors is None:
            return []
        if k <= 0:
            return []

        qv = self._query_vector(text)

        sims = cosine_similarity(qv, self.vectors).flatten()
        top_k = min(k, len(sims))
        indices = np.argsort(sims)[::-1][:top_k]

        return [
            {
                "chunk": self.chunks[i],
                "score": float(sims[i]),
                "index": i,
            }
            for i in indices
            if sims[i] > 0.01
        ]

    def add_chunks(self, chunks):
        """增量添加 chunk 并重建索引"""
        self.chunks.extend(chunks)
        self.build_index(self.chunks)

    def save(self, path):
        """持久化到磁盘"""
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.index_path = path
        data = {
            "chunks": self.chunks,
            "vectors": self.vectors.tolist() if self.vectors is not None else None,
            "vocab": {w: i for w, i in (self._tfidf_vocab or {}).items()} if self._tfidf_vocab else None,
            "idf": {w: float(v) for w, v in (self._tfidf_idf or {}).items()} if self._tfidf_idf else None,
            "use_api": self.use_api,
            "backend": self.backend,
            "embedding_signature": self._embedding_signature,
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    @classmethod
    def load(cls, path, llm_config=None):
        if not os.path.exists(path):
            vs = cls(llm_config=llm_config)
            vs.index_path = path
            return vs

        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        vs = cls(llm_config=llm_config)
        vs.chunks = data.get("chunks", [])
        vecs = data.get("vectors")
        vs.vectors = np.array(vecs, dtype=np.float32) if vecs else None
        vs._tfidf_vocab = data.get("vocab")
        vs._tfidf_idf = data.get("idf")
        vs.backend = data.get("backend")
        vs._embedding_signature = data.get("embedding_signature")
        vs.index_path = path
        return vs

    def needs_rebuild(self, current_chunks):
        """判断索引是否需要重建（chunk 数量或内容变化）"""
        if self._embedding_signature != embedding_signature(self.llm_config):
            return True
        if len(self.chunks) != len(current_chunks):
            return True
        for a, b in zip(self.chunks, current_chunks):
            if a.get("text") != b.get("text") or a.get("id") != b.get("id"):
                return True
        return False
