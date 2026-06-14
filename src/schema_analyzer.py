import json
import os
import yaml
import requests
import time
import re


class SchemaAnalyzer:
    def __init__(self, schema_path=None, llm_config_path=None):
        self.schema_path = schema_path or os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "config", "schema.json",
        )
        self.llm_config = self._load_llm_config(llm_config_path)
        self.current_schema = self._load_schema()

    def _load_llm_config(self, path):
        if path is None:
            path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "llm_config.yaml",
            )
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _load_schema(self):
        with open(self.schema_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _read_file_samples(self, file_paths, max_chars=3000):
        samples = []
        for fp in file_paths:
            ext = os.path.splitext(fp)[1].lower()
            try:
                if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
                    text = f"[Image file: {os.path.basename(fp)}]"
                elif ext == ".docx":
                    from docx import Document
                    doc = Document(fp)
                    text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
                elif ext == ".xlsx":
                    from openpyxl import load_workbook
                    wb = load_workbook(fp, read_only=True, data_only=True)
                    rows = []
                    for ws in wb.worksheets:
                        for row in ws.iter_rows(values_only=True):
                            vals = [str(v) for v in row if v is not None]
                            if vals:
                                rows.append(", ".join(vals))
                    text = "\n".join(rows)
                elif ext == ".pptx":
                    from pptx import Presentation
                    prs = Presentation(fp)
                    texts = []
                    for slide in prs.slides:
                        for shape in slide.shapes:
                            if shape.has_text_frame:
                                for p in shape.text_frame.paragraphs:
                                    if p.text.strip():
                                        texts.append(p.text)
                    text = "\n".join(texts)
                else:
                    with open(fp, "r", encoding="utf-8") as f:
                        text = f.read()
            except Exception as e:
                text = f"[Error reading {fp}: {e}]"

            text = text[:max_chars]
            samples.append({"filename": os.path.basename(fp), "text": text})
        return samples

    def _batch_samples(self, samples, batch_max_chars=20000):
        batches = []
        current_batch = []
        current_size = 0
        for s in samples:
            size = len(s["text"]) + len(s["filename"]) + 10
            if current_size + size > batch_max_chars and current_batch:
                batches.append(current_batch)
                current_batch = []
                current_size = 0
            current_batch.append(s)
            current_size += size
        if current_batch:
            batches.append(current_batch)
        return batches

    def _build_prompt(self, batch_samples, batch_index, total_batches):
        entity_types = self.current_schema.get("entities", [])
        relation_types = self.current_schema.get("relations", [])

        current_entities = "\n".join(
            f"  - {e['type']}: {e['label']} — {e['description']}"
            for e in entity_types
        )
        current_relations = "\n".join(
            f"  - {r['type']}: {r['label']} (subject: {r.get('valid_subject', 'any')}, object: {r.get('valid_object', 'any')})"
            for r in relation_types
        )

        samples_text = "\n\n".join(f"--- {s['filename']} ---\n{s['text']}" for s in batch_samples)

        batch_info = f" (批次 {batch_index + 1}/{total_batches})" if total_batches > 1 else ""
        prompt = f"""你是一个知识图谱本体设计专家。请根据以下文档内容{batch_info}，分析当前 schema 是否需要改进。

## 当前 Schema

### 实体类型 ({len(entity_types)} 个)
{current_entities}

### 关系类型 ({len(relation_types)} 个)
{current_relations}

## 文档内容样本
{samples_text}

## 任务
分析以上文档内容，判断：
1. 是否存在当前 schema 未覆盖的重要实体类型？
2. 是否存在当前 schema 未覆盖的重要关系类型？
3. 现有实体/关系类型的描述是否需要调整？

## 输出格式 (严格 JSON)
{{
  "suggested_new_entities": [
    {{"type": "NEW_TYPE", "label": "新类型标签", "description": "描述"}}
  ],
  "suggested_new_relations": [
    {{"type": "NEW_RELATION", "label": "新关系标签", "valid_subject": ["TYPE_A"], "valid_object": ["TYPE_B"]}}
  ],
  "modifications": [
    {{"type": "entity_or_relation", "target": "EXISTING_TYPE", "field": "description", "new_value": "新的描述"}}
  ],
  "reasoning": "简要说明你的分析理由"
}}

## 注意事项
- 只输出 JSON，不要其他解释
- 如果无需更改，"suggested_new_entities" 和 "suggested_new_relations" 返回空数组
- 不要建议过于宽泛的类型（如 "THING"），每个类型应有明确的语义边界
- 新类型应与现有类型有清晰的区分度
"""
        return prompt

    def _call_llm(self, prompt):
        provider = self.llm_config["llm"].get("provider", "ollama")
        base_url = self.llm_config["llm"]["base_url"].rstrip("/")
        api_key = self.llm_config["llm"].get("api_key", "")
        model = self.llm_config["llm"]["model"]
        timeout = self.llm_config["llm"].get("timeout", 120)

        if provider == "ollama":
            resp = requests.post(
                f"{base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
                timeout=timeout,
            )
            return resp.json().get("response", "")
        else:
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            payload = {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
            }
            resp = requests.post(
                f"{base_url}/chat/completions",
                headers=headers, json=payload, timeout=timeout,
            )
            return resp.json()["choices"][0]["message"]["content"]

    def _parse_json(self, raw):
        m = re.search(r'\{.*\}', raw, re.DOTALL)
        if m:
            return json.loads(m.group())
        raise ValueError(f"No JSON object found: {raw[:200]}")

    def analyze(self, file_paths, sample_chars=3000):
        print(f"  Reading {len(file_paths)} file(s) for schema analysis...")
        samples = self._read_file_samples(file_paths, max_chars=sample_chars)
        batches = self._batch_samples(samples)
        print(f"  Split into {len(batches)} batch(es) (~{len(samples)} total files)")

        all_suggestions = {"suggested_new_entities": [], "suggested_new_relations": [], "modifications": []}
        seen_entities = set()
        seen_relations = set()

        for i, batch in enumerate(batches):
            print(f"  Analyzing batch {i+1}/{len(batches)} ({len(batch)} files)...")
            prompt = self._build_prompt(batch, i, len(batches))
            raw = self._call_llm(prompt)
            try:
                suggestions = self._parse_json(raw)
            except ValueError as e:
                print(f"    Warning: batch {i+1} parse failed: {e}")
                continue

            for ne in suggestions.get("suggested_new_entities", []):
                t = ne.get("type", "").upper()
                if t and t not in seen_entities:
                    seen_entities.add(t)
                    all_suggestions["suggested_new_entities"].append(ne)

            for nr in suggestions.get("suggested_new_relations", []):
                t = nr.get("type", "").upper()
                if t and t not in seen_relations:
                    seen_relations.add(t)
                    all_suggestions["suggested_new_relations"].append(nr)

            all_suggestions["modifications"].extend(suggestions.get("modifications", []))

        return all_suggestions

    def merge_suggestions(self, suggestions):
        new_schema = json.loads(json.dumps(self.current_schema))
        existing_entity_types = {e["type"] for e in new_schema["entities"]}
        existing_relation_types = {r["type"] for r in new_schema["relations"]}

        added_entities = []
        for ne in suggestions.get("suggested_new_entities", []):
            t = ne.get("type", "").upper()
            if t and t not in existing_entity_types:
                new_schema["entities"].append({
                    "type": t,
                    "label": ne.get("label", t),
                    "description": ne.get("description", ""),
                })
                added_entities.append(t)

        added_relations = []
        for nr in suggestions.get("suggested_new_relations", []):
            t = nr.get("type", "").upper()
            if t and t not in existing_relation_types:
                new_schema["relations"].append({
                    "type": t,
                    "label": nr.get("label", t),
                    "valid_subject": nr.get("valid_subject"),
                    "valid_object": nr.get("valid_object"),
                })
                added_relations.append(t)

        modifications = []
        for mod in suggestions.get("modifications", []):
            target_type = mod.get("target", "")
            field = mod.get("field", "")
            new_val = mod.get("new_value", "")
            if not target_type or not field or not new_val:
                continue
            for group_name in ("entities", "relations"):
                for item in new_schema[group_name]:
                    if item["type"] == target_type and field in item:
                        old_val = item[field]
                        item[field] = new_val
                        modifications.append(f"  [{group_name}] {target_type}.{field}: {old_val[:50]!r} → {new_val[:50]!r}")
                        break

        return new_schema, {
            "added_entity_types": added_entities,
            "added_relation_types": added_relations,
            "modifications": modifications,
        }

    def show_diff(self, changes):
        if not any(changes.values()):
            print("  无建议的 schema 变更")
            return False

        if changes["added_entity_types"]:
            print(f"  [+] 新增实体类型:")
            for t in changes["added_entity_types"]:
                print(f"      - {t}")
        if changes["added_relation_types"]:
            print(f"  [+] 新增关系类型:")
            for t in changes["added_relation_types"]:
                print(f"      - {t}")
        if changes["modifications"]:
            print(f"  [~] 修改:")
            for m in changes["modifications"]:
                print(f"      {m}")
        return True

    def update_schema(self, new_schema):
        with open(self.schema_path, "w", encoding="utf-8") as f:
            json.dump(new_schema, f, indent=2, ensure_ascii=False)
        print(f"  Schema updated: {self.schema_path}")
