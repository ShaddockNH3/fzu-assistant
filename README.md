# fzu-assistant

福大助手 v2：基于 FastAPI、LangGraph、Qdrant 与 BM25 的福州大学私有 RAG 问答系统，支持 Web SSE 工作台与 QQBot HTTP 接入。

## 核心架构

```text
多源活水源（Firefly 转专业总介绍 · fzu-wiki · fzu-run 转专业 · fzu-notify-bugs）
  → 确定性清洗（URL 规范化 / 去重 / 删除线过期隔离 / Hash 增量）
  → 双书架索引（Qdrant 本地向量 + BM25 中文关键词）
  → FastAPI + LangGraph（规则护栏 → 白名单/LLM 分类 → 意图路由 → 混合检索/权威+时间加权/降序 Rerank/断崖截断 → 生成 → 引用核查）
  → 双渠道输出：POST /api/chat（QQBot JSON）· POST /api/chat/stream（Web SSE）
```

## 快速开始

```bash
# 1. 配置环境变量（填入你的模型 API Key；默认本地免费 BGE 向量，无需付费 Embedding）
cp .env.example .env

# 2. 克隆上游公开 Markdown 语料源（仅首次）
mkdir -p sources
git clone --depth 1 https://github.com/west2-online/fzu-wiki.git sources/fzu-wiki
git clone --depth 1 https://github.com/west2-online/fzu-run.git sources/fzu-run

# 3. 后端安装、入库与评测
cd backend
uv sync
uv run python -m app.cli ingest
uv run python -m app.cli eval
uv run uvicorn app.main:app --host 0.0.0.0 --port 8008 --reload

# 4. 前端工作台（另开终端）
cd frontend
pnpm install
pnpm dev
```

## 主要接口

| 方法 | 路径 | 用途 |
| :--- | :--- | :--- |
| `POST` | `/api/chat` | QQBot / 外部 HTTP 同步 JSON 接口（支持限流、`X-API-Key` 鉴权与超时降级） |
| `POST` | `/api/chat/stream` | Web 工作台 SSE 流式接口（含执行轨迹、引用卡片与护栏事件） |
| `POST` | `/api/ingest/run` | 触发后台增量入库（支持指定源与 `--force`） |
| `GET` | `/api/stats` | 向量/BM25 数量、各源分布、近期任务与 Trace |
| `GET` / `POST` | `/api/review` / `/api/review/{doc_id}` | 查看删除线过期隔离与低置信度复核条目 |
| `GET` / `PUT` / `POST` | `/api/providers` · `/slots` · `/test` | 云端/本地模型槽位热切换与未保存 Key 连通性实测 |
| `GET` / `POST` | `/api/eval/latest` · `/api/eval/run` | 获取或重跑检索消融与安全护栏评测 |
| `GET` | `/health` · `/health/ready` | 存活与就绪探针 |

## 常用配置（`.env`）

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | 空 | 智谱免费文本模型（默认 `glm-4-flash-250414`，可在 `providers.yaml` 切换） |
| `DEEPSEEK_API_KEY` / `SILICONFLOW_API_KEY` | 空 | 可选联网 OpenAI 兼容服务商 |
| `OLLAMA_BASE_URL` / `VLLM_BASE_URL` | 本地端口 | 可选本地推理服务地址 |
| `LOCAL_EMBEDDING_MODEL` | `BAAI/bge-small-zh-v1.5` | 免 GPU 本地 ONNX 向量模型（`fastembed` 自动缓存） |
| `BOT_API_KEY` / `ADMIN_API_KEY` | 空 | 生产环境部署时务必配置强随机鉴权密钥 |
| `ENABLE_SCHEDULER` | `0` | 设为 `1` 时启用每日凌晨 `02:00` 定时增量抓取 |

## 测试与校验

```bash
cd backend && uv run pytest -v && uv run ruff check app tests
cd frontend && pnpm typecheck && pnpm build
```

实测消融与护栏指标见 [`docs/BENCHMARK.md`](docs/BENCHMARK.md)。

## 已知限制

- 当前默认重排器为轻量本地混合重排（关键词覆盖 + 标题精确命中 + 向量分，严格降序）；如具备 GPU 或 SiliconFlow API，可在 `providers.yaml` 中扩展交叉编码器重排。
- `fzu_notify` 线上爬虫受教务/学院网站页面改版与网络环境影响，默认未随 `ingest` 强制开启，需要时传 `--include-crawl` 或启用定时调度。
- 评测集当前规模为 24 道核心检索题 + 16 道规则/白名单护栏题，后续可通过 QQBot 真实 bad case 持续扩充。

## 致谢

语料与灵感来自福州大学转专业总介绍（Firefly）、`west2-online/fzu-wiki`、`west2-online/fzu-run`、`ShaddockNH3/fzu-notify-bugs`。

## License

MIT
