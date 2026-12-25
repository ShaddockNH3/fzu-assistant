from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sqlite3
import tarfile
import time
from pathlib import Path

import httpx

from app.core.config import PROJECT_ROOT, Settings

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


def _verify_file_sha256(path: Path, expected_sha256: str) -> None:
    expected = expected_sha256.strip().lower()
    if not expected:
        return
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    actual = hasher.hexdigest().lower()
    if actual != expected:
        raise RuntimeError(f"预建索引包 SHA-256 校验失败: 期望 {expected}, 实际 {actual}")


def _resolve_local_pack(cfg: Settings) -> Path | None:
    raw = cfg.index_pack_path.strip()
    if raw:
        candidate = cfg.resolve_path(raw)
        if candidate.is_file():
            return candidate
        logger.warning("INDEX_PACK_PATH 指定的文件不存在: %s", candidate)
        return None
    dist_dir = PROJECT_ROOT / "dist_release"
    if dist_dir.is_dir():
        matches = sorted(dist_dir.glob("fzu-index-sanitized-*.tar.gz"))
        if matches:
            return matches[-1]
    return None


def _download_with_progress(url: str, dst: Path, expected_sha256: str = "") -> None:
    hasher = hashlib.sha256()
    timeout = httpx.Timeout(connect=15.0, read=30.0, write=30.0, pool=15.0)
    headers = {"User-Agent": "fzu-assistant-bootstrap/2.0"}
    downloaded = 0
    last_pct = -10
    last_log_ts = time.monotonic()

    with httpx.stream("GET", url, headers=headers, timeout=timeout, follow_redirects=True, trust_env=True) as resp:
        if resp.status_code not in {200}:
            raise RuntimeError(f"下载预建索引包失败: HTTP {resp.status_code} ({url})")
        total = int(resp.headers.get("content-length") or 0)
        with dst.open("wb") as out:
            for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                out.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                now = time.monotonic()
                if total > 0:
                    pct = int(downloaded * 100 / total)
                    if pct >= last_pct + 10 or downloaded == total:
                        logger.info(
                            "预建索引包下载进度: %d%% (%.1f / %.1f MB)",
                            pct,
                            downloaded / (1024 * 1024),
                            total / (1024 * 1024),
                        )
                        last_pct = pct
                        last_log_ts = now
                elif now - last_log_ts >= 30.0:
                    logger.info("预建索引包已下载: %.1f MB", downloaded / (1024 * 1024))
                    last_log_ts = now

    if expected_sha256.strip():
        actual = hasher.hexdigest().lower()
        expected = expected_sha256.strip().lower()
        if actual != expected:
            raise RuntimeError(f"预建索引包 SHA-256 校验失败: 期望 {expected}, 实际 {actual}")


def _upload_qdrant_snapshot(qdrant_url: str, collection: str, snapshot_file: Path, api_key: str = "") -> None:
    """流式上传 Qdrant 快照（避免大文件占满内存）。"""
    url = f"{qdrant_url.rstrip('/')}/collections/{collection}/snapshots/upload?priority=snapshot"
    headers = {"api-key": api_key} if api_key else {}
    timeout = httpx.Timeout(connect=15.0, read=600.0, write=600.0, pool=15.0)
    with snapshot_file.open("rb") as fh:
        with httpx.Client(timeout=timeout, trust_env=True) as client:
            resp = client.post(
                url,
                headers=headers,
                files={"snapshot": (snapshot_file.name, fh, "application/octet-stream")},
            )
            if resp.status_code not in {200, 201}:
                raise RuntimeError(f"Qdrant 快照恢复失败: HTTP {resp.status_code} {resp.text[:200]}")


def _find_tar_member(tar: tarfile.TarFile, target_rel: str) -> tarfile.TarInfo | None:
    normalized = target_rel.lstrip("./")
    for member in tar.getmembers():
        if not member.isfile():
            continue
        name = member.name.lstrip("./")
        if name == normalized:
            return member
    return None


def _extract_member_to(tar: tarfile.TarFile, member: tarfile.TarInfo, dst: Path) -> None:
    src = tar.extractfile(member)
    if src is None:
        raise RuntimeError(f"无法从压缩包读取文件: {member.name}")
    with src, dst.open("wb") as out:
        shutil.copyfileobj(src, out, length=1024 * 1024)


def _acquire_pack_tarball(cfg: Settings, tmp_download_path: Path) -> tuple[Path, bool]:
    """返回 (tar_path, should_delete_after_extract)。优先本地离线包，其次主/备 URL。"""
    local_pack = _resolve_local_pack(cfg)
    if local_pack is not None:
        logger.info("检测到本地预建索引包，跳过网络下载: %s", local_pack)
        if cfg.index_pack_sha256.strip():
            _verify_file_sha256(local_pack, cfg.index_pack_sha256)
        return local_pack, False

    urls = [u.strip() for u in (cfg.index_pack_url, cfg.index_pack_fallback_url) if u.strip()]
    if not urls:
        raise FileNotFoundError("未找到本地预建索引包，且未配置 INDEX_PACK_URL")

    last_exc: Exception | None = None
    for idx, url in enumerate(urls, start=1):
        try:
            logger.info("检测到空库，开始下载预建索引包 (%d/%d): %s", idx, len(urls), url)
            _download_with_progress(url, tmp_download_path, cfg.index_pack_sha256)
            return tmp_download_path, True
        except Exception as exc:
            last_exc = exc
            logger.warning("下载预建索引包失败 (%d/%d): %s", idx, len(urls), exc)
            tmp_download_path.unlink(missing_ok=True)
    assert last_exc is not None
    raise last_exc


def try_restore_index_pack(cfg: Settings) -> bool:
    """若本地 SQLite 为空且存在离线包或配置了 INDEX_PACK_URL（+ QDRANT_URL），则自动恢复预建索引。"""
    if _sqlite_has_chunks(cfg.sqlite_path):
        return False

    has_local = _resolve_local_pack(cfg) is not None
    has_url = bool(cfg.index_pack_url.strip() or cfg.index_pack_fallback_url.strip())
    if not has_local and not has_url:
        return False

    if not cfg.qdrant_url.strip():
        logger.warning("检测到预建索引包配置但未配置 QDRANT_URL，跳过快照恢复并回退本地种子入库。")
        return False

    cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
    tmp_tar = cfg.runtime_dir / ".bootstrap_index_pack.tar.gz.tmp"
    tmp_snap = cfg.runtime_dir / f".bootstrap_{cfg.index_collection_name}.snapshot.tmp"
    tmp_db = cfg.runtime_dir / ".bootstrap_fzu_assistant.db.tmp"
    should_delete_tar = False
    tar_path: Path | None = None

    try:
        tar_path, should_delete_tar = _acquire_pack_tarball(cfg, tmp_tar)
        db_rel = "runtime/fzu_assistant.db"
        snap_rel = f"qdrant/{cfg.index_collection_name}.snapshot"

        # 逐成员流式解压，避免在 /tmp 同时堆放压缩包、快照与 SQLite 三份大文件
        with tarfile.open(tar_path, "r:gz") as tar:
            snap_member = _find_tar_member(tar, snap_rel)
            db_member = _find_tar_member(tar, db_rel)
            if snap_member is None or db_member is None:
                raise RuntimeError(f"预建索引包缺少 {db_rel} 或 {snap_rel}")

            logger.info("正在解压 Qdrant 快照: %s", snap_member.name)
            _extract_member_to(tar, snap_member, tmp_snap)

            logger.info("正在恢复 Qdrant 快照至 %s ...", cfg.qdrant_url)
            _upload_qdrant_snapshot(cfg.qdrant_url, cfg.index_collection_name, tmp_snap, cfg.qdrant_api_key)
            tmp_snap.unlink(missing_ok=True)

            logger.info("正在解压 SQLite 索引库: %s", db_member.name)
            _extract_member_to(tar, db_member, tmp_db)

        if should_delete_tar and tar_path is not None:
            tar_path.unlink(missing_ok=True)

        os.replace(tmp_db, cfg.sqlite_path)
        logger.info("预建索引包自动恢复完成，已跳过重爬与向量重算！")
        return True
    finally:
        tmp_snap.unlink(missing_ok=True)
        tmp_db.unlink(missing_ok=True)
        if should_delete_tar and tar_path is not None:
            tar_path.unlink(missing_ok=True)
        tmp_tar.unlink(missing_ok=True)
