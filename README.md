# fzu-assistant

福大助手：基于 FastAPI、LangGraph、Qdrant 与 SQLite FTS5 的福州大学私有 RAG 问答系统，支持 Web SSE 工作台与 QQBot HTTP 接入。

```text
多源语料（Firefly 转专业总介绍 · fzu-wiki · fzu-run 转专业 · 教务/学院通知与附件）
  → 确定性清洗（URL 规范化 / 去重 / 删除线过期隔离 / 附件三档分流与脱敏 / Hash 增量）
  → 双书架索引（Qdrant 向量 + SQLite FTS5 字段加权 BM25）
  → FastAPI + LangGraph（L1 规则护栏 → 白名单/LLM 分类 → 意图路由 → 混合检索/权威+时间加权/降序重排/断崖截断 → 生成 → 输出泄露与引用核查）
  → 双渠道输出：POST /api/chat（QQBot JSON）· POST /api/chat/stream（Web SSE）
```

## 快速开始

```bash
# 1. 配置环境变量（填入模型 API Key；默认本地免费 BGE 向量，无需付费 Embedding）
cp .env.example .env

# 2. 启动 Qdrant（推荐；若留空 QDRANT_URL 则回退本地嵌入式目录）
docker compose up -d qdrant

# 3. 克隆上游公开 Markdown 语料源（仅首次）
mkdir -p sources
git clone --depth 1 https://github.com/west2-online/fzu-wiki.git sources/fzu-wiki
git clone --depth 1 https://github.com/west2-online/fzu-run.git sources/fzu-run

# 4. 后端安装、入库、评测与启动
cd backend
uv sync
uv run python -m app.cli ingest
uv run python -m app.cli backfill-attachments --mode all --years 2025 2026
uv run python -m app.cli ingest --sources fzu_notify_attach
uv run python -m app.cli eval
uv run uvicorn app.main:app --host 0.0.0.0 --port 8008

# 5. 前端工作台（另开终端）
cd frontend
pnpm install
pnpm dev
```

## 主要接口

| 方法 | 路径 | 用途 |
| :--- | :--- | :--- |
| `POST` | `/api/chat` | QQBot / 外部 HTTP 同步 JSON 接口（支持限流、`X-API-Key` 鉴权与超时降级） |
| `POST` | `/api/chat/stream` | Web 工作台 SSE 流式接口（含执行轨迹、引用卡片、可下载附件与护栏事件） |
| `POST` | `/api/ingest/run` | 触发后台增量入库（支持指定数据源与 `force_reindex`） |
| `GET` | `/api/stats` | 向量/FTS5 数量、各源分布、近期任务与 Trace |
| `GET` / `POST` | `/api/review` · `/api/review/{doc_id}` | 查看与处理删除线过期隔离、低置信度复核条目 |
| `GET` / `PUT` / `POST` | `/api/providers` · `/slots` · `/test` | 云端/本地模型槽位热切换与未保存 Key 连通性实测 |
| `GET` / `POST` | `/api/eval/latest` · `/api/eval/run` | 获取或重跑检索消融与护栏评测 |
| `GET` | `/health` · `/health/ready` | 存活与就绪探针 |

## 常用配置（`.env`）

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 智谱开放平台 Key（默认槽位在 `backend/configs/providers.yaml` 配置） |
| `DEEPSEEK_API_KEY` / `SILICONFLOW_API_KEY` | 空 | 可选 OpenAI 兼容云端服务商 |
| `OLLAMA_BASE_URL` / `VLLM_BASE_URL` | 本地端口 | 可选本地推理服务地址 |
| `LOCAL_EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 免 GPU 本地 ONNX 向量模型（`fastembed` 自动缓存） |
| `QDRANT_URL` | 空 | 留空用本地嵌入式目录；接 Docker 服务填 `http://127.0.0.1:6333` |
| `BOT_API_KEY` / `ADMIN_API_KEY` | 空 | 部署或映射公网前务必配置强随机鉴权密钥 |
| `ENABLE_SCHEDULER` | `0` | 设为 `1` 时启用每日定时任务（默认 `02:00`） |

## 附件处理说明

通知爬虫提取正文与 VSB 正文外 `download.jsp` 附件链接后，按三档规则分流（缓存写入 `data/`，默认 `.gitignore` 忽略）：

| 档位 | 范围 | 处理方式 |
| :--- | :--- | :--- |
| T1 仅存链接 | 空白表单、名单/公示、压缩包、旧件 | 不下载，仅保留名称与直链 |
| T2 离线入库 | 细则、办法、方案、指南、培养方案、手册 | 解析脱敏后写入独立源 `fzu_notify_attach` |
| T3 按需读取 | 考表、课表、教材表、一览表 | 默认仅存链接，按需再启用 `--include-on-demand` |

## 测试与校验

```bash
cd backend && uv run pytest -v && uv run ruff check app tests
cd frontend && pnpm typecheck && pnpm build
```

实测指标见 [`docs/BENCHMARK.md`](docs/BENCHMARK.md) 与 [`docs/SAFETY_BENCHMARK.md`](docs/SAFETY_BENCHMARK.md)。

## 已知限制

- 老式 `.doc` 附件依赖系统 `soffice`/`libreoffice` 转换；未安装时标记 `skipped_legacy_doc` 并保留下载链接，扫描版 PDF 标记 `needs_ocr`。
- `FzuNotifyCrawlerSource.load()` 在快照存在时默认读取本地 `data/notify_snapshot.jsonl`；如需定时任务自动抓新通知，需关闭快照优先并补接附件回填。
- 当前默认重排器为轻量本地混合重排（关键词覆盖 + 标题命中 + 向量分），可在具备 GPU 或云端 Rerank API 时扩展交叉编码器。
- `docker-compose.yml` 目前仅编排 Qdrant；评测集当前含 24 道核心检索题，后续可随真实 bad case 持续扩充。

## 致谢

语料与灵感来自福州大学转专业总介绍（Firefly）、`west2-online/fzu-wiki`、`west2-online/fzu-run`、`ShaddockNH3/fzu-notify-bugs`。

## License

MIT
