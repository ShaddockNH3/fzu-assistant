#!/usr/bin/env python3
"""导出仅含公开知识数据的脱敏 Release 数据包（严禁包含 .env、sessions、traces）。"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import tarfile
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_SQLITE = PROJECT_ROOT / "runtime" / "fzu_assistant.db"
DEFAULT_OUT_DIR = PROJECT_ROOT / "dist_release"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _export_corpus_tar(data_dir: Path, out_path: Path) -> dict[str, object]:
    included: list[str] = []
    with tarfile.open(out_path, "w:gz") as tar:
        for rel in (
            "seed",
            "archive",
            "notify_snapshot.jsonl",
            "notify_attachments_backfill.jsonl",
            "attachment_manifest.jsonl",
            "attachment_texts.jsonl",
        ):
            target = data_dir / rel
            if target.exists():
                tar.add(target, arcname=f"data/{rel}")
                included.append(f"data/{rel}")
    return {"file": out_path.name, "size_bytes": out_path.stat().st_size, "included": included}


def _sanitize_sqlite(src_db: Path, dst_db: Path) -> dict[str, object]:
    shutil.copy2(src_db, dst_db)
    conn = sqlite3.connect(str(dst_db))
    try:
        for tbl in ("sessions", "ingest_tasks", "eval_reports"):
            conn.execute(f"DELETE FROM {tbl}")
        conn.commit()
        conn.execute("VACUUM")
        conn.commit()

        # 强校验个人会话已彻底清零
        session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        if session_count != 0:
            raise RuntimeError(f"脱敏失败：sessions 仍残留 {session_count} 行")
        rows = conn.execute("SELECT source, COUNT(*) FROM chunks GROUP BY source ORDER BY COUNT(*) DESC").fetchall()
        fts_count = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
    finally:
        conn.close()
    return {
        "sessions_rows": 0,
        "chunks_by_source": {str(s): int(c) for s, c in rows},
        "chunks_total": sum(int(c) for _, c in rows),
        "fts_rows": int(fts_count),
    }


def _fetch_qdrant_snapshot(qdrant_url: str, collection: str, api_key: str, dst_file: Path) -> str:
    base = qdrant_url.rstrip("/")
    headers = {"api-key": api_key} if api_key else {}
    req_create = urllib.request.Request(
        f"{base}/collections/{collection}/snapshots?wait=true",
        method="POST",
        headers=headers,
    )
    with urllib.request.urlopen(req_create, timeout=300) as resp:
        snap_name = json.loads(resp.read())["result"]["name"]

    req_dl = urllib.request.Request(
        f"{base}/collections/{collection}/snapshots/{snap_name}",
        headers=headers,
    )
    with urllib.request.urlopen(req_dl, timeout=600) as resp, dst_file.open("wb") as fh:
        shutil.copyfileobj(resp, fh)

    # 清理 Qdrant 服务端临时生成的快照
    try:
        req_del = urllib.request.Request(
            f"{base}/collections/{collection}/snapshots/{snap_name}",
            method="DELETE",
            headers=headers,
        )
        urllib.request.urlopen(req_del, timeout=30).close()
    except Exception:
        pass
    return str(snap_name)


def main() -> None:
    parser = argparse.ArgumentParser(description="导出脱敏公开语料/索引 Release 数据包")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    parser.add_argument("--sqlite-path", default=str(DEFAULT_SQLITE))
    parser.add_argument("--include-index", action="store_true", help="同时导出脱敏 SQLite + Qdrant 官方 snapshot")
    parser.add_argument("--exclude-personal-source", action="store_true", help="在导出 SQLite 时排除 firefly_* 个人文档来源")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333")
    parser.add_argument("--qdrant-api-key", default="")
    parser.add_argument("--collection", default="fzu_knowledge_v2")
    args = parser.parse_args()

    stamp = datetime.now().strftime("%Y%m%d")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = Path(args.data_dir)
    sqlite_path = Path(args.sqlite_path)

    manifest: dict[str, object] = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "embedding_model": "BAAI/bge-small-zh-v1.5",
        "vector_dim": 512,
        "collection": args.collection,
        "excluded": [".env", "runtime/traces.jsonl", "sqlite.sessions", "sqlite.ingest_tasks", "sqlite.eval_reports"],
        "artifacts": [],
    }
    checksum_lines: list[str] = []

    corpus_tar = out_dir / f"fzu-corpus-{stamp}.tar.gz"
    corpus_info = _export_corpus_tar(data_dir, corpus_tar)
    checksum_lines.append(f"{_sha256_file(corpus_tar)}  {corpus_tar.name}")
    manifest["artifacts"].append(corpus_info)  # type: ignore[union-attr]

    if args.include_index:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            clean_db = tmpdir / "fzu_assistant.db"
            db_stats = _sanitize_sqlite(sqlite_path, clean_db)
            if args.exclude_personal_source:
                conn = sqlite3.connect(str(clean_db))
                try:
                    ids = [
                        r[0]
                        for r in conn.execute(
                            "SELECT doc_id FROM chunks WHERE source IN ('firefly_overview', 'firefly_guide')"
                        ).fetchall()
                    ]
                    if ids:
                        conn.executemany("DELETE FROM chunks WHERE doc_id = ?", [(i,) for i in ids])
                        conn.executemany("DELETE FROM chunks_fts WHERE doc_id = ?", [(i,) for i in ids])
                        conn.commit()
                        conn.execute("VACUUM")
                        conn.commit()
                    db_stats["excluded_personal_chunks"] = len(ids)
                finally:
                    conn.close()

            snap_file = tmpdir / f"{args.collection}.snapshot"
            snap_name = _fetch_qdrant_snapshot(args.qdrant_url, args.collection, args.qdrant_api_key, snap_file)

            idx_tar = out_dir / f"fzu-index-sanitized-{stamp}.tar.gz"
            with tarfile.open(idx_tar, "w:gz") as tar:
                tar.add(clean_db, arcname="runtime/fzu_assistant.db")
                tar.add(snap_file, arcname=f"qdrant/{args.collection}.snapshot")
            checksum_lines.append(f"{_sha256_file(idx_tar)}  {idx_tar.name}")
            manifest["artifacts"].append(  # type: ignore[union-attr]
                {
                    "file": idx_tar.name,
                    "size_bytes": idx_tar.stat().st_size,
                    "qdrant_snapshot_name": snap_name,
                    "sqlite": db_stats,
                }
            )

    manifest_path = out_dir / f"manifest-{stamp}.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    checksum_lines.append(f"{_sha256_file(manifest_path)}  {manifest_path.name}")

    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
