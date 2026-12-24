from __future__ import annotations

from dataclasses import dataclass

from app.application.services.chat_graph import ChatOrchestrator
from app.application.services.guardrails import GuardrailService
from app.application.services.ingest_pipeline import IngestPipeline
from app.application.services.retrieval import HybridRetriever
from app.core.config import Settings, load_yaml
from app.core.runtime import SlidingWindowRateLimiter
from app.infrastructure.fts5_store import SQLiteFTS5Index
from app.infrastructure.local_embedding import FastEmbedLocalProvider
from app.infrastructure.openai_provider import OpenAISlotProvider
from app.infrastructure.qdrant_store import QdrantLocalStore
from app.infrastructure.reranker import HybridLexicalReranker
from app.infrastructure.sources.attachment_source import FzuNotifyAttachmentsSource
from app.infrastructure.sources.markdown_source import (
    FireflyGuidesSource,
    FireflyOverviewSource,
    FzuRunChangeMajorSource,
    FzuWikiSource,
    LegacyArchiveSource,
    LegacyGuidesSeedSource,
)
from app.infrastructure.sources.notify_crawler import FzuNotifyCrawlerSource
from app.infrastructure.sqlite_repo import SQLiteRepository
from app.infrastructure.trace import LocalJsonlTracer


@dataclass
class AppContainer:
    settings: Settings
    providers_cfg: dict
    retrieval_cfg: dict
    guardrails_cfg: dict
    llm: OpenAISlotProvider
    embedding: FastEmbedLocalProvider
    reranker: HybridLexicalReranker
    repo: SQLiteRepository
    vector_store: QdrantLocalStore
    lexical_index: SQLiteFTS5Index
    retriever: HybridRetriever
    guardrails: GuardrailService
    ingest_pipeline: IngestPipeline
    chat_orchestrator: ChatOrchestrator
    tracer: LocalJsonlTracer
    bot_rate_limiter: SlidingWindowRateLimiter


def build_container(settings: Settings | None = None) -> AppContainer:
    cfg = settings or Settings()
    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    providers_cfg = load_yaml("providers.yaml")
    retrieval_cfg = load_yaml("retrieval.yaml")
    guardrails_cfg = load_yaml("guardrails.yaml")
    auth_weights = retrieval_cfg.get("authority_weights", {})

    llm = OpenAISlotProvider(providers_cfg)
    embedding = FastEmbedLocalProvider(
        model_name=cfg.local_embedding_model,
        cache_dir=cfg.runtime_dir / "models",
    )
    reranker = HybridLexicalReranker()
    repo = SQLiteRepository(cfg.sqlite_path)
    vector_store = QdrantLocalStore(
        path=cfg.qdrant_path,
        collection_name=str(retrieval_cfg.get("collection_name", "fzu_knowledge_v2")),
        dimension=512,
        url=cfg.qdrant_url,
        api_key=cfg.qdrant_api_key,
    )
    lexical_index = SQLiteFTS5Index(cfg.sqlite_path)
    retriever = HybridRetriever(
        embedding=embedding,
        vector_store=vector_store,
        lexical_index=lexical_index,
        reranker=reranker,
        cfg=retrieval_cfg,
    )
    guardrails = GuardrailService(guardrails_cfg, llm=llm)
    tracer = LocalJsonlTracer(cfg.trace_path)

    firefly_dir = cfg.resolve_path(cfg.firefly_fzu_dir)
    sources = {
        "firefly_overview": FireflyOverviewSource(firefly_dir, float(auth_weights.get("firefly_overview", 1.0))),
        "firefly_guide": FireflyGuidesSource(firefly_dir, float(auth_weights.get("firefly_guide", 0.72))),
        "fzu_wiki": FzuWikiSource(cfg.resolve_path(cfg.fzu_wiki_dir), float(auth_weights.get("fzu_wiki", 0.85))),
        "fzu_run_cm": FzuRunChangeMajorSource(cfg.resolve_path(cfg.fzu_run_cm_dir), float(auth_weights.get("fzu_run_cm", 0.62))),
        "legacy_guide": LegacyGuidesSeedSource(cfg.resolve_path(cfg.legacy_guides_dir), float(auth_weights.get("legacy_guide", 0.82))),
        "legacy_archive": LegacyArchiveSource(cfg.resolve_path("./data/archive"), float(auth_weights.get("legacy_archive", 0.45))),
        "fzu_notify": FzuNotifyCrawlerSource(
            authority_level=float(auth_weights.get("fzu_notify", 0.90)),
            snapshot_path=cfg.resolve_path("./data/notify_snapshot.jsonl"),
        ),
        "fzu_notify_attach": FzuNotifyAttachmentsSource(
            manifest_path=cfg.resolve_path("./data/attachment_manifest.jsonl"),
            texts_path=cfg.resolve_path("./data/attachment_texts.jsonl"),
            authority_level=float(auth_weights.get("fzu_notify_attach", 0.86)),
        ),
    }
    ingest_pipeline = IngestPipeline(
        sources=sources,
        repo=repo,
        embedding=embedding,
        vector_store=vector_store,
        lexical_index=lexical_index,
        retrieval_cfg=retrieval_cfg,
    )
    chat_orchestrator = ChatOrchestrator(
        llm=llm,
        retriever=retriever,
        guardrails=guardrails,
        session_repo=repo,
        trace_port=tracer,
        retrieval_cfg=retrieval_cfg,
    )
    rl_cfg = guardrails_cfg.get("qqbot_rate_limit", {})
    bot_rate_limiter = SlidingWindowRateLimiter(
        max_requests=int(rl_cfg.get("max_requests", 12)),
        window_seconds=int(rl_cfg.get("window_seconds", 60)),
    )
    return AppContainer(
        settings=cfg,
        providers_cfg=providers_cfg,
        retrieval_cfg=retrieval_cfg,
        guardrails_cfg=guardrails_cfg,
        llm=llm,
        embedding=embedding,
        reranker=reranker,
        repo=repo,
        vector_store=vector_store,
        lexical_index=lexical_index,
        retriever=retriever,
        guardrails=guardrails,
        ingest_pipeline=ingest_pipeline,
        chat_orchestrator=chat_orchestrator,
        tracer=tracer,
        bot_rate_limiter=bot_rate_limiter,
    )
