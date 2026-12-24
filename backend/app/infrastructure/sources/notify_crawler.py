from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from lxml import html

from app.domain.entities import RawDocument

logger = logging.getLogger(__name__)

_DATE_RE = re.compile(r"(20\d{2})[-./年](\d{1,2})[-./月](\d{1,2})")
_PUB_LABEL_RE = re.compile(r"(?:发布时间|发布日期|时间|日期)\s*[:：]\s*(20\d{2})[-./年](\d{1,2})[-./月](\d{1,2})")
_COUNTDOWN_NEXT_RE = re.compile(r"^(.*)/(\d+)\.htm$")
_WEBPLUS_NEXT_RE = re.compile(r"^(.*)/list(\d+)\.htm$")
_PAGENUM_RE = re.compile(r"PAGENUM=(\d+)", re.IGNORECASE)
_ATTACHMENT_EXTS = (
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".wps",
    ".et",
    ".dps",
    ".ppt",
    ".pptx",
    ".csv",
    ".txt",
    ".zip",
    ".rar",
    ".7z",
)
_DOWNLOAD_ENDPOINT_RE = re.compile(
    r"(?:download\.jsp|downloadattach|attachdown|filedownload|downloadfile)",
    re.IGNORECASE,
)
_QUERY_EXT_RE = re.compile(r"(?:^|&)e=(\.[a-z0-9]{2,5})(?:&|$)", re.IGNORECASE)
_NOISE_ATTACH_NAMES = {"下载", "点击下载", "附件", "此处下载", "点击此处下载", "立即下载"}

_MAX_VALID_DATE = date.today() + timedelta(days=7)
_EXTRA_TARGETS_PATH = Path(__file__).resolve().parents[3] / "configs" / "notify_extra_targets.json"
_STATIC_PUBLIC_PAGES: list[tuple[str, str, str, str]] = [
    ("教务处", "公共服务", "福州大学考试须知", "https://jwch.fzu.edu.cn/ggfw/ksxz.htm"),
    ("教务处", "公共服务", "福州大学作息时间", "https://jwch.fzu.edu.cn/ggfw/zxsj.htm"),
    ("教务处", "公共服务", "教务处常见问题", "https://jwch.fzu.edu.cn/ggfw/cjwt.htm"),
    ("教务处", "公共服务", "福州大学学年校历", "https://jwch.fzu.edu.cn/ggfw/xnxl.htm"),
]

# 覆盖 https://www.fzu.edu.cn/xysz.htm 全部 27 个教学科研单位 + 教务处全栏目 + 4 个校级职能部门
# 已剔除跳转 sso.fzu.edu.cn 的校内统一身份认证受保护栏目；全部栏目均全量翻页抓取（不再限制 1 页）
DEFAULT_TARGETS: list[dict[str, object]] = [
    # --- 教务处核心栏目 ---
    {"college": "教务处", "base_url": "https://jwch.fzu.edu.cn/", "url": "https://jwch.fzu.edu.cn/jxtz.htm", "list_xpath": "//ul[@class='list-gl']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "教务通知"},
    {"college": "教务处", "base_url": "https://jwch.fzu.edu.cn/", "url": "https://jwch.fzu.edu.cn/gsgg.htm", "list_xpath": "//ul[@class='list-gl']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "公示公告"},
    {"college": "教务处", "base_url": "https://jwch.fzu.edu.cn/", "url": "https://jwch.fzu.edu.cn/jxwj.htm", "list_xpath": "//ul[@class='list-gl']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "教学文件"},
    {"college": "教务处", "base_url": "https://jwch.fzu.edu.cn/", "url": "https://jwch.fzu.edu.cn/bszn.htm", "list_xpath": "//ul[@class='list-gl']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "办事指南"},
    {"college": "教务处", "base_url": "https://jwch.fzu.edu.cn/", "url": "https://jwch.fzu.edu.cn/xzzq.htm", "list_xpath": "//ul[@class='list-gl']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "下载专区"},
    # --- 校级职能部门 ---
    {"college": "研究生院", "base_url": "https://yjsy.fzu.edu.cn/", "url": "https://yjsy.fzu.edu.cn/", "category": "通知公告", "max_pages": 1},
    {"college": "招生办", "base_url": "https://zsb.fzu.edu.cn/", "url": "https://zsb.fzu.edu.cn/", "category": "招生考试", "max_pages": 1},
    {"college": "图书馆", "base_url": "https://lib.fzu.edu.cn/", "url": "https://lib.fzu.edu.cn/", "category": "通知讲座", "max_pages": 1},
    {"college": "档案馆", "base_url": "https://dag.fzu.edu.cn/", "url": "https://dag.fzu.edu.cn/", "category": "通知指南", "max_pages": 1},
    # --- 1. 电气工程与自动化学院 ---
    {"college": "电气工程与自动化学院", "base_url": "https://dqxy.fzu.edu.cn/", "url": "https://dqxy.fzu.edu.cn/index/tzgg.htm", "category": "通知公告"},
    {"college": "电气工程与自动化学院", "base_url": "https://dqxy.fzu.edu.cn/", "url": "https://dqxy.fzu.edu.cn/rcpy/bkpy1/pyfa.htm", "category": "本科培养方案"},
    # --- 2. 机械工程及自动化学院 ---
    {"college": "机械工程及自动化学院", "base_url": "https://jxxy.fzu.edu.cn/", "url": "https://jxxy.fzu.edu.cn/fwzn/tzgg.htm", "list_xpath": "//div[@class='ny-list']/ul/li", "title_xpath": "./a/text()", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "机械工程及自动化学院", "base_url": "https://jxxy.fzu.edu.cn/", "url": "https://jxxy.fzu.edu.cn/rcpy/bks/jxdt.htm", "category": "本科教学动态"},
    {"college": "机械工程及自动化学院", "base_url": "https://jxxy.fzu.edu.cn/", "url": "https://jxxy.fzu.edu.cn/rcpy/sjjx.htm", "category": "实践教学"},
    {"college": "机械工程及自动化学院", "base_url": "https://jxxy.fzu.edu.cn/", "url": "https://jxxy.fzu.edu.cn/zszp/bks/zszx.htm", "category": "本科招生"},
    {"college": "机械工程及自动化学院", "base_url": "https://jxxy.fzu.edu.cn/", "url": "https://jxxy.fzu.edu.cn/zszp/zsdt.htm", "category": "招生动态"},
    {"college": "机械工程及自动化学院", "base_url": "https://jxxy.fzu.edu.cn/", "url": "https://jxxy.fzu.edu.cn/fwzn/xzzq1.htm", "category": "下载专区"},
    # --- 3. 数学与统计学院 ---
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/xydt/tzgg.htm", "list_xpath": "//div[contains(@class, 'new_list3')]/dl/dd", "title_xpath": "./a[2]/@title", "href_xpath": "./a[2]/@href", "category": "通知公告"},
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/xydt/yngs.htm", "category": "院内公示"},
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/bkjy/zsxx.htm", "category": "本科招生"},
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/bkjy/jxhd.htm", "category": "教学活动"},
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/yjsjy/zsxx.htm", "category": "研究生招生"},
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/fwzn/zlxz.htm", "category": "资料下载"},
    {"college": "数学与统计学院", "base_url": "https://math.fzu.edu.cn/", "url": "https://math.fzu.edu.cn/fwzn/gzzd.htm", "category": "规章制度"},
    # --- 4. 化工学院 ---
    {"college": "化工学院", "base_url": "https://che.fzu.edu.cn/", "url": "https://che.fzu.edu.cn/xytz.htm", "list_xpath": "//div[span[@class='ovh']]", "title_xpath": ".//a/@title", "href_xpath": ".//a/@href", "category": "学院通知"},
    {"college": "化工学院", "base_url": "https://che.fzu.edu.cn/", "url": "https://che.fzu.edu.cn/jyjx/bksjy.htm", "list_xpath": "//div[span[@class='ovh']]", "title_xpath": ".//a/@title", "href_xpath": ".//a/@href", "category": "本科生教育"},
    {"college": "化工学院", "base_url": "https://che.fzu.edu.cn/", "url": "https://che.fzu.edu.cn/kxyj/tzgg.htm", "category": "科研通知"},
    # --- 5. 土木工程学院 ---
    {"college": "土木工程学院", "base_url": "https://civil.fzu.edu.cn/", "url": "https://civil.fzu.edu.cn/tzgg.htm", "list_xpath": "//section[contains(@class, 'n_list01')]/ul/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "土木工程学院", "base_url": "https://civil.fzu.edu.cn/", "url": "https://civil.fzu.edu.cn/rcpy/bksjy.htm", "category": "本科生教育"},
    {"college": "土木工程学院", "base_url": "https://civil.fzu.edu.cn/", "url": "https://civil.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    {"college": "土木工程学院", "base_url": "https://civil.fzu.edu.cn/", "url": "https://civil.fzu.edu.cn/xsgz/gzzd.htm", "category": "学工规章"},
    {"college": "土木工程学院", "base_url": "https://civil.fzu.edu.cn/", "url": "https://civil.fzu.edu.cn/zsjy/zsxx/yjszs.htm", "category": "研究生招生"},
    # --- 6. 环境与安全工程学院 ---
    {"college": "环境与安全工程学院", "base_url": "https://es.fzu.edu.cn/", "url": "https://es.fzu.edu.cn/index/tzgg.htm", "list_xpath": "//div[@class='list']/ul/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "环境与安全工程学院", "base_url": "https://es.fzu.edu.cn/", "url": "https://es.fzu.edu.cn/rcpy/bksjy.htm", "list_xpath": "//div[@class='list']/ul/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "本科生教育"},
    {"college": "环境与安全工程学院", "base_url": "https://es.fzu.edu.cn/", "url": "https://es.fzu.edu.cn/zsgz/bkzs.htm", "category": "本科招生"},
    {"college": "环境与安全工程学院", "base_url": "https://es.fzu.edu.cn/", "url": "https://es.fzu.edu.cn/zsgz/yjszs.htm", "category": "研究生招生"},
    {"college": "环境与安全工程学院", "base_url": "https://es.fzu.edu.cn/", "url": "https://es.fzu.edu.cn/xyyl/gzzd.htm", "category": "规章制度"},
    # --- 7. 经济与管理学院 ---
    {"college": "经济与管理学院", "base_url": "https://jgxy.fzu.edu.cn/", "url": "https://jgxy.fzu.edu.cn/tzgg.htm", "list_xpath": "//section[@class='TextList bgss']//ul/li", "title_xpath": "./a/p/text()", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "经济与管理学院", "base_url": "https://jgxy.fzu.edu.cn/", "url": "https://jgxy.fzu.edu.cn/xsgz/tzgg/tz.htm", "category": "学工通知"},
    {"college": "经济与管理学院", "base_url": "https://jgxy.fzu.edu.cn/", "url": "https://jgxy.fzu.edu.cn/xsgz/tzgg/gg.htm", "category": "学工公告"},
    {"college": "经济与管理学院", "base_url": "https://jgxy.fzu.edu.cn/", "url": "https://jgxy.fzu.edu.cn/zsxx.htm", "category": "招生信息"},
    # --- 8. 生物科学与工程学院 ---
    {"college": "生物科学与工程学院", "base_url": "https://bio.fzu.edu.cn/", "url": "https://bio.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    {"college": "生物科学与工程学院", "base_url": "https://bio.fzu.edu.cn/", "url": "https://bio.fzu.edu.cn/rcpy/bks/jwtz.htm", "category": "本科教务"},
    {"college": "生物科学与工程学院", "base_url": "https://bio.fzu.edu.cn/", "url": "https://bio.fzu.edu.cn/rcpy/yjs/jwtz.htm", "category": "研究生教务"},
    {"college": "生物科学与工程学院", "base_url": "https://bio.fzu.edu.cn/", "url": "https://bio.fzu.edu.cn/xygk/gsl.htm", "category": "公示栏"},
    # --- 9. 外国语学院 ---
    {"college": "外国语学院", "base_url": "https://sfl.fzu.edu.cn/", "url": "https://sfl.fzu.edu.cn/index/tzgg.htm", "list_xpath": "//div[@class='notice']/ul/li", "title_xpath": "./a/text()", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "外国语学院", "base_url": "https://sfl.fzu.edu.cn/", "url": "https://sfl.fzu.edu.cn/index/xygs.htm", "list_xpath": "//div[@class='notice']/ul/li", "title_xpath": "./a/text()", "href_xpath": "./a/@href", "category": "学院公示"},
    {"college": "外国语学院", "base_url": "https://sfl.fzu.edu.cn/", "url": "https://sfl.fzu.edu.cn/rcpy/tzgg.htm", "category": "人才培养通知"},
    {"college": "外国语学院", "base_url": "https://sfl.fzu.edu.cn/", "url": "https://sfl.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    {"college": "外国语学院", "base_url": "https://sfl.fzu.edu.cn/", "url": "https://sfl.fzu.edu.cn/xsgz/gzzd.htm", "category": "学工规章"},
    {"college": "外国语学院", "base_url": "https://sfl.fzu.edu.cn/", "url": "https://sfl.fzu.edu.cn/index/zlxz.htm", "category": "下载专区"},
    # --- 10. 计算机与大数据学院 ---
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/xwzx/xytz.htm", "list_xpath": "//div[contains(@class, 'new_list3')]/dl/dd", "title_xpath": "./a[2]/@title", "href_xpath": "./a[2]/@href", "category": "学院通知"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/xwzx/xygs.htm", "list_xpath": "//div[contains(@class, 'new_list3')]/dl/dd", "title_xpath": "./a[2]/@title", "href_xpath": "./a[2]/@href", "category": "学院公示"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/rcpy/jwtz.htm", "category": "教务通知"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/rcpy/jwdt.htm", "category": "教务动态"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/rcpy/jwgs.htm", "category": "教务公示"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/zsxx/bkzs.htm", "category": "本科招生"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/zsxx/yjszs.htm", "category": "研究生招生"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    {"college": "计算机与大数据学院", "base_url": "https://ccds.fzu.edu.cn/", "url": "https://ccds.fzu.edu.cn/xsgz/xggs.htm", "category": "学工公示"},
    # --- 11. 物理与信息工程学院、微电子学院 ---
    {"college": "物理与信息工程学院", "base_url": "https://wx.fzu.edu.cn/", "url": "https://wx.fzu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1113", "category": "通知公告"},
    {"college": "物理与信息工程学院", "base_url": "https://wx.fzu.edu.cn/", "url": "https://wx.fzu.edu.cn/rcpy/yjspy/yjszs.htm", "category": "研究生招生"},
    {"college": "物理与信息工程学院", "base_url": "https://wx.fzu.edu.cn/", "url": "https://wx.fzu.edu.cn/list.jsp?urltype=tree.TreeTempUrl&wbtreeid=1093", "category": "下载专区"},
    # --- 12. 化学学院 ---
    {"college": "化学学院", "base_url": "https://chem.fzu.edu.cn/", "url": "https://chem.fzu.edu.cn/xwzx/tzgg.htm", "list_xpath": "//ul[@class='txtList']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "化学学院", "base_url": "https://chem.fzu.edu.cn/", "url": "https://chem.fzu.edu.cn/rcpy/bksjy/bksjxggl.htm", "list_xpath": "//ul[@class='txtList']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "本科教务"},
    {"college": "化学学院", "base_url": "https://chem.fzu.edu.cn/", "url": "https://chem.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    {"college": "化学学院", "base_url": "https://chem.fzu.edu.cn/", "url": "https://chem.fzu.edu.cn/xwzx/zsgo.htm", "category": "招生工作"},
    # --- 13. 建筑与城乡规划学院 ---
    {"college": "建筑与城乡规划学院", "base_url": "https://jzxy.fzu.edu.cn/", "url": "https://jzxy.fzu.edu.cn/rcpy1/bkspydt.htm", "category": "本科培养动态"},
    {"college": "建筑与城乡规划学院", "base_url": "https://jzxy.fzu.edu.cn/", "url": "https://jzxy.fzu.edu.cn/rcpy1/yjspydt.htm", "category": "研究生培养动态"},
    {"college": "建筑与城乡规划学院", "base_url": "https://jzxy.fzu.edu.cn/", "url": "https://jzxy.fzu.edu.cn/xygs.htm", "category": "学院公示"},
    {"college": "建筑与城乡规划学院", "base_url": "https://jzxy.fzu.edu.cn/", "url": "https://jzxy.fzu.edu.cn/xygs/rcpygs.htm", "category": "人才培养公示"},
    {"college": "建筑与城乡规划学院", "base_url": "https://jzxy.fzu.edu.cn/", "url": "https://jzxy.fzu.edu.cn/xygs/xsgzgs.htm", "category": "学工公示"},
    # --- 14. 紫金地质与矿业学院 ---
    {"college": "紫金地质与矿业学院", "base_url": "https://zjxy.fzu.edu.cn/", "url": "https://zjxy.fzu.edu.cn/tzgg.htm", "list_xpath": "//div[@class='wznr']/ul/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "紫金地质与矿业学院", "base_url": "https://zjxy.fzu.edu.cn/", "url": "https://zjxy.fzu.edu.cn/rcpy/yjspy.htm", "category": "研究生培养"},
    {"college": "紫金地质与矿业学院", "base_url": "https://zjxy.fzu.edu.cn/", "url": "https://zjxy.fzu.edu.cn/kxyj/tzgg.htm", "category": "科研通知"},
    # --- 15. 厦门工艺美术学院 ---
    {"college": "厦门工艺美术学院", "base_url": "https://art.fzu.edu.cn/", "url": "https://art.fzu.edu.cn/jyjx/bksjy1/jxtz.htm", "category": "教学通知"},
    {"college": "厦门工艺美术学院", "base_url": "https://art.fzu.edu.cn/", "url": "https://art.fzu.edu.cn/xsgz/xstz.htm", "category": "学生通知"},
    {"college": "厦门工艺美术学院", "base_url": "https://art.fzu.edu.cn/", "url": "https://art.fzu.edu.cn/tzgg/dwgg.htm", "category": "对外公告"},
    {"college": "厦门工艺美术学院", "base_url": "https://art.fzu.edu.cn/", "url": "https://art.fzu.edu.cn/yntztzggdlist.jsp?urltype=tree.TreeTempUrl&wbtreeid=1258", "category": "院内通知"},
    {"college": "厦门工艺美术学院", "base_url": "https://art.fzu.edu.cn/", "url": "https://art.fzu.edu.cn/zsjy/bkszs.htm", "category": "本科招生"},
    {"college": "厦门工艺美术学院", "base_url": "https://art.fzu.edu.cn/", "url": "https://art.fzu.edu.cn/zsjy/yjszs.htm", "category": "研究生招生"},
    # --- 16. 材料科学与工程学院 ---
    {"college": "材料科学与工程学院", "base_url": "https://cl.fzu.edu.cn/", "url": "https://cl.fzu.edu.cn/gsgg.htm", "list_xpath": "//ul[@class='rightejlst']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "公示公告"},
    {"college": "材料科学与工程学院", "base_url": "https://cl.fzu.edu.cn/", "url": "https://cl.fzu.edu.cn/tzwj.htm", "list_xpath": "//ul[@class='rightejlst']/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "通知文件"},
    {"college": "材料科学与工程学院", "base_url": "https://cl.fzu.edu.cn/", "url": "https://cl.fzu.edu.cn/rcpy/bkspy/tzgg.htm", "category": "本科培养通知"},
    {"college": "材料科学与工程学院", "base_url": "https://cl.fzu.edu.cn/", "url": "https://cl.fzu.edu.cn/rcpy/cxsyb/tzgg.htm", "category": "创新实验班通知"},
    {"college": "材料科学与工程学院", "base_url": "https://cl.fzu.edu.cn/", "url": "https://cl.fzu.edu.cn/rcpy/ssspy.htm", "category": "硕士生培养"},
    {"college": "材料科学与工程学院", "base_url": "https://cl.fzu.edu.cn/", "url": "https://cl.fzu.edu.cn/rcpy/bsspy.htm", "category": "博士生培养"},
    # --- 17. 法学院 ---
    {"college": "法学院", "base_url": "https://law.fzu.edu.cn/", "url": "https://law.fzu.edu.cn/ggtz.htm", "list_xpath": "//div[@class='body1']/ul/li", "title_xpath": ".//a/@title", "href_xpath": ".//a/@href", "category": "公告通知"},
    {"college": "法学院", "base_url": "https://law.fzu.edu.cn/", "url": "https://law.fzu.edu.cn/jx2.htm", "category": "教学"},
    {"college": "法学院", "base_url": "https://law.fzu.edu.cn/", "url": "https://law.fzu.edu.cn/zs/zsxx.htm", "category": "招生"},
    {"college": "法学院", "base_url": "https://law.fzu.edu.cn/", "url": "https://law.fzu.edu.cn/xz2.htm", "category": "下载"},
    # --- 18. 至诚学院 ---
    {"college": "至诚学院", "base_url": "https://www.fdzcxy.edu.cn/", "url": "https://www.fdzcxy.edu.cn/532/list.htm", "category": "通知公告"},
    {"college": "至诚学院", "base_url": "https://www.fdzcxy.edu.cn/", "url": "https://www.fdzcxy.edu.cn/520/list.htm", "category": "招生就业"},
    # --- 19. 先进制造学院与海洋学院 ---
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/tzgg/dwgg.htm", "category": "通知公告"},
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/rcpy/jxdt.htm", "category": "教学动态"},
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/rcpy/bksjy/pyfa.htm", "category": "本科培养方案"},
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/rcpy/bksjy/jxwj.htm", "category": "本科教学文件"},
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/rcpy/yjsjy/pyfa.htm", "category": "研究生培养方案"},
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/zsjy/zsxx.htm", "category": "招生信息"},
    {"college": "先进制造学院与海洋学院", "base_url": "https://xjzz.fzu.edu.cn/", "url": "https://xjzz.fzu.edu.cn/fwzn/xzzq.htm", "category": "下载专区"},
    # --- 20. 继续教育学院 ---
    {"college": "继续教育学院", "base_url": "https://cjy.fzu.edu.cn/", "url": "https://cjy.fzu.edu.cn/tzgg.htm", "category": "通知公告"},
    {"college": "继续教育学院", "base_url": "https://cjy.fzu.edu.cn/", "url": "https://cjy.fzu.edu.cn/zsxx.htm", "category": "招生信息"},
    {"college": "继续教育学院", "base_url": "https://cjy.fzu.edu.cn/", "url": "https://cjy.fzu.edu.cn/xzzq.htm", "category": "下载专区"},
    # --- 21. 马克思主义学院 ---
    {"college": "马克思主义学院", "base_url": "https://marx.fzu.edu.cn/", "url": "https://marx.fzu.edu.cn/jyjx.htm", "category": "教育教学"},
    {"college": "马克思主义学院", "base_url": "https://marx.fzu.edu.cn/", "url": "https://marx.fzu.edu.cn/xzzq.htm", "category": "下载专区"},
    # --- 22. 人文社会科学学院 ---
    {"college": "人文社会科学学院", "base_url": "https://renwen.fzu.edu.cn/", "url": "https://renwen.fzu.edu.cn/tzgg.htm", "list_xpath": "//div[@class='list-text']/ul/li", "title_xpath": ".//div[@class='text']/p/text()", "href_xpath": "./a/@href", "category": "通知公告"},
    {"college": "人文社会科学学院", "base_url": "https://renwen.fzu.edu.cn/", "url": "https://renwen.fzu.edu.cn/jyjx/bksjx.htm", "category": "本科生教学"},
    {"college": "人文社会科学学院", "base_url": "https://renwen.fzu.edu.cn/", "url": "https://renwen.fzu.edu.cn/jyjx/yjsjx.htm", "category": "研究生教学"},
    {"college": "人文社会科学学院", "base_url": "https://renwen.fzu.edu.cn/", "url": "https://renwen.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    # --- 23. 梅努斯国际工程学院 ---
    {"college": "梅努斯国际工程学院", "base_url": "https://miec.fzu.edu.cn/", "url": "https://miec.fzu.edu.cn/xydt/tzgg.htm", "category": "通知公告"},
    {"college": "梅努斯国际工程学院", "base_url": "https://miec.fzu.edu.cn/", "url": "https://miec.fzu.edu.cn/xssw/gsl.htm", "category": "公示栏"},
    {"college": "梅努斯国际工程学院", "base_url": "https://miec.fzu.edu.cn/", "url": "https://miec.fzu.edu.cn/zsgz/zszx.htm", "category": "招生资讯"},
    # --- 24. 医学院 ---
    {"college": "医学院", "base_url": "https://med.fzu.edu.cn/", "url": "https://med.fzu.edu.cn/index/xytz.htm", "list_xpath": "//div[@class='newlist1']/ul/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "学院通知"},
    {"college": "医学院", "base_url": "https://med.fzu.edu.cn/", "url": "https://med.fzu.edu.cn/index/jxtz.htm", "list_xpath": "//div[@class='newlist1']/ul/li", "title_xpath": "./a/@title", "href_xpath": "./a/@href", "category": "教学通知"},
    {"college": "医学院", "base_url": "https://med.fzu.edu.cn/", "url": "https://med.fzu.edu.cn/xsgz/tzgg.htm", "category": "学工通知"},
    {"college": "医学院", "base_url": "https://med.fzu.edu.cn/", "url": "https://med.fzu.edu.cn/rcpy/zsjy/bkszs.htm", "category": "本科招生"},
    # --- 25. 未来技术学院 ---
    {"college": "未来技术学院", "base_url": "https://future.fzu.edu.cn/", "url": "https://future.fzu.edu.cn/xwzx/tzgg.htm", "category": "通知公告"},
    {"college": "未来技术学院", "base_url": "https://future.fzu.edu.cn/", "url": "https://future.fzu.edu.cn/rcpy/bksjy.htm", "category": "本科生教育"},
    {"college": "未来技术学院", "base_url": "https://future.fzu.edu.cn/", "url": "https://future.fzu.edu.cn/xwzx/zsgz.htm", "category": "招生工作"},
    # --- 26. 医工交叉研究院 ---
    {"college": "医工交叉研究院", "base_url": "https://iime.fzu.edu.cn/", "url": "https://iime.fzu.edu.cn/btlist.jsp?urltype=tree.TreeTempUrl&wbtreeid=1011", "category": "通知公告"},
    # --- 27. 体育教学研究部 ---
    {"college": "体育教学研究部", "base_url": "https://sports.fzu.edu.cn/", "url": "https://sports.fzu.edu.cn/tzgg.htm", "category": "通知公告"},
    {"college": "体育教学研究部", "base_url": "https://sports.fzu.edu.cn/", "url": "https://sports.fzu.edu.cn/jxgl.htm", "category": "教学管理"},
    {"college": "体育教学研究部", "base_url": "https://sports.fzu.edu.cn/", "url": "https://sports.fzu.edu.cn/xzzq.htm", "category": "下载专区"},
]

if _EXTRA_TARGETS_PATH.exists():
    try:
        _extra_loaded = json.loads(_EXTRA_TARGETS_PATH.read_text(encoding="utf-8"))
        _seen_t = {str(t["url"]).rstrip("/") for t in DEFAULT_TARGETS}
        for _item in _extra_loaded:
            _u = str(_item.get("url", "")).rstrip("/")
            if _u and _u not in _seen_t:
                DEFAULT_TARGETS.append(_item)
                _seen_t.add(_u)
    except Exception:
        logger.warning("Failed to load extra notify targets from %s", _EXTRA_TARGETS_PATH)


def _normalize_date(y: str, m: int, d: int) -> str | None:
    if not (1 <= m <= 12 and 1 <= d <= 31):
        return None
    try:
        dt = date(int(y), m, d)
    except ValueError:
        return None
    if dt > _MAX_VALID_DATE:
        return None
    return dt.isoformat()


def _extract_date(text: str, *, prefer_label: bool = False) -> str | None:
    if prefer_label:
        lm = _PUB_LABEL_RE.search(text)
        if lm:
            res = _normalize_date(lm.group(1), int(lm.group(2)), int(lm.group(3)))
            if res:
                return res
    for dm in _DATE_RE.finditer(text):
        res = _normalize_date(dm.group(1), int(dm.group(2)), int(dm.group(3)))
        if res:
            return res
    return None


def _is_article_url(href: str) -> bool:
    if not href or href.startswith("javascript:") or href.startswith("#"):
        return False
    low = href.lower()
    if low.endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".rar", ".jpg", ".png", ".jpeg")):
        return False
    return ("info/" in low) or ("content.jsp" in low) or ("/page.htm" in low)


def _is_sso_url(url: str) -> bool:
    return "sso.fzu.edu.cn" in url or "clogin.jsp" in url


def _is_next_label(label: str) -> bool:
    cleaned = label.strip().replace("\xa0", "")
    return cleaned in {"下页", "下一页", "下一页>", "下一页>>", "下页>", "下页>>", "Next"} or cleaned.startswith(("下页", "下一页"))


def _infer_attachment_ext(href: str, text: str = "") -> str:
    low_path = href.lower().split("#")[0].split("?")[0]
    for ext in _ATTACHMENT_EXTS:
        if low_path.endswith(ext):
            return ext
    if "?" in href:
        qm = _QUERY_EXT_RE.search(href.split("?", 1)[1])
        if qm and qm.group(1).lower() in _ATTACHMENT_EXTS:
            return qm.group(1).lower()
    low_text = text.strip().lower()
    for ext in _ATTACHMENT_EXTS:
        if low_text.endswith(ext):
            return ext
    return ""


def _is_attachment_link(href: str, text: str = "") -> bool:
    cleaned = href.strip()
    if not cleaned or cleaned.startswith(("javascript:", "#", "mailto:")):
        return False
    low = cleaned.lower()
    if "sso.fzu.edu.cn" in low or "clogin.jsp" in low:
        return False
    if _infer_attachment_ext(cleaned, text):
        return True
    if _DOWNLOAD_ENDPOINT_RE.search(low):
        qs = parse_qs(urlparse(cleaned).query)
        # 博达/VSB 标准附件接口必须带文件标识或 DownloadAttachUrl，避免误匹配模板 JS 链接
        if (
            "wbfileid" in qs
            or "fileid" in qs
            or "downloadattachurl" in low
            or "downloadfile" in low
            or "attachdown" in low
        ):
            return True
    return False


def _clean_attachment_name(raw_name: str, full_url: str) -> str:
    name = re.sub(r"\s+", " ", raw_name).strip()
    name = name.lstrip("/").strip("【】[] ")
    if not name or name in _NOISE_ATTACH_NAMES:
        tail = urlparse(full_url).path.rsplit("/", 1)[-1]
        if tail and tail.lower() not in {"download.jsp", "download", ""}:
            name = tail
        else:
            name = name or "未命名附件"
    return name[:180]


def _attachment_dedup_key(full_url: str) -> str:
    parsed = urlparse(full_url)
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    if "download.jsp" in path:
        qs = parse_qs(parsed.query)
        wbfileid = (qs.get("wbfileid") or [""])[0]
        owner = (qs.get("owner") or [""])[0]
        if wbfileid:
            return f"vsb|{host}|{owner}|{wbfileid}"
    return f"{host}{parsed.path}" + (f"?{parsed.query}" if parsed.query else "")


def extract_attachments(detail_html: bytes | str, page_url: str, body_el: Any = None) -> list[dict[str, str]]:
    """全页提取通知附件（覆盖正文内直链 + VSB 正文外 download.jsp 附件区），按 URL/wbfileid 去重。"""
    soup = BeautifulSoup(detail_html, "lxml") if body_el is None else None
    if soup is not None:
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        roots: list[Any] = [soup]
    else:
        root_soup = body_el.find_parent("[document]") or body_el
        roots = [body_el]
        if root_soup is not body_el:
            roots.append(root_soup)

    attachments: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    for root in roots:
        for a in root.find_all("a", href=True):
            # 跳过导航/页头/页脚里的全局下载入口
            if any(p.name in {"nav", "header", "footer"} for p in a.parents):
                continue
            href = str(a["href"]).strip()
            raw_text = a.get_text(" ", strip=True)
            title_attr = str(a.get("title") or "").strip()
            label = raw_text if len(raw_text) >= len(title_attr) else title_attr
            if not _is_attachment_link(href, label):
                continue
            full_url = urljoin(page_url, href)
            if not full_url.startswith("http"):
                continue
            dedup_key = _attachment_dedup_key(full_url)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            ext = _infer_attachment_ext(full_url, label)
            name = _clean_attachment_name(label, full_url)
            entry: dict[str, str] = {"name": name, "url": full_url}
            if ext:
                entry["ext"] = ext
            attachments.append(entry)
    return attachments


def _extract_detail(detail_html: bytes, page_url: str, list_date: str | None = None) -> tuple[str, str | None, list[dict[str, str]]]:
    soup = BeautifulSoup(detail_html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    # 优先从常见的发布时间 DOM 区域提取日期，避免误把正文里 "2029年规划" 当成发布日期
    detail_date: str | None = None
    for sel in (
        "meta[name='PubDate']",
        "meta[name='publishdate']",
        "div.info",
        "div.meta",
        "div.detail_info",
        "div.author",
        "span.date",
        "span.time",
        "div.time",
        "p.info",
        "div.arti_metas",
    ):
        el = soup.select_one(sel)
        if not el:
            continue
        raw_txt = el.get("content", "") if el.name == "meta" else el.get_text(" ", strip=True)
        d = _extract_date(str(raw_txt), prefer_label=True)
        if d:
            detail_date = d
            break

    body_el = (
        soup.select_one("div.v_news_content")
        or soup.select_one("div#vsb_content")
        or soup.select_one("div.wp_articlecontent")
        or soup.select_one("div.article")
        or soup.select_one("div.content")
        or soup.select_one("article")
        or soup.body
    )
    text = body_el.get_text("\n", strip=True) if body_el else soup.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()

    if not detail_date and not list_date:
        header_txt = soup.get_text(" ", strip=True)[:1000]
        detail_date = _extract_date(header_txt, prefer_label=True)

    # 先扫正文内，再扫全页以覆盖 VSB 正文外 <li>附件【download.jsp?...】</li>
    attachments = extract_attachments(detail_html, page_url, body_el=body_el or soup)
    return text[:60000], (list_date or detail_date), attachments


def _extract_list_items(
    page_bytes: bytes,
    target: dict[str, object],
    page_url: str,
) -> tuple[list[tuple[str, str, str | None]], str | None, list[str]]:
    """提取列表条目、下一页链接，以及可并发生成的剩余全部页 URL（针对 VSB 倒序分页 / WebPlus 分页 / PAGENUM）。"""
    max_items = int(target.get("max_items_per_page", 100))
    base_url = str(target["base_url"])
    extracted: list[tuple[str, str, str | None]] = []

    list_xpath = target.get("list_xpath")
    if list_xpath:
        try:
            tree = html.fromstring(page_bytes)
            for item in tree.xpath(str(list_xpath)):
                titles = item.xpath(str(target.get("title_xpath", "./a/@title")))
                hrefs = item.xpath(str(target.get("href_xpath", "./a/@href")))
                if not titles or not hrefs:
                    continue
                title = re.sub(r"\s+", " ", str(titles[0])).strip()
                href = urljoin(base_url, str(hrefs[0]).strip())
                if title and href.startswith("http") and _is_article_url(href):
                    extracted.append((title, href, _extract_date(item.text_content() or "")))
                if len(extracted) >= max_items:
                    break
        except Exception:
            pass

    soup = BeautifulSoup(page_bytes, "lxml")
    if not extracted:
        seen_local: set[str] = set()
        for a in soup.find_all("a", href=True):
            h = a["href"].strip()
            if not _is_article_url(h):
                continue
            full_url = urljoin(page_url, h)
            if full_url in seen_local or not full_url.startswith("http"):
                continue
            title = re.sub(r"\s+", " ", (a.get("title") or a.get_text(" ", strip=True))).strip()
            if len(title) < 4 or title in {"详情", "查看", "查看更多", "更多"}:
                continue
            seen_local.add(full_url)
            parent_text = a.parent.get_text(" ", strip=True) if a.parent else ""
            # 优先从同级/父级行文本提取列表日期
            list_date = _extract_date(parent_text)
            if not list_date and a.parent and a.parent.parent:
                row_txt = a.parent.parent.get_text(" ", strip=True)
                if len(row_txt) < 260:
                    list_date = _extract_date(row_txt)
            extracted.append((title, full_url, list_date))
            if len(extracted) >= max_items:
                break

    next_url: str | None = None
    last_url: str | None = None
    for a in soup.find_all("a", href=True):
        cls = " ".join(a.get("class") or [])
        if "p_next_d" in cls or "disabled" in cls:
            continue
        href_raw = a["href"].strip()
        if not href_raw or href_raw.startswith("javascript:"):
            continue
        label = a.get_text(strip=True)
        if not next_url and _is_next_label(label):
            cand = urljoin(page_url, href_raw)
            if cand != page_url and cand.startswith("http"):
                next_url = cand
        if not last_url and label.strip() == "尾页":
            cand = urljoin(page_url, href_raw)
            if cand.startswith("http"):
                last_url = cand

    # 若第 1 页能识别出规范分页模式，则生成其余全部页码 URL 供并发拉取
    bulk_pages: list[str] = []
    if next_url:
        m_cd = _COUNTDOWN_NEXT_RE.match(next_url)
        if m_cd:
            prefix, n_str = m_cd.group(1), m_cd.group(2)
            n = int(n_str)
            if 1 <= n <= 500:
                bulk_pages = [f"{prefix}/{i}.htm" for i in range(n, 0, -1)]
        else:
            m_wp = _WEBPLUS_NEXT_RE.match(next_url)
            m_wp_last = _WEBPLUS_NEXT_RE.match(last_url or "")
            if m_wp and m_wp_last and m_wp.group(1) == m_wp_last.group(1):
                prefix = m_wp.group(1)
                total_p = int(m_wp_last.group(2))
                if 2 <= total_p <= 500:
                    bulk_pages = [f"{prefix}/list{i}.htm" for i in range(2, total_p + 1)]
            elif last_url:
                m_pn = _PAGENUM_RE.search(last_url)
                if m_pn:
                    total_p = int(m_pn.group(1))
                    if 2 <= total_p <= 500:
                        bulk_pages = [_PAGENUM_RE.sub(f"PAGENUM={i}", last_url) for i in range(2, total_p + 1)]

    return extracted, next_url, bulk_pages


def _raw_to_dict(doc: RawDocument) -> dict[str, Any]:
    return {
        "source": doc.source,
        "title": doc.title,
        "url": doc.url,
        "content": doc.content,
        "authority_level": doc.authority_level,
        "content_type": doc.content_type,
        "publish_date": doc.publish_date,
        "department": doc.department,
        "category": doc.category,
        "section_prefix": doc.section_prefix,
        "attachments": doc.attachments,
    }


def _dict_to_raw(d: dict[str, Any]) -> RawDocument:
    return RawDocument(
        source=str(d.get("source", "fzu_notify")),
        title=str(d.get("title", "")),
        url=str(d.get("url", "")),
        content=str(d.get("content", "")),
        authority_level=float(d.get("authority_level", 0.90)),
        content_type=str(d.get("content_type", "html")),
        publish_date=d.get("publish_date"),
        department=d.get("department"),
        category=str(d.get("category", "通知公告")),
        section_prefix=str(d.get("section_prefix", "")),
        attachments=list(d.get("attachments") or []),
    )


class FzuNotifyCrawlerSource:
    """全量异步福州大学通知爬虫：覆盖 xysz.htm 全部 27 单位 + 教务处全栏目 + 4 校级部门，支持断点和快照复用。"""

    def __init__(
        self,
        *,
        targets: list[dict[str, object]] | None = None,
        timeout_s: float = 12.0,
        authority_level: float = 0.90,
        snapshot_path: Path | None = None,
        backfill_path: Path | None = None,
        use_snapshot_if_exists: bool = True,
        global_concurrency: int = 32,
        per_host_concurrency: int = 4,
        max_pages_per_target: int = 300,
    ) -> None:
        self.targets = targets or DEFAULT_TARGETS
        self.timeout_s = timeout_s
        self.authority_level = authority_level
        self.snapshot_path = snapshot_path
        self.backfill_path = backfill_path or (
            snapshot_path.parent / "notify_attachments_backfill.jsonl" if snapshot_path else None
        )
        self.use_snapshot_if_exists = use_snapshot_if_exists
        self.global_concurrency = global_concurrency
        self.per_host_concurrency = per_host_concurrency
        self.max_pages_per_target = max_pages_per_target

    def _load_backfill_overlay(self) -> dict[str, list[dict[str, str]]]:
        if not self.backfill_path or not self.backfill_path.exists():
            return {}
        overlay: dict[str, list[dict[str, str]]] = {}
        with self.backfill_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                url = str(rec.get("url", ""))
                atts = rec.get("attachments") or []
                if url and isinstance(atts, list) and atts:
                    overlay[url] = atts
        return overlay

    def load_snapshot(self, path: Path) -> list[RawDocument]:
        overlay = self._load_backfill_overlay()
        docs: list[RawDocument] = []
        seen: set[str] = set()
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                url = str(rec.get("url", ""))
                if not url or url in seen:
                    continue
                seen.add(url)
                doc = _dict_to_raw(rec)
                patched = overlay.get(url)
                if patched:
                    merged: list[dict[str, str]] = []
                    seen_keys: set[str] = set()
                    for a in [*doc.attachments, *patched]:
                        if not isinstance(a, dict) or not a.get("url"):
                            continue
                        k = _attachment_dedup_key(str(a["url"]))
                        if k not in seen_keys:
                            seen_keys.add(k)
                            merged.append(dict(a))
                    doc.attachments = merged
                    if "- 附件：" not in doc.content and merged:
                        att_lines = "\n".join(f"- 附件：{a.get('name', '附件')}（{a['url']}）" for a in merged)
                        doc.content = f"{doc.content}\n\n{att_lines}"
                docs.append(doc)
        return docs

    async def _fetch_bytes(
        self,
        client: httpx.AsyncClient,
        global_sem: asyncio.Semaphore,
        host_sems: dict[str, asyncio.Semaphore],
        url: str,
        retries: int = 2,
    ) -> tuple[bytes | None, str]:
        host = urlparse(url).netloc
        if host not in host_sems:
            host_sems[host] = asyncio.Semaphore(self.per_host_concurrency)
        for attempt in range(retries + 1):
            try:
                async with global_sem:
                    async with host_sems[host]:
                        resp = await client.get(url)
                final_url = str(resp.url)
                if _is_sso_url(final_url):
                    return None, final_url
                if resp.status_code == 200:
                    return resp.content, final_url
                if resp.status_code in {403, 404}:
                    return None, final_url
            except Exception:
                if attempt < retries:
                    await asyncio.sleep(0.5 * (attempt + 1))
        return None, url

    async def discover_all_items(
        self,
        client: httpx.AsyncClient,
        global_sem: asyncio.Semaphore,
        host_sems: dict[str, asyncio.Semaphore],
    ) -> tuple[list[dict[str, Any]], dict[str, int], list[str]]:
        """Phase A：并发翻完所有目标栏目的全部列表页，返回去重后的条目清单。"""
        discovered: dict[str, dict[str, Any]] = {}
        for col, cat, title, url in _STATIC_PUBLIC_PAGES:
            discovered[url] = {
                "college": col,
                "category": cat,
                "title": title,
                "url": url,
                "list_date": None,
            }
        page_counts: dict[str, int] = {}
        skipped_sso: list[str] = []

        async def _crawl_target(target: dict[str, object]) -> None:
            college = str(target["college"])
            category = str(target.get("category", "通知公告"))
            max_pages = int(target.get("max_pages", self.max_pages_per_target))
            start_url = str(target["url"])
            key = f"{college}·{category}"

            data, final_url = await self._fetch_bytes(client, global_sem, host_sems, start_url)
            if data is None:
                if _is_sso_url(final_url):
                    skipped_sso.append(f"{key} ({start_url})")
                page_counts[key] = 0
                return

            items, next_url, bulk_pages = _extract_list_items(data, target, final_url)
            pages_fetched = 1
            for title, full_url, list_date in items:
                if full_url not in discovered:
                    discovered[full_url] = {
                        "college": college,
                        "category": category,
                        "title": title,
                        "url": full_url,
                        "list_date": list_date,
                    }

            if max_pages > 1:
                if bulk_pages:
                    limited = bulk_pages[: max_pages - 1]

                    async def _fetch_list_page(pu: str) -> None:
                        pdata, pfinal = await self._fetch_bytes(client, global_sem, host_sems, pu)
                        if pdata is None:
                            return
                        pitems, _, _ = _extract_list_items(pdata, target, pfinal)
                        for title, full_url, list_date in pitems:
                            if full_url not in discovered:
                                discovered[full_url] = {
                                    "college": college,
                                    "category": category,
                                    "title": title,
                                    "url": full_url,
                                    "list_date": list_date,
                                }

                    await asyncio.gather(*(_fetch_list_page(pu) for pu in limited))
                    pages_fetched += len(limited)
                else:
                    visited = {start_url, final_url}
                    cur = next_url
                    while cur and cur not in visited and pages_fetched < max_pages:
                        visited.add(cur)
                        pdata, pfinal = await self._fetch_bytes(client, global_sem, host_sems, cur)
                        if pdata is None:
                            break
                        visited.add(pfinal)
                        pages_fetched += 1
                        pitems, next_cand, _ = _extract_list_items(pdata, target, pfinal)
                        for title, full_url, list_date in pitems:
                            if full_url not in discovered:
                                discovered[full_url] = {
                                    "college": college,
                                    "category": category,
                                    "title": title,
                                    "url": full_url,
                                    "list_date": list_date,
                                }
                        cur = next_cand

            page_counts[key] = pages_fetched

        await asyncio.gather(*(_crawl_target(t) for t in self.targets))
        return list(discovered.values()), page_counts, skipped_sso

    async def crawl_async(
        self,
        *,
        snapshot_path: Path | None = None,
        resume: bool = True,
        skip_details: bool = False,
        progress_cb: Any = None,
    ) -> list[RawDocument]:
        limits = httpx.Limits(
            max_connections=self.global_concurrency + 8,
            max_keepalive_connections=min(24, self.global_concurrency),
        )
        headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X) fzu-assistant/2.0"}
        global_sem = asyncio.Semaphore(self.global_concurrency)
        host_sems: dict[str, asyncio.Semaphore] = {}

        existing_by_url: dict[str, RawDocument] = {}
        if resume and snapshot_path and snapshot_path.exists():
            for doc in self.load_snapshot(snapshot_path):
                existing_by_url[doc.url] = doc

        async with httpx.AsyncClient(
            headers=headers,
            timeout=self.timeout_s,
            follow_redirects=True,
            verify=False,
            limits=limits,
        ) as client:
            items, page_counts, skipped_sso = await self.discover_all_items(client, global_sem, host_sems)
            if progress_cb:
                progress_cb("discovered", len(items), len(existing_by_url), page_counts, skipped_sso)

            pending = [it for it in items if it["url"] not in existing_by_url]
            if skip_details:
                return list(existing_by_url.values())

            results: list[RawDocument] = list(existing_by_url.values())
            if snapshot_path:
                snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            fh = snapshot_path.open("a", encoding="utf-8") if snapshot_path else None
            done_count = 0
            try:
                batch_size = 64
                for start in range(0, len(pending), batch_size):
                    batch = pending[start : start + batch_size]

                    async def _fetch_one(it: dict[str, Any]) -> RawDocument:
                        url = str(it["url"])
                        title = str(it["title"])
                        college = str(it["college"])
                        category = str(it["category"])
                        list_date = it.get("list_date")

                        body_text = title
                        attachments: list[dict[str, str]] = []
                        pub_date = list_date
                        data, final_url = await self._fetch_bytes(client, global_sem, host_sems, url, retries=1)
                        if data is not None:
                            extracted_text, extracted_date, attachments = _extract_detail(data, final_url, list_date=list_date)
                            if extracted_text:
                                body_text = extracted_text
                            pub_date = extracted_date or list_date
                        if attachments:
                            att_lines = "\n".join(f"- 附件：{a['name']}（{a['url']}）" for a in attachments)
                            body_text = f"{body_text}\n\n{att_lines}"

                        return RawDocument(
                            source="fzu_notify",
                            title=title,
                            url=url,
                            content=body_text or title,
                            authority_level=self.authority_level,
                            content_type="html",
                            publish_date=pub_date,
                            department=college,
                            category=category,
                            section_prefix=f"{college} · {category}",
                            attachments=attachments,
                        )

                    batch_docs = await asyncio.gather(*(_fetch_one(it) for it in batch))
                    for doc in batch_docs:
                        results.append(doc)
                        if fh:
                            fh.write(json.dumps(_raw_to_dict(doc), ensure_ascii=False) + "\n")
                    if fh:
                        fh.flush()
                    done_count += len(batch_docs)
                    if progress_cb and (done_count % 512 == 0 or done_count == len(pending)):
                        progress_cb("details", done_count, len(pending), page_counts, skipped_sso)
            finally:
                if fh:
                    fh.close()
        return results

    def load(self) -> list[RawDocument]:
        if self.use_snapshot_if_exists and self.snapshot_path and self.snapshot_path.exists():
            logger.info("Loading fzu_notify from snapshot: %s", self.snapshot_path)
            return self.load_snapshot(self.snapshot_path)
        return asyncio.run(self.crawl_async(snapshot_path=self.snapshot_path, resume=True))
