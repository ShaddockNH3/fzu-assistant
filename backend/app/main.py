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


def create_app(settings: Settings | None = None) -> FastAPI:
    setup_logging()
    cfg = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = build_container(cfg)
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
        title="福大助手 API (v2)",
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
