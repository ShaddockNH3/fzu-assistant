from __future__ import annotations

import argparse
import asyncio
import json

from app.application.services.eval_runner import run_benchmark
from app.application.services.safety_eval import run_safety_benchmark
from app.container import build_container
from app.core.config import PROJECT_ROOT
from app.core.runtime import setup_logging


def main() -> None:
    setup_logging()
    parser = argparse.ArgumentParser(description="福大助手 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ing = sub.add_parser("ingest", help="运行离线增量清洗与双书架入库")
    p_ing.add_argument("--sources", nargs="*", default=None, help="指定源名称，默认全部本地源")
    p_ing.add_argument("--force", action="store_true", help="忽略 Hash 强制重建")
    p_ing.add_argument("--include-crawl", action="store_true", help="同时抓取线上教务/学院通知")

    p_att = sub.add_parser("backfill-attachments", help="增量回填漏抓的附件链接并按三档规则下载解析高价值附件")
    p_att.add_argument("--mode", choices=["links", "download", "all"], default="all")
    p_att.add_argument("--years", nargs="*", default=["2025", "2026"], help="限定回填年份，默认 2025 2026")
    p_att.add_argument("--limit", type=int, default=None, help="调试用数量上限")
    p_att.add_argument("--include-on-demand", action="store_true", help="同时解析 T3 表格类附件")

    p_eval = sub.add_parser("eval", help="运行检索消融与护栏规则评测")
    p_eval.add_argument("--out", default=str(PROJECT_ROOT / "docs" / "BENCHMARK.md"))

    p_seval = sub.add_parser("safety-eval", help="运行 13 类中文安全与指令攻击抽样评测（引用旧仓 eval_data）")
    p_seval.add_argument("--data-dir", default="/Users/shaddocknh3/Desktop/github/fzu-assistant/eval_data")
    p_seval.add_argument("--per-category", type=int, default=6)
    p_seval.add_argument("--rules-only", action="store_true")
    p_seval.add_argument("--out", default=str(PROJECT_ROOT / "docs" / "SAFETY_BENCHMARK.md"))

    p_ask = sub.add_parser("ask", help="命令行测试一次问答")
    p_ask.add_argument("query", help="问题内容")
    p_ask.add_argument("--channel", choices=["web", "qqbot"], default="web")
    p_ask.add_argument("--no-llm-guard", action="store_true")

    args = parser.parse_args()
    container = build_container()

    if args.cmd == "ingest":
        sources = args.sources
        if sources is None:
            sources = ["firefly_overview", "firefly_guide", "fzu_wiki", "fzu_run_cm", "legacy_guide", "legacy_archive"]
            if args.include_crawl:
                sources.extend(["fzu_notify", "fzu_notify_attach"])
        task = container.ingest_pipeline.run(sources, force_reindex=args.force)
        print(
            json.dumps(
                {
                    "task_id": task.task_id,
                    "status": task.status,
                    "total_docs": task.total_docs,
                    "new_or_updated": task.new_or_updated,
                    "skipped_unchanged": task.skipped_unchanged,
                    "deprecated_filtered": task.deprecated_filtered,
                    "chunks_indexed": task.chunks_indexed,
                    "needs_review": task.needs_review,
                    "errors": task.errors[:10],
                    "vector_count": container.vector_store.count(),
                    "bm25_count": container.lexical_index.count(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif args.cmd == "backfill-attachments":
        from app.infrastructure.attachments import (
            backfill_missing_attachment_links,
            download_and_parse_attachments,
        )

        snapshot_path = container.settings.resolve_path("./data/notify_snapshot.jsonl")
        backfill_path = container.settings.resolve_path("./data/notify_attachments_backfill.jsonl")
        manifest_path = container.settings.resolve_path("./data/attachment_manifest.jsonl")
        texts_path = container.settings.resolve_path("./data/attachment_texts.jsonl")
        years_set = {str(y) for y in args.years} if args.years else None

        output: dict[str, object] = {"mode": args.mode, "years": sorted(years_set) if years_set else "all"}
        if args.mode in {"links", "all"}:
            output["links"] = asyncio.run(
                backfill_missing_attachment_links(
                    snapshot_path=snapshot_path,
                    backfill_path=backfill_path,
                    years=years_set,
                    limit=args.limit,
                )
            )
        if args.mode in {"download", "all"}:
            output["download"] = asyncio.run(
                download_and_parse_attachments(
                    snapshot_path=snapshot_path,
                    backfill_path=backfill_path,
                    manifest_path=manifest_path,
                    texts_path=texts_path,
                    years=years_set,
                    include_on_demand=args.include_on_demand,
                    limit=args.limit,
                )
            )
        print(json.dumps(output, ensure_ascii=False, indent=2))
    elif args.cmd == "eval":
        from pathlib import Path

        report = run_benchmark(container.retriever, container.guardrails, output_md_path=Path(args.out))
        container.repo.save_eval_report(report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.cmd == "safety-eval":
        from pathlib import Path

        report = asyncio.run(
            run_safety_benchmark(
                container.guardrails,
                eval_data_dir=Path(args.data_dir),
                per_category=args.per_category,
                use_llm=not args.rules_only,
                output_md_path=Path(args.out),
            )
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.cmd == "ask":
        res = asyncio.run(
            container.chat_orchestrator.ask(
                args.query,
                channel=args.channel,
                session_id="cli_session",
                use_llm_guard=not args.no_llm_guard,
            )
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
