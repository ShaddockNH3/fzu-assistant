# 数据获取、切分与复现指南

本文档说明 `fzu-assistant` 所有数据源的来源、清洗切分规则、附件分流策略，以及其他人从零复现或从脱敏 Release 包恢复的完整命令。

## 1. 数据源清单

| 数据源 (`source`) | 获取方式 | 权威权重 | 半衰期 (天) | 说明 |
| :--- | :--- | :---: | :---: | :--- |
| `fzu_notify` | 内置异步爬虫 [`notify_crawler.py`](../backend/app/infrastructure/sources/notify_crawler.py) | `0.90` | `365` | 覆盖教务处 5 栏、4 校级部门及 27 个教学科研单位官网公开通知 |
| `fzu_notify_attach` | 附件分流解析器 [`infrastructure/attachments/`](../backend/app/infrastructure/attachments/) | `0.86` | `365` | 仅离线解析 T2 高价值规则类附件（细则/办法/方案/指南/培养方案/手册） |
| `firefly_overview` | [blog.attilio.cc/posts/fzu/overview](https://blog.attilio.cc/posts/fzu/overview/) | `1.00` | `1800` | 转专业总介绍原文（无独立克隆源，从零复现可留空 `FIREFLY_FZU_DIR`；预建索引包已包含） |
| `fzu_wiki` | `git clone https://github.com/west2-online/fzu-wiki.git` | `0.85` | `1800` | 开源校园百科（MD/MDX），克隆至 `sources/fzu-wiki` |
| `legacy_guide` | 随仓提供：`data/seed/` | `0.82` | `1200` | 教务处/研究生院/档案馆精选办事指南种子数据 |
| `firefly_guide` | [blog.attilio.cc/posts/fzu/overview](https://blog.attilio.cc/posts/fzu/overview/) | `0.72` | `1200` | 配套转专业指南文章（同上，预建索引包已包含） |
| `fzu_run_cm` | `git clone https://github.com/west2-online/fzu-run.git` | `0.62` | `730` | 飞跃手册 `docs/change-major/` 转专业经验贴子集，克隆至 `sources/fzu-run` |
| `legacy_archive` | 随仓提供：`data/archive/` | `0.45` | `180` | 2002–2025 历史通知标题/日期/链接归档 |

## 2. 清洗与切分规则

所有原始文档统一进入 [`chunking.py`](../backend/app/application/services/chunking.py)（参数见 [`retrieval.yaml`](../backend/configs/retrieval.yaml)）：

| 规则项 | 当前配置 / 逻辑 |
| :--- | :--- |
| 切片长度 | `max_chars: 720`、`overlap_chars: 80`、`min_chars: 24` |
| URL 规范化 | 清理 `/../`、WebVPN 代理域名与末尾 `#` |
| 稳定 ID 与增量 | `doc_id = sha256(source \| url \| section_path \| idx)[:24]`；按 `content_hash` 做 Hash Diff，未变切片零重算 |
| 删除线过期隔离 | 剥离 Markdown `~~已过时内容~~` 并记入 `deprecated_notes`；整节删除的切片标 `expiry_status = "deprecated"` 不参与检索 |
| Markdown 切分 | 保护代码块后按 `h1–h4` 标题切分，保留面包屑路径 `section_path` 与图片 alt 文本 |
| 表格切分 | 超长 Markdown 表格按行切分，每个分片自动重复表头与分隔行 |
| 元数据推断 | 自动标注 `department`、`audience`（本科生/研究生/全校）、`campus`、`publish_date`、`aliases` |
| 附件三档分流 | T1 仅存链接（空表/名单/公示/压缩包/旧件）· T2 离线脱敏入库（规则/指南/手册，脱敏 18 位身份证与 11 位手机号）· T3 按需读取（考表/课表/教材表） |

## 3. 复现路径 A：从零自行抓取与构建

适合希望完全自行获取最新公开数据、不依赖第三方压缩包的使用者：

```bash
# 1. 配置环境（FIREFLY_FZU_DIR 留空即可）
cp .env.example .env

# 2. 克隆开源语料
mkdir -p sources
git clone --depth 1 https://github.com/west2-online/fzu-wiki.git sources/fzu-wiki
git clone --depth 1 https://github.com/west2-online/fzu-run.git sources/fzu-run

# 3. 启动 Qdrant（可选；若 .env 中 QDRANT_URL 留空则使用本地嵌入式目录）
docker compose up -d qdrant

# 4. 首次全量抓取并入库（耗时较长，支持断点续传至 data/notify_snapshot.jsonl）
cd backend
uv sync
uv run python -m app.cli ingest --include-crawl

# 5. 回填 2025–2026 VSB download.jsp 附件链接并解析 T2 规则类附件
uv run python -m app.cli backfill-attachments --mode all --years 2025 2026
uv run python -m app.cli ingest --sources fzu_notify_attach

# 6. 校验评测指标
uv run python -m app.cli eval
```

> 说明：
>
> - 默认向量模型为 `BAAI/bge-small-zh-v1.5`（512 维，ONNX CPU 运行），首次 `ingest` 会自动下载至 `runtime/models/`。
> - 若需解析老式 `.doc` 附件，请在运行环境安装 `libreoffice`（Docker 构建可传 `INSTALL_LIBREOFFICE=1`）。
> - `notify_crawler.py` 已内置覆盖 `fzu-bugs` 思路的独立异步实现，无需额外克隆 `fzu-bugs`。

## 4. 复现路径 B：从脱敏 Release 数据包恢复

如果仓库维护者已在 GitHub Release 发布脱敏数据包（不含 `.env`、`sessions` 与 `traces`）：

### B1. 使用纯语料快照包（推荐，体积最小）

```bash
tar -xzf fzu-corpus-YYYYMMDD.tar.gz -C .
cd backend
uv run python -m app.cli ingest --include-crawl
```

> `data/notify_snapshot.jsonl` 已存在时，`fzu_notify` 会直接读取快照，不会重新请求学校官网。

### B2. 使用脱敏预建索引包（免重爬、免重算向量，开箱即用）

```bash
# 1. 启动 Qdrant
docker compose up -d qdrant

# 2. 一键恢复 SQLite（已清空 sessions / ingest_tasks / eval_reports）与 Qdrant 官方快照
python3 scripts/restore_release_data.py fzu-index-sanitized-YYYYMMDD.tar.gz

# 3. 启动前后端（或 docker compose up -d）并校验就绪状态
curl http://127.0.0.1:8008/health/ready
```

## 5. 维护者：一键导出脱敏 Release 包

导出脚本 [`scripts/export_release_data.py`](../scripts/export_release_data.py) 仅打包可公开的数据与索引，强制清空 `sessions`、`ingest_tasks`、`eval_reports` 并执行 `VACUUM`：

```bash
# 仅导出纯语料包（data/）
python3 scripts/export_release_data.py

# 同时导出脱敏 SQLite + Qdrant 官方 snapshot（默认排除个人对话，可加 --exclude-personal-source 剔除 firefly_*）
python3 scripts/export_release_data.py --include-index --exclude-personal-source
```

导出产物生成在 `dist_release/`（已加入 `.gitignore`），包含 `SHA256SUMS.txt` 与 `manifest-YYYYMMDD.json`。
