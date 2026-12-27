"""增量更新追踪器：用稳定 doc_id/triple_id 记录文档快照与三元组归属。"""

import hashlib
import json
import os
import tempfile

from src.identity import make_doc_id, make_triple_id


STATE_VERSION = 2


def file_hash(filepath):
    """计算文件 SHA256（仅内容）"""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while True:
            chunk = f.read(8192)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class IncrementalTracker:
    def __init__(self, state_path, root=None):
        self.state_path = state_path
        self.root = os.path.abspath(root) if root is not None else None
        self.was_migrated = False
        self._scan_hashes = {}
        self.state = self._load_state()

    def _new_state(self):
        return {"version": STATE_VERSION, "files": {}}

    def _load_state(self):
        if not os.path.exists(self.state_path):
            return self._new_state()
        with open(self.state_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != STATE_VERSION:
            data = self._migrate_legacy_state(data)
            self.was_migrated = True
        data.setdefault("files", {})
        data["version"] = STATE_VERSION
        return data

    def _display_path(self, filepath):
        abst = os.path.abspath(os.fspath(filepath))
        if self.root is None:
            return abst
        try:
            if os.path.commonpath([self.root, abst]) == self.root:
                return os.path.relpath(abst, self.root).replace("\\", "/")
        except ValueError:
            pass
        return abst

    def _migrate_legacy_state(self, data):
        """把 v1 的绝对路径键/数组下标迁移为 doc_id/triple_ids。

        旧下标保留在 legacy_triple_indices 中，供首次加载 all_triples.json 时
        补全 doc_id/triple_id；一旦注册/同步完成即删除，不再作为长期身份。
        """
        migrated = {k: v for k, v in data.items() if k != "files"}
        migrated["version"] = STATE_VERSION
        migrated["files"] = {}
        for old_key, rec in (data.get("files") or {}).items():
            stored_path = rec.get("path") or old_key
            if os.path.isabs(old_key):
                source_path = old_key
            elif os.path.isabs(stored_path):
                source_path = stored_path
            else:
                source_path = os.path.abspath(stored_path)
            doc_id = make_doc_id(source_path, self.root)
            entry = {
                "path": self._display_path(source_path),
                "hash": rec.get("hash", ""),
                "chunk_ids": list(rec.get("chunk_ids", [])),
                "triple_ids": list(rec.get("triple_ids", [])),
            }
            legacy_indices = rec.get("triple_indices") or rec.get("legacy_triple_indices")
            if legacy_indices:
                entry["legacy_triple_indices"] = list(legacy_indices)
            migrated["files"][doc_id] = entry
        return migrated

    def save(self):
        os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(
            dir=os.path.dirname(self.state_path) or ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.state_path)
        finally:
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except OSError:
                pass

    def doc_id_for(self, filepath):
        return make_doc_id(filepath, self.root)

    def scan(self, filepaths):
        """返回 (new_files, modified_files, deleted_records, unchanged_files)。

        deleted_records 是旧状态记录（含 doc_id/path/hash/chunk_ids/triple_ids），
        不再用文件是否存在或数组下标推断归属。
        """
        current = {}
        for fp in filepaths:
            abs_fp = os.path.abspath(os.fspath(fp))
            doc_id = self.doc_id_for(abs_fp)
            current[doc_id] = abs_fp

        prev = self.state.get("files", {})
        new_files = []
        modified_files = []
        unchanged_files = []
        self._scan_hashes = {}

        for doc_id, abs_fp in current.items():
            cur_hash = file_hash(abs_fp)
            self._scan_hashes[doc_id] = cur_hash
            if doc_id not in prev:
                new_files.append(abs_fp)
            elif cur_hash != prev[doc_id].get("hash"):
                modified_files.append(abs_fp)
            else:
                unchanged_files.append(abs_fp)

        deleted_records = []
        for doc_id, rec in prev.items():
            if doc_id not in current:
                item = dict(rec)
                item["doc_id"] = doc_id
                deleted_records.append(item)
        return new_files, modified_files, deleted_records, unchanged_files

    def register_file(self, filepath, chunk_ids, triple_ids, doc_id=None, content_hash=None):
        """注册已完整处理（无失败 chunk）的文档，持久化内容哈希与 ID 集合。"""
        doc_id = doc_id or self.doc_id_for(filepath)
        digest = content_hash or self._scan_hashes.get(doc_id) or file_hash(filepath)
        self.state.setdefault("files", {})[doc_id] = {
            "path": self._display_path(filepath),
            "hash": digest,
            "chunk_ids": list(chunk_ids),
            "triple_ids": list(dict.fromkeys(triple_ids)),
        }
        return doc_id

    def unregister_file(self, doc_or_path):
        """移除文档记录；参数可以是 doc_id，也可以是文件路径。"""
        doc_id = doc_or_path if doc_or_path in self.state.get("files", {}) else self.doc_id_for(doc_or_path)
        return self.state.setdefault("files", {}).pop(doc_id, None)

    def remove_documents(self, doc_ids):
        for doc_id in doc_ids or ():
            self.state.setdefault("files", {}).pop(doc_id, None)

    def reset_documents(self):
        """全量重建开始时丢弃旧文档快照；配置元数据由调用方在成功后更新。"""
        self.state["files"] = {}

    def get_triple_ids(self, doc_id):
        return list(self.state.get("files", {}).get(doc_id, {}).get("triple_ids", []))

    def assign_triple_identities(self, triples):
        """为旧数据补 doc_id/triple_id，并同步未重抽文档的 triple_ids 状态。"""
        chunk_to_doc = {}
        index_to_doc = {}
        for doc_id, rec in self.state.get("files", {}).items():
            for chunk_id in rec.get("chunk_ids", []):
                chunk_to_doc.setdefault(chunk_id, doc_id)
            for idx in rec.get("legacy_triple_indices", []):
                index_to_doc.setdefault(idx, doc_id)

        used_ids = {t.get("triple_id") for t in triples if t.get("triple_id")}
        for idx, triple in enumerate(triples):
            if not triple.get("doc_id"):
                chunk_id = triple.get("source_chunk", "")
                doc_id = chunk_to_doc.get(chunk_id) or index_to_doc.get(idx)
                if not doc_id and "__" in chunk_id:
                    prefix = chunk_id.split("__", 1)[0]
                    if prefix.startswith("doc_"):
                        doc_id = prefix
                if doc_id:
                    triple["doc_id"] = doc_id
            if not triple.get("triple_id") or triple.get("triple_id") in used_ids:
                occurrence = 0
                candidate = make_triple_id(
                    triple.get("doc_id", ""), triple.get("source_chunk", ""), triple, occurrence
                )
                while candidate in used_ids:
                    occurrence += 1
                    candidate = make_triple_id(
                        triple.get("doc_id", ""), triple.get("source_chunk", ""), triple, occurrence
                    )
                triple["triple_id"] = candidate
            used_ids.add(triple["triple_id"])

        by_doc = {}
        for triple in triples:
            doc_id = triple.get("doc_id")
            if doc_id and triple.get("triple_id"):
                by_doc.setdefault(doc_id, []).append(triple["triple_id"])
        for doc_id, rec in self.state.get("files", {}).items():
            if doc_id in by_doc:
                rec["triple_ids"] = by_doc[doc_id]
            elif "legacy_triple_indices" in rec:
                rec["triple_ids"] = []
            rec.pop("legacy_triple_indices", None)
        return triples

    def is_first_run(self):
        return len(self.state.get("files", {})) == 0

    def get_config_fingerprint(self):
        return self.state.get("config_fingerprint")

    def set_config_fingerprint(self, fingerprint):
        self.state["config_fingerprint"] = fingerprint

    def clear_config_fingerprint(self):
        self.state.pop("config_fingerprint", None)

    def get_prompt_version(self):
        return self.state.get("prompt_version")

    def set_prompt_version(self, version):
        self.state["prompt_version"] = version
