"""统一的关系/证据模型。

图是唯一真相源：每条有向边持有一个 ``relations`` 证据列表，每个证据
包含关系类型、置信度、原文、来源 chunk 以及可选的稳定 evidence_id。
顶层 ``relation/confidence/source_text/source_chunk`` 只是最高置信度证据
的派生投影，供旧消费者兼容，不能独立修改。
"""

import hashlib
import json
import unicodedata

from src.identity import canonical_hash


def _text(value):
    return str(value if value is not None else "").strip()


def _confidence(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):
        return 0.0
    return max(0.0, min(1.0, number))


def _normalized_text(value):
    return unicodedata.normalize("NFC", _text(value)).casefold()


def _natural_key(entry):
    relation = _text(entry.get("relation"))
    triple_id = _text(entry.get("triple_id"))
    if triple_id:
        return ("triple", triple_id, relation)
    source_chunk = _text(entry.get("source_chunk"))
    doc_id = _text(entry.get("doc_id"))
    source_text = _normalized_text(entry.get("source_text"))
    if source_chunk or doc_id or source_text:
        return ("source", relation, source_chunk, doc_id, source_text)
    return ("relation", relation)


def make_evidence_id(entry):
    key = _natural_key(entry)
    digest = hashlib.sha256(json.dumps(
        list(key), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    return "ev_" + digest[:20]


def normalize_evidence(entry):
    if not isinstance(entry, dict):
        return None
    relation = _text(entry.get("relation"))
    if not relation:
        return None
    normalized = dict(entry)
    normalized["relation"] = relation
    normalized["confidence"] = _confidence(entry.get("confidence", 0))
    for field in ("source_text", "source_chunk", "doc_id", "triple_id"):
        normalized[field] = _text(entry.get(field))
    normalized["origin"] = _text(entry.get("origin")) or (
        "wiki" if entry.get("wiki_updated") else "extraction"
    )
    evidence_id = _text(entry.get("evidence_id"))
    normalized["evidence_id"] = evidence_id or make_evidence_id(normalized)
    return normalized


def _dedupe_evidence(entries):
    merged = {}
    ordered = []
    for raw in entries:
        entry = normalize_evidence(raw)
        if not entry:
            continue
        key = _natural_key(entry)
        if key not in merged:
            merged[key] = len(ordered)
            ordered.append(entry)
            continue
        index = merged[key]
        old = ordered[index]
        prefer_new = (
            entry["confidence"] > old["confidence"]
            or entry.get("origin") in ("wiki", "manual")
            or not old.get("evidence_id")
        )
        if prefer_new:
            # 同一证据保留稳定 ID，避免页面引用因置信度编辑而失效。
            entry["evidence_id"] = old.get("evidence_id") or entry.get("evidence_id")
            ordered[index] = entry
    return ordered


def get_edge_evidence(edge):
    raw = edge.get("relations")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        raw = []
    entries = _dedupe_evidence(raw)
    if not entries and _text(edge.get("relation")):
        primary = normalize_evidence({
            "relation": edge.get("relation"),
            "confidence": edge.get("confidence", 0),
            "source_text": edge.get("source_text", ""),
            "source_chunk": edge.get("source_chunk", ""),
            "doc_id": edge.get("doc_id", ""),
            "triple_id": edge.get("triple_id", ""),
            "wiki_updated": edge.get("wiki_updated", False),
        })
        if primary:
            entries = [primary]
    return entries


def derive_primary_edge(edge, entries=None):
    entries = _dedupe_evidence(entries if entries is not None else get_edge_evidence(edge))
    if not entries:
        edge.pop("relation", None)
        edge.pop("confidence", None)
        edge.pop("source_text", None)
        edge.pop("source_chunk", None)
        edge.pop("relations", None)
        return entries
    best = max(entries, key=lambda e: (e.get("confidence", 0), e.get("relation", "")))
    edge["relations"] = entries
    edge["relation"] = best["relation"]
    edge["confidence"] = best["confidence"]
    edge["source_text"] = best.get("source_text", "")
    edge["source_chunk"] = best.get("source_chunk", "")
    edge["doc_id"] = best.get("doc_id", "")
    edge["triple_id"] = best.get("triple_id", "")
    edge["wiki_updated"] = any(
        e.get("origin") == "wiki" or e.get("wiki_updated") for e in entries
    )
    return entries


def normalize_graph_relations(graph):
    for u, v, attrs in graph.edges(data=True):
        derive_primary_edge(attrs, get_edge_evidence(attrs))
    return graph


def add_evidence(graph, u, v, evidence):
    entry = normalize_evidence(evidence)
    if not entry:
        raise ValueError("evidence 缺少 relation")
    if not graph.has_node(u):
        graph.add_node(u, types=set())
    if not graph.has_node(v):
        graph.add_node(v, types=set())
    entries = get_edge_evidence(graph.edges[u, v]) if graph.has_edge(u, v) else []
    key = _natural_key(entry)
    matched = False
    for index, old in enumerate(entries):
        if _natural_key(old) != key:
            continue
        matched = True
        if (entry["confidence"] >= old.get("confidence", 0)
                or entry.get("origin") in ("wiki", "manual")):
            entry["evidence_id"] = old.get("evidence_id") or entry["evidence_id"]
            entries[index] = entry
        break
    if not matched:
        entries.append(entry)
    if graph.has_edge(u, v):
        derive_primary_edge(graph.edges[u, v], entries)
    else:
        graph.add_edge(u, v, relations=entries)
        derive_primary_edge(graph.edges[u, v], entries)
    return entry


def find_evidence_index(entries, evidence_id=None):
    if not evidence_id:
        return None
    for index, entry in enumerate(entries):
        if entry.get("evidence_id") == evidence_id:
            return index
    return None


def update_evidence(graph, u, v, evidence_id, confidence=None, **fields):
    if not graph.has_edge(u, v):
        return False
    entries = get_edge_evidence(graph.edges[u, v])
    index = find_evidence_index(entries, evidence_id)
    if index is None:
        return False
    entry = entries[index]
    if confidence is not None:
        entry["confidence"] = _confidence(confidence)
    for key, value in fields.items():
        if key in ("relation", "source_text", "source_chunk", "origin"):
            entry[key] = _confidence(value) if key == "confidence" else value
    if entry.get("origin") == "wiki":
        entry["wiki_updated"] = True
    derive_primary_edge(graph.edges[u, v], entries)
    return True


def remove_evidence(graph, u, v, evidence_id):
    if not graph.has_edge(u, v):
        return False
    entries = get_edge_evidence(graph.edges[u, v])
    kept = [entry for entry in entries if entry.get("evidence_id") != evidence_id]
    if len(kept) == len(entries):
        return False
    if not kept:
        graph.remove_edge(u, v)
    else:
        derive_primary_edge(graph.edges[u, v], kept)
    return True


def iter_edge_evidence(graph):
    for u, v, attrs in graph.edges(data=True):
        for entry in get_edge_evidence(attrs):
            yield u, v, entry


def relations_for_entity(graph, entity_name):
    outgoing = []
    incoming = []
    if not graph.has_node(entity_name):
        return outgoing, incoming
    for successor in graph.successors(entity_name):
        for entry in get_edge_evidence(graph.edges[entity_name, successor]):
            outgoing.append({**entry, "target": successor})
    for predecessor in graph.predecessors(entity_name):
        for entry in get_edge_evidence(graph.edges[predecessor, entity_name]):
            incoming.append({**entry, "source": predecessor})
    outgoing.sort(key=lambda e: (-e.get("confidence", 0), e.get("target", ""), e.get("evidence_id", "")))
    incoming.sort(key=lambda e: (-e.get("confidence", 0), e.get("source", ""), e.get("evidence_id", "")))
    return outgoing, incoming


def all_relation_types(graph):
    return sorted({entry["relation"] for _, _, entry in iter_edge_evidence(graph)})


def relation_count_by_type(graph):
    counts = {}
    for _, _, entry in iter_edge_evidence(graph):
        counts[entry["relation"]] = counts.get(entry["relation"], 0) + 1
    return counts


def evidence_fingerprint(outgoing, incoming, entity_type=""):
    payload = {
        "type": entity_type,
        "outgoing": [
            {key: entry.get(key, "") for key in (
                "target", "relation", "confidence", "evidence_id",
                "source_chunk", "source_text", "doc_id", "triple_id", "origin",
            )}
            for entry in outgoing
        ],
        "incoming": [
            {key: entry.get(key, "") for key in (
                "source", "relation", "confidence", "evidence_id",
                "source_chunk", "source_text", "doc_id", "triple_id", "origin",
            )}
            for entry in incoming
        ],
    }
    return canonical_hash(payload)
