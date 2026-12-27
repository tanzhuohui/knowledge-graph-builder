"""可测试的抽取执行层：断点续跑、稳定 ID 合并与文档注册。"""

import concurrent.futures
import json
import os

from src.extractor import CheckpointManager
from src.identity import (
    build_chunk_manifest,
    compute_run_fingerprint,
    ensure_triple_ids,
)


def _process_chunk(extractor, vector_store, chunk, rag_k):
    related_contexts = None
    if vector_store is not None:
        related_contexts = vector_store.query(chunk["text"], k=rag_k)
        related_contexts = [
            item for item in related_contexts
            if item["chunk"]["id"] != chunk["id"]
        ]
    local_low = []
    triples = extractor.extract(
        chunk["text"],
        chunk["id"],
        related_contexts,
        image_path=chunk.get("image_path"),
        low_conf_out=local_low,
        doc_id=chunk.get("doc_id"),
    )
    return triples, local_low


def _print_progress(done_count, total, last_bucket):
    if total <= 0:
        return last_bucket
    bucket = (int(done_count * 100 / total) // 2) * 2
    if bucket > last_bucket:
        print(f"  [进度] 已完成 {done_count}/{total} chunk ({bucket}%)", flush=True)
        return bucket
    return last_bucket


def run_extraction_chunks(extractor, chunks, existing_triples=None, checkpoint_path=None,
                          config_fingerprint="", vector_store=None, rag_k=3,
                          concurrency=1, low_conf=None):
    """抽取 chunks，并与已有三元组/断点做幂等合并（不清理断点）。"""
    existing = list(existing_triples or [])
    low_conf = low_conf if low_conf is not None else []
    manifest = build_chunk_manifest(chunks)
    chunk_ids = set(manifest)
    current_docs = {chunk.get("doc_id") for chunk in chunks if chunk.get("doc_id")}

    # 待处理文档的旧结果（失败重跑、旧下标遗留）全部按稳定身份移除，
    # 再由当前 checkpoint/新抽取结果统一注入，避免重复追加。
    merged = [
        triple for triple in existing
        if triple.get("source_chunk") not in chunk_ids
        and triple.get("doc_id") not in current_docs
    ]

    checkpoint = CheckpointManager(checkpoint_path) if checkpoint_path else None
    if checkpoint is not None:
        had_resumable_progress = checkpoint.exists()
        run_fp = compute_run_fingerprint(config_fingerprint, manifest)
        compatible = checkpoint.init_run(
            total_chunks=len(chunks), run_fingerprint=run_fp, manifest=manifest
        )
        if compatible and checkpoint.get_done_count():
            print(
                f"  Found checkpoint: {checkpoint.get_done_count()}/{len(chunks)} "
                "chunks done, fingerprint matched, resuming..."
            )
        elif had_resumable_progress and not compatible:
            print("  [checkpoint] 内容或配置指纹已变化，旧断点作废，重新开始")
        for chunk in chunks:
            if checkpoint.is_done(chunk["id"]):
                merged.extend(checkpoint.data.get("processed", {}).get(chunk["id"], []))

    todo = [
        chunk for chunk in chunks
        if not (checkpoint is not None and checkpoint.is_done(chunk["id"]))
    ]
    failed_chunk_ids = set()

    def accept(chunk, triples, local_low):
        merged.extend(triples)
        low_conf.extend(local_low)
        if checkpoint is not None:
            checkpoint.add_result(chunk["id"], triples)

    def fail(chunk, exc):
        failed_chunk_ids.add(chunk["id"])
        print(f"  ERROR on chunk {chunk['id']}: {exc}")

    if not todo:
        print(f"  All {len(chunks)} chunks already done, skipping extraction")
    elif concurrency <= 1:
        for i, chunk in enumerate(todo, start=1):
            print(f"  Extracting chunk {i}/{len(todo)}: {chunk['id']}")
            try:
                triples, local_low = _process_chunk(extractor, vector_store, chunk, rag_k)
                accept(chunk, triples, local_low)
            except Exception as exc:
                fail(chunk, exc)
    else:
        print(
            f"  Extracting {len(todo)}/{len(chunks)} chunks "
            f"(concurrency={concurrency})..."
        )
        done_count = 0
        last_bucket = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
            future_map = {
                executor.submit(_process_chunk, extractor, vector_store, chunk, rag_k): chunk
                for chunk in todo
            }
            for future in concurrent.futures.as_completed(future_map):
                chunk = future_map[future]
                try:
                    triples, local_low = future.result()
                    accept(chunk, triples, local_low)
                except Exception as exc:
                    fail(chunk, exc)
                done_count += 1
                last_bucket = _print_progress(done_count, len(todo), last_bucket)

    ensure_triple_ids(merged)
    if checkpoint is not None:
        # 确保旧格式/外部注入的结果也带稳定身份，但不主动清理断点。
        for chunk in chunks:
            if checkpoint.is_done(chunk["id"]):
                checkpoint.data["processed"][chunk["id"]] = [
                    t for t in merged if t.get("source_chunk") == chunk["id"]
                ]
        checkpoint._atomic_save()

    return {
        "triples": merged,
        "failed_chunk_ids": failed_chunk_ids,
        "checkpoint": checkpoint,
        "low_conf": low_conf,
    }


def _write_json_default(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def run_incremental_extraction(tracker, chunker, extractor, files_to_process,
                               chunks_dir, triples_dir, config_fingerprint,
                               full_rebuild=False, removed_doc_ids=None,
                               write_json=None, vector_store_factory=None,
                               concurrency=1, low_conf=None):
    """执行“分块 → 抽取 → 文档注册”完整增量批次。

    返回抽取后的三元组、失败 chunk 与断点对象。断点由调用方在整条管线
    成功后清理；只要存在失败 chunk 或后续阶段失败，断点都会保留。
    """
    write_json = write_json or _write_json_default
    removed_doc_ids = set(removed_doc_ids or ())
    triples_path = os.path.join(triples_dir, "all_triples.json")
    checkpoint_path = os.path.join(triples_dir, "extraction_checkpoint.json")

    if full_rebuild:
        tracker.reset_documents()
        existing = []
    else:
        existing = []
        if os.path.exists(triples_path):
            with open(triples_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        tracker.assign_triple_identities(existing)
        tracker.remove_documents(removed_doc_ids)
        existing = [
            triple for triple in existing
            if triple.get("doc_id") not in removed_doc_ids
        ]

    os.makedirs(chunks_dir, exist_ok=True)
    chunks = []
    doc_chunks = {}
    doc_files = {}
    skipped_doc_ids = []
    for filepath in files_to_process:
        doc_id = tracker.doc_id_for(filepath)
        print(f"  Chunking: {os.path.basename(filepath)}", flush=True)
        try:
            file_chunks = chunker.chunk_file(filepath, doc_id=doc_id)
        except Exception as exc:
            print(
                f"  [SKIP] 分块失败，跳过该文件: {os.path.basename(filepath)} "
                f"({type(exc).__name__}: {exc})",
                flush=True,
            )
            skipped_doc_ids.append(doc_id)
            continue
        if not file_chunks:
            skipped_doc_ids.append(doc_id)
            continue
        for chunk in file_chunks:
            chunk.setdefault("doc_id", doc_id)
        chunks.extend(file_chunks)
        doc_chunks[doc_id] = file_chunks
        doc_files[doc_id] = filepath
        write_json(os.path.join(chunks_dir, f"{doc_id}_chunks.json"), file_chunks)

    if not chunks:
        checkpoint = CheckpointManager(checkpoint_path)
        if checkpoint.exists():
            checkpoint.clear()
        return {
            "triples": existing,
            "failed_chunk_ids": set(),
            "checkpoint": None,
            "low_conf": low_conf if low_conf is not None else [],
            "chunks": [],
            "skipped_doc_ids": skipped_doc_ids,
            "registered_doc_ids": [],
        }

    vector_store = vector_store_factory(chunks) if vector_store_factory else None
    result = run_extraction_chunks(
        extractor,
        chunks,
        existing_triples=existing,
        checkpoint_path=checkpoint_path,
        config_fingerprint=config_fingerprint,
        vector_store=vector_store,
        concurrency=concurrency,
        low_conf=low_conf,
    )
    merged = result["triples"]
    failed_chunk_ids = result["failed_chunk_ids"]
    failed_docs = {
        chunk["doc_id"] for chunk in chunks
        if chunk["id"] in failed_chunk_ids
    }
    registered = []
    for doc_id, file_chunks in doc_chunks.items():
        if doc_id in failed_docs:
            continue
        triple_ids = [
            triple["triple_id"] for triple in merged
            if triple.get("doc_id") == doc_id
        ]
        tracker.register_file(
            doc_files[doc_id],
            [chunk["id"] for chunk in file_chunks],
            triple_ids,
            doc_id=doc_id,
        )
        registered.append(doc_id)

    result.update({
        "chunks": chunks,
        "skipped_doc_ids": skipped_doc_ids,
        "registered_doc_ids": registered,
    })
    return result
