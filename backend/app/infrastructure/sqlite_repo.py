from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.domain.entities import DocumentChunk, IngestTask, now_iso


class SQLiteRepository:
    """单机轻量 SQLite 仓储：管理文档 Hash、入库任务、复核队列、会话记忆与评测报告。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chunks (
                    doc_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    authority_level REAL NOT NULL,
                    title TEXT NOT NULL,
                    section_path TEXT NOT NULL,
                    url TEXT NOT NULL,
                    content_md TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    publish_date TEXT,
                    department TEXT,
                    category TEXT,
                    campus_json TEXT,
                    audience_json TEXT,
                    deprecated_json TEXT,
                    cross_refs_json TEXT,
                    aliases_json TEXT,
                    expiry_status TEXT NOT NULL DEFAULT 'active',
                    review_status TEXT NOT NULL DEFAULT 'auto_approved',
                    content_type TEXT NOT NULL DEFAULT 'markdown',
                    confidence REAL NOT NULL DEFAULT 1.0,
                    extra_json TEXT,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_source ON chunks(source);
                CREATE INDEX IF NOT EXISTS idx_chunks_review ON chunks(review_status);

                CREATE TABLE IF NOT EXISTS ingest_tasks (
                    task_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    total_docs INTEGER DEFAULT 0,
                    new_or_updated INTEGER DEFAULT 0,
                    skipped_unchanged INTEGER DEFAULT 0,
                    deprecated_filtered INTEGER DEFAULT 0,
                    chunks_indexed INTEGER DEFAULT 0,
                    needs_review INTEGER DEFAULT 0,
                    errors_json TEXT DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    channel TEXT NOT NULL DEFAULT 'web',
                    summary TEXT NOT NULL DEFAULT '',
                    profile_json TEXT NOT NULL DEFAULT '{}',
                    messages_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS eval_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    generated_at TEXT NOT NULL,
                    report_json TEXT NOT NULL
                );
                """
            )

    def _row_to_chunk(self, row: sqlite3.Row) -> DocumentChunk:
        return DocumentChunk(
            doc_id=row["doc_id"],
            source=row["source"],
            authority_level=row["authority_level"],
            title=row["title"],
            section_path=row["section_path"],
            url=row["url"],
            content_md=row["content_md"],
            content_hash=row["content_hash"],
            publish_date=row["publish_date"],
            department=row["department"],
            category=row["category"] or "general",
            campus=json.loads(row["campus_json"] or "[]"),
            audience=json.loads(row["audience_json"] or "[]"),
            deprecated_notes=json.loads(row["deprecated_json"] or "[]"),
            cross_refs=json.loads(row["cross_refs_json"] or "[]"),
            aliases=json.loads(row["aliases_json"] or "[]"),
            expiry_status=row["expiry_status"],
            review_status=row["review_status"],
            content_type=row["content_type"],
            confidence=row["confidence"],
            extra=json.loads(row["extra_json"] or "{}"),
        )

    def get_hashes_by_source(self, source: str) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT doc_id, content_hash FROM chunks WHERE source = ?", (source,)).fetchall()
        return {r["doc_id"]: r["content_hash"] for r in rows}

    def upsert_chunks(self, chunks: list[DocumentChunk]) -> None:
        ts = now_iso()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO chunks (
                    doc_id, source, authority_level, title, section_path, url, content_md, content_hash,
                    publish_date, department, category, campus_json, audience_json, deprecated_json,
                    cross_refs_json, aliases_json, expiry_status, review_status, content_type,
                    confidence, extra_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(doc_id) DO UPDATE SET
                    authority_level=excluded.authority_level,
                    title=excluded.title,
                    section_path=excluded.section_path,
                    url=excluded.url,
                    content_md=excluded.content_md,
                    content_hash=excluded.content_hash,
                    publish_date=excluded.publish_date,
                    department=excluded.department,
                    category=excluded.category,
                    campus_json=excluded.campus_json,
                    audience_json=excluded.audience_json,
                    deprecated_json=excluded.deprecated_json,
                    cross_refs_json=excluded.cross_refs_json,
                    aliases_json=excluded.aliases_json,
                    expiry_status=excluded.expiry_status,
                    review_status=excluded.review_status,
                    content_type=excluded.content_type,
                    confidence=excluded.confidence,
                    extra_json=excluded.extra_json,
                    updated_at=excluded.updated_at
                """,
                [
                    (
                        c.doc_id,
                        c.source,
                        c.authority_level,
                        c.title,
                        c.section_path,
                        c.url,
                        c.content_md,
                        c.content_hash,
                        c.publish_date,
                        c.department,
                        c.category,
                        json.dumps(c.campus, ensure_ascii=False),
                        json.dumps(c.audience, ensure_ascii=False),
                        json.dumps(c.deprecated_notes, ensure_ascii=False),
                        json.dumps(c.cross_refs, ensure_ascii=False),
                        json.dumps(c.aliases, ensure_ascii=False),
                        c.expiry_status,
                        c.review_status,
                        c.content_type,
                        c.confidence,
                        json.dumps(c.extra, ensure_ascii=False),
                        ts,
                    )
                    for c in chunks
                ],
            )

    def delete_missing_for_source(self, source: str, active_ids: set[str]) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT doc_id FROM chunks WHERE source = ?", (source,)).fetchall()
            removed = [r["doc_id"] for r in rows if r["doc_id"] not in active_ids]
            if removed:
                conn.executemany("DELETE FROM chunks WHERE doc_id = ?", [(d,) for d in removed])
        return removed

    def list_active_chunks(self) -> list[DocumentChunk]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM chunks WHERE expiry_status != 'deprecated'").fetchall()
        return [self._row_to_chunk(r) for r in rows]

    def list_review_items(self, status: str = "needs_review") -> list[dict[str, object]]:
        with self._connect() as conn:
            if status == "deprecated":
                rows = conn.execute("SELECT * FROM chunks WHERE expiry_status = 'deprecated' ORDER BY updated_at DESC LIMIT 60").fetchall()
            else:
                rows = conn.execute("SELECT * FROM chunks WHERE review_status = ? ORDER BY updated_at DESC LIMIT 60", (status,)).fetchall()
        return [
            {
                "doc_id": r["doc_id"],
                "source": r["source"],
                "title": r["title"],
                "section_path": r["section_path"],
                "url": r["url"],
                "expiry_status": r["expiry_status"],
                "review_status": r["review_status"],
                "confidence": r["confidence"],
                "snippet": r["content_md"][:200],
                "deprecated_notes": json.loads(r["deprecated_json"] or "[]"),
            }
            for r in rows
        ]

    def update_review_status(self, doc_id: str, status: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE chunks SET review_status = ?, updated_at = ? WHERE doc_id = ?",
                (status, now_iso(), doc_id),
            )
            return cur.rowcount > 0

    def save_task(self, task: IngestTask) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO ingest_tasks (
                    task_id, source, stage, status, started_at, finished_at,
                    total_docs, new_or_updated, skipped_unchanged, deprecated_filtered,
                    chunks_indexed, needs_review, errors_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    stage=excluded.stage, status=excluded.status, finished_at=excluded.finished_at,
                    total_docs=excluded.total_docs, new_or_updated=excluded.new_or_updated,
                    skipped_unchanged=excluded.skipped_unchanged, deprecated_filtered=excluded.deprecated_filtered,
                    chunks_indexed=excluded.chunks_indexed, needs_review=excluded.needs_review,
                    errors_json=excluded.errors_json
                """,
                (
                    task.task_id,
                    task.source,
                    task.stage,
                    task.status,
                    task.started_at,
                    task.finished_at,
                    task.total_docs,
                    task.new_or_updated,
                    task.skipped_unchanged,
                    task.deprecated_filtered,
                    task.chunks_indexed,
                    task.needs_review,
                    json.dumps(task.errors, ensure_ascii=False),
                ),
            )

    def _row_to_task(self, r: sqlite3.Row) -> IngestTask:
        return IngestTask(
            task_id=r["task_id"],
            source=r["source"],
            stage=r["stage"],
            status=r["status"],
            started_at=r["started_at"],
            finished_at=r["finished_at"],
            total_docs=r["total_docs"],
            new_or_updated=r["new_or_updated"],
            skipped_unchanged=r["skipped_unchanged"],
            deprecated_filtered=r["deprecated_filtered"],
            chunks_indexed=r["chunks_indexed"],
            needs_review=r["needs_review"],
            errors=json.loads(r["errors_json"] or "[]"),
        )

    def get_task(self, task_id: str) -> IngestTask | None:
        with self._connect() as conn:
            r = conn.execute("SELECT * FROM ingest_tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._row_to_task(r) if r else None

    def list_tasks(self, limit: int = 20) -> list[IngestTask]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM ingest_tasks ORDER BY started_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._row_to_task(r) for r in rows]

    def source_stats(self) -> dict[str, dict[str, int]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT source,
                       COUNT(*) AS total,
                       SUM(CASE WHEN expiry_status = 'deprecated' THEN 1 ELSE 0 END) AS deprecated,
                       SUM(CASE WHEN review_status = 'needs_review' THEN 1 ELSE 0 END) AS needs_review
                FROM chunks GROUP BY source
                """
            ).fetchall()
        return {
            r["source"]: {
                "total": int(r["total"]),
                "active": int(r["total"]) - int(r["deprecated"] or 0),
                "deprecated": int(r["deprecated"] or 0),
                "needs_review": int(r["needs_review"] or 0),
            }
            for r in rows
        }

    def get_session(self, session_id: str) -> tuple[str, list[dict[str, str]], dict[str, str]]:
        with self._connect() as conn:
            row = conn.execute("SELECT summary, messages_json, profile_json FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
        if row is None:
            return "", [], {}
        return row["summary"], json.loads(row["messages_json"] or "[]"), json.loads(row["profile_json"] or "{}")

    def append_turn(
        self,
        session_id: str,
        user_msg: str,
        assistant_msg: str,
        *,
        channel: str,
        summary: str | None = None,
        profile_patch: dict[str, str] | None = None,
    ) -> None:
        cur_sum, msgs, profile = self.get_session(session_id)
        msgs.append({"role": "user", "content": user_msg})
        msgs.append({"role": "assistant", "content": assistant_msg[:800]})
        # 轻量 Token Budget 滚动窗口：最多保留最近 12 条消息，超出折叠为简易摘要
        if len(msgs) > 12:
            dropped = msgs[:-10]
            msgs = msgs[-10:]
            folded = "；".join(f"{m['role']}:{m['content'][:40]}" for m in dropped if m["role"] == "user")
            cur_sum = f"{cur_sum} | {folded}".strip(" |")[-400:]
        if summary is not None:
            cur_sum = summary
        if profile_patch:
            profile.update({k: v for k, v in profile_patch.items() if v})
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (session_id, channel, summary, profile_json, messages_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    channel=excluded.channel, summary=excluded.summary,
                    profile_json=excluded.profile_json, messages_json=excluded.messages_json,
                    updated_at=excluded.updated_at
                """,
                (
                    session_id,
                    channel,
                    cur_sum,
                    json.dumps(profile, ensure_ascii=False),
                    json.dumps(msgs, ensure_ascii=False),
                    now_iso(),
                ),
            )

    def save_eval_report(self, report: dict[str, object]) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO eval_reports (generated_at, report_json) VALUES (?, ?)",
                (str(report.get("generated_at", now_iso())), json.dumps(report, ensure_ascii=False)),
            )

    def get_latest_eval_report(self) -> dict[str, object] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT report_json FROM eval_reports ORDER BY id DESC LIMIT 1").fetchone()
        return json.loads(row["report_json"]) if row else None
