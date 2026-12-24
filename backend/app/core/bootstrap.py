from __future__ import annotations

import hashlib
import logging
import shutil
import sqlite3
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from app.core.config import Settings

logger = logging.getLogger(__name__)


def _sqlite_has_chunks(db_path: Path) -> bool:
    if not db_path.exists():
        return False
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("SELECT 1 FROM chunks LIMIT 1").fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _download_with_sha256(url: str, dst: Path, expected_sha256: str = "") -> None:
    hasher = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "fzu-assistant-bootstrap/2.0"})
    with urllib.request.urlopen(req, timeout=600) as resp, dst.open("wb") as out:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            hasher.update(chunk)
    if expected_sha256:
        actual = hasher.hexdigest().lower()
        if actual != expected_sha256.strip().lower():
            raise RuntimeError(f"预建索引包 SHA-256 校验失败: 期望 {expected_sha256}, 实际 {actual}")


def _upload_qdrant_snapshot(qdrant_url: str, collection: str, snapshot_file: Path, api_key: str = "") -> None:
    """流式上传 Qdrant 快照（使用 httpx 或分块写入，避免大文件占满内存）。"""
    import httpx

    url = f"{qdrant_url.rstrip('/')}/collections/{collection}/snapshots/upload?priority=snapshot"
    headers = {"api-key": api_key} if api_key else {}
    with snapshot_file.open("rb") as fh:
        with httpx.Client(timeout=600.0) as client:
            resp = client.post(url, headers=headers, files={"snapshot": (snapshot_file.name, fh, "application/octet-stream")})
            if resp.status_code not in {200, 201}:
                raise RuntimeError(f"Qdrant 快照恢复失败: HTTP {resp.status_code} {resp.text[:200]}")


def try_restore_index_pack(cfg: Settings) -> bool:
    """若本地 SQLite 为空且配置了 INDEX_PACK_URL + QDRANT_URL，则自动下载并恢复预建索引包。"""
    pack_url = cfg.index_pack_url.strip()
    if not pack_url or _sqlite_has_chunks(cfg.sqlite_path):
        return False
    if not cfg.qdrant_url.strip():
        logger.warning("检测到 INDEX_PACK_URL 但未配置 QDRANT_URL，跳过快照恢复并回退本地种子入库。")
        return False

    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    logger.info("检测到空库，开始从 Release 自动下载预建索引包: %s", pack_url)
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        tar_path = tmpdir / "index_pack.tar.gz"
        _download_with_sha256(pack_url, tar_path, cfg.index_pack_sha256)

        with tarfile.open(tar_path, "r:gz") as tar:
            tar.extractall(tmpdir)

        db_src = tmpdir / "runtime" / "fzu_assistant.db"
        snap_src = tmpdir / "qdrant" / f"{cfg.index_collection_name}.snapshot"
        if not db_src.exists() or not snap_src.exists():
            raise RuntimeError("预建索引包缺少 runtime/fzu_assistant.db 或 Qdrant snapshot 文件")

        logger.info("正在恢复 Qdrant 快照: %s", snap_src.name)
        _upload_qdrant_snapshot(cfg.qdrant_url, cfg.index_collection_name, snap_src, cfg.qdrant_api_key)

        shutil.copy2(db_src, cfg.sqlite_path)
        logger.info("预建索引包自动恢复完成，已跳过重爬与向量重算！")
        return True
