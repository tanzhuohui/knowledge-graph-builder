"""稳定的文档、分块与三元组身份，以及内容/配置指纹。

这些值只依赖路径、内容和配置的规范化表示，不依赖文件顺序、绝对路径
（当提供 raw 根目录时）或当前进程，供增量状态和断点清单复用。
"""

import hashlib
import json
import os
import unicodedata


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _normalize_text(value):
    return unicodedata.normalize("NFC", str(value or "")).strip().casefold()


def canonical_json(obj):
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=lambda value: sorted(value) if isinstance(value, (set, frozenset)) else str(value),
    )


def canonical_hash(obj):
    return _sha256_bytes(canonical_json(obj).encode("utf-8"))


def _path_key(filepath, root=None):
    abs_path = os.path.abspath(os.fspath(filepath))
    if root is None:
        key = os.path.normcase(abs_path).replace("\\", "/")
        return "abs:" + unicodedata.normalize("NFC", key)
    rel_path = os.path.relpath(abs_path, os.path.abspath(os.fspath(root))).replace("\\", "/")
    return "rel:" + unicodedata.normalize("NFC", rel_path)


def make_doc_id(filepath, root=None):
    """按规范化路径生成稳定 doc_id；同一 raw 根目录下同名文件不会碰撞。"""
    return "doc_" + _sha256_bytes(_path_key(filepath, root).encode("utf-8"))[:24]


def make_source_doc_id(source):
    """为没有真实文件的直接 chunk_text 调用生成稳定作用域。"""
    normalized = unicodedata.normalize("NFC", str(source or "unknown"))
    return "doc_" + _sha256_bytes(("source:" + normalized).encode("utf-8"))[:24]


def make_chunk_id(doc_id, kind, index=None):
    suffix = str(kind)
    if index is not None:
        suffix += f"_{index}"
    return f"{doc_id}__{suffix}"


def _triple_semantic_key(triple):
    return (
        _normalize_text(triple.get("subject")),
        _normalize_text(triple.get("relation")),
        _normalize_text(triple.get("object")),
    )


def make_triple_id(doc_id, chunk_id, triple, occurrence=0):
    """基于归属、语义内容和同 chunk 内重复序号生成稳定 triple_id。"""
    subject, relation, obj = _triple_semantic_key(triple)
    payload = {
        "doc_id": doc_id or "",
        "chunk_id": chunk_id or "",
        "subject": subject,
        "relation": relation,
        "object": obj,
        "occurrence": int(occurrence),
    }
    return "trp_" + canonical_hash(payload)[:24]


def ensure_triple_ids(triples, doc_id=None, chunk_id=None, used_ids=None):
    """为缺少身份的三元组补 doc_id/triple_id（就地修改并返回列表）。

    已有 triple_id 会保留；若与已用 ID 冲突，则重新分配，保证持久身份唯一。
    """
    used = set(used_ids or ())
    counters = {}
    for triple in triples:
        if doc_id and not triple.get("doc_id"):
            triple["doc_id"] = doc_id
        if chunk_id and not triple.get("source_chunk"):
            triple["source_chunk"] = chunk_id
        scope_doc = triple.get("doc_id") or doc_id or ""
        scope_chunk = triple.get("source_chunk") or chunk_id or ""
        key = (scope_doc, scope_chunk, _triple_semantic_key(triple))
        base_occurrence = counters.get(key, 0)
        candidate = triple.get("triple_id")
        occurrence = base_occurrence
        while not candidate or candidate in used:
            candidate = make_triple_id(scope_doc, scope_chunk, triple, occurrence)
            occurrence += 1
            if candidate not in used:
                break
        counters[key] = max(base_occurrence + 1, occurrence)
        triple["triple_id"] = candidate
        used.add(candidate)
    return triples


def chunk_content_hash(chunk):
    """chunk 内容指纹；图片 chunk 额外纳入图片字节，避免只改像素不换文本时误复用。"""
    payload = {
        "text": chunk.get("text", ""),
        "doc_id": chunk.get("doc_id", ""),
        "index": chunk.get("index"),
    }
    image_path = chunk.get("image_path")
    if image_path and os.path.exists(image_path):
        with open(image_path, "rb") as f:
            payload["image_sha256"] = _sha256_bytes(f.read())
    return canonical_hash(payload)


def build_chunk_manifest(chunks):
    """构造可持久化、可比较的断点运行清单。"""
    manifest = {}
    for chunk in chunks:
        chunk_id = chunk["id"]
        manifest[chunk_id] = {
            "doc_id": chunk.get("doc_id") or "",
            "content_hash": chunk_content_hash(chunk),
        }
    return manifest


def compute_run_fingerprint(config_fingerprint, manifest):
    return canonical_hash({
        "config_fingerprint": config_fingerprint,
        "manifest": manifest,
    })


def extraction_config_fingerprint(prompt_version, chunking_config=None,
                                  llm_config=None, schema=None, extra=None):
    """影响抽取结果的配置指纹。

    不含 API Key、base_url、超时、并发等传输/性能参数；包含 prompt 版本、
    分块配置、Schema、模型/视觉模型、温度、最大输出和相关抽取阈值。
    """
    llm_config = llm_config or {}
    llm = llm_config.get("llm", {}) or {}
    extraction = llm_config.get("extraction", {}) or {}
    payload = {
        "prompt_version": str(prompt_version),
        "chunking": chunking_config or {},
        "schema": schema or {},
        "llm": {
            "provider": llm.get("provider"),
            "model": llm.get("model"),
            "vision_model": llm.get("vision_model"),
            "embedding_model": (llm.get("embedding") or {}).get("model"),
            "temperature": llm.get("temperature"),
            "max_tokens": llm.get("max_tokens"),
        },
        "extraction": {
            "confidence_threshold": extraction.get("confidence_threshold"),
            "max_triples_per_chunk": extraction.get("max_triples_per_chunk"),
        },
        "extra": extra or {},
    }
    return canonical_hash(payload)
