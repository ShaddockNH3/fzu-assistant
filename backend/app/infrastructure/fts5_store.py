from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import jieba

from app.domain.entities import DocumentChunk

_BM25_STOP = {
    "福州",
    "大学",
    "福大",
    "福州大学",
    "怎么",
    "如何",
    "什么",
    "请问",
    "可以",
    "的",
    "了",
    "吗",
    "呢",
    "是",
    "在",
    "有",
    "还",
    "能",
    "会",
    "要",
    "想",
    "和",
    "与",
    "及",
    "或",
    "等",
    "把",
    "被",
    "对",
    "为",
    "由",
    "以",
    "之",
    "其",
    "这",
    "那",
    "个",
    "哪",
    "哪里",
    "哪些",
    "是否",
    "需要",
    "是不是",
    "能不能",
    "有没有",
}

_FZU_TERMS = (
    "转专业",
    "转出",
    "转入",
    "辅修",
    "微专业",
    "推免",
    "保研",
    "综测",
    "德育测评",
    "旗山校区",
    "铜盘校区",
    "怡山校区",
    "晋江校区",
    "泉港校区",
    "梅努斯",
    "紫金地质",
    "至诚学院",
    "厦门工艺美术",
    "先进制造",
    "医工交叉",
    "学生手册",
    "教学手册",
    "PTA机考",
    "免听",
    "学分认定",
    "学士学位",
    "创业学籍",
    "国家励志奖学金",
    "国家奖学金",
    "勤工助学",
    "挂科",
    "webvpn",
    "atrust",
    "gpa",
)

_DICT_INITIALIZED = False


def _ensure_fzu_dict() -> None:
    global _DICT_INITIALIZED
    if _DICT_INITIALIZED:
        return
    for term in _FZU_TERMS:
        jieba.add_word(term)
    _DICT_INITIALIZED = True


def tokenize_zh_fts(text: str) -> list[str]:
    _ensure_fzu_dict()
    if not text:
        return []
    segments = re.findall(r"[A-Za-z0-9%]+|[\u4e00-\u9fff]+", text.lower())
    tokens: list[str] = []
    for seg in segments:
        if re.match(r"^[a-z0-9%]+$", seg):
            tokens.append(seg)
        else:
            tokens.extend(
                t.strip()
                for t in jieba.lcut_for_search(seg)
                if t.strip() and t.strip() not in _BM25_STOP
            )
    return tokens


def _to_fts_doc(text: str) -> str:
    return " ".join(tokenize_zh_fts(text))


def _build_match_query(query: str) -> str:
    # 查询侧使用精确分词，并在存在多字词时剔除单字噪声（避免 OR 命中有 80%+ 文档）
    _ensure_fzu_dict()
    segments = re.findall(r"[A-Za-z0-9%]+|[\u4e00-\u9fff]+", query.lower())
    raw_toks: list[str] = []
    for seg in segments:
        if re.match(r"^[a-z0-9%]+$", seg):
            raw_toks.append(seg)
        else:
            raw_toks.extend(
                t.strip() for t in jieba.lcut(seg) if t.strip() and t.strip() not in _BM25_STOP
            )
    toks = list(dict.fromkeys(raw_toks))
    if not toks:
        return ""
    multi_or_en = [t for t in toks if len(t) >= 2 or re.match(r"^[a-z0-9%]+$", t)]
    chosen = multi_or_en if multi_or_en else toks
    escaped = ['"' + t.replace('"', '""') + '"' for t in chosen[:16]]
    return " OR ".join(escaped)


class SQLiteFTS5Index:
    """基于 SQLite FTS5 的 C 级倒排索引 + 字段加权 BM25（标题 3.0x / 面包屑+别名 1.5x / 正文 1.0x）。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_table()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_table(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    doc_id UNINDEXED,
                    title_tokens,
                    section_tokens,
                    body_tokens,
                    tokenize='unicode61'
                )
                """
            )

    def _fts_row(self, c: DocumentChunk) -> tuple[str, str, str, str]:
        meta_text = " ".join([c.section_path, " ".join(c.aliases), c.department or "", c.category or ""])
        return (
            c.doc_id,
            _to_fts_doc(c.title),
            _to_fts_doc(meta_text),
            _to_fts_doc(c.content_md),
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

    def rebuild(self, chunks: list[DocumentChunk]) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM chunks_fts")
            batch_size = 1000
            for start in range(0, len(chunks), batch_size):
                batch = chunks[start : start + batch_size]
                conn.executemany(
                    "INSERT INTO chunks_fts (doc_id, title_tokens, section_tokens, body_tokens) VALUES (?, ?, ?, ?)",
                    [self._fts_row(c) for c in batch if c.expiry_status != "deprecated"],
                )
            conn.execute("INSERT INTO chunks_fts(chunks_fts) VALUES('optimize')")

    def upsert(self, chunks: list[DocumentChunk]) -> None:
        if not chunks:
            return
        with self._connect() as conn:
            ids = [(c.doc_id,) for c in chunks]
            conn.executemany("DELETE FROM chunks_fts WHERE doc_id = ?", ids)
            active = [self._fts_row(c) for c in chunks if c.expiry_status != "deprecated"]
            if active:
                conn.executemany(
                    "INSERT INTO chunks_fts (doc_id, title_tokens, section_tokens, body_tokens) VALUES (?, ?, ?, ?)",
                    active,
                )

    def delete_by_ids(self, doc_ids: list[str]) -> None:
        if not doc_ids:
            return
        with self._connect() as conn:
            conn.executemany("DELETE FROM chunks_fts WHERE doc_id = ?", [(d,) for d in doc_ids])

    def search(
        self,
        query: str,
        *,
        top_k: int,
        exclude_deprecated: bool = True,
        sources: list[str] | None = None,
        audience: str | None = None,
        publish_year: str | None = None,
    ) -> list[tuple[DocumentChunk, float]]:
        match_expr = _build_match_query(query)
        if not match_expr:
            return []

        has_meta_filter = bool(sources or publish_year or audience)
        # 两阶段查询：先在纯 FTS5 虚表上取 Top-K doc_id（不 Join 主表大文本），再回表取完整记录
        fts_limit = max(top_k * 6, 120) if has_meta_filter else max(top_k * 2, 48)
        with self._connect() as conn:
            conn.execute("PRAGMA cache_size = -65536")
            try:
                fts_rows = conn.execute(
                    """
                    SELECT doc_id, bm25(chunks_fts, 0.0, 3.0, 1.5, 1.0) AS fts_rank
                    FROM chunks_fts
                    WHERE chunks_fts MATCH ?
                    ORDER BY fts_rank ASC
                    LIMIT ?
                    """,
                    (match_expr, fts_limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []

            if not fts_rows:
                return []

            rank_map = {r["doc_id"]: max(0.0, -float(r["fts_rank"])) for r in fts_rows}
            doc_ids = [r["doc_id"] for r in fts_rows]
            placeholders = ",".join("?" for _ in doc_ids)
            where_clauses = [f"doc_id IN ({placeholders})"]
            params: list[object] = list(doc_ids)
            if exclude_deprecated:
                where_clauses.append("expiry_status != 'deprecated'")
            if sources:
                src_ph = ",".join("?" for _ in sources)
                where_clauses.append(f"source IN ({src_ph})")
                params.extend(sources)
            if publish_year:
                where_clauses.append("publish_date LIKE ?")
                params.append(f"{publish_year}%")

            rows = conn.execute(
                f"SELECT * FROM chunks WHERE {' AND '.join(where_clauses)}",
                params,
            ).fetchall()

        row_by_id = {r["doc_id"]: r for r in rows}
        results: list[tuple[DocumentChunk, float]] = []
        for did in doc_ids:
            row = row_by_id.get(did)
            if row is None:
                continue
            chunk = self._row_to_chunk(row)
            if audience and chunk.audience and audience not in chunk.audience and "全校" not in chunk.audience:
                continue
            results.append((chunk, rank_map[did]))
            if len(results) >= top_k:
                break
        return results

    def count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM chunks_fts").fetchone()
        return int(row["cnt"]) if row else 0
