from __future__ import annotations

import uuid
from pathlib import Path

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

from app.domain.entities import DocumentChunk

_NAMESPACE = uuid.UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")


def _point_uuid(doc_id: str) -> str:
    return str(uuid.uuid5(_NAMESPACE, doc_id))


class QdrantLocalStore:
    """Qdrant 向量库（支持本地嵌入式目录或独立 Docker/HTTP 服务，含 Metadata 过滤与幂等 Upsert）。"""

    def __init__(
        self,
        path: Path,
        collection_name: str,
        dimension: int = 512,
        *,
        url: str = "",
        api_key: str = "",
    ) -> None:
        self.path = path
        self.url = url.strip()
        self.collection_name = collection_name
        self.dimension = dimension
        if self.url:
            self.client = QdrantClient(url=self.url, api_key=api_key or None, timeout=60)
        else:
            self.path.mkdir(parents=True, exist_ok=True)
            self.client = QdrantClient(path=str(self.path))
        self._ensure_collection()

    def _ensure_collection(self) -> None:
        existing = {c.name for c in self.client.get_collections().collections}
        if self.collection_name not in existing:
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config=VectorParams(size=self.dimension, distance=Distance.COSINE),
            )
        if self.url:
            for field in ("source", "expiry_status", "audience", "publish_year", "department"):
                try:
                    self.client.create_payload_index(
                        collection_name=self.collection_name,
                        field_name=field,
                        field_schema=PayloadSchemaType.KEYWORD,
                    )
                except Exception:
                    pass

    def _to_payload(self, c: DocumentChunk) -> dict[str, object]:
        return {
            "doc_id": c.doc_id,
            "source": c.source,
            "authority_level": c.authority_level,
            "title": c.title,
            "section_path": c.section_path,
            "url": c.url,
            "content_md": c.content_md,
            "content_hash": c.content_hash,
            "publish_date": c.publish_date,
            "publish_year": c.publish_date[:4] if (c.publish_date and len(c.publish_date) >= 4) else None,
            "department": c.department,
            "category": c.category,
            "campus": c.campus,
            "audience": c.audience,
            "deprecated_notes": c.deprecated_notes,
            "cross_refs": c.cross_refs,
            "aliases": c.aliases,
            "expiry_status": c.expiry_status,
            "review_status": c.review_status,
            "content_type": c.content_type,
            "confidence": c.confidence,
            "extra": c.extra,
        }

    def _from_payload(self, p: dict[str, object]) -> DocumentChunk:
        return DocumentChunk(
            doc_id=str(p["doc_id"]),
            source=str(p["source"]),
            authority_level=float(p.get("authority_level", 0.5)),  # type: ignore[arg-type]
            title=str(p.get("title", "")),
            section_path=str(p.get("section_path", "")),
            url=str(p.get("url", "")),
            content_md=str(p.get("content_md", "")),
            content_hash=str(p.get("content_hash", "")),
            publish_date=p.get("publish_date"),  # type: ignore[arg-type]
            department=p.get("department"),  # type: ignore[arg-type]
            category=str(p.get("category", "general")),
            campus=list(p.get("campus") or []),  # type: ignore[arg-type]
            audience=list(p.get("audience") or []),  # type: ignore[arg-type]
            deprecated_notes=list(p.get("deprecated_notes") or []),  # type: ignore[arg-type]
            cross_refs=list(p.get("cross_refs") or []),  # type: ignore[arg-type]
            aliases=list(p.get("aliases") or []),  # type: ignore[arg-type]
            expiry_status=str(p.get("expiry_status", "active")),  # type: ignore[arg-type]
            review_status=str(p.get("review_status", "auto_approved")),  # type: ignore[arg-type]
            content_type=str(p.get("content_type", "markdown")),
            confidence=float(p.get("confidence", 1.0)),  # type: ignore[arg-type]
            extra=dict(p.get("extra") or {}),  # type: ignore[arg-type]
        )

    def upsert(self, chunks: list[DocumentChunk], vectors: list[list[float]]) -> None:
        if not chunks:
            return
        points = [
            PointStruct(id=_point_uuid(c.doc_id), vector=vec, payload=self._to_payload(c))
            for c, vec in zip(chunks, vectors, strict=True)
        ]
        self.client.upsert(collection_name=self.collection_name, points=points)

    def delete_by_ids(self, doc_ids: list[str]) -> None:
        if not doc_ids:
            return
        self.client.delete(
            collection_name=self.collection_name,
            points_selector=[_point_uuid(d) for d in doc_ids],
        )

    def search(
        self,
        query_vector: list[float],
        *,
        top_k: int,
        exclude_deprecated: bool = True,
        sources: list[str] | None = None,
        audience: str | None = None,
        publish_year: str | None = None,
    ) -> list[tuple[DocumentChunk, float]]:
        must: list[FieldCondition] = []
        must_not: list[FieldCondition] = []
        if exclude_deprecated:
            must_not.append(FieldCondition(key="expiry_status", match=MatchValue(value="deprecated")))
        if sources:
            must.append(FieldCondition(key="source", match=MatchAny(any=sources)))
        if audience:
            must.append(FieldCondition(key="audience", match=MatchAny(any=[audience, "全校"])))
        if publish_year:
            must.append(FieldCondition(key="publish_year", match=MatchValue(value=publish_year)))

        qfilter = Filter(must=must or None, must_not=must_not or None) if (must or must_not) else None
        resp = self.client.query_points(
            collection_name=self.collection_name,
            query=query_vector,
            limit=top_k,
            query_filter=qfilter,
            with_payload=True,
        )
        return [(self._from_payload(pt.payload or {}), float(pt.score)) for pt in resp.points]

    def count(self) -> int:
        return int(self.client.count(collection_name=self.collection_name, exact=True).count)

    def close(self) -> None:
        try:
            self.client.close()
        except Exception:
            pass
