from __future__ import annotations

import io
import json
from pathlib import Path

from docx import Document
from openpyxl import Workbook

from app.application.services.chunking import chunk_raw_document
from app.application.services.retrieval import hits_to_citations
from app.domain.entities import RawDocument, RetrievalHit
from app.infrastructure.attachments.classifier import classify_attachment
from app.infrastructure.attachments.parser import (
    extract_filename_from_cd,
    mask_pii,
    parse_attachment_bytes,
)
from app.infrastructure.sources.attachment_source import FzuNotifyAttachmentsSource
from app.infrastructure.sources.notify_crawler import _extract_detail, extract_attachments


def test_extract_attachments_finds_vsb_download_jsp_outside_body() -> None:
    html = """
    <html><body>
      <nav><a href="/system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=1&wbfileid=999">全局导航</a></nav>
      <div class="xl_main">
        <div class="v_news_content"><p>考试安排见附件。</p></div>
        <ul>
          <li>附件【<a href="/system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=1744984858&wbfileid=18611484">2601线性代数期末考.xlsx</a>】已下载12次</li>
          <li>附件【<a href="/system/_content/download.jsp?urltype=news.DownloadAttachUrl&owner=1744984858&wbfileid=18611484">重复链接</a>】</li>
          <li><a href="/__local/a/b/c.pdf?e=.pdf">评定细则</a></li>
        </ul>
      </div>
    </body></html>
    """.encode()

    text, _, atts = _extract_detail(html, "https://jwch.fzu.edu.cn/info/1036/14970.htm")
    assert "考试安排见附件" in text
    assert len(atts) == 2
    assert atts[0]["name"] == "2601线性代数期末考.xlsx"
    assert atts[0]["ext"] == ".xlsx"
    assert "wbfileid=18611484" in atts[0]["url"]
    assert atts[1]["name"] == "评定细则"
    assert atts[1]["ext"] == ".pdf"
    # nav 内的全局链接不应被抓取
    assert all("wbfileid=999" not in a["url"] for a in atts)


def test_extract_attachments_standalone_dedup() -> None:
    html = '<a href="/a.doc"> /foo.doc </a><a href="https://jwch.fzu.edu.cn/a.doc">foo.doc</a>'
    atts = extract_attachments(html, "https://jwch.fzu.edu.cn/info/1.htm")
    assert len(atts) == 1
    assert atts[0]["name"] == "foo.doc"
    assert atts[0]["ext"] == ".doc"


def test_classify_attachment_three_tiers() -> None:
    # T1：空白表单 / 公示名单 / 压缩包
    t, _ = classify_attachment(attachment_name="本科生转专业申请表.docx", ext=".docx", parent_title="转专业通知", publish_date="2026-03-01")
    assert t == "skip_link_only"
    t, _ = classify_attachment(attachment_name="2026年拟录取名单公示.xlsx", ext=".xlsx", parent_title="公示", publish_date="2026-04-01")
    assert t == "skip_link_only"
    t, _ = classify_attachment(attachment_name="相关材料.rar", ext=".rar", parent_title="教学通知", publish_date="2026-05-01")
    assert t == "skip_link_only"

    # T2：高价值规则类
    t, _ = classify_attachment(
        attachment_name="研究生国家奖学金评定细则.docx",
        ext=".docx",
        parent_title="评定细则通知",
        publish_date="2026-10-19",
    )
    assert t == "ingest_rag"
    t, _ = classify_attachment(
        attachment_name="福州大学学生手册.pdf",
        ext=".pdf",
        parent_title="学生手册",
        publish_date="2022-09-01",
    )
    assert t == "ingest_rag"

    # T3：考表/一览表
    t, _ = classify_attachment(
        attachment_name="2601线性代数期末考-12.27下午.xlsx",
        ext=".xlsx",
        parent_title="期末考试安排",
        publish_date="2026-12-18",
    )
    assert t == "on_demand"


def test_parse_docx_and_xlsx_and_mask_pii() -> None:
    doc = Document()
    doc.add_heading("评定条件", level=1)
    doc.add_paragraph("联系人张三，身份证 350102200001011234，手机 13800138000，办公电话 0591-22865161。")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "项目"
    tbl.cell(0, 1).text = "分值"
    tbl.cell(1, 0).text = "CCF A 类论文"
    tbl.cell(1, 1).text = "20 分"
    buf = io.BytesIO()
    doc.save(buf)

    text, status = parse_attachment_bytes(buf.getvalue(), ".docx")
    assert status == "ok"
    assert "# 评定条件" in text
    assert "[身份证号已脱敏]" in text
    assert "[手机号已脱敏]" in text
    assert "0591-22865161" in text
    assert "CCF A 类论文" in text

    wb = Workbook()
    ws = wb.active
    ws.title = "考表"
    ws.append(["课程", "教室", "时间"])
    ws.append(["线性代数", "铜盘B509", "12月27日下午"])
    xbuf = io.BytesIO()
    wb.save(xbuf)
    xtext, xstatus = parse_attachment_bytes(xbuf.getvalue(), ".xlsx")
    assert xstatus == "ok"
    assert "### 工作表：考表" in xtext
    assert "| 课程 | 教室 | 时间 |" in xtext
    assert "铜盘B509" in xtext


def test_chunk_preserves_table_header_and_attachment_extra() -> None:
    header = "| 课程 | 教室 | 时间 |\n| --- | --- | --- |"
    rows = "\n".join(f"| 高等数学第{i}班 | 公共教学楼西{i}-101 | 2026年12月27日下午 |" for i in range(40))
    raw = RawDocument(
        source="fzu_notify_attach",
        title="期末考试安排 · 附件：考表.xlsx",
        url="https://jwch.fzu.edu.cn/info/1036/14970.htm",
        content=f"{header}\n{rows}",
        authority_level=0.86,
        content_type="attachment",
        publish_date="2026-12-18",
        extra={
            "attachment_name": "考表.xlsx",
            "attachment_url": "https://jwch.fzu.edu.cn/system/_content/download.jsp?wbfileid=1",
            "ext": ".xlsx",
        },
    )
    chunks = chunk_raw_document(raw, {"max_chars": 300, "overlap_chars": 40, "min_chars": 20})
    assert len(chunks) >= 2
    for ch in chunks:
        assert "| 课程 | 教室 | 时间 |" in ch.content_md
        assert ch.extra["attachment_url"].endswith("wbfileid=1")

    cites = hits_to_citations([RetrievalHit(chunk=chunks[0], final_score=0.9)])
    assert cites[0].attachments == [
        {
            "name": "考表.xlsx",
            "url": "https://jwch.fzu.edu.cn/system/_content/download.jsp?wbfileid=1",
            "ext": ".xlsx",
        }
    ]


def test_attachment_source_and_cd_filename(tmp_path: Path) -> None:
    manifest = tmp_path / "manifest.jsonl"
    texts = tmp_path / "texts.jsonl"
    manifest.write_text(
        json.dumps(
            {
                "attachment_id": "abc",
                "url": "https://ccds.fzu.edu.cn/system/_content/download.jsp?wbfileid=18567337",
                "name": "评定细则.docx",
                "ext": ".docx",
                "tier": "ingest_rag",
                "parent_url": "https://ccds.fzu.edu.cn/info/1160/12064.htm",
                "parent_title": "研究生国家奖学金评定细则",
                "publish_date": "2026-11-17",
                "department": "计算机与大数据学院",
                "category": "通知公告",
                "sha256": "deadbeef",
                "status": "ok",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    texts.write_text(
        json.dumps({"attachment_id": "abc", "text": "参评论文须为本专业相关高水平期刊论文。"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    src = FzuNotifyAttachmentsSource(manifest_path=manifest, texts_path=texts)
    docs = src.load()
    assert len(docs) == 1
    assert docs[0].source == "fzu_notify_attach"
    assert docs[0].content_type == "attachment"
    assert docs[0].extra["attachment_name"] == "评定细则.docx"

    cd = "attachment; filename*=utf-8''%E8%AF%84%E5%AE%9A%E7%BB%86%E5%88%99.docx"
    assert extract_filename_from_cd(cd) == "评定细则.docx"
    masked, idc, mc = mask_pii("35010220000101123X 13912345678")
    assert idc == 1 and mc == 1 and "350102" not in masked
