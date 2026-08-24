# Knowledge Graph Builder - 开发进度记录

> 最后更新: 2026-08-05
> 当前版本: v1.14.0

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

### 1.14 RAG 子系统现状说明 (v1.11.0 补录)
- [x] **RAG 代码位置梳理**: 核心向量检索在 `src/vector_store.py`（`VectorStore` 类，TF-IDF / API Embedding 双后端）；混合搜索 CLI 为 `scripts/run_rag_search.py`（向量 + 图谱实体 + 路径发现，支持 `-i` 交互）；抽取期 RAG 上下文增强在 `src/extractor.py` 的 `extract_batch(rag_k=3)` 与 `scripts/run_extraction.py --rag`；Web UI 「🔎 混合搜索」标签页调用 `/api/rag-search`，复用同一份 `data/chunks/vector_index.json`。
- [x] **双后端与触发条件确认（已升级）**: 高精度 API Embedding 在 `provider ∈ {lmstudio, openai, deepseek}` 或 `base_url` 含 `openai`/`dashscope`/`deepseek` 时启用。关键约束：**DeepSeek 本账户无 `/embeddings` 端点**（chat 正常但 embedding 路由 404），故 embedding 实际改走 **DashScope 的 `text-embedding-v3`**（复用 `vision_api_key`，1024 维）。未配置 `embedding` 段时降级 TF-IDF。TF-IDF 仅依赖 numpy（无 scipy）。
- [x] **向量索引状态**: `data/chunks/vector_index.json` 已存在，当前为**高精度 API 版（1024 维、`backend=api`、约 200MB）**，由 `--rebuild` 经 DashScope `text-embedding-v3` 重建生成（替代早期 661MB TF-IDF 版）。

### 1.15 RAG 高精度 API Embedding 启用 + 静默回退修复 (v1.12.0)
- [x] **embedding 端点分离（绕过 DeepSeek 无 embedding 限制）** (`src/vector_store.py` + `config/llm_config.yaml`): DeepSeek 账户不提供 `/embeddings` 接口，故为 `call_embedding_api()` 增加 embedding 专属端点解析——优先读 `embedding.base_url`/`embedding.api_key`，回退到 `vision_api_key`/`vision_base_url`，再回退 `llm.api_key`/`llm.base_url`；分批（128）调用 `/embeddings`。`config/llm_config.yaml` 新增 `embedding` 段指向 DashScope `text-embedding-v3`（复用 vision 凭证）。
- [x] **`_has_embedding_support()` 扩展**: 新增 `deepseek` / `dashscope` / `openai` 分支（按 provider 或 base_url 命中），使 DeepSeek 配置也能正确触发 API Embedding 路径。
- [x] **静默回退 Bug 修复** (`src/vector_store.py`): 原 `build_index()` 在 API 调用抛任何异常时会**静默落到 TF-IDF** 并照常落盘，导致"以为建了 API 索引实则 TF-IDF"。现改为：(1) `call_embedding_api()` 每个批次（128）在瞬时错误时按 2s→4s 指数退避重试（最多 3 次）；(2) `build_index()` 整体重试 3 次，最终仍失败时**打印醒目 `WARNING` 横幅并标记 `backend="tfidf-fallback"`**，再回退 TF-IDF；(3) `save()`/`load()` 持久化 `backend` 字段，索引文件永远可区分"真 API"还是"TF-IDF 回退"。
- [x] **连通性验证**: 经生产代码路径 `call_embedding_api()` 实测返回 `(2, 1024)` 有效向量（无 NaN/全零）；直连 DashScope `/embeddings` 返回 HTTP 200 + 真实 1024 维向量。文本生成（DeepSeek）与向量 embedding（DashScope）互不干扰。
- [x] **DashScope 每批条数上限修复** (`src/vector_store.py`, v1.12.0 实测后补): 满量 `--rebuild` 时 DashScope `/embeddings` 对**单次请求条数**有硬上限（实测约 **10 条/请求**，11 条即返回 400），与单条文本长度无关（13381 字符单条可成功）。原分批上限 128 会导致整批 400 → 重试耗尽 → 回退 TF-IDF。已将 `call_embedding_api()` 的分批上限 `EMBED_MAX_ITEMS_PER_REQUEST` 降至 **8** 条/批，并对空/空白文本做占位无害化，避免脏数据触发 400。现 6873 chunks 以 8 条/批共 **966 批**稳定跑通。
- [x] **查询路径未传 config 导致 0 结果修复** (`scripts/run_rag_search.py`, v1.12.0): 查询/交互模式下 `VectorStore.load()` 未传入 `llm_config`，导致 `use_api=False`、query 向量走 TF-IDF 分支（索引为 API 版时 `_tfidf_vocab` 为 `None` → 全零查询向量 → 被相似度阈值过滤 → `(no results)`）。已让 `build_vector_store()` 与 `do_search()` 在 `load()` 时传入 `load_llm_config()`；并在 `_query_vector()` 增加 `backend=="api"` 优先判定，确保 API 索引的查询也走同一 DashScope 端点。`run_rag_search.py -k 3 "电力市场 现货交易结算机制"` 现返回 0.819/0.815/0.813 高相关结果。
- [x] **满量 API 索引重建完成**: 运行 `python scripts/run_rag_search.py --rebuild`（建议 `python -u` 无缓冲以便实时看进度），已生成 `data/chunks/vector_index.json`：**6873 chunks、1024 维、`backend=api`**，文件约 200MB（替代旧 661MB TF-IDF 版）。本地零算力，仅消耗约 966 批次 DashScope embedding 调用。
- [x] **沉淀为可复用 Skill `rag-vector-index-tuning`** (user 级, v1.12.0): 本次 RAG 索引构建与查询调优的完整工作流（DeepSeek 无 `/embeddings` → 改走 DashScope `text-embedding-v3`、`EMBED_MAX_ITEMS_PER_REQUEST=8` 条数上限、静默回退 loud-fix、`VectorStore.load()` 必传 config、前台无实时进度用 `python -u`+后台读日志、泛化查询漂移）已沉淀为用户级 Skill，路径 `C:\Users\Administrator\.workbuddy\skills\rag-vector-index-tuning\`（含 `SKILL.md` + `references/rag_gotchas.md`），开发期经 skill-creator 校验通过（`Skill is valid!`）。同时已生成**项目级副本**于 `H:\Work\knowledge-graph-builder\.workbuddy\skills\rag-vector-index-tuning\`，供仓库内团队共享（两副本内容一致，无硬编码用户路径）。后续遇 RAG 索引重建 / embeddings 400 / 查询 `no results` / 向量检索不准等问题可自动匹配触发。

### 1.16 Web UI 全量图谱可视化 (WebGL) 与交互修复 (v1.13.0)

Web UI 的图谱可视化能力全面升级，从「D3 抽样视图」扩展到「WebGL 全量图谱」，并修复了多个上线即暴露的渲染与交互缺陷。

- [x] **P0 社区着色 + 过滤面板** (`scripts/serve_webui.py`): D3 抽样视图新增社区着色与过滤面板，可一键按社区 / 实体类型 / 最小度数过滤，配色区分度显著提升。
- [x] **P1 局部图谱 + 聚焦高亮** (`scripts/serve_webui.py` + 新增 `/api/ego/<path:name>?hops=N`): 输入实体后高亮其 N 跳邻域（ego 网络），其余节点淡出；后端以 BFS 检索子图返回，降低大图浏览认知负担。
- [x] **P2 多布局切换** (`scripts/serve_webui.py`): 抽出统一 `applyLayout()`，支持力导向 / 环形 / 网格 / 径向 / 树形五种布局，可在交互中随时切换。
- [x] **P3 WebGL 全量渲染** (`scripts/serve_webui.py` + vendored `sigma.min.js` / `graphology.umd.min.js`): 新增「🌐 WebGL 全量」标签页，基于 sigma.js v2 + graphology 的 WebGL 渲染，**一次性绘制全部约 11,672 节点 / 16,265 边**（走独立的 `/api/graph-full` 接口，无抽样）；保留 D3 抽样视图作为轻量入口。
- [x] **节点全灰修复** (`scripts/serve_webui.py`): sigma v2 的节点属性 `type` 是**保留字（渲染程序名）**，原代码把实体类别（PRODUCT/ORG…）写入 `type` 导致 `could not find a suitable program for node type "PRODUCT"!` 异常、整屏黑。已改为 `type: 'circle'`（默认圆点程序）+ 实体类别另存 `category`，着色统一走 `nodeReducer`/`edgeReducer`（从 `baseColor` 取色）。D3 段读 API JSON 的 `type` 为正确用法，未动。
- [x] **黑屏 + 按钮失效修复** (`scripts/serve_webui.py`): `switchTab` 重写时漏掉 `'webgl'` 分支，导致 `wgInit()` 永不调用、`wgState` 为 null。已补 webgl 分支并纳入隐藏列表。
- [x] **「加载中」卡死 → WebGL 检测 + Canvas 2D 降级** (`scripts/serve_webui.py`): 初始化卡在 `new Sigma()`（WebGL 初始化）。新增 `wgHasWebGL()` 检测，不支持时自动切换 Canvas 2D 渲染（D3 力导自绘，支持缩放/拖拽/聚焦/过滤/查找）；错误改为覆盖画面的红色浮层，fetch 带 `AbortController` 超时，状态栏分步可见。
- [x] **`run_webui.bat` 启动即报错修复** (`run_webui.bat`): 原脚本用系统 `python` 而非 venv，且首版改写混入中文 + 复杂 `if/else` 块，在 cmd 按 ANSI 代码页解析时崩坏（`'Web'`/`'0.0.0]'`/`'to'` 被当命令执行）。已重写为**纯 ASCII 极简版**，优先用 `%~dp0.venv\Scripts\python.exe`，缺失才回退系统 `python`，与直接运行等价。
- [x] **相机不居中修复** (`scripts/serve_webui.py`): sigma 相机坐标系是归一化 [0,1]（图经 `createNormalizationFunction` 归一化）。「定位」原直接传节点原始坐标（±1000）导致偏出屏幕；现先用 `renderer.normalizationFunction(node)` 映射再 `camera.animate(...)`，「适配视图」改用 `camera.animatedReset()`（= 归一化全图视图）。
- [x] **布局中按鼠标整页消失且不可恢复修复** (`scripts/serve_webui.py`): sigma 默认开启节点拖拽（`enableDragNodes`），与力导循环每帧覆盖 `x/y` 互斥，把渲染状态搞崩；且 `step()` 无异常保护、`wgInit` 有 `inited` 守卫（切 tab 不重初始化）。已关闭布局期间 `enableDragNodes`、为 `step()` 包 `try/catch`、`wgLeave()` 销毁渲染器并复位状态（切回自动重建）、新增「重载」按钮作手动恢复入口。
- [x] **验证**: `py_compile` 通过；抽取内联 JS 语法校验（`new Function`）通过；起服务实测 `/api/graph-full` 返回 200（11,672 节点 / 16,265 边）、页面含 `normalizationFunction`/`animatedReset`/`enableDragNodes`/`wgReload`/`wgLeave` 等新逻辑。相机数学经 sigma 源码确认（`u(t)={.5+(t.x-l)/h, .5+(t.y-c)/h}`）。像素级 WebGL 效果由用户在本地 5060 独显 + Chrome/Edge 硬件加速环境确认通过。

### 1.17 WebGL 多布局 / 过渡动画 / 标签可读性 / 编码兼容 (v1.14.0)

- [x] **选中节点标签不可见修复** (`scripts/serve_webui.py`): `nodeReducer` 把焦点节点染纯白 `#ffffff`，与白色标签同色，白字落在白圆上看不见。改为深蓝 `#4169a1`（白字对比度约 4.2:1）；Canvas 2D 降级路径同步改色并给焦点节点加白色描边圈。
- [x] **普通节点标签不可见修复** (`scripts/serve_webui.py`): sigma 默认 `labelRenderer` 为无阴影纯白文字，白字落在浅色类型节点（`d3.schemeCategory10` 黄/淡绿等）上不可读。自定义 `labelRenderer`：白字 + 黑色阴影（`shadowBlur: 8`），与 hover 标签风格一致。
- [x] **hover 飞行标签不可见修复** (`scripts/serve_webui.py`): sigma 内置 `hoverRenderer` 填充纯白圆角气泡 + 白色文字（白字白底）。自定义 `hoverRenderer`：透明背景 + 白字黑阴影。
- [x] **WebGL 多布局** (`scripts/serve_webui.py`): WebGL 控制栏新增「布局」下拉框（力导向 / 圆形 / 同心圆 / 径向 / 网格 / 层级树 / 随机），几何布局复用 P2 图谱页 `applyLayout()`；新增 `_computeConcentric()`（按度数分圈层，圈数 ∛N 自适应）、`_computeRandom()`。
- [x] **布局平滑过渡动画** (`scripts/serve_webui.py`): vendor sigma 未暴露 `animateNodes`，自行实现 `wgRunAnim()`（rAF + easeInOutCubic，约 1.2s）；WebGL 路径写回 graphology 并 refresh，Canvas 降级路径直接改坐标重绘；动画中切换可接续、可取消；结束后同步 d3 模拟状态并解除 `fx/fy`。
- [x] **Gephi 式微调** (`scripts/serve_webui.py`): 「扩张 / 收缩」走 `camera.animatedZoom`（sigma 按 min/max 归一化坐标，整体缩放坐标会被抵消，须用相机；降级路径以视口中心为锚缩放 `transform.k`）；「旋转」绕 bbox 中心旋转坐标（400ms 动画）。
- [x] **Windows 编码兼容修复**: 项目全链路统一 UTF-8，但 4 处 `open()` 未指定编码，Windows（locale=cp936）下含中文文件读取必现 `UnicodeDecodeError`——`tests/test_infra.py` 写 Wiki 测试页（UTF-8 读取 GBK 字节）、`scripts/serve_webui.py` / `scripts/sync_wiki_to_graph.py`（读图谱 JSON，同步脚本直接崩溃、Web UI 静默空图）、`scripts/run_rag_search.py`（读 llm_config.yaml）。全部显式 `encoding="utf-8"`。
- [x] **验证**: `py_compile` 通过；起服务实测首页 200 且含 `labelRenderer`/`hoverRenderer`/`wgRunAnim`/`wgZoom`/`wgRotate`/`#wg-layout` 等新逻辑；`json.load(open(..., encoding='utf-8'))` 成功加载图谱（11,672 节点 / 16,265 边）；`pytest` 121 passed, 1 skipped。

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
| **RAG 索引静默回退 TF-IDF** | v1.12.0 修复 | `vector_store.build_index` 在 API embedding 异常时静默落到 TF-IDF 并照常落盘，造成"伪 API 索引"。改为批次/整体重试 + 醒目告警 + `backend` 字段持久化。 |
| **DashScope embedding 每批上限** | v1.12.0 修复 | DashScope `/embeddings` 单次请求硬限约 10 条，原分批 128 → 整批 400 → 回退 TF-IDF。降为 8 条/批 + 空文本无害化。 |
| **RAG 查询 0 结果** | v1.12.0 修复 | `run_rag_search.py` 查询路径 `VectorStore.load()` 未传 config → `use_api=False` → 全零查询向量 → `(no results)`。load 时传入 config + `backend=="api"` 优先判定。 |
| **Windows 读取图谱 JSON 崩溃/空图** | v1.14.0 修复 | 3 处 `open()` 未指定编码，Windows（GBK locale）读 UTF-8 图谱 JSON 抛 `UnicodeDecodeError`（`sync_wiki_to_graph.py` 直接退出；`serve_webui.py` 静默空图；`run_rag_search.py` 读 YAML）。全部显式 `encoding="utf-8"`。 |
| **测试编码不匹配** | v1.14.0 修复 | `tests/test_infra.py` 写 Wiki 测试页未指定编码（Windows 下 GBK 字节 vs UTF-8 读取）→ `UnicodeDecodeError`。写入显式 `encoding="utf-8"`。 |
| **选中/普通/hover 节点标签看不见** | v1.14.0 修复 | 焦点节点纯白与白标签同色、sigma 默认 labelRenderer/hoverRenderer 白字无对比。改为焦点节点深蓝 + 自定义 labelRenderer/hoverRenderer（白字黑阴影）。 |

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

### 4.4 RAG 增强（已完成）
- [x] **高精度 Embedding 支持**: DeepSeek 无 `/embeddings` 端点，故改为走 DashScope `text-embedding-v3`（复用 vision 凭证）。已为 `_has_embedding_support()` 加 `deepseek`/`dashscope`/`openai` 分支，并在 `config/llm_config.yaml` 增加 `embedding` 段。详见 §1.15。
- [x] **构建并验证向量索引**: 已运行 `--rebuild` 构建 `data/chunks/vector_index.json`，现已是 **1024 维 API 版**（`backend=api`、6873 chunks、约 200MB），混合搜索可用；修复过程中发现并解决了 DashScope 每批条数上限（→8 条/批）与查询路径未传 config（→0 结果）两个连带 Bug。
- [x] **静默回退 Bug 修复**: 见 §1.15 —— `build_index()` 增加批次/整体重试 + 失败醒目告警 + `backend` 字段持久化，杜绝"伪 API 索引"。

## 4.5 v1.15.0 / v1.16.0（I 盘合并记录，2026-08-22）

从 I 盘（本地 llama-server 部署实验）合并回 H 盘（默认云端 DeepSeek）的改动，统一为"云端默认、本地可选"口径：

- [x] **本地大模型可选支持** (`config/llm_config_local.yaml`)：Qwen3.6-35B GGUF 本地推理模板（64k 上下文 / 2 路并发、`max_tokens: 16384`、`timeout: 1800`），切换说明见文件头注释；H 盘默认仍走云端 `config/llm_config.yaml`（DeepSeek）。
- [x] **Windows 文件锁鲁棒性**: 4 处写盘点（`_atomic_write_json`、`save_graph`、`graph_builder.save_graphml/gexf`、`schema_analyzer.update_schema`、chunk 落盘）全部改为「临时文件 + `os.replace` + 指数退避重试 + `.fallback_*` 兜底」，数据绝不静默丢失。
- [x] **截断容错解析** (`src/extractor.py::_parse_json`): 响应被 `max_tokens` 截断时回收已完整顶层 JSON 对象，不再整块丢弃。
- [x] **set 序列化修复** (`_json_default`): 解决 `TypeError: set is not JSON serializable`，`types` 稳定输出为排序 list。
- [x] **消歧上下文自愈** (`src/resolver.py`): `ContextOverflowError` + 对半拆分递归重试 + 单实体候选截断兜底。
- [x] **并发抽取** (`scripts/run_extraction.py`): `ThreadPoolExecutor` + 全局锁（默认 1 串行，向后兼容），`_json_default`、`load_existing_graph` 类型恢复。
- [x] **max_tokens 注入**: 全部 LLM 调用路径（含 ollama 文本 `num_predict` 补齐）。
- [x] **provider 路由修复** (`src/wiki_linter.py`): 与 extractor 对齐。
- [x] **清理**: 两盘根目录孤儿 `llm_config.yaml`、I 盘 16 个 `tmp*.tmp` + fallback 备份、`Run_bat.txt`；H 盘合入 `run_extractor.bat`。

---

## 5. 重要文件索引

- `DESIGN.md`: 详细设计文档与参考文献
- `scripts/run_extraction.py`: 主流程入口 (9 步)
- `scripts/sync_feishu.py`: 飞书同步脚本
- `config/llm_config.yaml`: LLM 配置
- `config/feishu_config.yaml`: 飞书配置
