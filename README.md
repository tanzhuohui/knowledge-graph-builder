# LLM Knowledge Graph Builder

> 项目版本: v1.16.0 | 最后更新: 2026-08-22

基于大语言模型的知识图谱构建工具。从文档中自动抽取实体和关系，构建结构化知识图谱，并自动编译为可读的 Markdown Wiki。支持**增量更新**和**双向同步**（Obsidian ↔ Graph）。

## v1.16.0 更新亮点 (2026-08-22)

- **本地大模型可选支持**：提供 `config/llm_config_local.yaml` 本地推理模板（Qwen3.6-35B GGUF，64k 上下文 / 2 路并发，llama-server OpenAI 兼容），切换方法与前提详见该文件头注释。默认仍走云端 DeepSeek（`config/llm_config.yaml`）。
- **Windows 文件锁鲁棒性**：4 处写盘点（抽取 json、图谱 graphml/gexf/json、schema、chunk）全部改为「临时文件 + `os.replace` + 指数退避重试」；撞 `WinError 5` 时清只读位/删目标，仍被占用则改存 `.fallback_*` 备用名，数据绝不静默丢失。
- **截断容错解析**：`src/extractor.py::_parse_json` 在响应被 `max_tokens` 截断时回收已完整的顶层 JSON 对象，绝不因半截 JSON 整块丢弃。
- **set 序列化修复**：`json.dump` 增加 `_json_default` 兜底，节点 `types` 集合稳定输出为排序 list，修复 `TypeError: set is not JSON serializable`。

## 快速开始

### 1. 安装依赖

推荐使用一键环境脚本（自动检测可用 Python、创建/修复 `.venv`、安装 `requirements-dev.txt` 并运行测试自检）：

```bat
setup_env.bat
```

```bash
bash setup_env.sh
```

手工安装运行时依赖：

```bash
pip install -r requirements.txt
```

需要运行测试时安装 `requirements-dev.txt`（含 pytest）。

### 2. 配置 LLM

先复制脱敏模板，生成本地配置（`config/llm_config.yaml` 已被忽略，不会提交到 Git）：

```bash
cp config/llm_config.example.yaml config/llm_config.yaml
```

再编辑 `config/llm_config.yaml`，将 `YOUR_*` 占位符替换为你的 LLM 连接信息，例如：

```yaml
llm:
  provider: "lmstudio"
  model: "gemma-4-e4b-it"
  base_url: "http://127.0.0.1:1234/v1"
```

请勿把真实 API Key 写入模板或任何被 Git 跟踪的文件。

### 3. 运行

```bash
# 增量模式 (默认，首次自动全量)
python scripts/run_extraction.py

# 强制全量重建
python scripts/run_extraction.py --full

# 包含 Wiki 双向同步
python scripts/run_extraction.py --sync-wiki

# 仅同步 Wiki 编辑
python scripts/run_extraction.py --wiki-only
```

### 4. 查看结果

**机器可读图谱** 位于 `data/graphs/`：
- **GraphML** (.graphml) → Gephi / yEd / Neo4j
- **GEXF** (.gexf) → Gephi
- **JSON** (.json) → 自定义可视化

**人类可读 Wiki** 位于 `data/wiki/`：
- **index.md** → 知识库目录，支持 Obsidian/Logseq WikiLinks
- **entities/*.md** → 每个实体的独立页面，含关系溯源

## 项目结构

```
knowledge-graph-builder/
├── config/
│   ├── llm_config.example.yaml  # LLM 配置模板（可提交）
│   ├── llm_config.yaml          # LLM 本地配置（已忽略，含密钥）
│   ├── schema.example.json      # Schema 模板（可提交）
│   ├── schema.json              # 本地演化 Schema（已忽略）
│   └── chunking_config.yaml     # 分块参数
├── src/
│   ├── chunker.py               # 文档分块
│   ├── extractor.py             # LLM 实体关系抽取
│   ├── graph_builder.py         # NetworkX 图构建
│   ├── relation_model.py        # 统一关系/多证据模型与主字段派生
│   ├── resolver.py              # 实体对齐与消歧
│   ├── inferencer.py            # 图推理分析
│   ├── querier.py               # 图查询接口
│   ├── visualizer.py            # 可视化导出
│   ├── wiki_builder.py          # 维基编译器 (Graph → Markdown)
│   ├── wiki_linter.py           # 自愈合检查器
│   ├── wiki_sync.py             # [NEW] 双向同步 (Wiki → Graph)
│   └── incremental_tracker.py   # [NEW] 增量更新追踪器
├── data/
│   ├── raw/                     # 放入原始文档 (.md / .txt / .csv / .docx / .xlsx / .pptx / .pdf)
│   ├── chunks/                  # 分块输出
│   ├── triples/                 # 抽取的三元组
│   │   ├── all_triples.json        # 通过置信度阈值的三元组（进入图谱）
│   │   ├── low_confidence.json     # 低于置信度阈值的三元组（不再静默丢弃，供人工复核）
│   │   ├── resolved_triples.json   # 实体消歧后三元组
│   │   ├── incremental_state.json  # 增量状态快照
│   │   ├── extraction_checkpoint.json  # 抽取断点续跑中间状态
│   │   └── _disambig_cache.json      # [NEW] 实体消歧可续跑缓存（按模型隔离）
│   ├── graphs/                  # 最终图谱文件
│   └── wiki/                    # 人类可读知识库 (Markdown)
├── scripts/
│   ├── run_extraction.py        # 主流程入口 (支持增量 + 双向同步)
│   ├── run_inference.py         # 独立推理脚本
│   ├── sync_wiki_to_graph.py    # [NEW] Wiki 同步脚本
│   ├── serve_webui.py           # Web UI 服务器 (Flask + D3.js 抽样视图 + sigma.js/WebGL 全量视图)
│   ├── run_rag_search.py        # [NEW] 混合搜索 (向量+图谱)
│   ├── visualize.sh             # 可视化启动脚本
│   ├── sync_feishu.py           # 飞书知识库同步插件
│   └── run_webui.bat            # Windows 一键启动 (默认优先用 .venv 虚拟环境)
├── notebooks/
│   └── explore_graph.ipynb      # Jupyter 探索分析
├── tests/
│   └── test_extractor.py        # 单元测试
├── requirements.txt
└── README.md
```

## 支持的 LLM

`provider` 字段决定调用方式，规则如下：

- **`ollama`** → 走 Ollama 原生 `/api/generate` 端点（本地 Ollama）。
- **其余任意值**（`lmstudio` / `openai` / `dashscope` / 自定义名称）→ 一律当作 **OpenAI 兼容** 端点，走 `/chat/completions`。所以 LMStudio、vLLM、DashScope 兼容模式、OpenAI 官方 API 等都可直接填，只需改 `base_url` 和 `model`。

| Provider | `provider` 值 | `base_url` 示例 |
|----------|--------------|----------------|
| Ollama (本地) | `ollama` | `http://localhost:11434` |
| LMStudio (本地) | `lmstudio` | `http://192.168.3.70:1234/v1` |
| OpenAI 官方 | `openai` | `https://api.openai.com` |
| 阿里云百炼 / DashScope 兼容 | `dashscope` | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 任意 OpenAI 兼容端点 | 任意非 `ollama` 值 | 修改 `base_url` 和 `model` 即可 |

## Markdown Wiki (Karpathy 风格)

本项目在图谱构建后，会自动将知识编译为 **人类可读的 Markdown Wiki**：

- **每个实体一个页面**: 包含溯源 Frontmatter（`source:` 字段）、摘要、关系列表
- **按来源分组索引**: `index.md` 按原始文档来源分组，方便追溯出处
- **WikiLinks 导航**: `[[实体名]]` 格式，兼容 Obsidian / Logseq
- **自愈合 Lint**: 自动检测孤儿实体、矛盾关系、低置信度边
- **零基础设施**: 纯文本文件，可用 Git 版本控制

### 实体页面示例
```markdown
---
title: 大模型
source: sample.md
---

# 大模型
**类型**: CONCEPT
> ...
```

### 索引结构
```markdown
## 来源: sample.md
- [[大模型|大模型]]
- ...

## 来源: rk3588-npu-guide.md
- [[RK3588 NPU|RK3588 NPU]]
- ...
```

## 增量更新

默认启用增量模式，仅处理新增或修改的文档：

```bash
# 首次运行 — 全量抽取，建立文件快照
python scripts/run_extraction.py

# 后续运行 — 仅处理变更文件，复用已有三元组
python scripts/run_extraction.py

# 强制全量重建 (忽略快照)
python scripts/run_extraction.py --full
```

**工作原理：**
1. `doc_id` 由文件在 `data/raw/` 下的规范化相对路径哈希得到；不同子目录中的同名文件不会碰撞
2. 每个 chunk 使用 `doc_id__类型_序号` 作为稳定 ID，每条三元组使用基于文档、chunk、语义内容和重复序号的稳定 `triple_id`
3. 文件内容 SHA256 决定新增/修改/删除/未变；状态只保存 `doc_id → chunk_ids/triple_ids`，不再使用数组下标
4. 删除或修改文档时按 `doc_id`/`triple_id` 清理旧数据，不会因其他文件增删导致下标移位而误删
5. 增量配置指纹覆盖 prompt 版本、Schema、分块配置、模型/视觉/embedding 模型与影响输出的抽取参数；指纹变化会触发全量重建
6. 旧版按绝对路径与 `triple_indices` 保存的状态会自动迁移并补齐稳定身份
7. 状态保存在 `data/triples/incremental_state.json`

## 抽取断点续跑

抽取过程（Step 2）每完成一个 chunk 立即保存中间结果。如果中途断开（网络中断、LLM 服务重启等），下次运行自动从断点恢复，无需重新抽取已完成的部分。

**工作原理：**
1. 每完成一个 chunk，立即原子写入 `data/triples/extraction_checkpoint.json`
2. Checkpoint 绑定完整运行指纹（配置指纹 + 每个 chunk 的 `doc_id`/内容哈希清单）；只有清单与运行指纹完全一致才复用进度
3. 内容、分块配置、Schema、模型或 prompt 任一变化都会使旧断点作废并重新抽取
4. 单个 chunk 失败时保留断点且该文档不注册；重跑按稳定身份去重，不会重复追加已成功结果
5. 只有整条管线成功完成且没有失败 chunk 时才删除 checkpoint

**示例输出：**
```
[2/9] Extracting entity-relation triples...
  Found checkpoint: 150/500 chunks done, resuming...
  Extracting chunk 1/350: doc_xxx__chunk_150
```

## 实体消歧可续跑 (Disambiguation Cache)

实体消歧（Step 3）最贵的 LLM 调用现在支持**分片 + 可续跑缓存**，避免一次性把数千个待裁决实体塞进单个请求导致超时，且崩溃/重跑不重复消耗算力。

**工作原理：**
1. 待消歧实体按 `llm.disambig_chunk_size`（默认 60）切片，每片一次小 LLM 请求
2. 每片处理完即原子写入 `data/triples/_disambig_cache.json`（结构 `{"model": ..., "decisions": {name: canonical}}`）
3. 中断后再次运行，已裁决实体直接复用，仅对未完成的分片发 LLM 请求
4. 缓存按 `llm.model` 隔离；更换模型自动失效，同模型 + 同三元组可安全复用

**配置项（`config/llm_config.yaml`）：**
```yaml
llm:
  timeout: 600            # 现在会被真正读取（之前硬编码 30s 导致超时）
  disambig_chunk_size: 60  # 每片实体数，按需调小（如 30）以进一步缩短单请求耗时
```

**示例输出：**
```
[3/9] Resolving entities...
    Resolving entities: DONE 12361/12361  unique_entities=12361  ambiguous=6901  merged_aliases=1898
    Batch disambiguating 6901 ambiguous entities via LLM...
    Disambiguation cache: 6800/6901 reused, 101 need LLM
    Disambiguating: 6901/6901 (100%)
```

**续跑语义说明：**
- **LLM 消歧（最贵）**：真·续跑，粒度每 60 实体一片，已完成的片全部保留在磁盘缓存。
- **本地实体解析（免费）**：每次重跑会重新计算 12361 个名字的本地映射，但这是纯本地 Levenshtein 相似度、不调 API、不产生费用。
- **输出文件**：`resolved_triples.json` 只在整步成功时才一次性写出，中断不会产生半截脏文件。

**强制重新消歧**：删除 `data/triples/_disambig_cache.json` 即可（例如想忽略缓存用新模型重算）。

## Web UI 浏览与编辑

启动轻量级 Web 界面浏览和编辑知识图谱：

> 结构已拆分：`scripts/serve_webui.py` 仅保留 CLI；Flask 应用在 `src/webui/app.py`，图谱存取/原子保存在 `src/webui/graph_store.py`，HTML/CSS/JS 位于 `scripts/static/`。

```bash
# 启动 Web UI (默认 http://127.0.0.1:5050)
python scripts/serve_webui.py

# 允许局域网访问（务必设置 --token，否则同网段可任意修改图谱）
python scripts/serve_webui.py --host 0.0.0.0 --port 5050 --token 你的强令牌
# 首次在浏览器打开后，于登录页输入令牌；令牌不会进入 URL 或访问日志
# 或用 Windows 一键启动脚本（自动优先使用 .venv 虚拟环境）
run_webui.bat
```

### 功能

- **📊 概览**: 图谱统计（节点数、边数、密度、平均度数）
- **📄 详情/编辑**: 
  - 查看实体的出向/入向关系及置信度
  - 添加/删除/修改出向与入向关系，保留已有边的来源文本和 source_chunk
  - 修改实体类型和置信度
  - 同步 Wiki 编辑（双向同步）
  - 删除实体
- **🔗 图谱（D3 抽样视图）**: 基于 D3.js 的力导向图，支持拖拽、缩放、社区着色与过滤面板（按社区 / 实体类型 / 最小度数过滤），并提供力导向 / 环形 / 网格 / 径向 / 树形多种布局切换。默认抽样度数最高的 500 个节点。
- **🌐 WebGL 全量图谱（sigma.js）**: 基于 sigma.js v2 + graphology 的 WebGL 渲染，一次性绘制**全部约 11,672 个节点 / 16,265 条边**（无缝抽样），支持：
  - 社区 / 实体类型双模式着色
  - 局部聚焦：输入实体后高亮其邻域（ego 网络），其余节点淡出
  - 名称搜索并自动居中到目标节点
  - 按社区 / 类型 / 最小度数过滤
  - **多布局切换**：力导向（点「运行布局」动态模拟）/ 圆形 / 同心圆 / 径向(中心/hub) / 网格 / 层级树 / 随机，切换时节点**平滑过渡动画**（约 1.2s，easeInOutCubic）
  - **Gephi 式微调**：「扩张 / 收缩」相机缩放、「旋转」绕中心旋转
  - 「适配视图」一键全图居中、「重载」异常后一键恢复
  - **Canvas 2D 自动降级**：当运行环境不支持 WebGL（如远程桌面 / 虚拟机 / 集显）时，自动切换为 Canvas 2D 渲染，保证任意环境都能查看全量图谱（布局切换与动画同样可用）
- **🔎 混合搜索**: 向量搜索文档分块 + 图谱实体匹配
- **🔍 搜索**: 按名称搜索实体，按类型过滤

### 安全与性能提示

- **默认鉴权**：所有 `/api/*` 接口（除登录接口）都要求认证。默认仅本机监听时会自动生成随机令牌并给浏览器设置 `HttpOnly + SameSite=Strict` 会话 Cookie；直接调用 API 请使用 `Authorization: Bearer <token>` 或 `X-Access-Token`。令牌不再通过 URL 查询参数传递。
- **CSRF 防护**：使用 Cookie 的写请求还必须带 `X-Requested-With: XMLHttpRequest`，且 `Origin` / `Sec-Fetch-Site` 必须是同源；缺失或跨站时返回 `403`。写操作采用图谱深拷贝事务：校验、修改并成功落盘后才替换内存图，失败不会污染当前状态。
- **局域网暴露**：`--host` 为非本机地址时必须显式设置至少 8 位的 `--token`，否则拒绝启动；`--debug` 也不允许与非本机监听同时使用。登录页通过请求体提交令牌。局域网请配合反向代理 HTTPS，避免令牌在明文 HTTP 中传输。
- **大图谱抽样 vs 全量渲染**：`/api/graph-data` 默认只返回度数最高的 500 个节点及其边（避免一次性向浏览器灌入超大图谱导致卡死），前端会提示并可一键「加载全部」。可用 `?limit=N&sample=0` 调整。若需**一次性查看整张图谱**，请使用「🌐 WebGL 全量」标签页——它走独立的 `/api/graph-full` 接口，渲染全部约 11,672 节点 / 16,265 边，无需抽样。

## Wiki 双向同步 (Wiki ↔ Graph)

在 Obsidian 中编辑 Wiki 实体页面后，可将变更同步回知识图谱：

**唯一真相源是图谱本身**：每条有向边持有完整的 `relations` 证据列表（关系类型、置信度、原文、来源 chunk、稳定 `evidence_id`），顶层主关系字段只是最高置信度证据的派生投影。Wiki 页面是图的投影，不再反向决定隐藏证据是否存在。

### 支持的操作

| Wiki 编辑行为 | 图谱变更 |
|-------------|---------|
| 添加 `- **关系名** → [[目标实体]] (置信度: 0.9)` | 新增出向边 |
| 添加 `- **关系名** ← [[来源实体]] (置信度: 0.8)` | 新增入向边 |
| 删除带 `<!-- eid:... -->` 的证据行 | 只删除该证据；该关系证据全部删完才删除边 |
| 删除旧版无 eid 的关系行 | 旧版粗粒度编辑：保留图中未展示的证据，仅在置信度不同则更新最高置信度证据 |
| 修改带 eid 行的置信度数值 | 只更新对应证据的置信度 |
| 修改关系或端点（带 eid） | 移除旧证据并在新关系/端点下新增证据 |
| 修改 `**类型**` 字段 | 更新节点类型 |

同步应用到图后，会立即按最终图谱重写**受影响的源页面和关系对端页面**；因此 A 页删除关系不会被 B 页旧内容在下一轮同步中“复活”。页面断点使用实体投影指纹：未变化页面跳过，图谱关系/证据/来源变化时才重新生成。

### 使用方式

```bash
# 方式 1: 在主流程中同时同步
python scripts/run_extraction.py --sync-wiki

# 方式 2: 仅同步 Wiki（不跑抽取管线）
python scripts/run_extraction.py --wiki-only

# 方式 3: 独立运行同步脚本
python scripts/sync_wiki_to_graph.py

# 方式 4: 仅同步指定实体
python scripts/sync_wiki_to_graph.py --entity "RK3588"

# 预览变更但不实际修改图谱
python scripts/sync_wiki_to_graph.py --dry-run
```

## CSV 文档支持

本项目支持直接处理 CSV 格式文档，自动将其转换为知识图谱：

- **自动识别**: 将 `.csv` 文件放入 `data/raw/` 目录即可自动处理
- **按行分块**: CSV 每行转为一个文本块，格式为 `行 N: 列名=值, ...`
- **完整流程**: CSV → 分块 → LLM 抽取三元组 → 图谱构建 → Wiki 生成

### CSV 处理示例
```csv
人物,公司,职位,地点
张三,腾讯,工程师,深圳
李四,阿里巴巴,产品经理,杭州
```

处理后的 chunk 格式：
```
行 1: 人物=张三, 公司=腾讯, 职位=工程师, 地点=深圳
```

### 使用方法
```bash
# 1. 将 CSV 文件放入 raw 目录
cp your_data.csv data/raw/

# 2. 运行完整流程
python scripts/run_extraction.py
```

## Office 文档支持

本项目支持直接处理 Microsoft Office 格式文档：

- **Word (.docx)**: 按段落提取文本，自动分块
- **Excel (.xlsx)**: 每行转为一个文本块，格式为 `Sheet=名称, 行 N: 列名=值, ...`
- **PowerPoint (.pptx)**: 每张幻灯片为一个 chunk
- **PDF (.pdf)**: 按页提取文本，每页为一个 chunk

### 使用方法

```bash
# 放入 raw 目录即可自动识别
cp report.docx data/raw/
cp data.xlsx  data/raw/
cp slides.pptx data/raw/

python scripts/run_extraction.py
```

## 多模态支持 (图片/截图/图表)

本项目支持直接处理图片文件，利用视觉语言模型（如 Qwen-VL）自动解析截图、架构图和图表中的实体和关系：

- **支持的格式**: `.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.gif`
- **每张图片** 为一个独立 chunk，传递给视觉模型分析
- **视觉模型**: 通过 `llm_config.yaml` 中的 `vision_model` 字段配置（如 `qwen-vl-max`）
- **RAG 增强**: 图片 chunk 同样支持向量检索上下文补充

### 使用方法

```bash
# 将图片放入 data/raw/ 目录
cp architecture_diagram.png data/raw/
cp screenshot.jpg data/raw/

python scripts/run_extraction.py
```

## Schema 自动优化

本项目支持根据文档内容利用 LLM 自动分析和优化实体/关系类型定义：

- **全量采样**：读取 `data/raw/` 中所有文档（含 Office、图片），按 `batch_max_chars` 自动分批
- **跨批次去重**：多批次 LLM 调用结果自动去重合并
- **交互式流程**：检测到新增文件或 `--full` 全量重建时询问是否运行
- **手动触发**：`python scripts/run_extraction.py --schema-update`
- **非交互模式**：`python scripts/run_extraction.py --schema-update --yes`

## 飞书知识库同步

本项目内置了飞书同步插件，支持自动将飞书知识库转为 Markdown 并下载图片：

1. **获取凭证**：在飞书开放平台创建应用，获取 `App ID` 和 `App Secret`。
2. **配置权限**：添加 `wiki:wiki:readonly`, `docx:document:readonly`, `drive:drive:readonly`。
3. **填写配置**：先复制模板 `cp config/feishu_config.example.yaml config/feishu_config.yaml`，再编辑本地文件，填入 `app_id`、`app_secret` 和 `space_id`。本地文件已被 Git 忽略。
4. **执行同步**：运行 `python scripts/sync_feishu.py`，完成后直接运行主流程即可。

## 自定义 Schema

`config/schema.json` 会根据本地语料自动演化，因此不纳入 Git；新环境会回退读取 `config/schema.example.json`。如需手动修改，先复制模板生成本地文件（已被忽略），再添加或删除实体/关系类型：

```bash
cp config/schema.example.json config/schema.json
```

```json
{
  "entities": [
    {"type": "HARDWARE", "label": "硬件平台", "description": "芯片、开发板等"},
    {"type": "MODEL", "label": "模型", "description": "AI/ML 模型"}
  ],
  "relations": [
    {"type": "RUNS_ON", "label": "运行于", "valid_subject": ["MODEL"], "valid_object": ["HARDWARE"]}
  ]
}
```

## RAG 混合搜索

向量检索 + 图谱遍历的混合搜索，解决文档过长时 LLM context window 不足的问题。

### 抽取时启用 RAG 增强

在抽取阶段，为每个 chunk 查找 top-3 语义相似的 chunk 作为补充上下文：

```bash
python scripts/run_extraction.py --rag
```

### 独立混合搜索

```bash
# 交互式搜索
python scripts/run_rag_search.py -i

# 一次查询（向量 + 图谱）
python scripts/run_rag_search.py "NPU RK3588" -k 5 --graph

# 查找图谱路径
python scripts/run_rag_search.py "llama.cpp → RK3588" --graph

# 重建向量索引
python scripts/run_rag_search.py --rebuild
```

### 后端方案

| 方案 | 依赖 | 精度 |
|------|------|------|
| TF-IDF (默认 / 降级) | numpy | 中等 |
| API Embedding | DashScope `text-embedding-v3` / OpenAI 兼容 `/embeddings` | 高（1024 维语义向量） |

### 当前限制与配置

- **向量索引需先构建**：首次使用前需运行 `python scripts/run_rag_search.py --rebuild`（或带 `--rag` 的抽取流程）生成 `data/chunks/vector_index.json` 并缓存。索引文件带 `backend` 字段，可随时确认其为 `api`（DashScope 高精度）还是 `tfidf`（本地降级）。
- **API Embedding 现已启用（走 DashScope）**：当前 `config/llm_config.yaml` 文本模型用 DeepSeek，但 **DeepSeek 不提供 `/embeddings` 端点**，故向量 embedding 自动改走 **DashScope 的 `text-embedding-v3`**（复用 `vision_api_key`，1024 维）。`_has_embedding_support()` 在 `provider ∈ {lmstudio, openai, deepseek}` 或 `base_url` 含 `openai`/`dashscope`/`deepseek` 时即触发 API Embedding；未配置 `embedding` 段才会降级 TF-IDF（中等精度）。
- **当前配置示例**（`config/llm_config.yaml` 已含）：
  ```yaml
  llm:
    provider: "deepseek"
    base_url: "https://api.deepseek.com"
    vision_api_key: "sk-..."          # 同时用于 embedding 端点
    embedding:
      provider: "dashscope"
      base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1"
      model: "text-embedding-v3"
  ```
- **重试与失败可见性**：`--rebuild` 时每个批次（128 chunk）在瞬时错误（限流/5xx）下按 2s→4s 指数退避重试（最多 3 次）；若 API 持续不可用，会**打印醒目 `WARNING`** 并回退 TF-IDF（索引 `backend` 标记为 `tfidf-fallback`），不会再"静默假装成功"。
- **降级后的查询一致性**：查询向量严格跟随实际索引后端。`tfidf-fallback` 索引直接使用已保存的 vocab/idf 在本地检索，不会再次调用不可用的 Embedding API；索引同时保存 embedding 端点/模型签名，配置变化会触发重建提示。API 索引缺少 `llm_config` 或配置不一致时会明确报错，不再静默返回空结果。
- **Web UI 同样支持**：Web 界面「🔎 混合搜索」标签页即调用同一套向量检索（`/api/rag-search`），复用同一份 `vector_index.json`，无需命令行。

## 独立推理

```bash
# 完整分析
python scripts/run_inference.py --insights

# 查找两实体间路径
python scripts/run_inference.py --find-paths "Elon Musk" "Tesla"

# 仅计算中心性
python scripts/run_inference.py --centrality
```

## 单元测试

```bash
python -m pytest tests/ -v
```
