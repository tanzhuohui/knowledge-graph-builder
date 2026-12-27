import os
import re
import json
import yaml
import requests
import time
import concurrent.futures
from collections import defaultdict

from src.identity import canonical_hash
from src.relation_model import evidence_fingerprint, relations_for_entity


class WikiBuilder:
    def __init__(self, graph, output_dir, config_path=None, chunks_dir=None, max_workers=5):
        self.graph = graph
        self.output_dir = output_dir
        self.entities_dir = os.path.join(output_dir, "entities")
        self.llm_config = self._load_llm_config(config_path)
        self.chunk_to_source = self._load_chunk_mapping(chunks_dir)
        self.max_workers = max_workers

    def _load_llm_config(self, path):
        if path is None:
            path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "llm_config.yaml",
            )
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f)
        return None

    def _load_chunk_mapping(self, chunks_dir):
        """建立chunk_id到source文档的映射"""
        chunk_to_source = {}
        if chunks_dir is None:
            # 默认使用项目data/chunks目录
            chunks_dir = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "data", "chunks"
            )
        if not os.path.exists(chunks_dir):
            return chunk_to_source
        
        for fname in os.listdir(chunks_dir):
            if fname.endswith('_chunks.json'):
                fpath = os.path.join(chunks_dir, fname)
                try:
                    with open(fpath, 'r', encoding='utf-8') as f:
                        for chunk in json.load(f):
                            chunk_to_source[chunk['id']] = chunk['source']
                except Exception:
                    continue
        return chunk_to_source

    def _safe_filename(self, name):
        safe = re.sub(r'[^\w\u4e00-\u9fff\s-]', '', name)
        safe = re.sub(r'\s+', '_', safe.strip())
        return safe if safe else "unknown_entity"

    def _get_entity_relations(self, entity_name):
        return relations_for_entity(self.graph, entity_name)

    def _get_entity_type(self, entity_name):
        attrs = self.graph.nodes[entity_name]
        types = attrs.get("types", "ENTITY")
        if isinstance(types, set):
            types = ", ".join(sorted(types))
        return types

    def _is_junk_entity(self, name):
        """Check if an entity name is likely garbage (e.g. error messages)."""
        if len(name) < 2:
            return True
        junk_keywords = ["404", "Not Found", "Error", "Failed", "Exception", "undefined", "Traceback"]
        if any(kw in name for kw in junk_keywords):
            return True
        return False

    def _llm_summary(self, entity_name, entity_type, outgoing, incoming):
        if not self.llm_config:
            return f"{entity_name} is a {entity_type} entity with {len(outgoing)} outgoing and {len(incoming)} incoming relations."

        relations_text = []
        for rel in outgoing[:5]:
            relations_text.append(f"- {entity_name} --[{rel['relation']}]--> {rel['target']}")
        for rel in incoming[:5]:
            relations_text.append(f"- {rel['source']} --[{rel['relation']}]--> {entity_name}")

        prompt = f"""请根据以下关系信息，为实体 "{entity_name}" (类型: {entity_type}) 生成一段简洁的摘要 (50-100字)。

关系列表:
{chr(10).join(relations_text)}

要求:
- 只输出摘要文本，不要其他内容
- 使用客观陈述语气
- 如果信息不足以形成完整描述，简要说明该实体在知识图谱中的位置
"""
        try:
            provider = self.llm_config["llm"].get("provider", "ollama")
            if provider == "lmstudio":
                return self._call_lmstudio(prompt)
            return self._call_ollama(prompt)
        except Exception:
            return f"{entity_name} is a {entity_type} entity connected to {len(outgoing) + len(incoming)} other entities."

    def _call_lmstudio(self, prompt):
        base_url = self.llm_config["llm"]["base_url"].rstrip("/")
        api_key = self.llm_config["llm"].get("api_key", "")
        model = self.llm_config["llm"]["model"]
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers=headers,
            json={
            	"model": model, 
            	"messages": [{"role": "user", "content": prompt}], 
            	"temperature": 0.3,
            	"chat_template_kwargs":{"enable_thinking":False},
            },
            timeout=60,
        )
        return resp.json()["choices"][0]["message"]["content"].strip()

    def _call_ollama(self, prompt):
        model = self.llm_config["llm"]["model"]
        base_url = self.llm_config["llm"]["base_url"]
        resp = requests.post(
            f"{base_url}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False},
            timeout=60,
        )
        return resp.json().get("response", "").strip()

    def _get_entity_sources(self, entity_name):
        """获取实体的所有来源文档"""
        sources = set()
        outgoing, incoming = self._get_entity_relations(entity_name)
        for relation in outgoing + incoming:
            source = self._source_from_chunk(relation.get("source_chunk", ""))
            if source:
                sources.add(source)
        return sorted(sources)

    def _source_from_chunk(self, source_chunk):
        if not source_chunk:
            return ""
        if source_chunk in self.chunk_to_source:
            return self.chunk_to_source[source_chunk]
        for marker in ("_chunk_", "_row_", "_page_", "_slide_"):
            parts = source_chunk.rsplit(marker, 1)
            if len(parts) == 2:
                return parts[0]
        return ""

    def _generate_entity_page(self, entity_name, summary=None):
        entity_type = self._get_entity_type(entity_name)
        outgoing, incoming = self._get_entity_relations(entity_name)
        sources = self._get_entity_sources(entity_name)
        if summary is None:
            summary = self._llm_summary(entity_name, entity_type, outgoing, incoming)

        # 构建Frontmatter
        frontmatter_lines = ["---"]
        frontmatter_lines.append(f"title: {entity_name}")
        if sources:
            main_source = sources[0]
            frontmatter_lines.append(f"source: {main_source}")
            if len(sources) > 1:
                frontmatter_lines.append("sources:")
                for s in sources[1:]:
                    frontmatter_lines.append(f"  - {s}")
        frontmatter_lines.append("---\n")

        lines = frontmatter_lines + [
            f"# {entity_name}",
            f"",
            f"**类型**: {entity_type}",
            f"",
            f"> {summary}",
            f"",
            f"## 出向关系 (Outgoing)",
            f"",
        ]

        if outgoing:
            for rel in sorted(outgoing, key=lambda x: -x.get("confidence", 0)):
                target_link = f"[[{rel['target']}]]"
                evidence_id = rel.get("evidence_id", "")
                marker = f" <!-- eid:{evidence_id} -->" if evidence_id else ""
                lines.append(
                    f"- **{rel['relation']}** → {target_link} "
                    f"(置信度: {rel['confidence']:.2f}){marker}"
                )
                details = []
                if rel.get("source_chunk"):
                    details.append(f"chunk: {rel['source_chunk']}")
                if rel.get("source_text"):
                    snippet = rel["source_text"][:80]
                    details.append(f"原文: \"{snippet}...\"")
                if details:
                    lines.append(f"  - *{' · '.join(details)}*")
        else:
            lines.append("- 无出向关系")

        lines.extend([
            f"",
            f"## 入向关系 (Incoming)",
            f"",
        ])

        if incoming:
            for rel in sorted(incoming, key=lambda x: -x.get("confidence", 0)):
                source_link = f"[[{rel['source']}]]"
                evidence_id = rel.get("evidence_id", "")
                marker = f" <!-- eid:{evidence_id} -->" if evidence_id else ""
                lines.append(
                    f"- **{rel['relation']}** ← {source_link} "
                    f"(置信度: {rel['confidence']:.2f}){marker}"
                )
                details = []
                if rel.get("source_chunk"):
                    details.append(f"chunk: {rel['source_chunk']}")
                if rel.get("source_text"):
                    snippet = rel["source_text"][:80]
                    details.append(f"原文: \"{snippet}...\"")
                if details:
                    lines.append(f"  - *{' · '.join(details)}*")
        else:
            lines.append("- 无入向关系")

        lines.extend([
            f"",
            f"## 统计",
            f"",
            f"- 出向连接数: {len({r.get('target') for r in outgoing})}",
            f"- 入向连接数: {len({r.get('source') for r in incoming})}",
            f"- 证据总数: {len(outgoing) + len(incoming)}",
            f"",
        ])

        return "\n".join(lines), entity_type

    def _entity_fingerprint(self, entity_name):
        outgoing, incoming = self._get_entity_relations(entity_name)
        evidence = evidence_fingerprint(
            outgoing, incoming, self._get_entity_type(entity_name)
        )
        return canonical_hash({
            "evidence": evidence,
            "sources": self._get_entity_sources(entity_name),
        })

    def write_entity_page(self, entity_name, summary=None):
        """按当前图谱重写单个实体页面（供 Wiki 同步后刷新两端页面）。"""
        os.makedirs(self.entities_dir, exist_ok=True)
        content, entity_type = self._generate_entity_page(entity_name, summary=summary)
        filename = self._safe_filename(entity_name)
        filepath = os.path.join(self.entities_dir, f"{filename}.md")
        tmp_path = filepath + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, filepath)
        return filepath, entity_type

    def refresh_index(self):
        """只重算索引，不重新调用 LLM。"""
        pages = []
        for name in sorted(self.graph.nodes()):
            if self._is_junk_entity(name):
                continue
            filename = self._safe_filename(name)
            pages.append({
                "name": name,
                "filename": filename,
                "type": self._get_entity_type(name),
                "filepath": os.path.join(self.entities_dir, f"{filename}.md"),
            })
        path = os.path.join(self.output_dir, "index.md")
        tmp_path = path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(self._generate_index(pages))
        os.replace(tmp_path, path)
        return path

    def record_checkpoint(self, entity_names):
        """页面已按当前图谱重写后同步断点指纹，避免下次编译再次调用 LLM。"""
        checkpoint_path = os.path.join(self.output_dir, ".wiki_checkpoint.json")
        pages = {}
        if os.path.exists(checkpoint_path):
            try:
                with open(checkpoint_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and raw.get("version") == 2:
                    pages = dict(raw.get("pages") or {})
            except Exception:
                pages = {}
        for name in entity_names:
            pages[name] = self._entity_fingerprint(name)
        os.makedirs(self.output_dir, exist_ok=True)
        tmp_path = checkpoint_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "pages": pages}, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, checkpoint_path)

    def _generate_index(self, entity_pages):
        """生成按来源分组的知识库索引"""
        # 建立来源到实体的映射
        source_to_entities = defaultdict(list)
        
        for page_info in entity_pages:
            entity_name = page_info["name"]
            sources = self._get_entity_sources_by_name(entity_name)
            main_source = sources[0] if sources else "未知来源"
            source_to_entities[main_source].append(page_info)

        lines = [
            "# Knowledge Base Index",
            f"",
            f"**Generated by**: LLM Knowledge Graph Builder",
            f"**Total entities**: {len(entity_pages)}",
            f"",
            f"## 使用说明",
            f"- 本索引按**来源文档**分组，方便追溯原始出处",
            f"- 点击实体链接可查看详情、关系网络和原文引用",
            f"- 实体页面顶部Frontmatter标注了来源文档",
            f"- 在Obsidian中可使用`source:`属性进行筛选和排序",
            f"",
        ]

        # 按来源分组输出
        for source in sorted(source_to_entities.keys()):
            pages = source_to_entities[source]
            lines.append(f"## 来源: {source}")
            lines.append("")
            for page_info in sorted(pages, key=lambda x: x["name"]):
                filename = page_info["filename"]
                lines.append(f"- [[{filename}|{page_info['name']}]]")
            lines.append("")

        lines.extend([
            f"## Usage",
            f"",
            f"- Open individual entity pages via the links above",
            f"- Relations are marked with [[WikiLinks]] for navigation",
            f"- Compatible with Obsidian, Logseq, and other Markdown wikis",
            f"",
        ])

        return "\n".join(lines)

    def _get_entity_sources_by_name(self, entity_name):
        """通过实体名获取来源文档列表"""
        return self._get_entity_sources(entity_name)

    def _prune_stale_pages(self, keep_safe_names):
        """删除 entities/ 中不属于当前图谱的陈旧页面，避免历史构建残留导致页数膨胀。"""
        try:
            for fn in os.listdir(self.entities_dir):
                if not fn.endswith(".md"):
                    continue
                if fn[:-3] not in keep_safe_names:
                    try:
                        os.remove(os.path.join(self.entities_dir, fn))
                    except OSError:
                        pass
        except FileNotFoundError:
            pass

    def compile(self, resume=True, force=False):
        os.makedirs(self.entities_dir, exist_ok=True)
        nodes = list(self.graph.nodes())
        valid_nodes = [n for n in nodes if not self._is_junk_entity(n)]
        skipped = len(nodes) - len(valid_nodes)
        keep_safe = set(self._safe_filename(n) for n in valid_nodes)
        print(f"  Compiling {len(valid_nodes)} valid entities (skipped {skipped} junk)...")
        print(f"  Using {self.max_workers} concurrent workers...")

        # 断点续跑按“实体投影指纹”判断；指纹变化或文件缺失时重生成。
        checkpoint_path = os.path.join(self.output_dir, ".wiki_checkpoint.json")
        done = {}
        if resume and not force and os.path.exists(checkpoint_path):
            try:
                with open(checkpoint_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict) and raw.get("version") == 2 and isinstance(raw.get("pages"), dict):
                    done = dict(raw["pages"])
                if done:
                    print(f"  [续跑] 已加载 {len(done)} 个页面指纹，将跳过未变化页面")
            except Exception:
                done = {}
        if force and os.path.exists(checkpoint_path):
            try:
                os.remove(checkpoint_path)
            except Exception:
                pass

        entity_pages = []
        _completed = 0
        fingerprints = {name: self._entity_fingerprint(name) for name in valid_nodes}
        pending = []
        for name in valid_nodes:
            filename = self._safe_filename(name)
            filepath = os.path.join(self.entities_dir, f"{filename}.md")
            if (resume and not force and done.get(name) == fingerprints[name]
                    and os.path.isfile(filepath)):
                entity_pages.append({
                    "name": name, "filename": filename,
                    "type": self._get_entity_type(name), "filepath": filepath,
                })
            else:
                pending.append(name)
        if done and len(pending) < len(valid_nodes):
            print(f"  [续跑] 跳过 {len(valid_nodes) - len(pending)} 个未变化页面，待生成 {len(pending)} 个")

        def _save_cp():
            try:
                with open(checkpoint_path, "w", encoding="utf-8") as f:
                    json.dump({"version": 2, "pages": done}, f, ensure_ascii=False, indent=2)
            except Exception:
                pass

        if pending:
            with concurrent.futures.ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                future_map = {
                    executor.submit(self._generate_entity_page, name): name
                    for name in pending
                }
                for i, future in enumerate(concurrent.futures.as_completed(future_map), start=1):
                    entity_name = future_map[future]
                    filename = self._safe_filename(entity_name)
                    filepath = os.path.join(self.entities_dir, f"{filename}.md")
                    try:
                        page_content, entity_type = future.result()
                        tmp_path = filepath + ".tmp"
                        with open(tmp_path, "w", encoding="utf-8") as f:
                            f.write(page_content)
                        os.replace(tmp_path, filepath)
                        entity_pages.append({
                            "name": entity_name,
                            "filename": filename,
                            "type": entity_type,
                            "filepath": filepath,
                        })
                        done[entity_name] = fingerprints[entity_name]
                        _completed += 1
                        if _completed % 100 == 0:
                            _save_cp()
                        if i % 10 == 0 or i == len(pending):
                            print(f"    Completed {i}/{len(pending)} (new {_completed})")
                    except Exception as e:
                        print(f"    ERROR on {entity_name}: {e}")
        _save_cp()
        if done:
            print(f"  Wiki checkpoint saved: {len(done)} pages fingerprinted")

        print(f"  Generating index.md...")
        index_content = self._generate_index(entity_pages)
        index_path = os.path.join(self.output_dir, "index.md")
        with open(index_path, "w", encoding="utf-8") as f:
            f.write(index_content)

        stats_path = os.path.join(self.output_dir, "wiki_stats.json")
        stats = {
            "total_entities": len(entity_pages),
            "types": list(set(p["type"] for p in entity_pages)),
            "files": [p["filepath"] for p in entity_pages],
        }
        with open(stats_path, "w", encoding="utf-8") as f:
            json.dump(stats, f, indent=2, ensure_ascii=False)

        # 清理历史构建残留的陈旧页面，保持 entities/ 与图谱一致
        self._prune_stale_pages(keep_safe)

        print(f"  Wiki compiled to: {self.output_dir}")
        print(f"  Total pages: {len(entity_pages)}")
        return self.output_dir
