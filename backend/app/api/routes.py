from __future__ import annotations

import json
import threading
from dataclasses import asdict

from fastapi import APIRouter, BackgroundTasks, Header, Query, Request
from fastapi.responses import StreamingResponse

from app.api.schemas import (
    ChatRequest,
    IngestRequest,
    ProviderTestRequest,
    ReviewActionRequest,
    SlotUpdateRequest,
)
from app.application.services.eval_runner import run_benchmark
from app.container import AppContainer
from app.core.config import PROJECT_ROOT, get_env_value, save_yaml
from app.domain.errors import NotFoundError, UnauthorizedError

router = APIRouter()
_ingest_lock = threading.Lock()


def _container(request: Request) -> AppContainer:
    return request.app.state.container


def _check_bot_auth(container: AppContainer, x_api_key: str | None) -> None:
    expected = container.settings.bot_api_key.strip()
    if expected and x_api_key != expected:
        raise UnauthorizedError("BOT API Key 无效或缺失。")


def _check_admin_auth(container: AppContainer, x_api_key: str | None) -> None:
    expected = container.settings.admin_api_key.strip()
    if expected and x_api_key != expected:
        raise UnauthorizedError("Admin API Key 无效或缺失。")


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
async def health_ready(request: Request) -> dict[str, object]:
    c = _container(request)
    return {
        "status": "ready",
        "vector_count": c.vector_store.count(),
        "bm25_count": c.lexical_index.count(),
        "sources": c.repo.source_stats(),
    }


@router.post("/api/chat")
async def chat_json(
    payload: ChatRequest,
    request: Request,
    x_api_key: str | None = Header(default=None),
) -> dict[str, object]:
    c = _container(request)
    if payload.channel in {"qqbot", "api"}:
        _check_bot_auth(c, x_api_key)
        c.bot_rate_limiter.check(payload.session_id)
    return await c.chat_orchestrator.ask(
        payload.query,
        session_id=payload.session_id,
        channel=payload.channel,
        user_profile=payload.user_profile,
        max_chars=payload.options.max_chars,
        include_links=payload.options.include_links,
        include_citations=payload.options.include_citations,
        use_llm_guard=payload.options.use_llm_guard,
    )


@router.post("/api/chat/stream")
async def chat_stream(payload: ChatRequest, request: Request) -> StreamingResponse:
    c = _container(request)

    async def _gen():
        try:
            async for event, data in c.chat_orchestrator.stream_events(
                payload.query,
                session_id=payload.session_id,
                user_profile=payload.user_profile,
                use_llm_guard=payload.options.use_llm_guard,
            ):
                yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        except Exception as exc:
            err = {"code": "INTERNAL_ERROR", "message": str(exc)[:240]}
            yield f"event: error\ndata: {json.dumps(err, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/stats")
async def stats(request: Request) -> dict[str, object]:
    c = _container(request)
    return {
        "vector_count": c.vector_store.count(),
        "bm25_count": c.lexical_index.count(),
        "sources": c.repo.source_stats(),
        "recent_tasks": [asdict(t) for t in c.repo.list_tasks(limit=10)],
        "recent_traces": c.tracer.recent(limit=12),
    }


@router.post("/api/ingest/run")
async def run_ingest(
    payload: IngestRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    x_api_key: str | None = Header(default=None),
) -> dict[str, object]:
    c = _container(request)
    _check_admin_auth(c, x_api_key)

    def _job() -> None:
        with _ingest_lock:
            c.ingest_pipeline.run(payload.sources, force_reindex=payload.force_reindex)

    background_tasks.add_task(_job)
    return {"accepted": True, "sources": payload.sources or list(c.ingest_pipeline.sources.keys())}


@router.get("/api/tasks/{task_id}")
async def get_task(task_id: str, request: Request) -> dict[str, object]:
    c = _container(request)
    task = c.repo.get_task(task_id)
    if task is None:
        raise NotFoundError(f"任务不存在: {task_id}")
    return asdict(task)


@router.get("/api/review")
async def list_review(
    request: Request,
    status: str = Query(default="deprecated"),
) -> dict[str, object]:
    c = _container(request)
    return {"items": c.repo.list_review_items(status=status)}


@router.post("/api/review/{doc_id}")
async def update_review(
    doc_id: str,
    payload: ReviewActionRequest,
    request: Request,
    x_api_key: str | None = Header(default=None),
) -> dict[str, object]:
    c = _container(request)
    _check_admin_auth(c, x_api_key)
    ok = c.repo.update_review_status(doc_id, payload.status)
    if not ok:
        raise NotFoundError(f"切片不存在: {doc_id}")
    return {"ok": True, "doc_id": doc_id, "status": payload.status}


@router.get("/api/providers")
async def list_providers(request: Request) -> dict[str, object]:
    c = _container(request)
    providers = []
    for pid, meta in c.providers_cfg.get("providers", {}).items():
        key_env = str(meta.get("api_key_env", ""))
        base_env = str(meta.get("base_url_env", ""))
        has_key = bool(get_env_value(key_env, "")) if key_env else True
        providers.append(
            {
                "id": pid,
                "label": meta.get("label", pid),
                "mode": meta.get("mode", "cloud"),
                "base_url": get_env_value(base_env, str(meta.get("default_base_url", ""))) if base_env else str(meta.get("default_base_url", "")),
                "api_key_env": key_env,
                "has_key": has_key,
                "models": meta.get("models", []),
                "note": meta.get("note", ""),
            }
        )
    return {"providers": providers, "slots": c.providers_cfg.get("slots", {})}


@router.put("/api/providers/slots")
async def update_slot(
    payload: SlotUpdateRequest,
    request: Request,
    x_api_key: str | None = Header(default=None),
) -> dict[str, object]:
    c = _container(request)
    _check_admin_auth(c, x_api_key)
    slots = c.providers_cfg.setdefault("slots", {})
    if payload.slot not in slots:
        raise NotFoundError(f"未知槽位: {payload.slot}")
    if payload.provider not in c.providers_cfg.get("providers", {}):
        raise NotFoundError(f"未知服务商: {payload.provider}")
    slots[payload.slot]["provider"] = payload.provider
    slots[payload.slot]["model"] = payload.model
    save_yaml("providers.yaml", c.providers_cfg)
    c.llm.reload(c.providers_cfg)
    return {"ok": True, "slots": slots}


@router.post("/api/providers/test")
async def test_provider(payload: ProviderTestRequest, request: Request) -> dict[str, object]:
    c = _container(request)
    if payload.base_url.startswith("local://"):
        return {"ok": True, "latency_ms": 0.0, "error": None, "note": "本地 ONNX 模型按需加载"}
    key = payload.api_key
    # 如果前端留空 key，则尝试回落至已配置的智谱环境变量以便快速探测
    if not key and "bigmodel.cn" in payload.base_url:
        key = c.settings.zhipu_api_key
    ok, latency_ms, err = await c.llm.probe(
        base_url=payload.base_url,
        api_key=key,
        model=payload.model,
        timeout_s=payload.timeout_s,
    )
    return {"ok": ok, "latency_ms": latency_ms, "error": err}


@router.get("/api/eval/latest")
async def get_eval_latest(request: Request) -> dict[str, object]:
    c = _container(request)
    report = c.repo.get_latest_eval_report()
    return {"report": report}


@router.post("/api/eval/run")
async def trigger_eval(request: Request) -> dict[str, object]:
    c = _container(request)
    report = run_benchmark(
        c.retriever,
        c.guardrails,
        output_md_path=PROJECT_ROOT / "docs" / "BENCHMARK.md",
    )
    c.repo.save_eval_report(report)
    return {"report": report}
