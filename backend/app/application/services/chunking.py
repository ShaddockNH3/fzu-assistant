from __future__ import annotations

import hashlib
import re
from datetime import date, timedelta
from typing import Any

from app.domain.entities import DocumentChunk, RawDocument

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_STRIKE_RE = re.compile(r"~~(.+?)~~", re.DOTALL)
_CROSS_REF_RE = re.compile(r"见\s*([0-9]+(?:\.[0-9]+)?(?:\s*Q[0-9]+)?|附录\s*[A-F])")
_MDX_IMPORT_RE = re.compile(r"^\s*(?:import|export)\s+.*$", re.MULTILINE)
_JSX_TAG_RE = re.compile(r"</?(?:Tabs|Tab|Callout|Cards|Card|Steps|Step|FileTree)[^>]*>", re.IGNORECASE)
_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_DATE_RE = re.compile(r"(20\d{2})[-./年](\d{1,2})[-./月](\d{1,2})")
_CODE_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)


def normalize_url(url: str) -> str:
    cleaned = url.strip()
    cleaned = cleaned.replace("/../", "/")
    cleaned = cleaned.replace("webvpn.fzu.edu.cn", "fzu.edu.cn")
    cleaned = re.sub(r"-443\.fzu\.edu\.cn", ".fzu.edu.cn", cleaned)
    return cleaned.rstrip("#")


def stable_doc_id(source: str, url: str, section_path: str, idx: int = 0) -> str:
    key = f"{source}|{normalize_url(url)}|{section_path}|{idx}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def compute_content_hash(title: str, content: str) -> str:
    return hashlib.sha256(f"{title}\n{content}".encode()).hexdigest()[:24]


def extract_frontmatter(text: str) -> tuple[dict[str, str], str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    meta: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if ":" in line and not line.strip().startswith("-"):
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, text[match.end() :]


def strip_mdx_noise(text: str) -> str:
    text = _MDX_IMPORT_RE.sub("", text)
    text = _JSX_TAG_RE.sub("", text)
    return text


def extract_deprecated_segments(text: str) -> tuple[str, list[str]]:
    """剥离 Markdown 删除线 ~~已过时内容~~，避免旧政策污染在线检索。"""
    notes: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        val = re.sub(r"\s+", " ", match.group(1)).strip()
        if val and val != "示例字体":
            notes.append(val[:200])
        return ""

    cleaned = _STRIKE_RE.sub(_replace, text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, notes


def infer_audience(text: str, source: str) -> list[str]:
    if source == "firefly_overview":
        return ["本科生"]
    found: list[str] = []
    if any(k in text for k in ["本科", "大一", "大二", "大三", "转专业", "学士"]):
        found.append("本科生")
    if any(k in text for k in ["研究生", "硕士", "博士", "研一", "学位"]):
        found.append("研究生")
    return found or ["全校"]


def infer_campus(text: str) -> list[str]:
    campuses = [c for c in ["旗山", "铜盘", "怡山", "晋江", "厦门", "泉州"] if c in text]
    return campuses


def infer_department(text: str, fallback: str | None) -> str | None:
    if fallback:
        return fallback
    for dept in ["教务处", "研究生院", "档案馆", "团委", "学工处", "保卫处", "信息办", "财务处", "图书馆"]:
        if dept in text:
            return dept
    return None


def extract_date(text: str, fallback: str | None = None) -> str | None:
    if fallback and re.match(r"20\d{2}-\d{2}-\d{2}", fallback):
        return fallback[:10]
    max_valid = date.today() + timedelta(days=7)
    for match in _DATE_RE.finditer(text):
        y, m, d = match.group(1), int(match.group(2)), int(match.group(3))
        if not (1 <= m <= 12 and 1 <= d <= 31):
            continue
        try:
            dt = date(int(y), m, d)
        except ValueError:
            continue
        if dt <= max_valid:
            return dt.isoformat()
    return fallback


def _split_markdown_table(block: str, max_chars: int) -> list[str]:
    """按行切分超长 Markdown 表格，每个分片都保留表头与分隔行避免丢失列名。"""
    lines = [ln for ln in block.splitlines() if ln.strip()]
    if len(lines) < 3 or not lines[0].lstrip().startswith("|") or "---" not in lines[1]:
        return []
    header = f"{lines[0]}\n{lines[1]}"
    chunks: list[str] = []
    cur = header
    for row in lines[2:]:
        candidate = f"{cur}\n{row}"
        if len(candidate) <= max_chars or cur == header:
            cur = candidate
        else:
            chunks.append(cur)
            cur = f"{header}\n{row}"
    if cur and cur != header:
        chunks.append(cur)
    return chunks


def _split_oversized(body: str, max_chars: int, overlap_chars: int) -> list[str]:
    if len(body) <= max_chars:
        return [body]
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", body) if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        # 表格或单个长段落尽量不从中间腰斩；超长表格按行切分并保留表头
        if len(current) + len(para) + 2 <= max_chars:
            current = f"{current}\n\n{para}" if current else para
        else:
            if current:
                chunks.append(current)
                tail = current[-overlap_chars:] if overlap_chars > 0 and not current.lstrip().startswith("|") else ""
                current = f"{tail}\n{para}".strip() if tail else para
                if len(current) <= max_chars:
                    continue
                # 当前 para 依然超长，先剥离 tail 再切分 para
                current = ""
            table_parts = _split_markdown_table(para, max_chars)
            if table_parts:
                chunks.extend(table_parts)
            else:
                for start in range(0, len(para), max(1, max_chars - overlap_chars)):
                    chunks.append(para[start : start + max_chars])
    if current:
        chunks.append(current)
    return chunks


def _build_aliases(sec_title: str, content: str, source: str) -> list[str]:
    aliases: list[str] = []
    combined_title = sec_title.upper()
    if "挂" in sec_title and ("转专业" in sec_title or "转" in sec_title):
        aliases.extend(["挂科影响转专业吗", "挂科还能转专业吗"])
    if "学生证" in sec_title:
        aliases.extend(["补办学生证", "学生证丢了怎么办"])
    if "校园网" in sec_title:
        aliases.extend(["连校园网", "宽带认证"])
    if ("VPN" in combined_title and "邮箱" not in sec_title) or "webvpn" in content.lower() or "vpn2.fzu.edu.cn" in content.lower():
        aliases.extend(["WebVPN", "校外访问教务处", "校外连VPN", "aTrust"])
    if "转专业" in sec_title and "限制" in sec_title:
        aliases.extend(["哪些人不能转专业", "转专业资格限制"])
    if "实验班" in sec_title or "数理综合班" in sec_title:
        aliases.extend(["校级实验班", "数智实验班"])
    if source == "firefly_overview" and "机考" in sec_title:
        aliases.extend(["计算机转专业机考", "PTA机考"])
    if "成绩" in sec_title and "认定" in sec_title:
        aliases.extend(["学分互认", "课程学分认定"])
    if "补修" in sec_title or "免听" in sec_title:
        aliases.extend(["转专业后补课", "申请免听"])
    return list(dict.fromkeys(aliases))


def chunk_raw_document(raw: RawDocument, cfg: dict[str, Any]) -> list[DocumentChunk]:
    """按结构感知策略切分原始文档，保留标题面包屑、交叉引用与删除线过期隔离。"""
    max_chars = int(cfg.get("max_chars", 720))
    overlap_chars = int(cfg.get("overlap_chars", 80))
    min_chars = int(cfg.get("min_chars", 24))

    meta, body = extract_frontmatter(raw.content)
    if raw.content_type in {"mdx", "markdown"}:
        body = strip_mdx_noise(body)

    doc_title = meta.get("title") or raw.title
    pub_date = extract_date(body[:400], meta.get("published") or meta.get("date") or raw.publish_date)
    norm_url = normalize_url(raw.url)

    # 非 Markdown 文档（如教务通知、办事指南、附件正文）优先整条或按段落切分
    if raw.content_type not in {"markdown", "mdx"}:
        cleaned, dep_notes = extract_deprecated_segments(body)
        if not cleaned or len(cleaned) < min_chars:
            return []
        parts = _split_oversized(cleaned, max_chars, overlap_chars)
        base_extra = dict(raw.extra) if raw.extra else {}
        if raw.attachments and "attachments" not in base_extra:
            base_extra["attachments"] = raw.attachments
        chunks: list[DocumentChunk] = []
        for idx, part in enumerate(parts):
            sec_path = raw.section_prefix or doc_title
            chunks.append(
                DocumentChunk(
                    doc_id=stable_doc_id(raw.source, norm_url, sec_path, idx),
                    source=raw.source,
                    authority_level=raw.authority_level,
                    title=doc_title,
                    section_path=sec_path,
                    url=norm_url,
                    content_md=part,
                    content_hash=compute_content_hash(doc_title, part),
                    publish_date=pub_date,
                    department=infer_department(f"{doc_title}\n{part}", raw.department),
                    category=raw.category,
                    campus=infer_campus(part),
                    audience=infer_audience(f"{doc_title}\n{part}", raw.source),
                    deprecated_notes=dep_notes if idx == 0 else [],
                    cross_refs=_CROSS_REF_RE.findall(part),
                    aliases=_build_aliases(doc_title, part, raw.source),
                    content_type=raw.content_type,
                    extra=dict(base_extra),
                )
            )
        return chunks

    # Markdown / MDX：按标题层级切分（维护 h1-h4 面包屑）
    # 先保护代码块中的 `#` 注释不被误判为标题
    fence_placeholders: dict[str, str] = {}

    def _mask_code(m: re.Match[str]) -> str:
        token = f"__CODE_BLOCK_{len(fence_placeholders)}__"
        fence_placeholders[token] = m.group(0)
        return token

    masked = _CODE_FENCE_RE.sub(_mask_code, body)
    lines = masked.splitlines()

    heading_stack: list[tuple[int, str]] = []
    sections: list[tuple[str, str, list[str]]] = []
    buf: list[str] = []

    def _flush() -> None:
        text = "\n".join(buf).strip()
        buf.clear()
        if not text:
            return
        for tok, orig in fence_placeholders.items():
            text = text.replace(tok, orig)
        # 图片保留 alt 描述作为轻语义线索
        text = _IMAGE_RE.sub(lambda m: f"[配图：{m.group(1)}]" if m.group(1).strip() else "", text).strip()
        if not text:
            return
        path_parts = [h[1] for h in heading_stack]
        sec_title = path_parts[-1] if path_parts else doc_title
        sec_path = " > ".join([raw.section_prefix] + path_parts if raw.section_prefix else path_parts) or doc_title
        sections.append((sec_title, sec_path, [text]))

    for line in lines:
        hm = _HEADING_RE.match(line)
        if hm:
            _flush()
            level = len(hm.group(1))
            htitle = hm.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, htitle))
        else:
            buf.append(line)
    _flush()

    chunks = []
    for sec_title, sec_path, text_list in sections:
        raw_sec = "\n".join(text_list)
        cleaned, dep_notes = extract_deprecated_segments(raw_sec)
        # 如果整节全被删除线划掉，仍保留一条 deprecated 记录用于追溯与评测验证
        if not cleaned:
            if dep_notes:
                chunks.append(
                    DocumentChunk(
                        doc_id=stable_doc_id(raw.source, norm_url, sec_path, 0),
                        source=raw.source,
                        authority_level=raw.authority_level,
                        title=sec_title,
                        section_path=sec_path,
                        url=norm_url,
                        content_md="; ".join(dep_notes),
                        content_hash=compute_content_hash(sec_title, "; ".join(dep_notes)),
                        publish_date=pub_date,
                        department=infer_department(sec_title, raw.department),
                        category=raw.category,
                        deprecated_notes=dep_notes,
                        expiry_status="deprecated",
                        content_type=raw.content_type,
                    )
                )
            continue
        if len(cleaned) < min_chars:
            continue
        parts = _split_oversized(cleaned, max_chars, overlap_chars)
        for idx, part in enumerate(parts):
            full_title = sec_title if sec_title == doc_title else f"{doc_title} · {sec_title}"
            # 清理重复标题
            if sec_title in {"前言", "写在最后", "维护说明"} and idx > 0:
                continue
            chunks.append(
                DocumentChunk(
                    doc_id=stable_doc_id(raw.source, norm_url, sec_path, idx),
                    source=raw.source,
                    authority_level=raw.authority_level,
                    title=full_title,
                    section_path=sec_path,
                    url=norm_url,
                    content_md=part,
                    content_hash=compute_content_hash(full_title, part),
                    publish_date=pub_date,
                    department=infer_department(f"{full_title}\n{part}", raw.department),
                    category=raw.category,
                    campus=infer_campus(part),
                    audience=infer_audience(f"{sec_path}\n{part}", raw.source),
                    deprecated_notes=dep_notes if idx == 0 else [],
                    cross_refs=list(dict.fromkeys(_CROSS_REF_RE.findall(part))),
                    aliases=_build_aliases(sec_title, part, raw.source),
                    content_type=raw.content_type,
                    confidence=0.95 if raw.source == "firefly_overview" else 0.9,
                )
            )
    return chunks
