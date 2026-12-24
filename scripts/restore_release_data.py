#!/usr/bin/env python3
"""一键从 Release 预建索引包恢复 SQLite 与 Qdrant 快照（免重爬、免重算向量）。"""

from __future__ import annotations

import argparse
import shutil
import tarfile
import tempfile
import uuid
import urllib.request
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _upload_qdrant_snapshot(qdrant_url: str, collection: str, snapshot_file: Path, api_key: str = "") -> None:
    boundary = f"----fzu-{uuid.uuid4().hex}"
    url = f"{qdrant_url.rstrip('/')}/collections/{collection}/snapshots/upload?priority=snapshot"
    filename = snapshot_file.name
    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="snapshot"; filename="{filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8")
    tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
    data = head + snapshot_file.read_bytes() + tail

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["api-key"] = api_key
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=600) as resp:
        if resp.status not in {200, 201}:
            raise RuntimeError(f"Qdrant 快照恢复失败: HTTP {resp.status}")


def main() -> None:
    parser = argparse.ArgumentParser(description="从 fzu-index-sanitized-*.tar.gz 一键恢复预建索引")
    parser.add_argument("tarball", help="预建索引压缩包路径")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333")
    parser.add_argument("--qdrant-api-key", default="")
    parser.add_argument("--collection", default="fzu_knowledge_v2")
    args = parser.parse_args()

    tar_path = Path(args.tarball).resolve()
    if not tar_path.exists():
        raise FileNotFoundError(f"找不到压缩包: {tar_path}")

    runtime_dir = PROJECT_ROOT / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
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
