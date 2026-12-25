# fzu-assistant

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./docs/assets/banner-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="./docs/assets/banner-light.svg" />
    <img src="./docs/assets/banner-light.svg" width="640" alt="fzu-assistant" />
  </picture>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-%3E%3D3.12-3776AB?logo=python&amp;logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/Vue-3.5-4FC08D?logo=vuedotjs&amp;logoColor=white" alt="Vue 3.5" />
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/LangGraph-1C3C3C?logo=langgraph&amp;logoColor=white" alt="LangGraph" />
  <img src="https://img.shields.io/badge/Qdrant-DC244C?logo=qdrant&amp;logoColor=white" alt="Qdrant" />
  <img src="https://img.shields.io/badge/SQLite%20FTS5-003B57?logo=sqlite&amp;logoColor=white" alt="SQLite FTS5" />
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&amp;logoColor=white" alt="Docker ready" />
  <a href="./LICENSE"><img src="https://img.shields.io/badge/License-MIT-d97b8f" alt="MIT License" /></a>
</p>

<p align="center">
  <a href="#-快速开始">快速开始</a>
  ·
  <a href="./docs/BENCHMARK.md">检索评测</a>
  ·
  <a href="./docs/DATA_REPRODUCE.md">语料复现</a>
  ·
  <a href="https://github.com/ShaddockNH3/fzu-assistant/issues">反馈问题</a>
</p>

## 简介

fzu-assistant 是基于 FastAPI、LangGraph、Qdrant 与 SQLite FTS5 构建的福州大学私有 RAG 问答系统，覆盖教务通知、转专业攻略、学院附件与校园百科，支持 Web SSE 工作台和 QQBot HTTP 双渠道接入。

## 🧭 架构总览

![fzu-assistant 私有 RAG 问答架构](docs/assets/architecture.svg)

## ✨ 核心特性

- **双书架混合检索**：Qdrant 向量（免 GPU 本地 ONNX BGE）+ SQLite FTS5 字段加权 BM25，结合权威度/时间加权、重排与断崖截断。
- **确定性清洗管道**：URL 规范化、去重、删除线过期隔离、附件三档分流与脱敏、Hash 增量入库。
- **可观测护栏流程**：L1 规则护栏 → 白名单/LLM 分类 → 意图路由 → 生成 → 输出核查，SSE 实时推送执行轨迹与引用卡片。
- **多服务商热切换**：支持智谱 GLM、DeepSeek、SiliconFlow、Ollama / vLLM，后台支持未保存 Key 连通性实测。

## 🚀 快速开始

### 方案一：Docker Compose 一键部署（推荐，开箱即得 14.6 万片）

```bash
cp .env.example .env                    # 填入大模型 API Key（已预填 Release 索引包地址）
docker compose up -d --build            # 首次启动自动还原 SQLite + Qdrant 快照，并起前后端 (:8080)
```

启动后访问 `http://localhost:8080`。未配置 `INDEX_PACK_URL` 或下载失败时会自动回退导入随仓 `data/seed/` + `data/archive/`。

> [!TIP]
> 国内加速可在 `.env` 设 `PYPI_MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple` 和 `NPM_REGISTRY=https://registry.npmmirror.com`。离线恢复可把 `fzu-index-sanitized-*.tar.gz` 放入 `./dist_release/`（或设 `INDEX_PACK_PATH`），常驻约 4–5 GB，解压峰值建议 ≥ 6 GB；需要代理可设 `HTTP_PROXY` / `HTTPS_PROXY`。

### 方案二：本地原生部署（开发调试 / 可免 Docker）

```bash
cp .env.example .env                    # QDRANT_URL 留空即回退本地嵌入式目录 runtime/qdrant
# 可选：docker compose up -d qdrant     # 独立运行 Qdrant 时设 QDRANT_URL=http://127.0.0.1:6333

mkdir -p sources
git clone --depth 1 https://github.com/west2-online/fzu-wiki.git sources/fzu-wiki
git clone --depth 1 https://github.com/west2-online/fzu-run.git sources/fzu-run

cd backend && uv sync
uv run python -m app.cli ingest --include-crawl
uv run python -m app.cli backfill-attachments --mode all --years 2025 2026
uv run python -m app.cli ingest --sources fzu_notify_attach
uv run uvicorn app.main:app --host 0.0.0.0 --port 8008

cd ../frontend && pnpm install && pnpm dev   # 另开终端访问 http://localhost:5173
```

> [!NOTE]
> `firefly_overview` / `firefly_guide` 源自 [福州大学转专业总介绍](https://blog.attilio.cc/posts/fzu/overview/)，无独立克隆仓库；从零复现时 `FIREFLY_FZU_DIR` 留空即可（预建 Release 索引包已包含对应切片）。完整数据源与切分参数见 [docs/DATA_REPRODUCE.md](./docs/DATA_REPRODUCE.md)。

## 🔌 主要接口

| 方法 | 路径 | 用途 |
| :--- | :--- | :--- |
| `POST` | `/api/chat` | QQBot / 外部 HTTP 同步 JSON 接口（限流、`X-API-Key` 鉴权、超时降级） |
| `POST` | `/api/chat/stream` | Web 工作台 SSE 流式接口（执行轨迹、引用卡片、附件下载、护栏事件） |
| `POST` | `/api/ingest/run` | 触发后台增量入库（支持指定源与 `force_reindex`） |
| `GET` | `/api/stats` | 向量/FTS5 数量、各源分布、近期任务与 Trace |
| `GET` / `POST` | `/api/review` · `/api/review/{doc_id}` | 查看与处理过期隔离及低置信度复核条目 |
| `GET` / `PUT` / `POST` | `/api/providers` · `/slots` · `/test` | 模型槽位热切换与未保存 Key 连通性实测 |
| `GET` / `POST` | `/api/eval/latest` · `/api/eval/run` | 获取或重跑检索消融与护栏评测 |
| `GET` | `/health` · `/health/ready` | 存活与就绪探针 |

## ⚙️ 常用配置（`.env`）

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 智谱开放平台 Key（默认槽位见 `backend/configs/providers.yaml`） |
| `DEEPSEEK_API_KEY` / `SILICONFLOW_API_KEY` | 空 | 可选联网 OpenAI 兼容服务商 |
| `OLLAMA_BASE_URL` / `VLLM_BASE_URL` | 本地端口 | 可选本地推理服务地址 |
| `LOCAL_EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 免 GPU 本地 ONNX 向量模型（首次运行自动缓存） |
| `QDRANT_URL` | 空 | 留空用本地嵌入式目录；Compose 下自动注入 `http://qdrant:6333` |
| `INDEX_PACK_URL` | Release `data-20261224` | 首次启动空库自动下载恢复的预建索引包（另支持 `INDEX_PACK_FALLBACK_URL`） |
| `INDEX_PACK_PATH` | 空 | 离线预建索引包路径（留空自动探测 `./dist_release/fzu-index-sanitized-*.tar.gz`） |
| `PYPI_MIRROR` / `NPM_REGISTRY` | 空 | Docker 构建可选国内 PyPI / npm 镜像地址 |
| `HF_ENDPOINT` | `https://hf-mirror.com` | 首次加载本地 ONNX 向量模型使用的 HuggingFace 镜像 |
| `BOT_API_KEY` / `ADMIN_API_KEY` | 空 | 对外或生产部署务必配置强随机鉴权密钥 |
| `ENABLE_SCHEDULER` | `0` | 设为 `1` 时启用每日定时任务（默认 `02:00`） |

## 🧪 测试与导出

```bash
cd backend && uv run pytest -v && uv run ruff check app tests
cd frontend && pnpm typecheck && pnpm build
```

- 维护者导出公开脱敏包（自动清空 `sessions` 与任务/评测表）：`python3 scripts/export_release_data.py --include-index`。
- 实测报告见 [docs/BENCHMARK.md](./docs/BENCHMARK.md) 与 [docs/SAFETY_BENCHMARK.md](./docs/SAFETY_BENCHMARK.md)。

## 已知限制

- 老式 `.doc` 附件需系统 `libreoffice` 转换（未装时标记 `skipped_legacy_doc` 保留链接）；扫描版 PDF 标记 `needs_ocr`。
- `FzuNotifyCrawlerSource.load()` 在本地快照存在时默认读快照，定时任务在线抓新通知尚需关闭快照优先并补接附件回填。
- 默认重排器为轻量本地混合重排，可在有 GPU 或 Rerank API 时扩展交叉编码器；QQ 群接入需另配协议端（如 NapCat / NoneBot）调用 `POST /api/chat`。
- 推荐服务器内存 ≥ 4 GB（同时运行 Qdrant、FastAPI 与本地 ONNX BGE 模型）。

## 🙏 致谢

- **项目渊源**：本项目为独立重构实现，需求背景与部分功能思路受 [west2-online/fzu-assistant](https://github.com/west2-online/fzu-assistant)（AGPL-3.0）启发。
- **语料来源**：福州大学教务处、校级部门及各教学科研单位官网公开通知与附件；[福州大学转专业总介绍（Firefly）](https://blog.attilio.cc/posts/fzu/overview/)；[west2-online/fzu-wiki](https://github.com/west2-online/fzu-wiki)；[west2-online/fzu-run](https://github.com/west2-online/fzu-run)。
- **采集思路**：通知抓取逻辑参考 [ShaddockNH3/fzu-bugs](https://github.com/ShaddockNH3/fzu-bugs)。

## License

源代码采用 [MIT](LICENSE) 协议；外部公开通知、附件及开源语料版权与许可协议归各自原发布方或原仓库所有。
