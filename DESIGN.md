# LLM Knowledge Graph Builder — 项目设计文档

> 融合知识图谱推理与 Karpathy LLM Wiki 理念的混合型知识库系统

---

## 一、设计思路

### 1.1 核心理念

本项目解决的核心问题是：**如何从非结构化文档中提取、组织并持久化知识？**

传统方案有两条路线：

- **RAG (检索增强生成)**：将文档分块 → 向量化 → 存入向量数据库 → 查询时检索相似片段
- **知识图谱 (KG)**：从文档中抽取实体和关系 → 构建图结构 → 支持图遍历与推理

每条路线都有其局限性：

- RAG 的向量检索基于"语义相似度"，容易遗漏精确的结构化关系，且每次查询都要重新推理
- 知识图谱是"黑盒"数据格式（JSON/GraphML），人类难以直接阅读和审计

### 1.2 Karpathy 的启示

2026 年 4 月，Andrej Karpathy 提出了 **"LLM Wiki"** 概念：

- 不用向量数据库，而是让 LLM 将原始文档**编译**为结构化的 Markdown Wiki
- 知识以人类可读的 `.md` 文件存储，支持 Git 版本控制
- LLM 定期运行 "Lint" 检查，自动发现矛盾并修复（自愈合）
- 核心隐喻：**知识应像代码一样被"编译"，而不是像数据一样被"检索"**

### 1.3 融合方案

本项目将 **知识图谱的推理能力** 与 **Karpathy Wiki 的可读性** 结合，并支持**增量更新**和**双向同步**：

```
原始文档 (含飞书/本地文件)
    │
    ▼
[信息抽取] LLM 从文本中提取三元组 (实体→关系→实体)
    │
    ▼
[图谱构建] NetworkX 构建有向图，支持图论分析
    │
    ▼
[推理增强] PageRank、社区发现、传递推理
    │
    ▼
[Wiki 编译] 将图谱"反编译"为 Markdown Wiki (Karpathy 风格)
    │
    ▼
[自愈合 Lint] 检测矛盾、孤儿节点、低置信度边并自动修复
    │
    ▼
[双向同步] Wiki 编辑 → 解析变更 → 反馈回图谱 (新增/删除关系、修改置信度)
    │
    ▼
输出: 机器可读图谱 + 人类可读 Wiki (Obsidian 双向同步)
```

**增量更新机制：**

```
首次运行 ──▶ 全量抽取 ──▶ 建立文件快照 (SHA256)
                                   │
后续运行 ──▶ 对比快照 ──▶ 仅处理新增/修改/删除的文件 ──▶ 合并三元组
```

**为什么两者都要？**

| 维度      | 知识图谱              | Markdown Wiki           |
| ------- | ----------------- | ----------------------- |
| **用途**  | 算法分析、图论计算         | 人类阅读、知识管理               |
| **查询**  | Cypher、图遍历        | Obsidian WikiLinks、全文搜索 |
| **分析**  | PageRank、中心度、社区发现 | 不适用                     |
| **可读性** | 低 (JSON/GraphML)  | 高 (纯文本 Markdown)        |
| **维护**  | 增量更新 (仅处理变更)      | 双向同步 (Wiki ↔ Graph)     |

---

## 二、项目实现

### 2.1 项目结构

```
knowledge-graph-builder/
├── config/
│   ├── llm_config.yaml          # LLM 连接配置 (provider, model, base_url)
│   ├── schema.json              # 实体/关系类型定义 (ontology)
│   ├── chunking_config.yaml     # 文档分块参数
│   └── feishu_config.yaml       # 飞书插件凭证配置
│
├── src/
│   ├── chunker.py               # 文档分块 (fixed / sliding_window / csv)
│   ├── extractor.py             # LLM 实体关系抽取 (lmstudio / ollama) + 抽取断点续跑 (CheckpointManager)
│   ├── graph_builder.py         # NetworkX 有向图构建
│   ├── relation_model.py        # 统一关系/多证据模型
│   ├── resolver.py              # 实体对齐与消歧 (Levenshtein + LLM)
│   ├── inferencer.py            # 图推理 (PageRank、社区、传递推理)
│   ├── querier.py               # 图查询接口 (路径查找、Cypher 导出)
│   ├── visualizer.py            # 可视化导出 (GraphML/GEXF/JSON)
│   ├── wiki_builder.py          # 维基编译器 (Graph → Markdown)
│   ├── wiki_linter.py           # 自愈合检查器
│   ├── wiki_sync.py             # [NEW] 双向同步 (Wiki → Graph)
│   └── incremental_tracker.py   # [NEW] 增量更新追踪器
│
├── data/
│   ├── raw/                     # 原始文档 (.md / .txt / .csv / .docx / .xlsx / .pptx / .pdf / feishu_images)
│   ├── chunks/                  # 分块后的文本
│   ├── triples/                 # 抽取的三元组 (JSON)
│   │   ├── incremental_state.json  # [NEW] 增量状态快照
│   │   └── extraction_checkpoint.json  # [NEW] 抽取断点续跑中间状态
│   ├── graphs/                  # 导出的图文件
│   └── wiki/                    # 人类可读知识库 (Markdown)
│
├── scripts/
│   ├── run_extraction.py        # 主流程入口 (支持增量 + 双向同步)
│   ├── run_inference.py         # 独立推理脚本
│   ├── sync_wiki_to_graph.py    # [NEW] Wiki 同步脚本 (独立运行)
│   ├── serve_webui.py           # Web UI 服务器 (Flask + D3.js 抽样视图 + sigma.js/WebGL 全量视图 + Canvas 2D 降级)
│   ├── visualize.sh             # 可视化启动脚本
│   └── sync_feishu.py           # 飞书知识库同步插件
│
├── notebooks/
│   └── explore_graph.ipynb      # Jupyter 探索分析
├── tests/
│   └── test_extractor.py        # 单元测试
├── requirements.txt
└── README.md
```

### 2.2 核心模块

#### 2.2.1 文档分块 (`chunker.py`)

- **固定长度分块**：按段落聚合，控制 chunk_size (默认 1500 词)
- **滑动窗口分块**：保留 overlap (默认 250 词)，避免切断语义
- **CSV 分块**：按行分块，每行转为 `行 N: 列名=值, ...` 格式
- **Office 分块**：`.docx` 按段落、`.xlsx` 按行（含 Sheet 名）、`.pptx` 按幻灯片、`.pdf` 按页
- **图片分块**：每张图片为一个 chunk，携带 `image_path` 字段供视觉模型处理
- 输出格式：`{"id", "source", "index", "text", "word_count"}`
- 支持文件类型：`.md`, `.txt`, `.csv`, `.docx`, `.xlsx`, `.pptx`, `.pdf`, 图片 (.png/.jpg/.jpeg/.webp/.bmp/.gif)

#### 2.2.2 实体关系抽取 (`extractor.py`)

- 支持 **LMStudio** 和 **Ollama** 两种本地 LLM provider
- 使用结构化 Prompt 引导 LLM 输出 JSON 数组
- **视觉模型支持**：通过 `config/llm_config.yaml` 中的 `vision_model` 字段配置（如 `qwen-vl-max`），自动对图片 chunk 调用多模态 API（base64 编码 + OpenAI 兼容格式 / Ollama images 字段）
- **抽取断点续跑**：`CheckpointManager` 类每完成一个 chunk 立即原子写入 checkpoint 文件，中断后下次运行自动跳过已完成部分（详见 2.2.13）
- 输出格式：`{"subject", "subject_type", "relation", "object", "object_type", "confidence", "source_text"}`
- 内置重试机制 (exponential backoff) 和置信度过滤

#### 2.2.3 实体对齐 (`resolver.py`)

- **第一层**：Levenshtein 相似度 (阈值 0.85)，合并拼写变体
- **第二层**：LLM 判断，处理语义等价但字面不同的实体
- 维护 `entity_map` 映射别名到规范名称

#### 2.2.4 图构建 (`graph_builder.py`)

- 使用 `networkx.DiGraph` 构建有向图
- 边属性：`relation`, `confidence`, `source_text`, `source_chunk`
- 节点属性：`types` (集合，支持多类型)
- 支持 GraphML、GEXF 和 JSON 导出

#### 2.2.5 推理分析 (`inferencer.py`)

- **路径发现**：`find_paths(source, target, max_depth)`
- **传递推理**：A→B→C ⇒ 推断 A `{R1}_VIA_{R2}` C（置信度 = min(conf₁, conf₂) × 0.8）
- **中心性计算**：Degree, PageRank, Betweenness
- **社区发现**：Clauset-Newman-Moore 贪心模块度优化 (`greedy_modularity_communities`)

#### 2.2.6 维基编译器 (`wiki_builder.py`)

- 遍历图节点，为每个实体生成独立的 Markdown 页面
- 页面结构：
  ```markdown
  ---
  title: 实体名称
  source: 主要来源文档
  sources:
    - 其他来源1
    - 其他来源2
  ---

  # 实体名称

  > [LLM 生成的摘要]

  ## 出向关系
  - **WORKS_FOR** → [[公司名]] (置信度: 0.95)

  ## 入向关系
  - **CREATED** ← [[创始人]] (置信度: 0.90)

  ## 统计
  - 出向连接数 / 入向连接数 / 总连接数
  ```
- **溯源功能**：通过 `chunk_to_source` 映射自动获取实体来源文档，写入 Frontmatter
- 生成 `index.md` 作为知识库目录，**按来源文档分组**（而非实体类型），方便追溯原始出处
- 使用 `[[WikiLinks]]` 格式，兼容 Obsidian / Logseq

#### 2.2.7 自愈合 Linter (`wiki_linter.py`)

检测并修复四类问题：

1. **孤儿实体**：度数为 0 的孤立节点 (warning)
2. **低置信度边**：confidence < 0.5 的关系 (info)
3. **矛盾关系**：同一实体对存在多种关系类型 (warning，LLM 自动裁决)
4. **缺失摘要**：Wiki 页面内容不完整 (info)

#### 2.2.8 增量更新追踪器 (`incremental_tracker.py`) — [NEW]

基于 SHA256 文件快照的增量处理机制：

**工作原理：**

1. 文件身份 `doc_id` 由 `data/raw/` 下规范化相对路径的哈希得到，不依赖 basename 或绝对路径
2. 每个 chunk 使用 `doc_id__类型_序号`，每条三元组使用稳定的 `triple_id`（文档、chunk、语义内容、重复序号）
3. 后续运行时对比内容哈希，识别新增、修改、删除、未变；状态仅保存 `doc_id → chunk_ids/triple_ids`
4. 修改/删除文件按稳定 ID 清理旧数据，不再使用可移位的数组下标
5. 配置指纹覆盖 prompt、Schema、分块、模型与影响输出的抽取参数；变化时全量重建
6. 旧版按绝对路径和 `triple_indices` 保存的状态自动迁移并补齐稳定 ID
7. 状态保存在 `data/triples/incremental_state.json`

#### 2.2.9 双向同步模块 (`wiki_sync.py`) — [NEW]

从 Wiki Markdown 页面的编辑反馈回知识图谱：

**工作原理：**

1. **关系/证据模型** — `relation_model.py` 定义边上的完整证据列表；`relation/confidence/source_text/source_chunk` 只是最高置信度证据的派生主字段
2. **解析** — 读取页面 Frontmatter、类型和关系/证据行（含稳定 `<!-- eid:... -->` 标记和来源 chunk）
3. **对比** — 图是唯一真相源：带 eid 的页面按证据逐条对比；旧版无 eid 行按关系组粗粒度对比，保留图中未展示的额外证据
4. **应用** — 只增删改对应证据；证据全部删除才删边，主字段由模型统一重算
5. **收敛** — 应用后按最终图重写受影响实体和所有关系对端页面，并刷新索引；下一轮同步应无差异
6. **页面断点** — `.wiki_checkpoint.json` 保存实体投影指纹，未变化页面不再调用 LLM，图谱变化时只重建受影响页面

**支持的编辑操作：**

| Wiki 编辑行为                          | 图谱变更   |
| ---------------------------------- | ------ |
| 添加 `- **REL** → [[目标]] (置信度: 0.9)` | 新增出向证据，双端页面刷新 |
| 添加 `- **REL** ← [[来源]] (置信度: 0.8)` | 新增入向证据，双端页面刷新 |
| 删除带 eid 的证据行 | 只删除该证据；最后一条证据删除后才移除边 |
| 修改带 eid 行的置信度 | 只更新对应证据 |
| 修改 `**类型**` 字段 | 更新节点类型并重写页面 |

#### 2.2.11 飞书同步插件 (`sync_feishu.py`)

针对企业知识库的自动化同步插件，支持将飞书 (Feishu/Lark) 知识库无缝转为本地 Markdown。

**设计思路：**

1. **API 优先**：通过飞书开放平台 API (`open.feishu.cn`) 获取结构化数据，而非网页抓取，保证稳定性。
2. **递归遍历**：自动从 `root_node` 开始，深度优先遍历知识库节点树。
3. **Markdown 转换**：将飞书的 Block 结构（标题、正文、列表、图片）转换为本项目可识别的 Markdown 格式。
4. **图片处理**：自动调用媒体下载 API 将图片保存至 `data/raw/feishu_images/`，并修正 Markdown 引用路径。

**支持元素：**

- **文本/公式**：完美支持文本和 LaTeX 格式公式。
- **图片**：自动下载并建立本地引用。
- **链接**：提取并保留文档内外部链接。

**注意事项：**

- 当前使用的 `gemma-4-e4b-it` 为纯文本模型，无法解析图片中的视觉信息。
- 如需完全解析图片内容，建议后续升级为多模态模型（如 Qwen-VL）。

#### 2.2.12 抽取断点续跑 (`extractor.py:CheckpointManager`) — [NEW]

抽取过程每完成一个 chunk 立即保存中间结果，中断后下次运行自动跳过已完成部分。

**工作原理：**

1. 启动抽取时创建 `CheckpointManager`，初始化 `data/triples/extraction_checkpoint.json`
2. 每完成一个 chunk 的 LLM 抽取，立即原子写入 checkpoint（`tempfile + os.replace`，防崩溃损坏）
3. checkpoint 绑定运行指纹与 chunk 清单（doc_id、内容哈希）；只有完全一致才复用已完成 chunk
4. 内容或配置变化会作废旧断点；部分 chunk 失败时保留断点且不注册该文档，重跑按稳定身份去重
5. 整条管线成功且没有失败 chunk 后才删除 checkpoint

**Checkpoint 文件格式：**

```json
{
  "version": 2,
  "created_at": "2026-12-27T18:00:00",
  "total_chunks": 500,
  "run_fingerprint": "sha256(config_fingerprint + manifest)",
  "manifest": {"doc_x__chunk_0": {"doc_id": "doc_x", "content_hash": "..."}},
  "processed": {"doc_x__chunk_0": [{"triple_id": "trp_...", "doc_id": "doc_x", "...": "..."}]}
}
```

**适用场景：**

- 大规模文档抽取（数百个 chunk），单次运行耗时数小时
- 网络不稳定或 LLM 服务偶发中断
- 增量模式下新增/修改文件较多时

### 2.3 主流程

```python
# scripts/run_extraction.py
[1/8] Chunking documents      → 分块处理 (增量模式仅处理变更文件)
[2/8] Extracting triples      → LLM 抽取三元组 (增量模式复用已有)
[3/8] Resolving entities      → 实体对齐消歧
[4/8] Building graph          → 构建 NetworkX 图
[5/8] Running inference       → 图推理分析
[6/8] Exporting visualization → 导出 GraphML/GEXF/JSON
[7/8] Compiling Wiki          → 生成 Markdown 知识库
[8/8] Running lint checks     → 自愈合检查与修复
[Sync] Wiki → Graph sync      → 双向同步 (可选，--sync-wiki)
```

### 2.10 向量检索与 RAG 混合层 (`vector_store.py`, `scripts/run_rag_search.py`) — [NEW]

对超出 LLM context window 的文档引入向量检索作为补充。

**架构：**

1. **向量索引构建**：抽取阶段将文档分块构建 TF-IDF 向量（零外部依赖），或通过 LLM Provider 的 embedding API
2. **RAG 上下文增强**：抽取每个 chunk 时，查询 top-3 语义相似 chunk 加入 LLM prompt，帮助跨文档关联
3. **混合搜索**：`scripts/run_rag_search.py` 支持向量搜索 + 图谱遍历 + 路径发现，可交互式查询

**后端方案：**

| 方案               | 依赖                                                      | 精度            |
| ---------------- | ------------------------------------------------------- | ------------- |
| TF-IDF (默认 / 降级) | numpy                                                   | 中等            |
| API Embedding    | DashScope `text-embedding-v3` / OpenAI 兼容 `/embeddings` | 高（1024 维语义向量） |

**使用方式：**

```bash
# 抽取时启用 RAG 增强
python scripts/run_extraction.py --rag

# 混合搜索（交互式）
python scripts/run_rag_search.py -i

# 一次查询
python scripts/run_rag_search.py "NPU RK3588" -k 5 --graph

# 重建向量索引
python scripts/run_rag_search.py --rebuild
```

**当前限制：**

- 向量索引首次需运行 `run_rag_search.py --rebuild`（或带 `--rag` 的抽取）生成 `data/chunks/vector_index.json`。
- API Embedding 在 `provider ∈ {lmstudio, openai, deepseek}` 或 `base_url` 含 `openai` / `dashscope` / `deepseek` 时启用。注意 **DeepSeek 账户无 `/embeddings` 端点**（chat 正常、embedding 路由 404），故 embedding 实际由 DashScope `text-embedding-v3`（复用 vision 凭证，1024 维）承载；未配置 `embedding` 段时降级为 TF-IDF。`build_index()` 已加批次/整体重试（2s→4s 指数退避，最多 3 次）与失败醒目告警，索引文件持久化 `backend` 字段（见 STATUS §1.15）。
- Web UI 「🔎 混合搜索」标签页与 `run_rag_search.py` 共用同一向量索引。

### 2.11 Schema 自动优化 (`schema_analyzer.py`) — [NEW]

根据文档内容利用 LLM 分析并自动优化 `config/schema.json`：

**工作流程：**

1. 读取 `data/raw/` 中**全部**文档，每种格式自动提取文本（`.md`/`.txt`/`.csv`/`.docx`/`.xlsx`/`.pptx`/`.pdf`/图片）
2. 按 `batch_max_chars=20000` 自动分批，每批内的文档样本结合当前 schema 构建 prompt
3. 逐批调用 LLM 分析是否需要新增/修改实体类型或关系类型，跨批次**去重合并**建议
4. 展示汇总 diff 给用户确认后写回 `config/schema.json`

**触发方式：**

- **自动提示**：检测到新增文件或 `--full` 全量重建时，交互式询问是否运行
- **手动运行**：`python scripts/run_extraction.py --schema-update`
- **非交互模式**：`python scripts/run_extraction.py --schema-update --yes`

### 2.12 技术栈更新

| 组件       | 选型                                                                               | 说明                 |
| -------- | -------------------------------------------------------------------------------- | ------------------ |
| **LLM**  | gemma-4-e4b-it (via LMStudio)                                                    | 本地部署，OpenAI 兼容 API |
| **图处理**  | NetworkX 3.0+                                                                    | 轻量级 Python 图库      |
| **文本处理** | PyYAML, python-Levenshtein                                                       | 配置解析与字符串相似度        |
| **可视化**  | Gephi, yEd, Obsidian；Web UI (D3.js 抽样视图 + sigma.js v2/WebGL 全量视图 + Canvas 2D 降级) | 图谱与知识库浏览           |
| **增量追踪** | SHA256 快照                                                                        | 文件级变更检测            |
| **双向同步** | Markdown 解析 + 图变更应用                                                              | Wiki ↔ Graph 双向更新  |


### 2.13 Web UI 可视化架构 (v1.13.0)

Web UI 内置**两条独立的可视化渲染路径**，分别服务于「快速抽样浏览」与「全量图谱审视」两个不同的使用场景：

#### 2.13.1 两条渲染路径

| 标签页 | 渲染技术 | 数据来源 | 规模 | 适用场景 |
|--------|---------|---------|------|---------|
| **🔗 图谱（D3 抽样视图）** | D3.js v7 (SVG) | `/api/graph-data`（默认抽样度数最高 500 节点） | ≤ 数千节点 | 交互探索、详情联动、社区/类型着色、多布局切换 |
| **🌐 WebGL 全量图谱** | sigma.js v2 + graphology (WebGL) | `/api/graph-full`（全量，无抽样） | 全部 ~11,672 节点 / 16,265 边 | 一眼纵览整张知识图谱 |

**降级策略**：当运行环境不支持 WebGL（远程桌面、虚拟机、集显等）时，WebGL 全量视图自动切换为 **Canvas 2D 渲染**（同样基于 D3 力导布局自绘，支持缩放/拖拽/聚焦/过滤/查找），保证任意环境都能查看全量图谱，不会黑屏。

#### 2.13.2 后端接口扩展

- **`/api/graph-full`**：返回完整图谱（节点含 `community` / `degree` / `type` 实体类别，边含 `confidence`），**不做抽样**，供 WebGL 全量视图使用。
- **`/api/ego/<path:name>?hops=N`**：以指定实体为起点做 BFS 邻域检索，返回其 N 跳子图，供「局部聚焦 / 高亮邻域」使用。
- **`community_map`**：后端预计算的社区划分（Louvain/模块度），随页面下发，前端据此着色。

#### 2.13.3 关键设计约束（来自实测踩坑）

1. **sigma 节点 `type` 是保留字**：sigma v2 用节点属性 `type` 表示**渲染程序名**（如 `circle` / `image`）。绝不能把业务实体类别（PRODUCT/ORG/…）写入 `type`，否则初始化会抛 `could not find a suitable program for node type "PRODUCT"!`。实体类别须另存字段（本项目用 `category`），渲染程序统一显式设为 `type: 'circle'`。着色一律走 `nodeReducer` / `edgeReducer`（从 `baseColor` 取色），直接改写 `color` 属性会被 sigma 忽略。
2. **相机坐标系是归一化 [0,1]**：图在初始化时被 `createNormalizationFunction` 归一化到 [0,1]，因此「定位到节点」必须用 `renderer.normalizationFunction(node)` 把节点原始坐标映射到 [0,1] 再传给 `camera.animate(...)`；「适配全图」直接 `camera.animatedReset()`（= `{x:.5,y:.5,ratio:1}`）。直接传原始坐标（±1000）会偏出屏幕。
3. **布局动画与拖拽互斥**：力导布局每帧覆盖节点 `x/y`，与 sigma 默认开启的节点拖拽（`enableDragNodes`）互斥，会造成渲染状态崩溃且不可恢复。布局期间关闭 `enableDragNodes`；布局循环 `step()` 包 `try/catch`，异常时优雅停止并复位状态；离开标签页触发 `wgLeave()` 销毁渲染器并复位，切回自动重建；另提供「重载」按钮作手动恢复入口。

### 2.14 WebGL 多布局 / 过渡动画 / 标签可读性 (v1.14.0)

#### 2.14.1 标签可读性（三个独立缺陷，同一诉求：白字在深色主题上必须清晰）

1. **选中节点标签不可见**：`nodeReducer` 把焦点节点染成纯白 `#ffffff`，与标签颜色（`labelColor: '#ffffff'`）同色，白字落在白色节点圆上完全消失。→ 焦点节点改用深蓝 `#4169a1`（白字对比度约 4.2:1，且与黑底 `#0b1021` 区分明显）；Canvas 2D 降级路径同步处理并给焦点节点加白色描边圈。
2. **普通节点标签不可见**：sigma 默认 `labelRenderer` 是无阴影纯白文字，白字落在浅色类型节点（`d3.schemeCategory10` 的黄/淡绿等）上不可读。→ 自定义 `labelRenderer`：白字 + 黑色阴影（`shadowBlur: 8`），与 sigma 自带 hover 标签风格一致。
3. **hover 飞行标签不可见**：sigma 内置 `hoverRenderer` 先填充**纯白圆角气泡**再画同样白色的文字（白字白底）。→ 自定义 `hoverRenderer`：透明背景 + 白字黑阴影，与普通标签视觉统一。

#### 2.14.2 多布局与平滑过渡动画

- **布局下拉框**（WebGL 控制栏）：力导向 / 圆形 / **同心圆** / 径向(中心/hub) / 网格 / 层级树 / **随机**。几何布局复用 P2 图谱页的 `applyLayout()` + `_compute*` 系列（`_computeConcentric` 按度数降序分圈层、圈数随 `∛N` 自适应；`_computeRandom` 随机打散）。
- **过渡动画 `wgRunAnim()`**：vendor sigma 未向页面暴露 `animateNodes`，自行实现等价效果——`requestAnimationFrame` 逐帧在起始/目标坐标间插值（easeInOutCubic，约 1.2s），WebGL 路径每帧写回 graphology `x/y` 并 `renderer.refresh()`，Canvas 降级路径直接改节点坐标 + 重绘；动画中切换布局自然接续（起始坐标取 graph 当前值），可随时取消；结束后同步 d3 模拟节点状态并解除 `fx/fy` 固定。
- **Gephi 式微调**：「扩张 / 收缩」走 `camera.animatedZoom`（关键：sigma 按节点 min/max 自动归一化，**整体缩放节点坐标会被归一化抵消**，必须用相机缩放；Canvas 降级路径以视口中心为锚缩放 `transform.k`）；「旋转」绕当前节点集 bbox 中心旋转坐标（归一化不抵消旋转），复用 `wgRunAnim` 做 400ms 平滑动画。

#### 2.14.3 Windows 编码兼容性（UTF-8 显式化）

Windows 上 `open()` 默认用 locale 编码（cp936/GBK），而项目全链路统一 UTF-8 读写，导致含中文的文件在读取时 `UnicodeDecodeError`：

- `tests/test_infra.py`：写 Wiki 测试页未指定编码（GBK 字节 vs UTF-8 读取）→ 显式 `encoding="utf-8"`。
- `scripts/serve_webui.py` / `scripts/sync_wiki_to_graph.py` / `scripts/run_rag_search.py`：读图谱 JSON / YAML 未指定编码，Windows 上必现崩溃（同步脚本直接退出）或静默空图（Web UI try/except 吞掉异常）→ 全部显式 `encoding="utf-8"`。

---

### 2.15 本地 LLM 适配与抽取吞吐调优 (v1.15.0)

以下为 I 盘上针对**本地 llama-server（Qwen3.6-35B-A3B GGUF）**部署做的调优记录。H 盘默认走云端 DeepSeek，但仍保留了其中的通用加固：

- **客户端可控并发**（`scripts/run_extraction.py`）：抽取主循环由纯串行 `for` 改为 `ThreadPoolExecutor`，并发路数读 `config/llm_config.yaml` 的 `extraction.concurrency`（默认 1 时完全保持原串行行为，向后兼容）；用锁保护 `all_triples` 累积、checkpoint 写盘与失败集。云端无需并发，保持默认串行即可。
- **生成上限**（`llm.max_tokens`）：注入到全部 LLM 请求 payload，防止个别长 chunk 无限生成触发 ReadTimeout。
- **单 chunk 三元组硬上限**（`extraction.max_triples_per_chunk`，默认 60）：配合 `source_text ≤ 20 字` 的 prompt 约束，从源头压低单 chunk 输出量，避免撞 `max_tokens` 被截断。
- **截断容错解析**（`src/extractor.py::_parse_json`）：响应被 `max_tokens` 截断时，回收已完整的顶层 JSON 对象（打印 `[WARN] 已回收 N 条`），绝不因半截 JSON 整块丢弃；完全无 JSON 时仍正确抛错。
- **消歧上下文自愈**（`src/resolver.py`）：新增 `ContextOverflowError`，批量消歧若触发服务端上下文超限（HTTP 400 `exceed_context_size_error`），自动对半拆分递归重试；单片仍超限则截断候选逐条兜底。
- **本地推理参数要点**（仅本地路线，详见 `config/llm_config_local.yaml`）：`llama-server` 需 `-c 65536 -np 2`（64k/2，单槽 32k，满足 schema 分析 ~26k token 批次；KV ≈ 5.0 GiB 可放 8GB 卡，128k/2 会 OOM），客户端 `extraction.concurrency: 2` 对齐；`timeout: 1800`、`max_tokens: 16384`。本地 GGUF 为纯文本权重，视觉与向量 embedding 走云端 DashScope。

#### 2.15.3 性能基线（本地路线参考，RTX 5060 8GB / Ryzen 5 7500F 6 核）

4 并发时总吞吐 ≈ 17 t/s（单 slot ≈ 4.33 t/s，瓶颈为共享 6 核 CPU 上的 MoE 专家层）；64k/2 配置下为 2 路并发。

### 2.16 Windows 文件锁鲁棒性 + 通用加固 (v1.16.0)

#### 2.16.2 Windows 瞬时文件锁 → 写盘点全加固

Windows 上 Defender 实时扫描 / 云盘同步 / 其他进程短暂独占会锁住产出文件，`open(w)` / `os.replace` 直写大文件时抛 `PermissionError: WinError 5` / `Errno 13`，管线往往在跑了几小时、最后一步落盘时功亏一篑。因此把全部关键写盘点改为抗锁原子写：

1. **`scripts/run_extraction.py::_atomic_write_json`**（统一 JSON 落盘）：同目录 `mkstemp` 临时文件 → 写入并 `fsync` → `os.replace` 原子替换；撞 `PermissionError` 时先清只读位（`chmod 0o666`）+ 尝试删除被占目标，仍失败立即改存 `.fallback_<rand>` 备用名保住数据；整体 8 次 × 1.5s 指数退避；任何路径失败都清理临时文件，数据绝不静默丢弃。
2. **`scripts/run_extraction.py::save_graph`**（图谱 JSON）：改用 `_atomic_write_json`。
3. **`src/graph_builder.py::save_graphml / save_gexf`**：`mkstemp` + `os.replace` 抗锁原子写。
4. **`src/schema_analyzer.py::update_schema`**：抗锁原子写 + `.fallback_<时间戳>` 兜底。
5. **chunk 落盘**（`scripts/run_extraction.py` [1/9] 分块写 `data/chunks/`）：同样改走 `_atomic_write_json`。

#### 2.16.3 set 序列化兜底 (`_json_default`)

图谱节点属性 `types` 在内存中为 `set`，GraphML/GEXF 原生支持，但 `json.dump` 不支持，实测崩溃复现：`TypeError: Object of type set is not JSON serializable`（当时 pipeline 已跑到建图最后一步）。`_atomic_write_json` 通过 `default=_json_default` 兜底：`set/frozenset → sorted list`、`tuple → list`、`bytes → utf-8`，其余转 str。产物 `knowledge_graph.json` 中 `types` 为确定性排序 list（可 diff、可往返还原为 set）。

#### 2.16.4 ollama 一致性修复

`src/extractor.py::_call_ollama`（文本）的 `options` 补上 `num_predict`（默认取 `llm.max_tokens`，缺省 4096），与 `_call_ollama_vision` 一致，防止 ollama provider 下无生成长度上限。

---

## 三、使用方法

### 3.1 快速开始

#### 安装

```bash
cd knowledge-graph-builder
pip install -r requirements.txt
```

#### 配置 LLM

编辑 `config/llm_config.yaml`：

```yaml
llm:
  provider: "lmstudio"
  model: "gemma-4-e4b-it"
  base_url: "http://192.168.3.70:1234/v1"
  api_key: "your-api-key"
  temperature: 0
  timeout: 120

extraction:
  confidence_threshold: 0.7
  max_retries: 3
  batch_size: 10
```

#### 准备数据

将原始文档放入 `data/raw/` 目录（支持 `.md`, `.txt`, `.csv`, `.docx`, `.xlsx`, `.pptx`, `.pdf` 及图片文件）：

```bash
cp ~/my-research-paper.md data/raw/
```

#### 运行

```bash
# 增量模式 (默认，首次自动全量)
python scripts/run_extraction.py

# 强制全量重建
python scripts/run_extraction.py --full

# 包含 Wiki 双向同步
python scripts/run_extraction.py --sync-wiki

# 仅同步 Wiki 编辑，跳过文档抽取
python scripts/run_extraction.py --wiki-only
```

### 3.2 查看结果

#### 机器可读图谱

```
data/graphs/
├── knowledge_graph.graphml    → Gephi / yEd / Neo4j
├── knowledge_graph.gexf       → Gephi
├── knowledge_graph.json       → 自定义可视化
└── insights.json              → 分析洞察
```

#### 人类可读 Wiki

```
data/wiki/
├── index.md                   → 知识库目录 (按来源文档分组，Obsidian 打开)
├── wiki_stats.json            → 统计信息
├── lint_report.json           → 自检报告
└── entities/
    ├── Andrej_Karpathy.md     → 实体页面 (含 Frontmatter 溯源信息)
    └── Tesla.md
```

**溯源功能**：
- 每个实体页面顶部包含 YAML Frontmatter，标注来源文档（`source:` 字段）
- `index.md` 按**来源文档**分组（如 `## 来源: sample.md`），方便追溯原始出处
- 在 Obsidian 中可使用 `source:` 属性进行筛选和排序

打开 `data/wiki/index.md` 即可用 Obsidian 浏览知识库。

### 3.3 独立 Wiki 同步

在 Obsidian 中编辑实体页面后，将变更同步回图谱：

```bash
# 全量同步所有 Wiki 页面
python scripts/sync_wiki_to_graph.py

# 仅同步指定实体
python scripts/sync_wiki_to_graph.py --entity "RK3588"

# 预览变更但不实际修改图谱
python scripts/sync_wiki_to_graph.py --dry-run
```

### 3.4 独立推理

```bash
# 完整分析
python scripts/run_inference.py --insights

# 查找两实体间路径
python scripts/run_inference.py --find-paths "Elon Musk" "Tesla"

# 仅计算中心性
python scripts/run_inference.py --centrality

# 仅查找社区
python scripts/run_inference.py --communities
```

### 3.5 Jupyter 探索

```bash
cd notebooks
jupyter notebook explore_graph.ipynb
```

包含：统计概览、中心性分析、社区可视化、图布局渲染、Cypher 导出。

### 3.6 单元测试

```bash
python -m pytest tests/ -v
```

覆盖：分块功能、实体相似度、同名合并、不同名区分。

### 3.7 自定义 Schema

编辑 `config/schema.json` 添加领域特定的实体和关系类型：

```json
{
  "entities": [
    {"type": "PERSON", "label": "人物", "description": "..."},
    {"type": "TECHNOLOGY", "label": "技术", "description": "..."}
  ],
  "relations": [
    {"type": "INVENTED", "label": "发明", "valid_subject": ["PERSON"], "valid_object": ["TECHNOLOGY"]}
  ]
}
```

### 3.8 飞书文档同步 (Feishu Sync)

通过飞书同步插件，可自动将云端知识库拉取到本地进行处理。

**步骤：**

1.  **获取凭证**：
    在 [飞书开放平台](https://open.feishu.cn/) 创建应用，获取 `App ID` 和 `App Secret`。
2.  **配置权限**：
    为应用添加以下权限：`wiki:wiki:readonly`, `docx:document:readonly`, `drive:drive:readonly`。
3.  **填写配置**：
    编辑 `config/feishu_config.yaml`：
    ```yaml
    feishu:
      app_id: "cli_xxxx"
      app_secret: "xxxx"
      space_id: "69xxx" # 知识库 URL 中 /wiki/space/ 后的部分
    ```
4.  **执行同步**：
    ```bash
    python scripts/sync_feishu.py
    ```
5.  **构建图谱**：
    同步后的文档将自动存入 `data/raw/`，直接运行主流程即可：
    ```bash
    python scripts/run_extraction.py
    ```

---

## 四、参考文献与出处

### 4.1 Karpathy LLM Wiki 原始出处

| 来源 | 日期 | 关键内容 |
|------|------|---------|
| **Andrej Karpathy GitHub Gist** | 2026-04-03 | 首次提出 "LLM Wiki" 概念，描述三文件夹架构 (`raw/`, `articles/`, `schema`) |
| **Karpathy Context Patterns** | 2026 | contextpatterns.com — "Context engineering is the delicate art of filling the context window" |
| **Karpathy X/Twitter** | 2026-04-03 | 描述个人研究记忆管理系统，称其为 "hacky collection of scripts" |

### 4.2 二手分析与解读

| 来源 | 日期 | 要点 |
|------|------|------|
| **VentureBeat** | 2026-04 | 标题 "Karpathy bypasses RAG"，引发行业争论 |
| **Atlan: LLM Wiki vs RAG** | 2026-04-07 | compile-time vs query-time knowledge assembly；50k-100k tokens 为分界线 |
| **Archyde: Beyond RAG** | 2026-04-04 | "编译器"隐喻；self-healing linting；SFT 终局 |
| **MindStudio: Compiler Analogy** | 2026-04-07 | 类比源代码→编译→机器码，LLM 将原始文档→编译→结构化知识 |
| **Proudfrog** | 2026-04-04 | ~100 篇文章 / 40 万词规模下的实证效果；Links beat embeddings |
| **Denser.ai** | 2026-04-16 | "Compile once, query many"；hybrid retrieval 企业落地方案 |
| **Decode The Future** | 2026-04-13 | 3-layer pattern；L1 cache 隐喻；scale ceiling 分析 |
| **NewClawTimes** | 2026-04-05 | Agent memory design；context-limit reset 问题 |


### 4.3 核心观点摘录

#### Karpathy 的核心隐喻：知识即编译代码
> Standard RAG is like cooking from scratch every time you're hungry. A compiled knowledge base is like meal prepping once and reheating.
> — MindStudio, 2026-04-07

#### 向量检索的局限性
> Vector search is a blunt instrument. It relies on semantic similarity, which often misses the precise, structural relationships required for complex engineering.
> — Archyde, 2026-04-04

#### 规模阈值
> The 50,000–100,000 token threshold is where the wiki approach stops working reliably. Beyond that, you need semantic search — there is no shortcut around information-theoretic limits of context windows.
> — Decode The Future, 2026-04-13

#### Links vs Embeddings
> You can follow a link. You cannot follow a vector.
> — Proudfrog, 2026-04-04

#### 自愈合的价值
> The LLM "lints" the files, correcting contradictions and updating summaries as the project grows. This approach solves the "Lost in the Middle" phenomenon.
> — Archyde, 2026-04-04

#### 混合方案的未来
> The strongest approach for mid-scale use cases is a hybrid: a compiled wiki for stable core knowledge, plus RAG for dynamic or overflow content.
> — Decode The Future, 2026-04-13

### 4.4 传统参考资料

| 来源 | 链接 |
|------|------|
| Microsoft GraphRAG | https://github.com/microsoft/graphrag |
| Neo4j LLM Integration | https://neo4j.com/docs/cypher-chatgpt/ |
| LangChain Knowledge Graph | https://python.langchain.com/docs/use_cases/graph/ |

---

## 五、设计决策记录

### 5.1 为什么选择 NetworkX 而非 Neo4j？

- **轻量级**：无需安装和运行外部数据库服务
- **Python 原生**：与 LLM 调用无缝集成
- **适合原型**：快速迭代，易于调试
- **可扩展**：后续可导出为 GraphML 导入 Neo4j

### 5.2 为什么保留三元组抽取而非直接生成 Wiki？

- **两阶段解耦**：抽取阶段确保事实准确性，编译阶段负责可读性
- **可追溯**：每条关系都保留 `source_chunk` 和 `source_text` 溯源
- **可复用**：图谱可用于算法分析，Wiki 用于人类阅读

### 5.3 LLM 在流程中的四次使用

| 阶段 | 用途 | 温度 |
|------|------|------|
| **抽取** | 从文本中提取三元组 | 0 |
| **消歧** | 判断实体是否同指 | 0 |
| **摘要** | 为实体生成一句话简介 | 0.3 |
| **Lint** | 裁决矛盾关系 | 0 |

### 5.4 Wiki 格式的选择

选用 Obsidian 兼容的 `[[WikiLinks]]` 格式：
- **零锁定**：纯 Markdown 文本，不依赖任何专有格式
- **生态丰富**：Obsidian / Logseq / Foam / Docusaurus 均可打开
- **版本控制友好**：`git diff` 可以直接查看知识变更

### 5.5 为什么实现双向同步？

传统知识图谱流程是单向的：文档 → 抽取 → 图谱 → Wiki。用户无法直接修改图谱。
通过双向同步：
- 用户在 Obsidian 中编辑 Wiki 页面即可调整知识（增删关系、修改置信度）
- 同步后变更自动反馈到图谱，无需重新跑 LLM 抽取
- 形成"图谱生成 Wiki → 用户编辑 Wiki → 同步回图谱"的闭环

---

## 六、局限性与改进方向

### 6.1 当前局限

1. **批量性能**：每个实体独立调用 LLM 生成摘要，大规模图谱速度较慢
2. **Wiki 编辑限制**：仅支持关系行格式编辑（添加/删除/修改置信度），不支持自然语言编辑

### 6.2 改进方向

- [ ] **异步批量**：使用 LLM batch API 并行生成 Wiki 页面
- [x] **RAG 混合层**：对超出 context window 的文档引入向量检索作为补充（TF-IDF / API Embedding 双后端）
- [x] **Web UI**：`scripts/serve_webui.py` — Flask + D3.js 轻量级界面，支持浏览、搜索、编辑、图可视化、双向同步；新增 **WebGL 全量图谱视图**（sigma.js v2 + graphology，渲染全部约 11,672 节点 / 16,265 边）、社区/类型双模式着色、局部聚焦（ego 网络）、多布局切换，并在无 WebGL 环境下自动降级 Canvas 2D
- [x] **多模态增强**：集成视觉模型解析图片中的图表与手写笔记（`src/chunker.py` 图片分块 + `src/extractor.py` 视觉 LLM 调用）
- [ ] **自然语言 Wiki 编辑**：支持用户在 Wiki 中用自然语言描述变更，自动解析为图谱操作

---

*文档版本: v1.14.0*
*最后更新: 2026-08-05*
