from __future__ import annotations

from typing import Literal

AttachmentTier = Literal["skip_link_only", "ingest_rag", "on_demand"]

# T1：空白表格、压缩包、纯名单/公示等，默认仅保留名称与下载链接
_ARCHIVE_EXTS = {".zip", ".rar", ".7z", ".tar", ".gz"}
_PARSEABLE_DOC_EXTS = {".docx", ".pdf", ".doc", ".txt", ".csv", ".md", ".rtf"}
_PARSEABLE_SHEET_EXTS = {".xlsx", ".xls"}

_BLANK_FORM_KWS = (
    "申请表",
    "报名表",
    "登记表",
    "承诺书",
    "推荐表",
    "审批表",
    "汇总表",
    "统计表",
    "确认书",
    "申报表",
    "备案表",
    "模板",
    "样表",
    "空表",
    "封面",
    "回执",
    "签到表",
    "签收表",
    "委托书",
    "证明模板",
    "调查表",
    "测评表",
    "考核表",
)

_PII_LIST_KWS = (
    "名单",
    "拟录取",
    "拟推荐",
    "拟获得",
    "拟资助",
    "公示",
    "获奖",
    "通过人员",
    "面试名单",
    "复试名单",
    "成绩单",
    "分班表",
    "座次表",
    "座位表",
    "排班表",
    "通讯录",
    "联系方式",
)

_ON_DEMAND_TABLE_KWS = (
    "考表",
    "期末考",
    "期末考试",
    "期中考",
    "补考",
    "缓考",
    "考试安排",
    "课表",
    "教材",
    "一览表",
    "时间表",
    "日程表",
)

_HIGH_VALUE_RULE_KWS = (
    "细则",
    "办法",
    "方案",
    "指南",
    "流程",
    "培养方案",
    "手册",
    "规定",
    "章程",
    "条例",
    "规范",
    "须知",
    "大纲",
    "说明",
    "要求",
    "标准",
    "实施意见",
    "管理办法",
    "评选条件",
    "评定标准",
    "转专业",
    "推免",
    "奖学金",
    "学位",
    "毕业",
    "学分",
    "校历",
    "作息",
    "常见问题",
    "指导性",
)


def classify_attachment(
    *,
    attachment_name: str,
    ext: str,
    parent_title: str = "",
    publish_date: str | None = None,
    category: str = "",
    min_year_for_ingest: int = 2024,
) -> tuple[AttachmentTier, str]:
    """根据文件名、扩展名、父标题与年份将附件分为三档：skip_link_only / ingest_rag / on_demand。"""
    ext_low = (ext or "").lower().strip()
    name_low = attachment_name.lower()
    combined = f"{attachment_name} {parent_title}"

    if ext_low in _ARCHIVE_EXTS:
        return "skip_link_only", "archive_ext"

    # 空白表单 / 模板类：同学只需下载，正文无检索价值
    if any(k in attachment_name for k in _BLANK_FORM_KWS):
        return "skip_link_only", "blank_form"

    # 名单 / 公示类：高噪声 + 个人隐私风险
    if any(k in attachment_name for k in _PII_LIST_KWS):
        return "skip_link_only", "pii_or_publicity_list"

    # 若父标题本身就是纯粹名单公示且附件不是规则类，则仅保留链接
    has_rule_kw = any(k in combined for k in _HIGH_VALUE_RULE_KWS)
    if any(k in parent_title for k in ("名单", "拟录取", "拟推荐", "公示")) and not any(
        k in attachment_name for k in ("细则", "办法", "方案", "指南", "流程", "规定", "手册")
    ):
        return "skip_link_only", "parent_publicity_list"

    # 高频时效表格类：平时仅存链接，按需临时读取解析
    if any(k in combined for k in _ON_DEMAND_TABLE_KWS) and ext_low in (_PARSEABLE_SHEET_EXTS | {".pdf", ".docx", ""}):
        return "on_demand", "schedule_or_table"

    # 年份门槛：常青指南/手册/培养方案豁免，其余仅解析近期文档
    is_evergreen = any(k in combined for k in ("手册", "指南", "培养方案", "办法", "规定", "章程", "校历", "流程", "常见问题"))
    year = int(publish_date[:4]) if (publish_date and len(publish_date) >= 4 and publish_date[:4].isdigit()) else None
    if year is not None and year < min_year_for_ingest and not is_evergreen:
        return "skip_link_only", f"old_year_{year}"

    # 已知不可直接解析的后缀（如 ppt/wps/未知且非 download.jsp）
    if ext_low and ext_low not in (_PARSEABLE_DOC_EXTS | _PARSEABLE_SHEET_EXTS):
        return "skip_link_only", f"unsupported_ext_{ext_low}"

    # 高价值规则/指南/说明类（若 ext 为空，通常是 download.jsp，需 HEAD 探测后再确定）
    if has_rule_kw or any(k in category for k in ("办事指南", "教学文件", "学生手册", "教学手册", "规章制度", "文件规定", "培养方案")):
        if ext_low in _PARSEABLE_SHEET_EXTS:
            return "on_demand", "rule_related_sheet"
        if "download.jsp" in name_low or ext_low == "" or ext_low in _PARSEABLE_DOC_EXTS:
            return "ingest_rag", "high_value_rule"

    return "skip_link_only", "default_link_only"
