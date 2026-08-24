import re
import os
import json
import yaml
import requests


class ContextOverflowError(Exception):
    """LLM 服务端因请求超出其上下文窗口而拒绝（HTTP 400 exceed_context_size_error）。"""
    pass


try:
    from Levenshtein import ratio as lev_ratio
except ImportError:
    def lev_ratio(a, b):
        max_len = max(len(a), len(b))
        if max_len == 0:
            return 1.0
        dist = _basic_distance(a, b)
        return 1.0 - dist / max_len

    def _basic_distance(a, b):
        if len(a) < len(b):
            return _basic_distance(b, a)
        if len(b) == 0:
            return len(a)
        prev_row = range(len(b) + 1)
        for i, c1 in enumerate(a):
            curr_row = [i + 1]
            for j, c2 in enumerate(b):
                insertions = prev_row[j + 1] + 1
                deletions = curr_row[j] + 1
                substitutions = prev_row[j] + (c1 != c2)
                curr_row.append(min(insertions, deletions, substitutions))
            prev_row = curr_row
        return prev_row[-1]


class EntityResolver:
    def __init__(self, threshold=0.85, llm_config_path=None, low_sim_skip=0.6, max_candidates=5):
        self.threshold = threshold
        self.low_sim_skip = low_sim_skip
        self.max_candidates = max_candidates
        self.llm_config = self._load_llm_config(llm_config_path)
        llm_cfg = (self.llm_config or {}).get("llm", {})
        self.model = llm_cfg.get("model")
        self.llm_timeout = llm_cfg.get("timeout", 30)
        self.batch_chunk = int(llm_cfg.get("disambig_chunk_size") or 24)
        self.disambig_cache_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "data", "triples", "_disambig_cache.json",
        )
        self.entity_map = {}
        self._merged_aliases = []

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

    def _name_similarity(self, name_a, name_b):
        a = re.sub(r'[^\w\u4e00-\u9fff]', '', name_a.lower())
        b = re.sub(r'[^\w\u4e00-\u9fff]', '', name_b.lower())
        return lev_ratio(a, b)

    def resolve(self, triples, progress=False):
        # 进度：先统计去重后的实体名总数（用于百分比）
        names = set()
        for triple in triples:
            for key in ("subject", "object"):
                n = (triple.get(key) or "").strip()
                if n:
                    names.add(n)
        total_names = len(names)

        name_to_canonical = {}
        merged = []
        ambiguous = []  # (name, [最接近的若干已有实体])，交给后续批量 LLM 裁决
        processed = 0

        for triple in triples:
            for key in ("subject", "object"):
                name = (triple.get(key) or "").strip()
                if not name:
                    continue
                if name not in name_to_canonical:
                    canonical, is_ambiguous = self._find_or_register(name, name_to_canonical)
                    name_to_canonical[name] = canonical
                    if canonical != name:
                        merged.append((name, canonical))
                    if is_ambiguous:
                        cands = self._closest_candidates(
                            name, set(name_to_canonical.values()), self.max_candidates
                        )
                        ambiguous.append((name, cands))
                    processed += 1
                    if progress and processed % 500 == 0:
                        pct = (processed * 100 // total_names) if total_names else 0
                        print(f"    Resolving entities: {processed}/{total_names} ({pct}%)  unique={len(name_to_canonical)}  ambiguous={len(ambiguous)}", flush=True)

        if progress:
            print(f"    Resolving entities: DONE {processed}/{total_names}  unique_entities={len(name_to_canonical)}  ambiguous={len(ambiguous)}  merged_aliases={len(merged)}", flush=True)

        # 批量消歧：把 ambiguous 实体分片（每片 ~batch_chunk 个）批量询问 LLM，
        # 并用磁盘缓存记录已裁决结果，崩溃/重跑时直接复用，避免重复消耗算力。
        if ambiguous and self.llm_config:
            if progress:
                print(f"    Batch disambiguating {len(ambiguous)} ambiguous entities via LLM...", flush=True)

            cache = self._load_disambig_cache()
            decisions = self._batch_disambiguate(ambiguous, cache, progress=progress)
            self._save_disambig_cache(cache)
            for name, canonical in decisions.items():
                if canonical and canonical != name and canonical in name_to_canonical.values():
                    for k, v in list(name_to_canonical.items()):
                        if v == name:
                            name_to_canonical[k] = canonical
                            if k != name:
                                merged.append((k, canonical))
                    name_to_canonical[name] = canonical

        for triple in triples:
            for key in ("subject", "object"):
                name = (triple.get(key) or "").strip()
                if name:
                    triple[key] = name_to_canonical[name]

        self.entity_map = name_to_canonical
        self._merged_aliases = merged
        return triples

    def _find_or_register(self, name, mapping):
        """返回 (canonical_name, is_ambiguous)。

        - 完全匹配或相似度 >= threshold：直接合并（不再调 LLM）
        - 相似度 < low_sim_skip：明显是新实体，跳过 LLM，直接登记
        - 中间区间：标记为 ambiguous，交给后续批量 LLM 裁决
        """
        best_sim = 0.0
        for existing in mapping.values():
            if existing == name:
                return existing, False
            sim = self._name_similarity(name, existing)
            if sim > best_sim:
                best_sim = sim
            if sim >= self.threshold:
                return existing, False

        if best_sim < self.low_sim_skip:
            return name, False
        return name, True

    def _closest_candidates(self, name, existing_set, top_k):
        """返回与 name 最相似的 top_k 个已有实体（用于批量消歧的候选集）。"""
        scored = [(self._name_similarity(name, e), e) for e in existing_set]
        scored.sort(reverse=True)
        return [e for _, e in scored[:top_k]]

    def _batch_disambiguate(self, ambiguous, cache, progress=False):
        """对 ambiguous 实体分片批量询问 LLM，返回 {name: canonical}（NEW 用 name 自身表示）。

        - 已缓存且模型一致的实体直接复用，跳过 LLM；
        - 未缓存的实体按 batch_chunk 切片，每片一次批量询问，并即时写回缓存（崩溃可续）；
        - 单片批量失败则降级为该片的逐条单点询问（自带 3 次重试 + 配置超时）。
        cache 字典会被原地更新（记录所有已裁决结果）。
        """
        items = [(name, cands) for name, cands in ambiguous if cands]
        if not items:
            return {}

        decisions = {}
        pending = []
        for name, cands in items:
            if name in cache:
                decisions[name] = cache[name]
            else:
                pending.append((name, cands))

        total = len(items)
        reused = len(decisions)
        if progress and reused:
            print(f"    Disambiguation cache: {reused}/{total} reused, {len(pending)} need LLM", flush=True)

        chunk = max(1, self.batch_chunk)
        done = reused
        for start in range(0, len(pending), chunk):
            piece = pending[start:start + chunk]
            self._disambiguate_piece(piece, decisions, cache)
            done += len(piece)
            if progress:
                print(f"    Disambiguating: {done}/{total} ({100 * done // total}%)", flush=True)
        return decisions

    def _disambiguate_piece(self, piece, decisions, cache):
        """消歧一个分片并即时写回缓存。

        若批量请求触发服务端上下文超限（ContextOverflowError），自动对半拆分重试，
        直到单实体仍超限则降级为逐条单点兜底——无论服务端上下文多大都能自愈，
        不再整片静默失败（旧逻辑会把整片记为 NEW 污染缓存）。
        """
        try:
            sub = self._batch_disambiguate_chunk(piece)
        except ContextOverflowError:
            if len(piece) > 1:
                mid = len(piece) // 2
                self._disambiguate_piece(piece[:mid], decisions, cache)
                self._disambiguate_piece(piece[mid:], decisions, cache)
                return
            # 单个实体仍超限（候选列表极长）：截断候选后逐条兜底
            sub = {}
            for name, cands in piece:
                d = self._ask_llm(name, cands[:8])
                sub[name] = d if d else name
        for name, val in sub.items():
            decisions[name] = val
            cache[name] = val
        self._save_disambig_cache(cache)

    def _batch_disambiguate_chunk(self, chunk_items):
        """对单个分片做一次批量 LLM 询问，返回 {name: canonical_or_name}。"""
        lines = []
        for name, cands in chunk_items:
            lines.append(f'- 新实体: "{name}"\n  最接近候选: {cands}')
        prompt = (
            "判断以下每个新实体是否指向已有实体。\n\n"
            + "\n".join(lines)
            + "\n\n对每个新实体：\n"
            "- 若它与某个候选指向同一事物，返回该候选名称；\n"
            "- 否则返回 NEW。\n"
            "只输出一个严格 JSON 对象，键为新实体名称，值为候选名称或 \"NEW\"，不要其他内容。\n"
            "示例: {\"苹果公司\": \"Apple Inc.\", \"张三\": \"NEW\"}"
        )
        raw = ""
        try:
            raw = self._call_llm_raw(prompt)
        except ContextOverflowError:
            raise
        except Exception:
            raw = ""
        obj = {}
        if raw:
            try:
                obj = json.loads(self._extract_json_obj(raw))
            except Exception:
                obj = {}
        if not obj:
            # 该分片批量失败 → 逐条单点兜底（自带 3 次重试与配置超时）
            sub = {}
            for name, cands in chunk_items:
                d = self._ask_llm(name, cands)
                sub[name] = d if d else name
            return sub
        sub = {}
        for name, _ in chunk_items:
            val = obj.get(name)
            sub[name] = name if not isinstance(val, str) or val == "NEW" else val
        return sub

    def _load_disambig_cache(self):
        """读取消歧缓存；模型不一致或文件损坏时返回空字典。"""
        path = self.disambig_cache_path
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("model") != self.model:
                return {}
            return data.get("decisions", {})
        except Exception:
            return {}

    def _save_disambig_cache(self, decisions):
        """原子写入消歧缓存（先写 .tmp 再替换），避免崩溃时写坏。"""
        path = self.disambig_cache_path
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"model": self.model, "decisions": decisions}, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            print(f"  [warn] 无法写入消歧缓存: {e}", flush=True)

    def _extract_json_obj(self, raw):
        if not raw:
            return "{}"
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end == -1 or end < start:
            return "{}"
        return raw[start:end + 1]

    def _call_llm_raw(self, prompt, timeout=None):
        """返回 LLM 原始文本（供批量消歧），复用 provider 路由。

        对网络超时/连接错误做 3 次重试（指数退避），避免单次 DashScope
        抖动就打挂整轮运行。连续失败则返回空字符串，由调用方降级处理。

        若服务端返回 400 且明确是上下文超限（exceed_context_size_error），
        则抛出 ContextOverflowError 交由上层对半拆分重试，不再盲目重试。
        """
        if timeout is None:
            timeout = self.llm_timeout
        import time
        llm = self.llm_config["llm"]
        provider = (llm.get("provider", "ollama") or "ollama").lower()
        api_key = llm.get("api_key", "")
        model = llm.get("model")
        max_tokens = int(llm.get("max_tokens", 4096))
        last_err = None
        for attempt in range(3):
            try:
                if provider == "ollama":
                    resp = requests.post(
                        f"{llm['base_url'].rstrip('/')}/api/generate",
                        json={"model": model, "prompt": prompt, "stream": False,
                              "options": {"temperature": llm.get("temperature", 0), "num_predict": max_tokens}},
                        timeout=timeout,
                    )
                else:
                    resp = requests.post(
                        f"{llm['base_url'].rstrip('/')}/chat/completions",
                        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        json={"model": model, "messages": [{"role": "user", "content": prompt}],
                              "temperature": 0, "max_tokens": max_tokens},
                        timeout=timeout,
                    )
                if resp.status_code == 400:
                    body = (resp.text or "").lower()
                    if "context" in body or "exceed" in body or "n_ctx" in body:
                        raise ContextOverflowError(resp.text)
                    resp.raise_for_status()
                resp.raise_for_status()
                if provider == "ollama":
                    return resp.json().get("response", "")
                return resp.json()["choices"][0]["message"]["content"]
            except ContextOverflowError:
                raise
            except Exception as e:
                last_err = e
                if attempt < 2:
                    time.sleep(1.5 ** attempt)
        print(f"  Resolver LLM (batch) failed after 3 attempts: {last_err}", flush=True)
        return ""

    def _ask_llm(self, name, existing_names):
        if len(existing_names) > 20:
            return None

        if not existing_names:
            return None

        prompt = f"""判断以下实体是否指向已有实体:

新实体: {name}
已有实体列表: {existing_names}

如果新实体与列表中某个实体指向同一事物，直接返回该实体名称。否则返回 "NEW"。
只返回名称或 NEW，不要其他内容。
"""
        provider = self.llm_config["llm"].get("provider", "ollama").lower()
        last_err = None
        for attempt in range(3):
            try:
                if provider == "ollama":
                    return self._ask_ollama(prompt, existing_names)
                if provider == "lmstudio":
                    return self._ask_lmstudio(prompt, existing_names)
                return self._ask_openai(prompt, existing_names)
            except Exception as e:
                last_err = e
                import time
                time.sleep(1.5 ** attempt)

        print(f"  Resolver LLM failed after 3 attempts ({provider}): {last_err}")
        return None

    def _ask_openai(self, prompt, existing_names):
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
            json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": 256},
            timeout=self.llm_timeout,
        )
        result = resp.json()["choices"][0]["message"]["content"].strip().strip('"')
        if result in existing_names:
            return result
        return None

    def _ask_lmstudio(self, prompt, existing_names):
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
            json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": 256},
            timeout=self.llm_timeout,
        )
        result = resp.json()["choices"][0]["message"]["content"].strip().strip('"')
        if result in existing_names:
            return result
        return None

    def _ask_ollama(self, prompt, existing_names):
        model = self.llm_config["llm"]["model"]
        base_url = self.llm_config["llm"]["base_url"]
        resp = requests.post(
            f"{base_url}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False, "options": {"temperature": 0, "num_predict": 256}},
            timeout=self.llm_timeout,
        )
        result = resp.json().get("response", "").strip().strip('"')
        if result in existing_names:
            return result
        return None

    def get_stats(self):
        if not self.entity_map:
            return {"unique_entities": 0, "merged_aliases": 0}
        unique = set(self.entity_map.values())
        merged_count = len(self.entity_map) - len(unique)
        if hasattr(self, "_merged_aliases"):
            merged_count = max(merged_count, len(self._merged_aliases))
        return {
            "unique_entities": len(unique),
            "merged_aliases": merged_count,
        }
