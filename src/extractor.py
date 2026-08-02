import json
import os
import yaml
import requests
import re
import time
import tempfile
from datetime import datetime


class CheckpointManager:
    """抽取过程断点续跑：每完成一个 chunk 立即保存，中断后下次可跳过已完成部分。"""

    def __init__(self, checkpoint_path):
        self.checkpoint_path = checkpoint_path
        self.data = self._load()

    def _load(self):
        if os.path.exists(self.checkpoint_path):
            with open(self.checkpoint_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"created_at": None, "total_chunks": 0, "processed": {}}

    def _atomic_save(self):
        dir_name = os.path.dirname(self.checkpoint_path) or "."
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            os.replace(tmp_path, self.checkpoint_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def init_run(self, total_chunks):
        if not self.data.get("created_at"):
            self.data["created_at"] = datetime.now().isoformat()
        self.data["total_chunks"] = total_chunks
        self._atomic_save()

    def is_done(self, chunk_id):
        return chunk_id in self.data.get("processed", {})

    def get_triple_count(self):
        total = 0
        for triples in self.data.get("processed", {}).values():
            total += len(triples)
        return total

    def get_done_count(self):
        return len(self.data.get("processed", {}))

    def add_result(self, chunk_id, triples):
        self.data.setdefault("processed", {})[chunk_id] = triples
        self._atomic_save()

    def get_all_triples(self):
        result = []
        for triples in self.data.get("processed", {}).values():
            result.extend(triples)
        return result

    def clear(self):
        if os.path.exists(self.checkpoint_path):
            os.unlink(self.checkpoint_path)
        self.data = {"created_at": None, "total_chunks": 0, "processed": {}}

    def exists(self):
        return os.path.exists(self.checkpoint_path) and bool(self.data.get("processed"))


class EntityExtractor:
    def __init__(self, config_path=None, schema_path=None):
        self.llm_config = self._load_llm_config(config_path)
        self.schema = self._load_schema(schema_path)

    def _load_llm_config(self, path):
        if path is None:
            path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "llm_config.yaml",
            )
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)

    def _load_schema(self, path):
        if path is None:
            path = os.path.join(
                os.path.dirname(os.path.dirname(__file__)),
                "config", "schema.json",
            )
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _build_prompt(self, text, related_contexts=None):
        entity_types = [e["type"] for e in self.schema.get("entities", [])]
        relation_types = [r["type"] for r in self.schema.get("relations", [])]

        prompt_body = f"""你是一个知识图谱构建专家。请从以下文本中提取所有实体和关系。

【文本内容】
{text}

"""

        if related_contexts:
            related_section = "\n【相关上下文】（以下内容与本文本语义相近，可作为抽取参考）\n"
            for i, ctx in enumerate(related_contexts[:3]):
                related_section += f"\n--- 相关片段 {i+1} (相似度: {ctx['score']:.2f}) ---\n{ctx['chunk']['text'][:500]}\n"
            prompt_body += related_section

        prompt_body += f"""
【提取要求】
1. 实体类型: {", ".join(entity_types)}
2. 关系类型: {", ".join(relation_types)}
3. 输出格式 (严格 JSON 数组):
[
  {{
    "subject": "实体 A",
    "subject_type": "PERSON",
    "relation": "WORKS_FOR",
    "object": "实体 B",
    "object_type": "ORGANIZATION",
    "confidence": 0.95,
    "source_text": "原文引用"
  }}
]

【注意事项】
- 只输出 JSON，不要其他解释
- 关系必须有明确的方向性
- 不确定的关系标注 confidence < 0.7
- 优先从【文本内容】中抽取，【相关上下文】仅作为补充参考
"""
        return prompt_body

    def _build_vision_prompt(self, text, related_contexts=None):
        entity_types = [e["type"] for e in self.schema.get("entities", [])]
        relation_types = [r["type"] for r in self.schema.get("relations", [])]

        prompt_body = f"""你是一个知识图谱构建专家。请分析这张图片/图表/截图，提取其中包含的实体和关系。
图片说明: {text}
"""

        if related_contexts:
            related_section = "\n【相关上下文】（以下内容与本文本语义相近，可作为抽取参考）\n"
            for i, ctx in enumerate(related_contexts[:3]):
                related_section += f"\n--- 相关片段 {i+1} (相似度: {ctx['score']:.2f}) ---\n{ctx['chunk']['text'][:500]}\n"
            prompt_body += related_section

        prompt_body += f"""
【提取要求】
1. 实体类型: {", ".join(entity_types)}
2. 关系类型: {", ".join(relation_types)}
3. 输出格式 (严格 JSON 数组):
[
  {{
    "subject": "实体 A",
    "subject_type": "PERSON",
    "relation": "WORKS_FOR",
    "object": "实体 B",
    "object_type": "ORGANIZATION",
    "confidence": 0.95,
    "source_text": "图片中可见的内容描述"
  }}
]

【注意事项】
- 只输出 JSON，不要其他解释
- 关系必须有明确的方向性
- 不确定的关系标注 confidence < 0.7
- 优先从图片可见内容中抽取
- 如果图片中没有可抽取的内容，返回 []
"""
        return prompt_body

    def _call_llm(self, prompt, max_retries=3):
        provider = self.llm_config["llm"].get("provider", "ollama").lower()
        if provider == "ollama":
            return self._call_ollama(prompt, max_retries)
        if provider == "lmstudio":
            return self._call_lmstudio(prompt, max_retries)
        # openai / dashscope / 任意 OpenAI 兼容端点 统一走 /chat/completions
        return self._call_openai(prompt, max_retries)

    def _call_openai(self, prompt, max_retries=3):
        base_url = self.llm_config["llm"]["base_url"].rstrip("/")
        api_key = self.llm_config["llm"].get("api_key", "")
        model = self.llm_config["llm"]["model"]
        timeout = self.llm_config["llm"].get("timeout", 120)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.llm_config["llm"].get("temperature", 0),
        }

        for attempt in range(max_retries):
            try:
                resp = requests.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
            except Exception as e:
                print(f"  LLM call attempt {attempt+1}/{max_retries} failed: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                else:
                    raise

    def _call_lmstudio(self, prompt, max_retries=3):
        base_url = self.llm_config["llm"]["base_url"].rstrip("/")
        api_key = self.llm_config["llm"].get("api_key", "")
        model = self.llm_config["llm"]["model"]
        timeout = self.llm_config["llm"].get("timeout", 120)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": self.llm_config["llm"].get("temperature", 0),
        }
        # chat_template_kwargs 仅对支持"思考"(thinking)的模型有意义
        # （如 Qwen3 / Gemma 等推理模型），关闭思考可稳定输出结构化 JSON。
        # 其他模型（含部分 OpenAI 兼容端点）传此字段可能报错，故按模型名判断后再加入。
        if self._is_thinking_model(model):
            payload["chat_template_kwargs"] = {"enable_thinking": False}

        for attempt in range(max_retries):
            try:
                resp = requests.post(
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=timeout,
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
            except Exception as e:
                print(f"  LLM call attempt {attempt+1}/{max_retries} failed: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                else:
                    raise

    @staticmethod
    def _is_thinking_model(model):
        """判断模型是否属于需要关闭 thinking 的推理模型家族。

        这些模型在 LMStudio 等后端下若开启 thinking 会输出大量推理链，
        干扰结构化 JSON 抽取；关闭后可稳定输出。其它模型（Llama、Mistral、
        部分 OpenAI 兼容端点）不支持该字段，传了反而报错，故默认不加。
        """
        m = (model or "").lower()
        return any(k in m for k in (
            "qwen3", "qwen-3", "qwq",
            "gemma",
            "deepseek-r1", "r1",
            "glm-z1", "glm4.5",
            "hunyuan", "thinking", "reasoning",
        ))

    def _call_ollama(self, prompt, max_retries=3):
        model = self.llm_config["llm"]["model"]
        base_url = self.llm_config["llm"]["base_url"]
        timeout = self.llm_config["llm"].get("timeout", 120)

        payload = {
            "model": model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": self.llm_config["llm"].get("temperature", 0),
            },
        }

        for attempt in range(max_retries):
            try:
                resp = requests.post(
                    f"{base_url}/api/generate",
                    json=payload,
                    timeout=timeout,
                )
                resp.raise_for_status()
                return resp.json().get("response", "")
            except Exception as e:
                print(f"  LLM call attempt {attempt+1}/{max_retries} failed: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                else:
                    raise

    def _call_vision_llm(self, prompt, image_path, max_retries=3):
        provider = self.llm_config["llm"].get("provider", "ollama")
        if provider == "ollama":
            return self._call_ollama_vision(prompt, image_path, max_retries)
        return self._call_openai_vision(prompt, image_path, max_retries)

    def _call_openai_vision(self, prompt, image_path, max_retries=3):
        import base64
        llm_cfg = self.llm_config["llm"]
        # 视觉模型可走独立的多模态后端（如 qwen-vl-max 走 DashScope），
        # 与文本模型分离配置；优先使用 vision_* 专属端点，否则回退主端点。
        base_url = (llm_cfg.get("vision_base_url") or llm_cfg.get("base_url", "")).rstrip("/")
        api_key = llm_cfg.get("vision_api_key", "") or llm_cfg.get("api_key", "")
        model = llm_cfg.get("vision_model", llm_cfg["model"])
        timeout = llm_cfg.get("timeout", 120)

        with open(image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")

        ext = os.path.splitext(image_path)[1].lower()
        mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                    ".webp": "image/webp", ".bmp": "image/bmp", ".gif": "image/gif"}
        mime = mime_map.get(ext, "image/png")

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
                ],
            }],
            "temperature": self.llm_config["llm"].get("temperature", 0),
        }

        for attempt in range(max_retries):
            try:
                resp = requests.post(
                    f"{base_url}/chat/completions",
                    headers=headers, json=payload, timeout=timeout,
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
            except Exception as e:
                print(f"  Vision API call attempt {attempt+1}/{max_retries} failed: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                else:
                    raise

    def _call_ollama_vision(self, prompt, image_path, max_retries=3):
        import base64
        llm_cfg = self.llm_config["llm"]
        # 同样支持视觉专属端点（参见 _call_openai_vision）。
        model = llm_cfg.get("vision_model", llm_cfg["model"])
        base_url = (llm_cfg.get("vision_base_url") or llm_cfg.get("base_url", "")).rstrip("/")
        timeout = llm_cfg.get("timeout", 120)

        with open(image_path, "rb") as f:
            image_b64 = base64.b64encode(f.read()).decode("utf-8")

        payload = {
            "model": model,
            "prompt": prompt,
            "images": [image_b64],
            "stream": False,
            "options": {"temperature": self.llm_config["llm"].get("temperature", 0)},
        }

        for attempt in range(max_retries):
            try:
                resp = requests.post(
                    f"{base_url}/api/generate",
                    json=payload, timeout=timeout,
                )
                resp.raise_for_status()
                return resp.json().get("response", "")
            except Exception as e:
                print(f"  Ollama vision call attempt {attempt+1}/{max_retries} failed: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)
                else:
                    raise

    def _parse_json(self, raw_text):
        start = raw_text.find('[')
        if start == -1:
            raise ValueError(f"No JSON array found in response: {raw_text[:200]}")
        depth = 0
        in_string = False
        escape_next = False
        for i in range(start, len(raw_text)):
            ch = raw_text[i]
            if escape_next:
                escape_next = False
                continue
            if ch == '\\' and in_string:
                escape_next = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == '[':
                depth += 1
            elif ch == ']':
                depth -= 1
                if depth == 0:
                    return json.loads(raw_text[start:i + 1])
        raise ValueError(f"Unbalanced brackets in response: {raw_text[:200]}")

    def extract(self, text, chunk_id="unknown", related_contexts=None, image_path=None, low_conf_out=None):
        """抽取三元组。

        - 置信度 >= threshold 的三元组进入主结果；
        - 置信度 < threshold 的三元组不再被静默丢弃，若传入 low_conf_out（列表），
          会被归集进去，供人工复核（见 run_extraction 导出 low_confidence.json）。
        """
        if image_path:
            prompt = self._build_vision_prompt(text, related_contexts)
            raw = self._call_vision_llm(prompt, image_path)
        else:
            prompt = self._build_prompt(text, related_contexts)
            raw = self._call_llm(prompt)
        triples = self._parse_json(raw)

        for t in triples:
            t["source_chunk"] = chunk_id

        confidence_threshold = self.llm_config.get("extraction", {}).get(
            "confidence_threshold", 0.7
        )
        filtered = []
        for t in triples:
            conf = t.get("confidence", 0)
            if conf >= confidence_threshold:
                filtered.append(t)
            elif low_conf_out is not None:
                low_conf_out.append(t)
        return filtered

    def extract_batch(self, chunks, vector_store=None, rag_k=3, checkpoint_path=None, low_confidence_path=None):
        checkpoint = CheckpointManager(checkpoint_path) if checkpoint_path else None
        if checkpoint and checkpoint.exists():
            done_count = checkpoint.get_done_count()
            print(f"  Found checkpoint: {done_count}/{len(chunks)} chunks done, resuming...")
        if checkpoint:
            checkpoint.init_run(len(chunks))

        all_triples = []
        low_conf = []

        for i, chunk in enumerate(chunks):
            if checkpoint and checkpoint.is_done(chunk["id"]):
                print(f"  Skipping chunk {i+1}/{len(chunks)}: {chunk['id']} (already done)")
                continue

            print(f"  Extracting chunk {i+1}/{len(chunks)}: {chunk['id']}")
            related_contexts = None
            if vector_store is not None:
                related_contexts = vector_store.query(chunk["text"], k=rag_k)
                related_contexts = [rc for rc in related_contexts if rc["chunk"]["id"] != chunk["id"]]
                if related_contexts:
                    print(f"    → RAG context: {len(related_contexts)} similar chunk(s)")
            try:
                triples = self.extract(chunk["text"], chunk["id"], related_contexts,
                                       image_path=chunk.get("image_path"),
                                       low_conf_out=low_conf)
                all_triples.extend(triples)
                if checkpoint:
                    checkpoint.add_result(chunk["id"], triples)
            except Exception as e:
                print(f"  ERROR on chunk {chunk['id']}: {e}")

        if checkpoint:
            all_triples = checkpoint.get_all_triples()
            # 仅当所有 chunk 都成功完成才清空断点；
            # 若有 chunk 报错，保留断点以便下次从中断处续跑。
            if checkpoint.get_done_count() == len(chunks):
                checkpoint.clear()

        if low_confidence_path and low_conf:
            os.makedirs(os.path.dirname(low_confidence_path) or ".", exist_ok=True)
            with open(low_confidence_path, "w", encoding="utf-8") as f:
                json.dump(low_conf, f, ensure_ascii=False, indent=2)
            print(f"  Exported {len(low_conf)} low-confidence triple(s) → {low_confidence_path}")

        return all_triples
