from __future__ import annotations

import json
from pathlib import Path

from app.domain.entities import RawDocument


class FireflyOverviewSource:
    """最高权威源：Firefly 转专业总介绍（overview/index.md）。"""

    def __init__(self, root_dir: Path, authority_level: float = 1.0) -> None:
        self.root_dir = root_dir
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        overview_file = self.root_dir / "overview" / "index.md"
        if not overview_file.exists():
            return []
        content = overview_file.read_text(encoding="utf-8")
        return [
            RawDocument(
                source="firefly_overview",
                title="福州大学转专业总介绍",
                url="https://blog.attilio.cc/posts/fzu/overview/",
                content=content,
                authority_level=self.authority_level,
                content_type="markdown",
                department="转专业文档组",
                category="transfer_policy",
            )
        ]


class FireflyGuidesSource:
    """个人深度指南（cs-guide / vehicle-cs 等）。"""

    def __init__(self, root_dir: Path, authority_level: float = 0.72) -> None:
        self.root_dir = root_dir
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        docs: list[RawDocument] = []
        for slug in ["cs-guide", "vehicle-cs"]:
            fp = self.root_dir / slug / "index.md"
            if not fp.exists():
                continue
            docs.append(
                RawDocument(
                    source="firefly_guide",
                    title=slug,
                    url=f"https://blog.attilio.cc/posts/fzu/{slug}/",
                    content=fp.read_text(encoding="utf-8"),
                    authority_level=self.authority_level,
                    content_type="markdown",
                    category="experience",
                )
            )
        return docs


class FzuWikiSource:
    """west2-online/fzu-wiki 上游 MDX/MD 校园百科。"""

    def __init__(self, content_dir: Path, authority_level: float = 0.85) -> None:
        self.content_dir = content_dir
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        if not self.content_dir.exists():
            return []
        docs: list[RawDocument] = []
        for fp in sorted(self.content_dir.rglob("*")):
            if fp.suffix.lower() not in {".md", ".mdx"} or not fp.is_file():
                continue
            rel = fp.relative_to(self.content_dir).with_suffix("")
            rel_str = rel.as_posix()
            url = f"https://wiki.west2.online/{'' if rel_str == 'index' else rel_str}"
            docs.append(
                RawDocument(
                    source="fzu_wiki",
                    title=rel.name,
                    url=url,
                    content=fp.read_text(encoding="utf-8"),
                    authority_level=self.authority_level,
                    content_type="mdx" if fp.suffix.lower() == ".mdx" else "markdown",
                    category="wiki",
                    section_prefix=f"FZU Wiki > {rel.parent.as_posix()}" if rel.parent.as_posix() != "." else "FZU Wiki",
                )
            )
        return docs


class FzuRunChangeMajorSource:
    """west2-online/fzu-run 仅转专业经验贴子集（docs/change-major/）。"""

    def __init__(self, change_major_dir: Path, authority_level: float = 0.62) -> None:
        self.change_major_dir = change_major_dir
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        if not self.change_major_dir.exists():
            return []
        docs: list[RawDocument] = []
        for fp in sorted(self.change_major_dir.rglob("*.md")):
            if fp.name.lower() == "readme.md":
                continue
            rel = fp.relative_to(self.change_major_dir).with_suffix("")
            major = rel.parts[0] if rel.parts else "general"
            url = f"https://run.west2.online/change-major/{rel.as_posix()}/"
            content = fp.read_text(encoding="utf-8")
            if len(content.strip()) < 80:
                continue
            docs.append(
                RawDocument(
                    source="fzu_run_cm",
                    title=f"转专业经验贴（{major}）· {rel.name}",
                    url=url,
                    content=content,
                    authority_level=self.authority_level,
                    content_type="markdown",
                    category="experience",
                    section_prefix=f"飞跃手册转专业 > {major}",
                )
            )
        return docs


class LegacyGuidesSeedSource:
    """精选办事指南种子数据（教务处/研究生院/档案馆，含完整办事正文）。"""

    def __init__(self, seed_dir: Path, authority_level: float = 0.82) -> None:
        self.seed_dir = seed_dir
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        if not self.seed_dir.exists():
            return []
        docs: list[RawDocument] = []
        for fp in sorted(self.seed_dir.glob("*.json")):
            dept = fp.stem.replace("办事指南", "")
            items = json.loads(fp.read_text(encoding="utf-8"))
            for item in items:
                title = str(item.get("title", "")).strip()
                content = str(item.get("content", "")).strip()
                url = str(item.get("link", "")).strip()
                pub_date = item.get("date") or None
                if not title or not content:
                    continue
                docs.append(
                    RawDocument(
                        source="legacy_guide",
                        title=title,
                        url=url or f"https://jwch.fzu.edu.cn/#{title}",
                        content=content,
                        authority_level=self.authority_level,
                        content_type="guide",
                        publish_date=str(pub_date) if pub_date else None,
                        department=dept or "教务处",
                        category="guide",
                        section_prefix=f"{dept}办事指南",
                    )
                )
        return docs


class LegacyArchiveSource:
    """2002-2025 历史通知归档源（去重清洗后保留标题、日期与原链接，支持按年份精确检索）。"""

    def __init__(self, archive_dir: Path, authority_level: float = 0.45) -> None:
        self.archive_dir = archive_dir
        self.authority_level = authority_level

    def load(self) -> list[RawDocument]:
        if not self.archive_dir.exists():
            return []
        docs: list[RawDocument] = []
        seen: set[str] = set()
        for fp in sorted(self.archive_dir.glob("*.json")):
            cat = fp.stem
            items = json.loads(fp.read_text(encoding="utf-8"))
            for item in items:
                title = str(item.get("title", "")).strip()
                url = str(item.get("link", "")).strip()
                pub_date = str(item.get("date") or item.get("data") or "").strip() or None
                body = str(item.get("content", "")).strip()
                if not title or not url:
                    continue
                dedup_key = f"{pub_date}|{title}"
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                content = body if body else f"【历史归档 · {cat}】{pub_date or '日期未知'}：{title}\n原文链接：{url}"
                docs.append(
                    RawDocument(
                        source="legacy_archive",
                        title=title,
                        url=url,
                        content=content,
                        authority_level=self.authority_level,
                        content_type="archive",
                        publish_date=pub_date,
                        department="教务处" if "教务处" in cat else cat,
                        category=cat,
                        section_prefix=f"历史归档 > {cat}",
                    )
                )
        return docs
