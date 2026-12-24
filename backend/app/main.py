from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.container import build_container
from app.core.config import Settings
from app.core.runtime import new_request_id, setup_logging
from app.domain.errors import (
    ConfigError,
    DomainError,
    NotFoundError,
    ProviderError,
    RateLimitError,
    UnauthorizedError,
)

_ERROR_STATUS: dict[type[DomainError], int] = {
    ConfigError: 400,
    UnauthorizedError: 401,
    NotFoundError: 404,
    RateLimitError: 429,
    ProviderError: 502,
}


def _auto_seed_if_empty(container) -> None:
    """首次启动空库兜底：自动导入随仓自带的 seed/archive（以及已存在的本地语料），避免开箱即空库。"""
    import logging

    logger = logging.getLogger(__name__)
    try:
        if container.repo.source_stats():
            return
        available = ["legacy_guide", "legacy_archive"]
        if container.settings.resolve_path(container.settings.fzu_wiki_dir).exists():
            available.append("fzu_wiki")
        if container.settings.resolve_path(container.settings.fzu_run_cm_dir).exists():
            available.append("fzu_run_cm")
        if container.settings.resolve_path("./data/notify_snapshot.jsonl").exists():
            available.append("fzu_notify")
        if container.settings.resolve_path("./data/attachment_manifest.jsonl").exists():
            available.append("fzu_notify_attach")
        logger.info("检测到空知识库，开始自动导入本地可用数据源: %s", available)
        container.ingest_pipeline.run(available)
    except Exception:
        logger.exception("首次启动自动导入失败，请稍后手动执行 app.cli ingest")


def create_app(settings: Settings | None = None) -> FastAPI:
    setup_logging()
    cfg = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            from app.core.bootstrap import try_restore_index_pack

            try_restore_index_pack(cfg)
        except Exception:
            import logging

            logging.getLogger(__name__).exception("自动下载/恢复预建索引包失败，将回退至本地种子自动导入")
        app.state.container = build_container(cfg)
        _auto_seed_if_empty(app.state.container)
        scheduler = None
        if cfg.enable_scheduler:
            from apscheduler.schedulers.background import BackgroundScheduler

            scheduler = BackgroundScheduler()
            scheduler.add_job(
                lambda: app.state.container.ingest_pipeline.run(["fzu_notify", "firefly_overview", "fzu_wiki", "fzu_run_cm"]),
                "cron",
                hour=cfg.crawl_cron_hour,
                minute=cfg.crawl_cron_minute,
            )
            scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown(wait=False)
            app.state.container.vector_store.close()

    app = FastAPI(
        title="福大助手 API",
        version="2.0.0",
        description="时效与权威感知混合检索 RAG + LangGraph 受控路由 + 多层安全护栏 + QQBot HTTP 服务",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        rid = request.headers.get("X-Request-Id") or new_request_id()
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        return response

    @app.exception_handler(DomainError)
    async def domain_error_handler(request: Request, exc: DomainError):
        status = _ERROR_STATUS.get(type(exc), 400)
        return JSONResponse(
            status_code=status,
            content={"error": type(exc).__name__, "message": str(exc)},
        )

    app.include_router(router)
    return app


app = create_app()
