from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol

from app.domain.entities import DocumentChunk, IngestTask, RawDocument, RetrievalHit


class LLMPort(Protocol):
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        slot: str = "chat",
        temperature: float = 0.2,
        max_tokens: int = 1024,
        json_mode: bool = False,
    ) -> tuple[str, dict[str, int]]: ...

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        slot: str = "chat",
        temperature: float = 0.2,
        max_tokens: int = 1200,
    ) -> AsyncIterator[str]: ...

    async def probe(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 15.0,
    ) -> tuple[bool, float, str | None]: ...


class EmbeddingPort(Protocol):
    @property
    def dimension(self) -> int: ...

    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class RerankerPort(Protocol):
    def rerank(
        self,
        query: str,
        hits: list[RetrievalHit],
        *,
        top_n: int,
    ) -> list[RetrievalHit]: ...


class VectorStorePort(Protocol):
    def upsert(self, chunks: list[DocumentChunk], vectors: list[list[float]]) -> None: ...

    def delete_by_ids(self, doc_ids: list[str]) -> None: ...

    def search(
        self,
        query_vector: list[float],
        *,
        top_k: int,
        exclude_deprecated: bool = True,
        sources: list[str] | None = None,
        audience: str | None = None,
        publish_year: str | None = None,
    ) -> list[tuple[DocumentChunk, float]]: ...

    def count(self) -> int: ...


class LexicalIndexPort(Protocol):
    def rebuild(self, chunks: list[DocumentChunk]) -> None: ...

    def search(
        self,
        query: str,
        *,
        top_k: int,
        exclude_deprecated: bool = True,
        sources: list[str] | None = None,
        audience: str | None = None,
        publish_year: str | None = None,
    ) -> list[tuple[DocumentChunk, float]]: ...

    def count(self) -> int: ...


class DocumentRepoPort(Protocol):
    def get_hashes_by_source(self, source: str) -> dict[str, str]: ...

    def upsert_chunks(self, chunks: list[DocumentChunk]) -> None: ...

    def delete_missing_for_source(self, source: str, active_ids: set[str]) -> list[str]: ...

    def list_active_chunks(self) -> list[DocumentChunk]: ...

    def list_review_items(self, status: str = "needs_review") -> list[dict[str, object]]: ...

    def update_review_status(self, doc_id: str, status: str) -> bool: ...

    def save_task(self, task: IngestTask) -> None: ...

    def get_task(self, task_id: str) -> IngestTask | None: ...

    def list_tasks(self, limit: int = 20) -> list[IngestTask]: ...

    def source_stats(self) -> dict[str, dict[str, int]]: ...


class SessionRepoPort(Protocol):
    def get_session(self, session_id: str) -> tuple[str, list[dict[str, str]], dict[str, str]]: ...

    def append_turn(
        self,
        session_id: str,
        user_msg: str,
        assistant_msg: str,
        *,
        channel: str,
        summary: str | None = None,
        profile_patch: dict[str, str] | None = None,
    ) -> None: ...

    def save_eval_report(self, report: dict[str, object]) -> None: ...

    def get_latest_eval_report(self) -> dict[str, object] | None: ...


class DocumentSourcePort(Protocol):
    def load(self) -> list[RawDocument]: ...


class TracePort(Protocol):
    def record(self, payload: dict[str, object]) -> None: ...
