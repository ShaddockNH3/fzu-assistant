from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.domain.entities import now_iso
from app.infrastructure.attachments.classifier import classify_attachment
from app.infrastructure.attachments.parser import extract_filename_from_cd, parse_attachment_bytes
from app.infrastructure.sources.notify_crawler import (
    _attachment_dedup_key,
    _infer_attachment_ext,
    extract_attachments,
)

logger = logging.getLogger(__name__)

_ALLOWED_HOST_SUFFIXES = (".fzu.edu.cn", "fzu.edu.cn", ".fdzcxy.edu.cn", "fdzcxy.edu.cn")
_MENTION_ATT_WORDS = ("附件", "附表", "下载", "详见下", "download.jsp")
_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) fzu-assistant/2.0"}


def _is_allowed_host(url: str) -> bool:
    host = urlparse(url).netloc.split(":")[0].lower()
    return any(host == s or host.endswith(s) for s in _ALLOWED_HOST_SUFFIXES)


def _attachment_id(url: str) -> str:
    return hashlib.sha256(_attachment_dedup_key(url).encode("utf-8")).hexdigest()[:20]


def _load_jsonl_map(path: Path, key_field: str) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                k = str(rec.get(key_field, ""))
                if k:
                    out[k] = rec
            except Exception:
                continue
    return out


def _detect_magic_ext(data: bytes) -> str:
    if data.startswith(b"%PDF-"):
        return ".pdf"
    if data.startswith(b"PK\x03\x04"):
        # 通过 zip 内文件名区分 docx / xlsx / pptx
        if b"word/" in data[:4096]:
            return ".docx"
        if b"xl/" in data[:4096]:
            return ".xlsx"
        if b"ppt/" in data[:4096]:
            return ".pptx"
        return ".zip"
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        return ".doc"
    if data.startswith(b"Rar!"):
        return ".rar"
    return ""


async def backfill_missing_attachment_links(
    *,
    snapshot_path: Path,
    backfill_path: Path,
    years: set[str] | None = None,
    limit: int | None = None,
    global_concurrency: int = 20,
    per_host_concurrency: int = 3,
    timeout_s: float = 12.0,
) -> dict[str, int]:
    """对快照中提及附件但未提取到链接的历史详情页做增量回填，结果写入独立的 backfill JSONL。"""
    existing = _load_jsonl_map(backfill_path, "url")
    candidates: list[dict[str, Any]] = []
    with snapshot_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            url = str(d.get("url", ""))
            if not url or url in existing or not _is_allowed_host(url):
                continue
            if d.get("attachments"):
                continue
            pub_date = str(d.get("publish_date") or "")
            if years and pub_date[:4] not in years:
                continue
            content = str(d.get("content") or "")
            category = str(d.get("category") or "")
            is_download_short = ("下载" in category or "资料" in category) and len(content.strip()) < 80
            if not is_download_short and not any(w in content for w in _MENTION_ATT_WORDS):
                continue
            candidates.append(d)
            if limit and len(candidates) >= limit:
                break

    stats = {
        "candidates": len(candidates),
        "already_checked": len(existing),
        "checked_now": 0,
        "docs_found_attachments": 0,
        "total_attachments_found": 0,
        "fetch_failed": 0,
    }
    if not candidates:
        return stats

    backfill_path.parent.mkdir(parents=True, exist_ok=True)
    global_sem = asyncio.Semaphore(global_concurrency)
    host_sems: dict[str, asyncio.Semaphore] = {}
    limits = httpx.Limits(max_connections=global_concurrency + 4, max_keepalive_connections=min(16, global_concurrency))

    async with httpx.AsyncClient(
        headers=_HEADERS,
        timeout=timeout_s,
        follow_redirects=True,
        verify=False,
        limits=limits,
    ) as client:
        with backfill_path.open("a", encoding="utf-8") as out_fh:
            batch_size = 48
            for start in range(0, len(candidates), batch_size):
                batch = candidates[start : start + batch_size]

                async def _fetch_one(rec: dict[str, Any]) -> dict[str, Any]:
                    url = str(rec["url"])
                    host = urlparse(url).netloc
                    if host not in host_sems:
                        host_sems[host] = asyncio.Semaphore(per_host_concurrency)
                    try:
                        async with global_sem:
                            async with host_sems[host]:
                                resp = await client.get(url)
                        final_url = str(resp.url)
                        if "sso.fzu.edu.cn" in final_url or "clogin.jsp" in final_url:
                            return {"url": url, "status": "sso", "attachments": [], "checked_at": now_iso()}
                        if resp.status_code != 200:
                            return {"url": url, "status": f"http_{resp.status_code}", "attachments": [], "checked_at": now_iso()}
                        atts = extract_attachments(resp.content, final_url)
                        return {"url": url, "status": "ok", "attachments": atts, "checked_at": now_iso()}
                    except Exception:
                        return {"url": url, "status": "error", "attachments": [], "checked_at": now_iso()}

                results = await asyncio.gather(*(_fetch_one(r) for r in batch))
                for res in results:
                    stats["checked_now"] += 1
                    if res["status"] == "ok":
                        atts = res["attachments"]
                        if atts:
                            stats["docs_found_attachments"] += 1
                            stats["total_attachments_found"] += len(atts)
                    else:
                        stats["fetch_failed"] += 1
                    out_fh.write(json.dumps(res, ensure_ascii=False) + "\n")
                out_fh.flush()
    return stats


async def download_and_parse_attachments(
    *,
    snapshot_path: Path,
    backfill_path: Path,
    manifest_path: Path,
    texts_path: Path,
    years: set[str] | None = None,
    include_on_demand: bool = False,
    limit: int | None = None,
    max_bytes: int = 15 * 1024 * 1024,
    global_concurrency: int = 12,
    per_host_concurrency: int = 2,
    timeout_s: float = 20.0,
) -> dict[str, int]:
    """合并快照与回填链接，按三档规则仅下载并解析高价值附件，缓存到独立 manifest/texts JSONL。"""
    backfill_map = _load_jsonl_map(backfill_path, "url")
    existing_manifest = _load_jsonl_map(manifest_path, "attachment_id")
    allowed_tiers = {"ingest_rag", "on_demand"} if include_on_demand else {"ingest_rag"}
    min_year = min(int(y) for y in years if y.isdigit()) if years else 2024

    tasks: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    tier_counts = {"skip_link_only": 0, "ingest_rag": 0, "on_demand": 0}

    with snapshot_path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            parent_url = str(d.get("url", ""))
            parent_title = str(d.get("title", ""))
            pub_date = d.get("publish_date")
            dept = d.get("department")
            category = str(d.get("category") or "")
            if years and str(pub_date or "")[:4] not in years:
                continue

            raw_atts: list[dict[str, Any]] = list(d.get("attachments") or [])
            patched = backfill_map.get(parent_url, {}).get("attachments") or []
            raw_atts.extend(patched)
            if not raw_atts:
                continue

            for a in raw_atts:
                if not isinstance(a, dict):
                    continue
                att_url = str(a.get("url", "")).strip()
                if not att_url or not _is_allowed_host(att_url):
                    continue
                aid = _attachment_id(att_url)
                if aid in seen_ids:
                    continue
                seen_ids.add(aid)
                att_name = str(a.get("name", "") or "附件").strip()
                ext = str(a.get("ext") or _infer_attachment_ext(att_url, att_name)).lower()
                tier, reason = classify_attachment(
                    attachment_name=att_name,
                    ext=ext,
                    parent_title=parent_title,
                    publish_date=str(pub_date) if pub_date else None,
                    category=category,
                    min_year_for_ingest=min_year,
                )
                tier_counts[tier] += 1
                if tier not in allowed_tiers:
                    continue
                if aid in existing_manifest:
                    continue
                tasks.append(
                    {
                        "attachment_id": aid,
                        "url": att_url,
                        "name": att_name,
                        "ext": ext,
                        "tier": tier,
                        "reason": reason,
                        "parent_url": parent_url,
                        "parent_title": parent_title,
                        "publish_date": pub_date,
                        "department": dept,
                        "category": category,
                    }
                )
                if limit and len(tasks) >= limit:
                    break
            if limit and len(tasks) >= limit:
                break

    stats: dict[str, int] = {
        **{f"tier_{k}": v for k, v in tier_counts.items()},
        "already_processed": len(existing_manifest),
        "queued_now": len(tasks),
        "parsed_ok": 0,
        "skipped_or_needs_ocr": 0,
        "failed": 0,
    }
    if not tasks:
        return stats

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    texts_path.parent.mkdir(parents=True, exist_ok=True)
    global_sem = asyncio.Semaphore(global_concurrency)
    host_sems: dict[str, asyncio.Semaphore] = {}
    limits = httpx.Limits(max_connections=global_concurrency + 4, max_keepalive_connections=min(12, global_concurrency))

    async with httpx.AsyncClient(
        headers=_HEADERS,
        timeout=timeout_s,
        follow_redirects=True,
        verify=False,
        limits=limits,
    ) as client:
        with manifest_path.open("a", encoding="utf-8") as mf, texts_path.open("a", encoding="utf-8") as tf:
            batch_size = 24
            for start in range(0, len(tasks), batch_size):
                batch = tasks[start : start + batch_size]

                async def _process_one(t: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
                    url = t["url"]
                    host = urlparse(url).netloc
                    if host not in host_sems:
                        host_sems[host] = asyncio.Semaphore(per_host_concurrency)
                    try:
                        async with global_sem:
                            async with host_sems[host]:
                                async with client.stream("GET", url) as resp:
                                    final_url = str(resp.url)
                                    if "sso.fzu.edu.cn" in final_url or "clogin.jsp" in final_url:
                                        return {**t, "status": "sso", "parsed_chars": 0, "updated_at": now_iso()}, None
                                    if resp.status_code != 200:
                                        return {**t, "status": f"http_{resp.status_code}", "parsed_chars": 0, "updated_at": now_iso()}, None
                                    cl = resp.headers.get("content-length")
                                    if cl and cl.isdigit() and int(cl) > max_bytes:
                                        return {**t, "status": "skipped_too_large", "size_bytes": int(cl), "parsed_chars": 0, "updated_at": now_iso()}, None
                                    cd_name = extract_filename_from_cd(resp.headers.get("content-disposition"))
                                    buf = bytearray()
                                    async for chunk in resp.aiter_bytes():
                                        buf.extend(chunk)
                                        if len(buf) > max_bytes:
                                            return {**t, "status": "skipped_too_large", "size_bytes": len(buf), "parsed_chars": 0, "updated_at": now_iso()}, None
                                    data = bytes(buf)
                    except Exception as exc:
                        return {**t, "status": f"download_error:{type(exc).__name__}", "parsed_chars": 0, "updated_at": now_iso()}, None

                    filename = cd_name or t["name"]
                    ext = t["ext"] or _infer_attachment_ext(url, filename) or _detect_magic_ext(data)
                    # 下载后若发现真实扩展名是压缩包，直接跳过
                    if ext in {".zip", ".rar", ".7z"}:
                        return {
                            **t,
                            "name": filename,
                            "ext": ext,
                            "size_bytes": len(data),
                            "status": "skipped_archive",
                            "parsed_chars": 0,
                            "updated_at": now_iso(),
                        }, None

                    sha = hashlib.sha256(data).hexdigest()[:24]
                    parsed_text, status = parse_attachment_bytes(data, ext)
                    meta = {
                        **t,
                        "name": filename,
                        "ext": ext,
                        "size_bytes": len(data),
                        "sha256": sha,
                        "status": status,
                        "parsed_chars": len(parsed_text),
                        "updated_at": now_iso(),
                    }
                    return meta, (parsed_text if status == "ok" else None)

                results = await asyncio.gather(*(_process_one(t) for t in batch))
                for meta, text in results:
                    st = meta["status"]
                    if st == "ok" and text:
                        stats["parsed_ok"] += 1
                        tf.write(
                            json.dumps(
                                {
                                    "attachment_id": meta["attachment_id"],
                                    "text": text,
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                    elif st.startswith(("skipped", "needs_ocr", "empty")):
                        stats["skipped_or_needs_ocr"] += 1
                    else:
                        stats["failed"] += 1
                    mf.write(json.dumps(meta, ensure_ascii=False) + "\n")
                mf.flush()
                tf.flush()
    return stats
