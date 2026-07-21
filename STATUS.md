# Knowledge Graph Builder - 开发进度记录

> 最后更新: 2026-07-21
> 当前版本: v1.11.0

---

## 1. 核心功能完成情况 (Core Features)

### 1.1 数据处理管线 (Pipeline)
- [x] **分块处理**: 支持 Fixed、Sliding Window 策略，按字符计数（中英文通用），新增 CSV 按行分块 (`src/chunker.py`)
- [x] **信息抽取**: 支持 LMStudio / Ollama 本地模型 (`src/extractor.py`)
- [x] **实体对齐**: Levenshtein + LLM 混合消歧 (`src/resolver.py`)
- [x] **图构建**: NetworkX 有向图，边支持多条关系（`relations` 列表）(`src/graph_builder.py`)
- [x] **推理分析**: PageRank, 社区发现, 传递推理 (`src/inferencer.py`)
- [x] **维基编译**: 生成 Markdown Wiki 供人类阅读，支持溯源 Frontmatter 和按来源分组索引 (`src/wiki_builder.py`)
- [x] **自愈合 Lint**: 检测孤儿节点、矛盾关系 (`src/wiki_linter.py`)

### 1.2 新增功能 (v1.2.0)
- [x] **CSV 文档支持**: 自动识别 `.csv` 文件，按行分块并转为文本描述 (`src/chunker.py`, `scripts/run_extraction.py`)
- [x] **溯源功能**: 实体页面添加 `source:` Frontmatter，索引按来源文档分组 (`src/wiki_builder.py`)

### 1.3 新增功能 (v1.3.0)
- [x] **增量更新**: 基于 SHA256 快照，仅处理新增/修改文档 (`src/incremental_tracker.py`)
- [x] **双向同步**: Wiki Markdown 编辑反馈回图谱 (`src/wiki_sync.py`, `scripts/sync_wiki_to_graph.py`)

### 1.5 新增功能 (v1.5.0)
- [x] **Office 文档支持**: 自动识别 `.docx`/`.xlsx`/`.pptx`，分别按段落、行、幻灯片分块提取文本 (`src/chunker.py`, `scripts/run_extraction.py`)
- [x] **多模态支持**: 支持 `.png`/`.jpg`/`.webp`/`.bmp`/`.gif` 图片文件，通过视觉模型 (Qwen-VL) 自动解析截图和架构图中的实体与关系 (`src/chunker.py`, `src/extractor.py`, `config/llm_config.yaml`)
- [x] **Schema 自动优化**: 根据文档内容利用 LLM 分析并更新 `config/schema.json`，支持全量文档分批采样、跨批次去重合并 (`src/schema_analyzer.py`, `scripts/run_extraction.py`)

### 1.6 新增功能 (v1.7.0)
- [x] **PDF 文档支持**: 基于 `pypdf` 按页提取文本，支持增量更新、RAG 检索、Schema 分析等全管线 (`src/chunker.py`, `scripts/run_extraction.py`, `requirements.txt`)

### 1.7 修复与优化 (v1.8.0)
- [x] **增量抽取数据丢失 Bug** (`run_extraction.py`): 增量分支内 `new_triples` 始终为空；已修复，现在正确累加新三元组。
- [x] **Wiki 双向同步覆盖 Bug** (`run_extraction.py`): `--sync-wiki` 模式下先保存 Wiki 编辑再构建新图导致编辑丢失；已改为延迟同步（图谱构建后再应用 Wiki 变更）。流水线扩展为 9 步。
- [x] **同实体对多关系保留** (`graph_builder.py`): `DiGraph` 边现在维护 `relations` 列表保留所有关系（主边为最高置信度）。不破坏 28+ 处下游访问。新增 `get_stats()["total_relations"]`。
- [x] **中文分块计数修复** (`chunker.py`): `len(text.split())` 在中文上失效；新增 `_measure()` 按字符计数，`chunk_size` 默认为 3000 字符，`overlap` 为 500。
- [x] **GraphML/GEXF 导出不再污染原图** (`graph_builder.py`): 使用 `copy.deepcopy` 导出副本，原图的 `types` 属性保持为 `set`。
- [x] **新增 13 个测试**: `TestGraphBuilderMultiRelation` (5 tests) + `TestDocumentChunker` 中文/字符测量 (3 tests) + PDF 小修 (3 tests)。

### 1.8 修复与优化 (v1.9.0)
- [x] **Resolver 死代码修复** (`resolver.py`): `entity_map` 和 `get_stats()` 之前从未填充。现在 `resolve()` 填充 `self.entity_map` 并跟踪合并别名；`get_stats()` 真实反映统计。
- [x] **Resolver LLM 调用重试** (`resolver.py`): 之前单次失败被静默吞掉。现加重试（3 次指数退避），失败时打印错误日志。
- [x] **JSON 解析贪婪匹配修复** (`extractor.py`): `_parse_json()` 之前用 `.*` 贪婪匹配会吞掉多个 `[...]`；现改为平衡括号扫描，正确处理嵌套和字符串内的括号。
- [x] **Wiki 同步解析脆弱性修复** (`wiki_sync.py`): Section header 改为 `line.startswith("## 出向关系")`（不再要求精确匹配）；source list item 解析改用 `re.split`（不再用 `line.strip("- ")` 截断含连字符的名称）。
- [x] **Inferencer 传递推理语义 + 性能** (`inferencer.py`): `find_transitive_relations()` 之前生成语义失真的 `INFLUENCES` 关系且 O(N*(V+E))；现用 2-hop 扫描 (O(E)) 生成 `{R1}_VIA_{R2}` 语义关系名，置信度取路径最小值 × 0.8。
- [x] **新增 15 个测试**: `TestResolverStats` (5 tests), `TestExtractorParseJson` (6 tests), `TestInferencerTransitive` (4 tests)。

### 1.9 低优先级修复 (v1.9.1)
- [x] **DESIGN.md 算法描述修正**: 传递置信度描述从 "0.5" 更正为动态计算，社区发现算法名称从 "Girvan-Newman" 更正为 "Clauset-Newman-Moore"。
- [x] **requirements.txt 依赖补全**: 补充 `flask>=3.0` (Web UI) 和 `numpy>=1.24` (向量存储) 遗漏项。
- [x] **依赖文档清理**: STATUS.md 移除未使用的 `lxml` 和 `scipy`，与 requirements.txt 保持一致。

### 1.10 测试覆盖 + 隐藏 Bug 修复 (v1.9.2)
- [x] **新增 `tests/test_infra.py`**: 61 项测试覆盖 6 个此前未测试模块 (`incremental_tracker`, `wiki_sync`, `vector_store`, `wiki_linter`, `querier`, `visualizer`)。
- [x] **`wiki_linter._check_contradictory_relations` 修复**: 适配多关系存储，检查 `attrs["relations"]` 列表而非单一 `relation` 字段。
- [x] **`querier.py:find_connections` 修复**: `self.graph.edges[node]` 是错误的 NetworkX 语法；改为 `self.graph.edges(node, data=True)` + 转成结构化 dict。
- [x] **`visualizer.py:export_gexf` 修复**: `export_gexf` 之前直接调用 `nx.write_gexf` 未转换 `set` 类型的节点属性，导致 GEXF 导出失败。现统一将 `set` 转为排序字符串，`relations` 列表转为 JSON 字符串。
- [x] **测试发现额外 Bug**: 2 项 (querier.edges 语法错误 + visualizer.gexf 类型转换缺失)。✅ v1.9.2。

### 1.11 热修复：GraphML 导出 `relations` 列表崩溃 (v1.9.3)
- [x] **`visualizer.py:export_graphml` 修复**: v1.8.0 多关系 `relations` 列表属性在 GraphML 导出时因 `list` 类型未转字符串导致 `TypeError`。引入 `_scalarize()` 统一处理所有节点/边的 set/list/dict 属性，并对整图做 `copy.deepcopy` 避免污染内存图。
- [x] **`visualizer.py:export_gexf` 统一**: 同样改走 `_scalarize()` + deepcopy，与 GraphML 保持一致。
- [x] **`visualizer.py:export_json` 健壮性**: `json.dump` 增加 `default=str` 兜底，防止未知可序列化对象崩溃。
- [x] **回归测试**: 新增 3 项测试 (`test_export_graphml_with_relations_list_attribute`、`test_export_gexf_with_relations_list_attribute`、`test_export_does_not_mutate_original_graph`)，直接重现用户报告场景。
- [x] **完整模块覆盖**: 13/13 源模块均有测试覆盖（之前覆盖率 7/13 = 54%）。

### 1.12 抽取断点续跑 (v1.10.0)
- [x] **抽取过程自动保存中间结果** (`src/extractor.py`): 新增 `CheckpointManager` 类，每完成一个 chunk 立即原子写入 `data/triples/extraction_checkpoint.json`，中断后下次运行自动跳过已完成部分。
- [x] **`extract_batch` 支持 checkpoint** (`src/extractor.py`): 公开 API `extract_batch()` 新增 `checkpoint_path` 参数，传入即启用断点续跑。
- [x] **主流程接入 checkpoint** (`scripts/run_extraction.py`): 增量路径和全量路径均接入 `CheckpointManager`，启动时检测已有 checkpoint 并恢复，成功完成后自动清除。
- [x] **原子写入防损坏**: 使用 `tempfile.mkstemp` + `os.replace` 确保写入过程中崩溃不会损坏 checkpoint 文件。

### 1.13 实体消歧稳态与可续跑 (v1.11.0)
- [x] **Step-3 进度输出** (`resolver.py`): `resolve()` 现在打印逐 500 实体进度 `Resolving entities: X/Y (pct%) unique=.. ambiguous=..`、完成行 `DONE ...`、进入批量消歧前的 `Batch disambiguating N ambiguous entities via LLM...`、以及分片进度 `Disambiguating: done/total (pct%)`。
- [x] **批量消歧分片** (`resolver.py`): 之前把全部 ambiguous 实体（可达数千，如 6901）塞进同一次 LLM 请求，prompt 过大导致 read timeout。现按 `batch_chunk`（默认 60，可由 `llm.disambig_chunk_size` 配置）切片，每片一次小请求，远在超时内返回。
- [x] **尊重配置超时** (`resolver.py`): 之前 `_call_llm_raw` / `_ask_*` 硬编码 `timeout=30/15`，忽略了 `config/llm_config.yaml` 的 `timeout: 600`。现统一读取 `llm.timeout` 存入 `self.llm_timeout`，所有 LLM 调用均使用。
- [x] **可续跑的消歧缓存** (`resolver.py`): 新增 `data/triples/_disambig_cache.json`（结构 `{"model": ..., "decisions": {name: canonical}}`）。每片处理完即原子写盘（先 `.tmp` 再 `os.replace`）；重跑/崩溃后已裁决实体直接复用，0 重复 LLM 调用。按模型名隔离，更换 `llm.model` 自动失效重算。
- [x] **分片批量失败降级**: 单片批量 LLM 调用失败 → 该片的逐条单点 `_ask_llm`（自带 3 次重试 + 配置超时），不再让单次超时打挂整轮。
- [x] **回归测试**: 离线 mock LLM 验证分片（14 个 ambiguous → 2 次调用）与缓存复用（重跑 0 次调用）；`pytest` 121 passed, 1 skipped。

### 1.4 插件与扩展
- [x] **飞书同步**: 自动拉取飞书知识库并转 Markdown (`scripts/sync_feishu.py`)
- [x] **独立推理**: 支持对已有图谱运行分析脚本 (`scripts/run_inference.py`)
- [x] **可视化脚本**: Bash 脚本一键打开图谱 (`scripts/visualize.sh`)
- [x] **Jupyter 支持**: 探索性分析 Notebook (`notebooks/explore_graph.ipynb`)
- [x] **递归目录支持**: 自动扫描 `data/raw/` 下所有子目录

---

## 2. 配置与环境

- **LLM 后端**: LMStudio / DashScope (OpenAI 兼容)
- **文本模型**: `qwen3.7-max`
- **视觉模型**: `qwen-vl-max` (通过 `vision_model` 配置)
- **API 地址**: `https://dashscope.aliyuncs.com/compatible-mode/v1`
- **主要依赖**: `networkx`, `pyyaml`, `requests`, `python-Levenshtein`, `python-docx`, `openpyxl`, `python-pptx`, `pypdf`, `flask`, `numpy`
- **测试总数**: 121 passed (0 failed) · 覆盖 13/13 源模块

---

## 3. 已知问题与修复记录 (Known Issues & Fixes)

| 问题描述 | 状态 | 解决方案/备注 |
|------|------|------|
| **GraphML 导出报错** | 已修复 | NetworkX 不支持 set/list 属性。已修改代码在导出前转为字符串。 |
| **Wiki 生成卡顿/无效实体** | 已优化 | 增加了垃圾实体过滤 (`_is_junk_entity`)，自动跳过 "404 Not Found" 等无效实体。 |
| **飞书图片解析** | 局限 | 当前 gemma-4-e4b-it 为纯文本模型，无法理解图片内容。仅下载图片并引用。 |
| **401 鉴权错误** | 偶发 | LMStudio API Key 配置问题，需确保 `config/llm_config.yaml` 中的 Key 有效。 |
| **增量抽取产生 0 三元组** | v1.8.0 修复 | `run_extraction.py` 增量分支未把 `triples` 加入 `new_triples`。已加 `new_triples.extend(triples)`。 |
| **Wiki 双向同步丢失** | v1.8.0 修复 | `--sync-wiki` 不带 `--wiki-only` 时，先保存再构建新图覆盖编辑。改为延迟到图谱构建后执行。 |
| **同实体对第二条关系丢失** | v1.8.0 修复 | `DiGraph` 仅存一条边。现边上维护 `relations` 列表，保留所有不同关系（主边取最高置信度）。 |
| **中文文档分块异常** | v1.8.0 修复 | `len(text.split())` 对无空格中文返回 1。改为字符计数 `_measure()`，`chunk_size=3000` 字符。 |
| **GraphML 导出破坏内存状态** | v1.8.0 修复 | `save_graphml` 原地把 `types` set 转为 str，影响后续访问。改为在 `deepcopy` 副本上操作。 |
| **Resolver `get_stats()` 永远返回 0** | v1.9.0 修复 | `resolve()` 填充 `entity_map` 并跟踪合并别名；`get_stats()` 返回真实统计。 |
| **Resolver LLM 调用失败静默吞掉** | v1.9.0 修复 | 单次失败后实体被视为新实体。现加 3 次指数退避重试，失败时打印日志。 |
| **Extractor JSON 解析贪婪匹配** | v1.9.0 修复 | `re.search(r'\[.*\]', ...)` 贪婪匹配会吞掉多个 `[...]` 块。改为平衡括号扫描。 |
| **Wiki 同步 Section header 解析脆弱** | v1.9.0 修复 | 精确字符串匹配 `line == "## 出向关系 (Outgoing)"`，改为 `startswith`；source list item 解析改用 `re.split`。 |
| **Inferencer 传递推理想象语义失真** | v1.9.0 修复 | 一律生成 `INFLUENCES` 关系且 O(N²) 性能。改为 2-hop 扫描 O(E)，生成 `{R1}_VIA_{R2}` 语义关系名。 |

---

## 4. 待办事项 (Next Steps)

### 4.1 中优先级（v1.9.0 完成）
- [x] **Resolver 死代码**: `entity_map` / `get_stats()` 未填充，一直返回 0。✅ 已修复。
- [x] **Resolver LLM 无重试**: 单次失败被静默吞掉，实体被当作新实体。✅ 已修复（3 次指数退避重试）。
- [x] **`_parse_json` 贪婪匹配**: `extractor.py:269` 贪婪 `.*` 可能吞掉多个 [...]。✅ 已修复（平衡括号解析）。
- [x] **frontmatter 解析脆弱**: `title:` 含冒号会被截断，section header 完全字符串匹配。✅ 已修复（`startswith` 匹配）。
- [x] **Inferencer 语义失真**: `find_transitive_relations` 一律生成 `INFLUENCES` 且 O(N²)。✅ 已修复（`R1_VIA_R2` 语义名 + O(E) 扫描）。

### 4.2 低优先级（v1.9.1–v1.9.2 完成）
- [x] **DESIGN.md 社区算法名称**: "Girvan-Newman" → "Clauset-Newman-Moore"。✅ v1.9.1。
- [x] **requirements.txt 缺依赖**: `flask>=3.0`, `numpy>=1.24` 已补全。✅ v1.9.1。
- [x] **测试覆盖不完整**: 新增 61 项 infra 测试，13/13 源模块全覆盖。✅ v1.9.2。
- [x] **隐藏 Bug 发现并修复**: `querier.py:edges` 语法错误 + `visualizer.py:gexf` 类型转换。✅ v1.9.2。

### 4.3 高优先级（已完成）
- [x] **增量更新**: 已实现。默认仅处理新增/修改文档，复用已有三元组。支持 `--full` 强制全量重建。详见 `src/incremental_tracker.py`。
- [x] **双向同步**: 已实现 Wiki → Graph 反馈。用户在 Obsidian 中编辑实体页面（增删关系、修改置信度/类型），同步后自动更新图谱。详见 `src/wiki_sync.py` 和 `scripts/sync_wiki_to_graph.py`。
- [x] **多模态支持**: 引入视觉模型 (如 Qwen-VL) 以解析文档截图和架构图。详见 `src/chunker.py` (图片分块), `src/extractor.py` (视觉 LLM 调用), `config/llm_config.yaml` (`vision_model` 配置)。

### 4.3 优化项
- [x] **性能提升**: Wiki 编译阶段使用 `ThreadPoolExecutor` 并发请求 LLM，默认 5 个 worker (`src/wiki_builder.py`, `max_workers` 参数可配置)。
- [x] **Schema 自动优化**: `run_extraction.py` 检测到新增文件或全量重建时交互式询问是否运行 schema 分析，支持 `--schema-update` 和 `--yes` 参数。支持按 `batch_max_chars` 自动分批、全量文档采样、跨批次去重。
- [x] **Web UI**: 基于 Flask + D3.js 的轻量级 Web 界面，支持浏览、搜索、编辑图谱和双向同步。详见 `scripts/serve_webui.py`。

---

## 5. 重要文件索引

- `DESIGN.md`: 详细设计文档与参考文献
- `scripts/run_extraction.py`: 主流程入口 (9 步)
- `scripts/sync_feishu.py`: 飞书同步脚本
- `config/llm_config.yaml`: LLM 配置
- `config/feishu_config.yaml`: 飞书配置
