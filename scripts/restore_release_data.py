#!/usr/bin/env python3
"""一键从本地文件或 GitHub Release URL 恢复 SQLite 与 Qdrant 快照（免重爬、免重算向量）。"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _download_with_sha256(url: str, dst: Path, expected_sha256: str = "") -> None:
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "fzu-assistant-restore/2.0"})
    with urllib.request.urlopen(req, timeout=600) as resp, dst.open("wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            h.update(chunk)
    if expected_sha256 and h.hexdigest().lower() != expected_sha256.strip().lower():
        raise RuntimeError(f"SHA-256 校验失败: 期望 {expected_sha256}, 实际 {h.hexdigest()}")


def _upload_qdrant_snapshot(qdrant_url: str, collection: str, snapshot_file: Path, api_key: str = "") -> None:
    url = f"{qdrant_url.rstrip('/')}/collections/{collection}/snapshots/upload?priority=snapshot"
    cmd = ["curl", "-fsS", "-X", "POST", url, "-F", f"snapshot=@{snapshot_file}"]
    if api_key:
        cmd.extend(["-H", f"api-key: {api_key}"])
    subprocess.run(cmd, check=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="从 fzu-index-sanitized-*.tar.gz（本地或 URL）一键恢复预建索引")
    parser.add_argument("tarball", nargs="?", help="本地预建索引压缩包路径")
    parser.add_argument("--url", default="", help="直接从 Release URL 下载并恢复")
    parser.add_argument("--sha256", default="", help="可选 SHA-256 校验值（配合 --url 使用）")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333")
    parser.add_argument("--qdrant-api-key", default="")
    parser.add_argument("--collection", default="fzu_knowledge_v2")
    args = parser.parse_args()

    if not args.tarball and not args.url:
        parser.error("请提供本地压缩包路径或 --url 参数")

    runtime_dir = PROJECT_ROOT / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        if args.url:
            tar_path = tmpdir / "index_pack.tar.gz"
            print(f"正在下载预建索引包: {args.url}")
            _download_with_sha256(args.url, tar_path, args.sha256)
        else:
            tar_path = Path(args.tarball).resolve()
            if not tar_path.exists():
                raise FileNotFoundError(f"找不到压缩包: {tar_path}")

        with tarfile.open(tar_path, "r:gz") as tar:
            tar.extractall(tmpdir)

        db_src = tmpdir / "runtime" / "fzu_assistant.db"
        if not db_src.exists():
            raise RuntimeError("压缩包中缺少 runtime/fzu_assistant.db")
        db_dst = runtime_dir / "fzu_assistant.db"
        shutil.copy2(db_src, db_dst)
        print(f"已恢复 SQLite: {db_dst}")

        snap_src = tmpdir / "qdrant" / f"{args.collection}.snapshot"
        if not snap_src.exists():
            raise RuntimeError(f"压缩包中缺少 qdrant/{args.collection}.snapshot")
        print(f"正在上传并恢复 Qdrant 快照到 {args.qdrant_url} ...")
        _upload_qdrant_snapshot(args.qdrant_url, args.collection, snap_src, args.qdrant_api_key)
        print("Qdrant 快照恢复完成！")


if __name__ == "__main__":
    main()
