import json
import os
import yaml
import requests
import re
import time
import tempfile
from datetime import datetime

from src.identity import extraction_config_fingerprint, make_triple_id
from src.schema_paths import resolve_schema_path


class CheckpointManager:
    """抽取断点：绑定运行指纹与 chunk 清单，仅在完全一致时复用。"""

    VERSION = 2

    def __init__(self, checkpoint_path):
        self.checkpoint_path = checkpoint_path
        self.data = self._load()

    @staticmethod
    def _empty_data():
        return {
            "version": CheckpointManager.VERSION,
            "created_at": None,
            "total_chunks": 0,
            "run_fingerprint": None,
            "manifest": {},
            "processed": {},
        }

    def _load(self):
        if os.path.exists(self.checkpoint_path):
            try:
                with open(self.checkpoint_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (json.JSONDecodeError, OSError):
                pass
        return self._empty_data()

    def _atomic_save(self):
        dir_name = os.path.dirname(self.checkpoint_path) or "."
        fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False)
            self._replace_with_retry(tmp_path)
        finally:
            # 无论成功/失败/放弃，清理临时文件（os.replace 成功后 tmp 已不存在，unlink 抛错被吞）
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _replace_with_retry(self, tmp_path, retries=5, backoff=1.0):
        """os.replace 抗 Windows 瞬时锁：目标被锁(WinError 5 / Errno 13)时先清只读位
        + 尝试删除被占目标，再做指数退避重试；仍失败则打印醒目告警后放弃——checkpoint
        是续跑优化，写失败只失去磁盘断点，不应让整轮抽取崩溃（与 run_extraction.py
        的 _atomic_write_json 同思路，仅不落备用名，因 checkpoint 路径固定）。"""
        for attempt in range(retries):
            try:
                os.replace(tmp_path, self.checkpoint_path)
                return
            except (PermissionError, OSError) as e:
                path = self.checkpoint_path
                if isinstance(e, PermissionError) and os.path.exists(path):
                    try:
                        os.chmod(path, 0o666)
                    except OSError:
                        pass
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                if attempt < retries - 1:
                    print(f"  [checkpoint-write-retry] {os.path.basename(path)} 被锁({type(e).__name__})，"
                          f"{backoff * (2 ** attempt):.1f}s 后重试 ({attempt + 1}/{retries})", flush=True)
                    time.sleep(backoff * (2 ** attempt))
                    continue
        print(f"  [WARN] checkpoint 写盘失败（{retries} 次重试后仍被锁），本轮抽取继续但失去磁盘断点续跑能力",
              flush=True)

    def _is_compatible(self, run_fingerprint, manifest):
        if self.data.get("version") != self.VERSION:
            return False
        if run_fingerprint is None and manifest is None:
            return bool(self.data.get("created_at"))
        return (
            self.data.get("run_fingerprint") == run_fingerprint
            and self.data.get("manifest") == manifest
            and self.data.get("total_chunks") == len(manifest)
        )

    def init_run(self, total_chunks=None, run_fingerprint=None, manifest=None):
        """初始化/校验断点。

        调用方传入 run_fingerprint 与 manifest 时，任一内容或配置变化都会
        丢弃旧进度并从头开始；不传时保留旧式调用行为（仅按总量初始化）。
        """
        if manifest is not None:
            total_chunks = len(manifest)
        compatible = self._is_compatible(run_fingerprint, manifest)
        if not compatible:
            self.data = self._empty_data()
            self.data["created_at"] = datetime.now().isoformat()
        elif not self.data.get("created_at"):
            self.data["created_at"] = datetime.now().isoformat()
        if run_fingerprint is not None:
            self.data["run_fingerprint"] = run_fingerprint
        if manifest is not None:
            self.data["manifest"] = manifest
        self.data["total_chunks"] = int(total_chunks or 0)
        self._atomic_save()
        return compatible

    def is_done(self, chunk_id):
        if self.data.get("version") != self.VERSION:
            return False
        manifest = self.data.get("manifest") or {}
        if manifest and chunk_id not in manifest:
            return False
        return chunk_id in self.data.get("processed", {})

    def get_triple_count(self):
        total = 0
        for triples in self.data.get("processed", {}).values():
            total += len(triples)
        return total

    def get_done_count(self):
        processed = self.data.get("processed", {})
        manifest = self.data.get("manifest") or {}
        if manifest:
            return sum(1 for chunk_id in processed if chunk_id in manifest)
        return len(processed)

    def add_result(self, chunk_id, triples):
        manifest = self.data.get("manifest") or {}
        if manifest and chunk_id not in manifest:
            raise KeyError(f"chunk 不在当前断点清单中: {chunk_id}")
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
        self.data = self._empty_data()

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
        with open(resolve_schema_path(path), "r", encoding="utf-8") as f:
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

        max_triples = int(self.llm_config.get("extraction", {}).get("max_triples_per_chunk", 60))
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
    "source_text": "行59: 阻塞调整原理"
  }}
]

【注意事项】
- 只输出 JSON，不要其他解释
- 关系必须有明确的方向性
- 不确定的关系标注 confidence < 0.7
- 优先从【文本内容】中抽取，【相关上下文】仅作为补充参考
- source_text 必须是能定位出处的极短片段（如示例 "行59: 阻塞调整原理"），不超过 20 字，严禁照抄整行/整段原文；上下文已提供，无需重复
- 硬约束：每个 chunk 最多输出 {max_triples} 条三元组。若实体关系超过此数量，只保留最重要的 {max_triples} 条，宁可漏掉次要关系也不要超出；这是硬性上限，必须严格遵守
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

        max_triples = int(self.llm_config.get("extraction", {}).get("max_triples_per_chunk", 60))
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
    "source_text": "图表标题: 电力曲线"
  }}
]

【注意事项】
- 只输出 JSON，不要其他解释
- 关系必须有明确的方向性
- 不确定的关系标注 confidence < 0.7
- 优先从图片可见内容中抽取
- 如果图片中没有可抽取的内容，返回 []
- source_text 只写能定位出处的极短片段（如 "图中标题: XX"），不超过 20 字，禁止大段照抄图片内容
- 硬约束：每个 chunk 最多输出 {max_triples} 条三元组。若实体关系超过此数量，只保留最重要的 {max_triples} 条，宁可漏掉次要关系也不要超出；这是硬性上限，必须严格遵守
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
            "max_tokens": self.llm_config["llm"].get("max_tokens", 4096),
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
            "max_tokens": self.llm_config["llm"].get("max_tokens", 4096),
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
                "num_predict": self.llm_config["llm"].get("max_tokens", 4096),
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
            "max_tokens": self.llm_config["llm"].get("max_tokens", 4096),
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
            "options": {"temperature": self.llm_config["llm"].get("temperature", 0), "num_predict": self.llm_config["llm"].get("max_tokens", 4096)},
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
        # 从每个候选 '[' 位置依次尝试解析，避免 LLM 回复中的解释性方括号
        # （如"结果见 [1,2,3] 如下："）被误判为数组起点。真正的三元组数组
        # 会在后续候选起点被命中。存在多个可解析数组时，优先选三元组形状
        # （元素为含 subject/relation/object 的对象）、其次最长者，避免把
        # 解释文本里的短数组（如 [1,2,3]）当成抽取结果。
        candidates = []
        errs = []
        i = 0
        while True:
            start = raw_text.find('[', i)
            if start == -1:
                break
            try:
                candidates.append(
                    (start, EntityExtractor._parse_array_from(raw_text, start))
                )
                i = start + 1  # 继续探测，收集所有可解析候选
            except (ValueError, json.JSONDecodeError) as e:
                errs.append(e)
                i = start + 1  # 尝试下一个可能的数组起点
        if candidates:
            return EntityExtractor._pick_best_array(candidates)
        if errs:
            raise ValueError(f"Unbalanced brackets in response: {raw_text[:200]}"
                             f" (尝试 {len(errs)} 个数组起点均失败)")
        raise ValueError(f"No JSON array found in response: {raw_text[:200]}")

    @staticmethod
    def _parse_array_from(raw_text, start):
        """从指定起点 start 起扫描一个 JSON 数组并解析。
        - 正常闭合：返回解析结果；
        - 未闭合（max_tokens 截断）：回收完整顶层对象；
        - 回收对象无法整段解析时，逐顶层对象兜底。
        """
        arr_depth = 0
        obj_depth = 0
        in_string = False
        escape_next = False
        last_complete_object_end = -1  # 最后一个“已完整闭合的顶层对象”的 '}' 位置
        n = len(raw_text)
        for i in range(start, n):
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
                arr_depth += 1
            elif ch == ']':
                arr_depth -= 1
                if arr_depth == 0:
                    return json.loads(raw_text[start:i + 1])
            elif ch == '{':
                obj_depth += 1
            elif ch == '}':
                obj_depth -= 1
                if arr_depth == 1 and obj_depth == 0:
                    last_complete_object_end = i  # 顶层对象完整结束
        # 走到末尾仍未闭合 ']' => 响应被 max_tokens 截断
        if last_complete_object_end != -1:
            recovered = raw_text[start:last_complete_object_end + 1] + ']'
            n_obj = recovered.count('}')
            try:
                result = json.loads(recovered)
                print(f"  [WARN] 响应在 max_tokens 处被截断，已回收 {n_obj} 条完整三元组，丢弃未完成的尾部对象。")
                return result
            except json.JSONDecodeError:
                # 整段仍无法解析（如截断在嵌套数组/字符串内）：逐顶层对象兜底
                objects = EntityExtractor._extract_top_level_objects(
                    raw_text[start:last_complete_object_end + 1]
                )
                if objects:
                    print(f"  [WARN] 响应在 max_tokens 处被截断，逐对象兜底回收 {len(objects)} 条。")
                    return objects
        raise ValueError(f"Unbalanced brackets in response: {raw_text[:200]}")

    @staticmethod
    def _extract_top_level_objects(text):
        """从一段未闭合的数组体内，用 raw_decode 逐条提取可完整解析的顶层 JSON 对象。
        返回对象列表；一条解析失败即停止（其后对象已损坏不可信）。
        """
        decoder = json.JSONDecoder()
        results = []
        pos = 0
        n = len(text)
        while pos < n:
            # 跳过空白与分隔符
            while pos < n and text[pos] in ' \t\r\n,':
                pos += 1
            if pos >= n:
                break
            if text[pos] != '{':
                break
            try:
                obj, end = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                break
            results.append(obj)
            pos = end
        return results

    @staticmethod
    def _pick_best_array(candidates):
        """从多个可解析数组中挑选最优的——优先三元组形状（元素为 dict 且
        多数含 subject/relation/object 键）、其次取最长。避免把 LLM 回复
        解释文本里的短数组（如 [1,2,3]）当成真正的抽取结果。
        """
        def triple_shape(arr):
            if not isinstance(arr, list) or not arr:
                return -1
            objs = [e for e in arr if isinstance(e, dict)]
            if not objs:
                return -1
            score = sum(
                1 for e in objs
                if all(k in e for k in ("subject", "relation", "object"))
                and isinstance(e.get("subject"), (str,)) and isinstance(e.get("object"), (str,))
            )
            return score

        by_start = {}
        for start, result in candidates:
            by_start[start] = result

        # 三元组形状得分最高者优先；并列时取更长
        best_start = max(
            candidates,
            key=lambda c: (triple_shape(c[1]), len(c[1])),
        )[0]
        return by_start[best_start]

    def extract(self, text, chunk_id="unknown", related_contexts=None, image_path=None, low_conf_out=None, doc_id=None):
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

        for ordinal, t in enumerate(triples):
            t["source_chunk"] = chunk_id
            if doc_id:
                t["doc_id"] = doc_id
            t["triple_id"] = make_triple_id(doc_id or chunk_id, chunk_id, t, ordinal)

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
        from src.extraction_pipeline import run_extraction_chunks

        low_conf = []
        config_fp = extraction_config_fingerprint("extract_batch", {}, self.llm_config, self.schema)
        result = run_extraction_chunks(
            self,
            chunks,
            existing_triples=[],
            checkpoint_path=checkpoint_path,
            config_fingerprint=config_fp,
            vector_store=vector_store,
            rag_k=rag_k,
            low_conf=low_conf,
        )
        all_triples = result["triples"]
        checkpoint = result["checkpoint"]
        if (checkpoint is not None and not result["failed_chunk_ids"]
                and checkpoint.get_done_count() == len(chunks)):
            checkpoint.clear()

        if low_confidence_path and low_conf:
            os.makedirs(os.path.dirname(low_confidence_path) or ".", exist_ok=True)
            with open(low_confidence_path, "w", encoding="utf-8") as f:
                json.dump(low_conf, f, ensure_ascii=False, indent=2)
            print(f"  Exported {len(low_conf)} low-confidence triple(s) → {low_confidence_path}")

        return all_triples
