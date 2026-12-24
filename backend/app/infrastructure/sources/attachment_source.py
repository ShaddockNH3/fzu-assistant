from __future__ import annotations

import json
import logging
from pathlib import Path

from app.domain.entities import RawDocument

logger = logging.getLogger(__name__)


class FzuNotifyAttachmentsSource:
    """高价值通知附件正文数据源：读取离线分流解析缓存，以独立来源入库便于单独开关与回滚。"""

    def __init__(
        self,
        *,
        manifest_path: Path,
        texts_path: Path,
        authority_level: float = 0.86,
    ) -> None:
        self.manifest_path = manifest_path
        self.texts_path = texts_path
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        if not self.manifest_path.exists() or not self.texts_path.exists():
            logger.info("Attachment cache not found (%s); returning 0 docs.", self.manifest_path)
            return []

        texts_by_id: dict[str, str] = {}
        with self.texts_path.open("r", encoding="utf-8") as tf:
            for line in tf:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                aid = str(rec.get("attachment_id", ""))
                txt = str(rec.get("text", "")).strip()
                if aid and txt:
                    texts_by_id[aid] = txt

        docs: list[RawDocument] = []
        seen_sha: set[str] = set()
        with self.manifest_path.open("r", encoding="utf-8") as mf:
            for line in mf:
                line = line.strip()
                if not line:
                    continue
                meta = json.loads(line)
                if meta.get("status") != "ok":
                    continue
                if meta.get("tier") != "ingest_rag":
                    continue
                aid = str(meta.get("attachment_id", ""))
                text = texts_by_id.get(aid, "")
                if not text:
                    continue
                sha = str(meta.get("sha256", ""))
                if sha and sha in seen_sha:
                    continue
                if sha:
                    seen_sha.add(sha)

                parent_title = str(meta.get("parent_title", "")).strip()
                att_name = str(meta.get("name", "") or "附件").strip()
                parent_url = str(meta.get("parent_url", "")).strip()
                att_url = str(meta.get("url", "")).strip()
                dept = meta.get("department")
                category = str(meta.get("category") or "通知附件")
                ext = str(meta.get("ext") or "")

                docs.append(
                    RawDocument(
                        source="fzu_notify_attach",
                        title=f"{parent_title} · 附件：{att_name}" if parent_title else f"附件：{att_name}",
                        url=parent_url or att_url,
                        content=text,
                        authority_level=self.authority_level,
                        content_type="attachment",
                        publish_date=meta.get("publish_date"),
                        department=dept,
                        category=category,
                        section_prefix=f"{dept or '福州大学'} · {category} · 附件：{att_name}",
                        attachments=[{"name": att_name, "url": att_url, "ext": ext}] if att_url else [],
                        extra={
                            "attachment_id": aid,
                            "attachment_name": att_name,
                            "attachment_url": att_url,
                            "parent_url": parent_url,
                            "ext": ext,
                            "attachments": [{"name": att_name, "url": att_url, "ext": ext}] if att_url else [],
                        },
                    )
                )
        return docs
