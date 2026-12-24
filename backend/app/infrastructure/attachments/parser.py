from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import unquote

_ID_CARD_RE = re.compile(r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)")
_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_CD_UTF8_RE = re.compile(r"filename\*\s*=\s*(?:utf-8|UTF-8)''([^;\s]+)")
_CD_PLAIN_RE = re.compile(r'filename\s*=\s*"?([^";]+)"?')


def extract_filename_from_cd(content_disposition: str | None) -> str | None:
    if not content_disposition:
        return None
    m_utf8 = _CD_UTF8_RE.search(content_disposition)
    if m_utf8:
        return unquote(m_utf8.group(1)).strip()
    m_plain = _CD_PLAIN_RE.search(content_disposition)
    if m_plain:
        raw = unquote(m_plain.group(1)).strip()
        try:
            # 处理部分旧服务器直接输出 latin-1 字节的中文文件名
            if any(ord(ch) > 127 for ch in raw):
                fixed = raw.encode("latin-1").decode("utf-8")
                return fixed
        except Exception:
            pass
        return raw
    return None


def mask_pii(text: str) -> tuple[str, int, int]:
    """脱敏 18 位身份证号与 11 位个人手机号，保留校内办公座机与规则正文。"""
    id_count = 0
    mobile_count = 0

    def _mask_id(_: re.Match[str]) -> str:
        nonlocal id_count
        id_count += 1
        return "[身份证号已脱敏]"

    def _mask_mobile(_: re.Match[str]) -> str:
        nonlocal mobile_count
        mobile_count += 1
        return "[手机号已脱敏]"

    cleaned = _ID_CARD_RE.sub(_mask_id, text)
    cleaned = _MOBILE_RE.sub(_mask_mobile, cleaned)
    return cleaned, id_count, mobile_count


def _format_md_table(rows: list[list[str]], max_rows: int = 200) -> str:
    norm: list[list[str]] = []
    for row in rows:
        cleaned = [re.sub(r"\s+", " ", str(c or "")).strip().replace("|", "\\|") for c in row]
        if any(cleaned):
            norm.append(cleaned)
    if not norm:
        return ""
    col_count = max(len(r) for r in norm)
    if col_count == 0:
        return ""
    padded = [r + [""] * (col_count - len(r)) for r in norm[: max_rows + 1]]
    header = padded[0]
    sep = ["---"] * col_count
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
    for row in padded[1:]:
        lines.append("| " + " | ".join(row) + " |")
    if len(norm) > max_rows + 1:
        lines.append(f"\n（表格共 {len(norm) - 1} 行，已截断保留前 {max_rows} 行，完整内容请下载原附件）")
    return "\n".join(lines)


def _parse_docx_bytes(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts: list[str] = []

    # 按文档原生顺序遍历段落与表格
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            txt = "".join(child.itertext()).strip()
            if not txt:
                continue
            pstyle = ""
            pPr = child.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pPr")
            if pPr is not None:
                ps = pPr.find("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pStyle")
                if ps is not None:
                    pstyle = str(ps.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") or "")
            if pstyle.lower().startswith("heading"):
                lvl = pstyle[-1] if pstyle[-1].isdigit() else "2"
                parts.append("#" * min(4, int(lvl)) + " " + txt)
            else:
                parts.append(txt)
        elif tag == "tbl":
            ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
            rows: list[list[str]] = []
            for tr in child.findall(f"{ns}tr"):
                cells = [re.sub(r"\s+", " ", "".join(tc.itertext())).strip() for tc in tr.findall(f"{ns}tc")]
                rows.append(cells)
            tbl_md = _format_md_table(rows)
            if tbl_md:
                parts.append(tbl_md)
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(parts)).strip()


def _parse_xlsx_bytes(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts: list[str] = []
    try:
        for name in wb.sheetnames[:8]:
            ws = wb[name]
            rows: list[list[str]] = []
            for idx, r in enumerate(ws.iter_rows(values_only=True)):
                rows.append(["" if v is None else str(v) for v in r])
                if idx >= 260:
                    break
            tbl_md = _format_md_table(rows, max_rows=200)
            if tbl_md:
                parts.append(f"### 工作表：{name}\n\n{tbl_md}")
    finally:
        wb.close()
    return "\n\n".join(parts).strip()


def _parse_xls_bytes(data: bytes) -> str:
    import xlrd

    wb = xlrd.open_workbook(file_contents=data)
    parts: list[str] = []
    for name in wb.sheet_names()[:8]:
        ws = wb.sheet_by_name(name)
        rows: list[list[str]] = []
        for r_idx in range(min(ws.nrows, 260)):
            rows.append([str(ws.cell_value(r_idx, c_idx)) for c_idx in range(ws.ncols)])
        tbl_md = _format_md_table(rows, max_rows=200)
        if tbl_md:
            parts.append(f"### 工作表：{name}\n\n{tbl_md}")
    return "\n\n".join(parts).strip()


def _parse_pdf_bytes(data: bytes, max_pages: int = 40) -> tuple[str, str]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    total_pages = len(reader.pages)
    texts: list[str] = []
    for page in reader.pages[:max_pages]:
        txt = (page.extract_text() or "").strip()
        if txt:
            texts.append(txt)
    joined = re.sub(r"\n{3,}", "\n\n", "\n\n".join(texts)).strip()
    if len(joined) < 40 and total_pages > 0:
        return "", "needs_ocr"
    if total_pages > max_pages:
        joined += f"\n\n（PDF 共 {total_pages} 页，已提取前 {max_pages} 页）"
    return joined, "ok"


def _parse_text_bytes(data: bytes) -> str:
    for enc in ("utf-8", "gb18030", "utf-16", "latin-1"):
        try:
            return data.decode(enc).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip()


def _try_convert_legacy_doc(data: bytes) -> tuple[str, str]:
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return "", "skipped_legacy_doc"
    with tempfile.TemporaryDirectory() as tmpdir:
        src = Path(tmpdir) / "input.doc"
        src.write_bytes(data)
        try:
            subprocess.run(
                [soffice, "--headless", "--convert-to", "docx", "--outdir", tmpdir, str(src)],
                check=True,
                timeout=30,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            dst = Path(tmpdir) / "input.docx"
            if dst.exists():
                return _parse_docx_bytes(dst.read_bytes()), "ok"
        except Exception:
            return "", "failed_legacy_doc"
    return "", "failed_legacy_doc"


def parse_attachment_bytes(data: bytes, ext: str, *, max_chars: int = 30000) -> tuple[str, str]:
    """按扩展名解析附件字节流，返回 (脱敏后文本, 状态)。"""
    ext_low = (ext or "").lower().strip()
    if not data:
        return "", "empty"

    try:
        if ext_low == ".docx":
            text, status = _parse_docx_bytes(data), "ok"
        elif ext_low == ".pdf":
            text, status = _parse_pdf_bytes(data)
        elif ext_low == ".xlsx":
            text, status = _parse_xlsx_bytes(data), "ok"
        elif ext_low == ".xls":
            text, status = _parse_xls_bytes(data), "ok"
        elif ext_low in {".txt", ".csv", ".md"}:
            text, status = _parse_text_bytes(data), "ok"
        elif ext_low == ".doc":
            text, status = _try_convert_legacy_doc(data)
        else:
            return "", f"skipped_ext_{ext_low or 'unknown'}"
    except Exception as exc:
        return "", f"parse_error:{type(exc).__name__}"

    if status != "ok":
        return "", status

    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 20:
        return "", "empty_text"

    masked, _, _ = mask_pii(text[:max_chars])
    return masked, "ok"
