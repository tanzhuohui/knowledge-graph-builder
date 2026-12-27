"""Wiki ↔ Graph 双向同步：图是唯一真相源，Wiki 页面是图的证据投影。"""

import os
import re
import json

from src.relation_model import (
    add_evidence,
    get_edge_evidence,
    iter_edge_evidence,
    relations_for_entity,
    remove_evidence,
    update_evidence,
)
from src.schema_paths import resolve_schema_path


class WikiSync:
    """解析页面编辑并应用到图谱；应用后重写受影响实体及关系对端页面。"""

    RELATION_OUT_RE = re.compile(
        r"^-\s+\*\*(?P<relation>[\w-]+)\*\*\s+→\s+\[\[(?P<target>[^\]]+)\]\]\s+"
        r"\(置信度:\s*(?P<confidence>[\d.]+)\)"
        r"(?:\s+<!--\s*eid:(?P<evidence_id>[A-Za-z0-9_-]+)\s*-->)?"
    )
    RELATION_IN_RE = re.compile(
        r"^-\s+\*\*(?P<relation>[\w-]+)\*\*\s+←\s+\[\[(?P<source>[^\]]+)\]\]\s+"
        r"\(置信度:\s*(?P<confidence>[\d.]+)\)"
        r"(?:\s+<!--\s*eid:(?P<evidence_id>[A-Za-z0-9_-]+)\s*-->)?"
    )

    def __init__(self, graph, wiki_dir, chunks_dir=None):
        self.graph = graph
        self.wiki_dir = wiki_dir
        self.chunks_dir = chunks_dir
        self.entities_dir = os.path.join(wiki_dir, "entities")
        self.schema_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "config", "schema.json"
        )
        self._valid_relations = self._load_valid_relations()

    def _load_valid_relations(self):
        path = resolve_schema_path(self.schema_path)
        if not os.path.exists(path):
            return None
        with open(path, "r", encoding="utf-8") as f:
            schema = json.load(f)
        return {r["type"] for r in schema.get("relations", [])}

    def _safe_filename(self, name):
        safe = re.sub(r'[^\w\u4e00-\u9fff\s-]', '', name)
        safe = re.sub(r'\s+', '_', safe.strip())
        return safe if safe else "unknown_entity"

    def _page_path(self, entity_name):
        return os.path.join(self.entities_dir, self._safe_filename(entity_name) + ".md")

    # ---- 解析 ----

    def parse_entity_page(self, filepath):
        with open(filepath, "r", encoding="utf-8") as f:
            return self.parse_entity_content(f.read())

    def _parse_detail_line(self, line):
        stripped = line.strip()
        if not stripped.startswith("- *") or not stripped.endswith("*"):
            return {}
        body = stripped[3:-1]
        result = {}
        for part in body.split(" · "):
            if part.startswith("chunk: "):
                result["source_chunk"] = part[len("chunk: "):].strip()
        return result

    def parse_entity_content(self, content):
        result = {
            "title": None,
            "entity_type": None,
            "summary": None,
            "sources": [],
            "outgoing": [],
            "incoming": [],
        }
        lines = content.split("\n")
        in_frontmatter = False
        section = None
        i = 0
        while i < len(lines):
            raw_line = lines[i]
            line = raw_line.strip()
            if line == "---":
                in_frontmatter = not in_frontmatter
                i += 1
                continue
            if in_frontmatter:
                if line.startswith("title:"):
                    result["title"] = line.split(":", 1)[1].strip()
                elif line.startswith("source:"):
                    src = line.split(":", 1)[1].strip()
                    if src and src not in result["sources"]:
                        result["sources"].append(src)
                elif re.match(r"^\s*-\s+", line):
                    src = re.sub(r"^\s*-\s+", "", line).strip()
                    if src and src not in result["sources"]:
                        result["sources"].append(src)
                i += 1
                continue
            m = re.match(r"^#\s+(.+)", line)
            if m:
                result["title"] = m.group(1).strip()
                i += 1
                continue
            m = re.match(r"^\*\*类型\*\*:\s*(.+)", line)
            if m:
                result["entity_type"] = m.group(1).strip()
                i += 1
                continue
            if line.startswith("> ") and section is None and result["summary"] is None:
                result["summary"] = line[2:].strip()
                i += 1
                continue
            if line.startswith("## 出向关系"):
                section = "outgoing"
                i += 1
                continue
            if line.startswith("## 入向关系"):
                section = "incoming"
                i += 1
                continue
            if line.startswith("## "):
                section = None
                i += 1
                continue

            matched = None
            if section == "outgoing":
                m = self.RELATION_OUT_RE.match(line)
                if m:
                    matched = {
                        "relation": m.group("relation"),
                        "target": m.group("target"),
                        "confidence": float(m.group("confidence")),
                    }
            elif section == "incoming":
                m = self.RELATION_IN_RE.match(line)
                if m:
                    matched = {
                        "relation": m.group("relation"),
                        "source": m.group("source"),
                        "confidence": float(m.group("confidence")),
                    }
            if matched:
                if m.group("evidence_id"):
                    matched["evidence_id"] = m.group("evidence_id")
                if i + 1 < len(lines):
                    detail = self._parse_detail_line(lines[i + 1])
                    if detail.get("source_chunk"):
                        matched["source_chunk"] = detail["source_chunk"]
                        i += 1
                result[section].append(matched)
            i += 1
        return result

    # ---- 对比 ----

    def _graph_edges_for_entity(self, entity_name):
        return relations_for_entity(self.graph, entity_name)

    def _group_entries(self, entries, direction):
        groups = {}
        endpoint_key = "target" if direction == "out" else "source"
        for entry in entries:
            key = (entry.get("relation", ""), entry.get(endpoint_key, ""))
            groups.setdefault(key, []).append(entry)
        return groups

    def _diff_direction(self, graph_entries, page_entries, direction, added_key,
                        removed_key, updated_key):
        added, removed, updated = [], [], []
        graph_groups = self._group_entries(graph_entries, direction)
        page_groups = self._group_entries(page_entries, direction)

        for key, graph_group in graph_groups.items():
            if key not in page_groups:
                removed.extend(graph_group)
        for key, page_group in page_groups.items():
            if key not in graph_groups:
                added.extend(page_group)
                continue

            graph_group = graph_groups[key]
            has_rich_metadata = len(page_group) > 1 or any(
                entry.get("evidence_id") or entry.get("source_chunk")
                for entry in page_group
            )
            if not has_rich_metadata and len(page_group) == 1:
                # 旧版页面一行只代表一个关系组：只允许更新最高置信度证据，
                # 不把图中未展示的额外证据误判为用户删除。
                best_graph = max(graph_group, key=lambda e: e.get("confidence", 0))
                if abs(page_group[0].get("confidence", 0) - best_graph.get("confidence", 0)) > 0.001:
                    item = dict(best_graph)
                    item["confidence"] = page_group[0]["confidence"]
                    updated.append(item)
                continue

            graph_by_eid = {
                entry.get("evidence_id"): entry
                for entry in graph_group if entry.get("evidence_id")
            }
            page_eids = {
                entry.get("evidence_id") for entry in page_group if entry.get("evidence_id")
            }
            for entry in graph_group:
                if entry.get("evidence_id") not in page_eids:
                    removed.append(entry)
            for entry in page_group:
                evidence_id = entry.get("evidence_id")
                if evidence_id and evidence_id in graph_by_eid:
                    graph_entry = graph_by_eid[evidence_id]
                    if abs(entry.get("confidence", 0) - graph_entry.get("confidence", 0)) > 0.001:
                        item = dict(graph_entry)
                        item["confidence"] = entry["confidence"]
                        updated.append(item)
                else:
                    added.append(entry)
        return added, removed, updated

    def diff_entity(self, entity_name, page_content=None, filepath=None):
        if filepath and os.path.exists(filepath):
            parsed = self.parse_entity_page(filepath)
        elif page_content is not None:
            parsed = self.parse_entity_content(page_content)
        else:
            return None

        graph_out, graph_in = self._graph_edges_for_entity(entity_name)
        changes = {
            "entity": entity_name,
            "added_outgoing": [], "removed_outgoing": [], "updated_outgoing": [],
            "added_incoming": [], "removed_incoming": [], "updated_incoming": [],
            "new_entity_type": None,
        }
        (changes["added_outgoing"], changes["removed_outgoing"],
         changes["updated_outgoing"]) = self._diff_direction(
            graph_out, parsed["outgoing"], "out",
            "added_outgoing", "removed_outgoing", "updated_outgoing",
        )
        (changes["added_incoming"], changes["removed_incoming"],
         changes["updated_incoming"]) = self._diff_direction(
            graph_in, parsed["incoming"], "in",
            "added_incoming", "removed_incoming", "updated_incoming",
        )

        if parsed["entity_type"]:
            if self.graph.has_node(entity_name):
                graph_types = self.graph.nodes[entity_name].get("types", set())
                graph_type_str = ", ".join(sorted(graph_types)) if isinstance(graph_types, set) else str(graph_types)
            else:
                graph_type_str = ""
            if parsed["entity_type"] != graph_type_str:
                changes["new_entity_type"] = parsed["entity_type"]
        return changes

    def diff_all_pages(self):
        if not os.path.exists(self.entities_dir):
            return []
        results = []
        for fname in os.listdir(self.entities_dir):
            if not fname.endswith(".md"):
                continue
            filepath = os.path.join(self.entities_dir, fname)
            parsed = self.parse_entity_page(filepath)
            entity_name = parsed["title"]
            if not entity_name:
                continue
            changes = self.diff_entity(entity_name, filepath=filepath)
            if changes and self._has_changes(changes):
                results.append(changes)
        return results

    def _has_changes(self, changes):
        return bool(
            changes["added_outgoing"] or changes["removed_outgoing"] or changes["updated_outgoing"]
            or changes["added_incoming"] or changes["removed_incoming"] or changes["updated_incoming"]
            or changes["new_entity_type"]
        )

    # ---- 应用 ----

    def _endpoint(self, edge, direction):
        return edge.get("target") if direction == "out" else edge.get("source")

    def _add_change(self, graph, entity, entry, direction, global_ids):
        endpoint = self._endpoint(entry, direction)
        u, v = (entity, endpoint) if direction == "out" else (endpoint, entity)
        evidence = {
            "relation": entry.get("relation", "RELATED_TO"),
            "confidence": entry.get("confidence", 0),
            "source_text": entry.get("source_text", ""),
            "source_chunk": entry.get("source_chunk", ""),
            "evidence_id": entry.get("evidence_id", ""),
            "origin": "wiki",
            "wiki_updated": True,
        }
        if evidence["evidence_id"] and evidence["evidence_id"] in global_ids:
            evidence["evidence_id"] = ""
        added = add_evidence(graph, u, v, evidence)
        global_ids.add(added.get("evidence_id"))
        return added

    def _remove_change(self, graph, entity, entry, direction):
        endpoint = self._endpoint(entry, direction)
        u, v = (entity, endpoint) if direction == "out" else (endpoint, entity)
        evidence_id = entry.get("evidence_id")
        if evidence_id:
            return remove_evidence(graph, u, v, evidence_id)
        if not graph.has_edge(u, v):
            return False
        for current in get_edge_evidence(graph.edges[u, v]):
            if (current.get("relation") == entry.get("relation")
                    and current.get("source_chunk", "") == entry.get("source_chunk", "")):
                return remove_evidence(graph, u, v, current.get("evidence_id"))
        return False

    def apply_changes(self, changes, dry_run=False):
        entity = changes["entity"]
        applied = {"entity": entity, "actions": []}

        if not dry_run and not self.graph.has_node(entity):
            self.graph.add_node(entity, types=set())

        if changes["new_entity_type"]:
            new_type = changes["new_entity_type"]
            applied["actions"].append(f"类型变更 → {new_type}")
            if not dry_run:
                self.graph.nodes[entity]["types"] = {new_type}

        global_ids = {
            entry.get("evidence_id") for _, _, entry in iter_edge_evidence(self.graph)
        }
        for direction, prefix in (("out", "出向"), ("in", "入向")):
            section = "outgoing" if direction == "out" else "incoming"
            for entry in changes[f"added_{section}"]:
                endpoint = self._endpoint(entry, direction)
                applied["actions"].append(
                    f"新增{prefix}: {entity} --[{entry['relation']}]--> {endpoint} "
                    f"(置信度: {entry['confidence']})"
                )
                if not dry_run:
                    added = self._add_change(self.graph, entity, entry, direction, global_ids)
                    if added:
                        entry["evidence_id"] = added.get("evidence_id")
            for entry in changes[f"removed_{section}"]:
                endpoint = self._endpoint(entry, direction)
                applied["actions"].append(
                    f"删除{prefix}: {entity} --[{entry['relation']}]--> {endpoint} "
                    f"(证据: {entry.get('evidence_id', '')})"
                )
                if not dry_run:
                    self._remove_change(self.graph, entity, entry, direction)
            for entry in changes[f"updated_{section}"]:
                endpoint = self._endpoint(entry, direction)
                applied["actions"].append(
                    f"更新{prefix}置信度: {entity} --[{entry['relation']}]--> {endpoint} "
                    f"→ {entry['confidence']}"
                )
                if not dry_run and entry.get("evidence_id"):
                    u, v = (entity, endpoint) if direction == "out" else (endpoint, entity)
                    update_evidence(self.graph, u, v, entry["evidence_id"],
                                    confidence=entry["confidence"])
        return applied

    def _affected_entities(self, diffs):
        affected = set()
        for changes in diffs:
            affected.add(changes["entity"])
            for direction in ("out", "in"):
                section = "outgoing" if direction == "out" else "incoming"
                for suffix in ("added", "removed", "updated"):
                    for entry in changes[f"{suffix}_{section}"]:
                        endpoint = entry.get("target") if direction == "out" else entry.get("source")
                        if endpoint:
                            affected.add(endpoint)
        return sorted(affected)

    def _existing_summary(self, entity_name):
        path = self._page_path(entity_name)
        if not os.path.isfile(path):
            return None
        try:
            return self.parse_entity_page(path).get("summary")
        except Exception:
            return None

    def sync_all(self, dry_run=False):
        diffs = self.diff_all_pages()
        if not diffs:
            print("  No wiki changes detected. Graph is up to date.")
            return []
        affected = self._affected_entities(diffs)
        summaries = {name: self._existing_summary(name) for name in affected}

        results = []
        for changes in diffs:
            results.append(self.apply_changes(changes, dry_run))

        if not dry_run:
            from src.wiki_builder import WikiBuilder
            builder = WikiBuilder(
                self.graph, self.wiki_dir, config_path="/nonexistent",
                chunks_dir=self.chunks_dir,
            )
            for name in affected:
                if self.graph.has_node(name):
                    builder.write_entity_page(name, summary=summaries.get(name))
            builder.refresh_index()
            builder.record_checkpoint(affected)
            for result in results:
                result["pages_rewritten"] = affected

        mode = "[Dry Run] " if dry_run else ""
        print(f"  {mode}Sync complete: {len(results)} entity page(s) modified")
        for result in results:
            print(f"    {result['entity']}:")
            for action in result["actions"]:
                print(f"      - {action}")
        return results
