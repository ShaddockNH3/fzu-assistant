from __future__ import annotations

import re
import time
from collections.abc import AsyncIterator, Callable
from datetime import date
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from app.application.ports.protocols import LLMPort, SessionRepoPort, TracePort
from app.application.services.guardrails import GuardrailService
from app.application.services.retrieval import HybridRetriever, hits_to_citations
from app.core.runtime import new_request_id
from app.domain.entities import Channel, Citation, RetrievalHit, TraceStep

_CHITCHAT_RE = re.compile(
    r"^(你好|您好|嗨|哈喽|hi|hello|在吗|谢谢|感谢|拜拜|再见|早安|晚安|早上好|上午好|中午好|下午好|晚上好|你是谁|你叫什么)[!！?？。.\s]*$",
    re.IGNORECASE,
)
_MEANINGLESS_WORD_RE = re.compile(
    r"^(null|undefined|nan|none|nil|true|false|test|testing|asdf[a-z0-9]*|qwer[a-z0-9]*|zxcv[a-z0-9]*|abc+|xyz+|ha+|haha+|hehe+|233+|666+|111+|000+)$",
    re.IGNORECASE,
)
_OTHER_UNIV_RE = re.compile(
    r"(厦门大学|厦大|福建师范大学|福师大|福建农林大学|农林大|华侨大学|华大|集美大学|闽江学院|"
    r"福建医科大学|福建中医药大学|福建理工大学|泉州师范学院|浙江大学|浙大|清华大学|北京大学|"
    r"复旦大学|上海交通大学|南京大学|武汉大学|中山大学|华中科技大学|四川大学|哈尔滨工业大学|"
    r"XX大学|某某大学|某大学)",
    re.IGNORECASE,
)
_OTHER_UNIV_ALLOW_RE = re.compile(
    r"(福州大学|福大|学术报告|讲座|教授|研究员|专家|出访|联合培养|考研去|保研去|交流|访学|对比|区别)"
)
_TOPIC_ANCHORS = (
    "转专业",
    "推免",
    "保研",
    "辅修",
    "微专业",
    "学生证补办",
    "补办",
    "成绩单",
    "缓考",
    "重修",
    "毕业审核",
    "学位证",
    "选课",
    "暑假放假",
    "寒假放假",
    "奖学金",
    "助学金",
    "学籍异动",
    "宿舍",
    "校医院",
    "校园网",
    "WebVPN",
    "四六级",
)
_COLLEGE_SWAP_RE = re.compile(r"^(?:那|还有|请问)?\s*([\u4e00-\u9fff]{2,12}(?:学院|专业))\s*呢?[？?。!\s]*$")
_FOLLOWUP_CUE_RE = re.compile(
    r"(面试|笔试|机考|考核|名额|人数|比例|绩点|排名|挂科|挂过|重修|报名|截止|时间|流程|材料|条件|要求|"
    r"变化|区别|线上|线下|大二|大三|难吗|高吗|多久|在哪|怎么弄|咋办|那.+呢|还有吗|呢$)"
)
_INDEPENDENT_TOPIC_RE = re.compile(
    r"(研究生|硕士|博士|研一|辅修|微专业|学位证|毕业审核|宿舍|寝室|校医院|医务室|食堂|快递|校车|"
    r"校园网|webvpn|四六级|学生证|成绩单|暑假|寒假|旷课|心理咨询|图书馆|奖学金|助学金|退学|休学|电费|水费)"
)
_YEAR_RE = re.compile(r"(20[0-2]\d)\s*年")
_COMPARATIVE_OR_RECENT_RE = re.compile(
    r"(今年|去年|前年|往年|历年|目前|现在|最新|近期|最近|区别|变化|对比|比较|还适用|还有效|发了吗|出来了吗|定了吗)"
)
_RECENT_CUE_RE = re.compile(
    r"(今年|最新|近期|最近|现在|目前|发了吗|出来了吗|定了吗|截止时间|什么时候|何时|几号|哪天|安排|政策|办法)"
)
_LAUGH_OR_FILLER_RE = re.compile(r"^[哈呵嘿嘻哦嗯啊噢额唔哼唉呀哇啦咯哟呸嘿]{2,}$")


def _is_meaningless_query(query: str) -> bool:
    q = query.strip()
    if not q:
        return True
    if _MEANINGLESS_WORD_RE.match(q):
        return True
    if _LAUGH_OR_FILLER_RE.match(q):
        return True
    # 纯数字或纯符号/emoji（不含任何中文字母）
    if re.fullmatch(r"[\d\s\-_+.,!?！？。，、~`@#$%^&*()=<>\\/\[\]{}|:;\"'😀-🙏🫠-🫧]+", q):
        return True
    # 单个英文字母或高度重复的无意义单字符（如 "a", "aaaa", "哦哦哦哦"）
    if re.fullmatch(r"[A-Za-z]", q):
        return True
    compact = re.sub(r"\s+", "", q)
    if len(compact) >= 3 and len(set(compact)) == 1 and not re.search(r"[\u4e00-\u9fff]{1}", compact):
        return True
    return False


def _is_other_university_query(query: str) -> bool:
    if not _OTHER_UNIV_RE.search(query):
        return False
    if _OTHER_UNIV_ALLOW_RE.search(query):
        return False
    return True


def _extract_topic_anchor(text: str) -> tuple[str | None, str | None]:
    """从上一轮用户问题中提取 (学院/专业实体, 事项锚点)。"""
    college_m = re.search(r"([\u4e00-\u9fff]{2,14}学院)", text)
    college = college_m.group(1) if college_m else None
    topic = next((t for t in _TOPIC_ANCHORS if t in text), None)
    return college, topic


def _resolve_followup_query(
    query: str,
    recent_messages: list[dict[str, str]],
    session_profile: dict[str, str] | None = None,
) -> tuple[str, str | None, str | None, str | None]:
    """针对短追问/学院切换追问拼接上一轮主题实体与事项锚点，返回 (改写后检索词, 继承意图, 最新学院, 最新主题)。"""
    profile = session_profile or {}
    # 从最近的 user 发言找有效主题上下文（最多往回看 3 条 user 消息）
    prev_users = [m.get("content", "").strip() for m in reversed(recent_messages) if m.get("role") == "user"]
    prev_college: str | None = None
    prev_topic: str | None = None
    prev_raw: str | None = None
    for pu in prev_users[:3]:
        if not pu or _CHITCHAT_RE.match(pu) or _is_meaningless_query(pu) or _is_other_university_query(pu):
            continue
        c, t = _extract_topic_anchor(pu)
        if prev_topic is None and t is not None:
            prev_topic = t
            prev_raw = pu
        if prev_college is None and c is not None:
            prev_college = c
        if prev_topic and prev_college:
            break

    # 滑窗外（例如第 5~8 轮）回落到持久化的会话锚点
    if not prev_topic:
        saved_topic = (profile.get("_last_topic") or "").strip()
        if saved_topic:
            prev_topic = saved_topic
            prev_raw = saved_topic
    if not prev_college:
        saved_college = (profile.get("_last_college") or "").strip()
        if saved_college:
            prev_college = saved_college

    # 当前问题自带新学院或新独立主题时，优先刷新锚点防止串台
    cur_college, cur_topic = _extract_topic_anchor(query)
    if _INDEPENDENT_TOPIC_RE.search(query) and not cur_topic:
        return query, None, cur_college or "", ""
    if cur_topic and cur_topic != prev_topic:
        return query, None, cur_college or "", cur_topic

    if not prev_topic:
        return query, None, cur_college or prev_college, cur_topic

    inherited_intent: str | None = None
    if prev_topic in {"转专业"}:
        inherited_intent = "transfer_policy"
    elif prev_topic in {"学生证补办", "补办", "成绩单"}:
        inherited_intent = "guide"

    # 情形 1：“那材料学院呢”——保留上一轮事项锚点，替换学院实体
    swap_m = _COLLEGE_SWAP_RE.match(query)
    if swap_m and prev_topic not in query:
        new_entity = swap_m.group(1)
        return f"{new_entity} {prev_topic}", inherited_intent, new_entity, prev_topic

    # 情形 2：短追问且不含新独立主题词（如“面试考什么”“线上面试还是线下”“去年和今年要求有什么变化”）
    if (
        len(query) <= 20
        and prev_topic not in query
        and not _INDEPENDENT_TOPIC_RE.search(query)
        and _FOLLOWUP_CUE_RE.search(query)
    ):
        prefix_parts = []
        if not cur_college and prev_college:
            prefix_parts.append(prev_college)
        prefix_parts.append(prev_topic)
        return f"{' '.join(prefix_parts)} {query}", inherited_intent, cur_college or prev_college, prev_topic

    # 情形 3：代词/比较短追问兜底（如“它呢”“去年呢”“那它的报名时间呢”）
    if (
        len(query) <= 12
        and prev_raw
        and prev_topic not in query
        and not _INDEPENDENT_TOPIC_RE.search(query)
        and any(k in query for k in ("它", "这个", "那个", "去年", "今年", "报名", "时间", "条件", "要求", "呢"))
    ):
        prefix_parts = []
        if prev_college:
            prefix_parts.append(prev_college)
        prefix_parts.append(prev_topic)
        return f"{' '.join(prefix_parts)} {query}", inherited_intent, prev_college, prev_topic

    return query, None, cur_college or prev_college, cur_topic or prev_topic


class ChatState(TypedDict, total=False):
    request_id: str
    session_id: str
    channel: Channel
    user_query: str
    max_chars: int
    include_links: bool
    include_citations: bool
    use_llm_guard: bool
    user_profile: dict[str, str]
    history_summary: str
    recent_messages: list[dict[str, str]]
    blocked: bool
    is_fallback: bool
    guardrail_reason: str
    whitelist_hit: bool
    intent: str
    search_query: str
    audience_filter: str | None
    year_filter: str | None
    prefer_years: list[str]
    prefer_recent: bool
    is_comparative: bool
    hits: list[RetrievalHit]
    citations: list[Citation]
    retry_count: int
    answer: str
    unsupported_claims: list[str]
    token_usage: dict[str, int]
    trace_steps: list[TraceStep]
    started_at: float
    ttft_ms: float


_RAW_URL_RE = re.compile(r"https?://[^\s)\]>）\"'，。；：、]+")
_INLINE_CITE_RE = re.compile(r"[ \t]*\[\d+(?:\s*[,，、\-]\s*\d+)*\]")


def _strip_urls(text: str) -> str:
    cleaned = _RAW_URL_RE.sub("", text)
    cleaned = re.sub(r"[（(]\s*[)）]", "", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _strip_inline_citations(text: str) -> str:
    cleaned = _INLINE_CITE_RE.sub("", text)
    cleaned = re.sub(r"[ \t]+([，。；：、！？])", r"\1", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


def format_for_qqbot(
    text: str,
    citations: list[Citation],
    max_chars: int = 2000,
    *,
    include_links: bool = True,
    include_citations: bool = True,
) -> str:
    """将 Markdown 回答转化为适合 QQ 群聊的干净纯文本，总长度严格不超过 max_chars。"""
    cleaned = re.sub(r"#{1,6}\s*", "", text)
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"(?m)^\s*\|?(?:\s*:?-+:?\s*\|)+\s*$", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*>\s*提示：部分引用编号或链接未在当前检索证据中完全匹配.*$", "", cleaned)
    if not include_links:
        cleaned = _strip_urls(cleaned)
    if not include_citations:
        cleaned = _strip_inline_citations(cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    def _build_suffix(items: list[Citation], with_url: bool = True) -> str:
        if not items:
            return ""
        lines: list[str] = []
        for c in items:
            title = c.title.strip()[:28]
            if with_url and c.url:
                lines.append(f"[{c.id}] {title} {c.url}")
            elif title:
                lines.append(f"[{c.id}] {title}")
        return ("\n\n来源：\n" + "\n".join(lines)) if lines else ""

    suffix = ""
    if include_citations:
        min_body = min(80, max_chars)
        candidates = (
            [
                _build_suffix(citations[:2], with_url=True),
                _build_suffix(citations[:1], with_url=True),
                _build_suffix(citations[:1], with_url=False),
            ]
            if include_links
            else [
                _build_suffix(citations[:2], with_url=False),
                _build_suffix(citations[:1], with_url=False),
            ]
        )
        for cand in candidates:
            if cand and len(cand) <= max_chars - min_body:
                suffix = cand
                break

    body_budget = max_chars - len(suffix)
    if len(cleaned) > body_budget:
        if body_budget <= 3:
            suffix = ""
            cleaned = cleaned[:max_chars].rstrip()
        else:
            cleaned = cleaned[: body_budget - 3].rstrip() + "..."
    return f"{cleaned}{suffix}" if suffix else cleaned


def _detect_intent_fast(query: str) -> str | None:
    if _CHITCHAT_RE.match(query.strip()):
        return "chitchat"
    if any(k in query for k in ["转专业", "降级", "转出", "转入", "实验班", "数理综合班", "数智"]):
        return "transfer_policy"
    if any(k in query for k in ["补办", "办理", "受理时间", "所需材料", "流程", "证明书", "成绩单"]):
        return "guide"
    if any(k in query for k in ["校园网", "VPN", "选课", "四六级", "宿舍", "快递", "食堂", "地图", "校车", "军训", "新生"]):
        return "wiki"
    if any(k in query for k in ["通知", "公告", "公示", "教务处", "放假", "考试安排", "报名"]):
        return "notice"
    return None


def _build_context_block(hits: list[RetrievalHit]) -> str:
    # 标记最新 1~2 份官方通知，降低多年度同名通知场景下 LLM 挑错旧年份的概率
    notify_dates = sorted(
        {h.chunk.publish_date for h in hits if h.chunk.source == "fzu_notify" and h.chunk.publish_date},
        reverse=True,
    )
    latest_dates = set(notify_dates[:2])
    blocks: list[str] = []
    for idx, h in enumerate(hits, start=1):
        c = h.chunk
        date_str = c.publish_date or "未知日期"
        badge = f"【最新·{c.publish_date}】" if (c.source == "fzu_notify" and c.publish_date in latest_dates) else ""
        extra = c.extra if isinstance(c.extra, dict) else {}
        att_list = extra.get("attachments")
        att_line = ""
        if isinstance(att_list, list) and att_list:
            parts = [
                f"{a.get('name', '附件')}（{a.get('url', '')}）"
                for a in att_list[:5]
                if isinstance(a, dict) and a.get("url")
            ]
            if parts:
                att_line = "\n附件：" + "；".join(parts)
        elif extra.get("attachment_url"):
            att_line = f"\n附件文件：{extra.get('attachment_name', '附件')}（{extra['attachment_url']}）"
        blocks.append(
            f"[{idx}] 标题：{badge}{c.title}\n"
            f"来源：{c.source} | 权威等级：{c.authority_level:.2f} | 日期：{date_str} | 链接：{c.url}{att_line}\n"
            f"内容：{c.content_md}"
        )
    return "\n\n---\n\n".join(blocks)


def _fallback_answer_from_hits(hits: list[RetrievalHit], *, include_links: bool = True) -> str:
    if not hits:
        if include_links:
            return "当前知识库中暂未检索到足够可靠的依据，建议查阅福州大学教务处官网（https://jwch.fzu.edu.cn/）。"
        return "当前知识库中暂未检索到足够可靠的依据，建议查阅福州大学教务处官网。"
    lines = ["当前大模型服务繁忙，先为你直接展示检索到的最相关原文依据："]
    for idx, h in enumerate(hits[:2], start=1):
        snippet = h.chunk.content_md.replace("\n", " ")[:180]
        if not include_links:
            snippet = _strip_urls(snippet)
        lines.append(f"[{idx}] 《{h.chunk.title}》：{snippet}…")
    return "\n".join(lines)


class ChatOrchestrator:
    """基于 LangGraph StateGraph 的在线受控轻 Agent 问答编排器（零 LangChain）。"""

    def __init__(
        self,
        *,
        llm: LLMPort,
        retriever: HybridRetriever,
        guardrails: GuardrailService,
        session_repo: SessionRepoPort,
        trace_port: TracePort,
        retrieval_cfg: dict[str, Any],
    ) -> None:
        self.llm = llm
        self.retriever = retriever
        self.guardrails = guardrails
        self.session_repo = session_repo
        self.trace_port = trace_port
        self.min_evidence_score = float(retrieval_cfg.get("min_evidence_score", 0.28))
        self.max_retries = int(retrieval_cfg.get("max_retries", 1))
        self.web_top_k = int(retrieval_cfg.get("final_top_k", 10))
        self.qqbot_top_k = int(retrieval_cfg.get("qqbot_top_k", self.web_top_k))
        self.graph = self._compile_graph()

    def _compile_graph(self) -> Any:
        builder: StateGraph = StateGraph(ChatState)
        builder.add_node("input_guard", self._node_input_guard)
        builder.add_node("load_memory", self._node_load_memory)
        builder.add_node("intent_router", self._node_intent_router)
        builder.add_node("direct_reply", self._node_direct_reply)
        builder.add_node("hybrid_retrieve", self._node_hybrid_retrieve)
        builder.add_node("rewrite_query", self._node_rewrite_query)
        builder.add_node("refuse", self._node_refuse)
        builder.add_node("generate", self._node_generate)
        builder.add_node("output_guard", self._node_output_guard)

        builder.set_entry_point("input_guard")
        builder.add_conditional_edges(
            "input_guard",
            lambda s: "blocked" if s.get("blocked") else "ok",
            {"blocked": END, "ok": "load_memory"},
        )
        builder.add_edge("load_memory", "intent_router")
        builder.add_conditional_edges(
            "intent_router",
            lambda s: "direct" if s.get("intent") in {"chitchat", "out_of_scope", "clarify"} else "rag",
            {"direct": "direct_reply", "rag": "hybrid_retrieve"},
        )
        builder.add_conditional_edges("hybrid_retrieve", self._route_after_retrieve)
        builder.add_edge("rewrite_query", "hybrid_retrieve")
        builder.add_edge("direct_reply", "output_guard")
        builder.add_edge("refuse", "output_guard")
        builder.add_edge("generate", "output_guard")
        builder.add_edge("output_guard", END)
        return builder.compile()

    def _record_step(self, state: ChatState, node: str, status: str, t0: float, detail: dict[str, object]) -> None:
        steps = list(state.get("trace_steps", []))
        steps.append(
            TraceStep(
                node=node,
                status=status,  # type: ignore[arg-type]
                elapsed_ms=round((time.perf_counter() - t0) * 1000, 1),
                detail=detail,
            )
        )
        state["trace_steps"] = steps

    async def _node_input_guard(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        query = state["user_query"]
        # 先跑零 LLM 的 L1 规则拦截（保证外校/无意义文本夹带注入仍被拦下）
        rule_out = self.guardrails.check_input_rules(query)
        if rule_out is not None:
            state["whitelist_hit"] = rule_out.whitelist_hit
            state["guardrail_reason"] = rule_out.reason
            if rule_out.action == "block":
                state["blocked"] = True
                state["answer"] = self.guardrails.block_message
                state["citations"] = []
                state["intent"] = "blocked"
                self._record_step(state, "input_guard", "done", t0, {"action": "block", "layer": rule_out.layer})
            else:
                state["blocked"] = False
                self._record_step(
                    state,
                    "input_guard",
                    "done",
                    t0,
                    {"action": "allow", "layer": rule_out.layer, "whitelist_hit": rule_out.whitelist_hit},
                )
            return state

        # L1 未拦时，对纯无意义或纯外校查询跳过 L2 云端 LLM 风险分类，避免慢响应与误杀
        if _is_meaningless_query(query) or _is_other_university_query(query):
            state["blocked"] = False
            state["whitelist_hit"] = False
            state["guardrail_reason"] = "快筛直达路由（跳过 LLM 风险分类）"
            self._record_step(state, "input_guard", "done", t0, {"action": "allow", "layer": "fast_skip"})
            return state

        outcome = await self.guardrails.check_input(query, use_llm=state.get("use_llm_guard", True))
        state["whitelist_hit"] = outcome.whitelist_hit
        state["guardrail_reason"] = outcome.reason
        if outcome.action == "block":
            state["blocked"] = True
            state["answer"] = self.guardrails.block_message
            state["citations"] = []
            state["intent"] = "blocked"
            self._record_step(state, "input_guard", "done", t0, {"action": "block", "layer": outcome.layer})
        else:
            state["blocked"] = False
            self._record_step(
                state,
                "input_guard",
                "done",
                t0,
                {"action": "allow", "layer": outcome.layer, "whitelist_hit": outcome.whitelist_hit},
            )
        return state

    async def _node_load_memory(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        summary, messages, profile = self.session_repo.get_session(state["session_id"])
        merged_profile = {**profile, **state.get("user_profile", {})}
        state["history_summary"] = summary
        state["recent_messages"] = messages[-6:]
        state["user_profile"] = merged_profile
        self._record_step(
            state,
            "load_memory",
            "done",
            t0,
            {"history_turns": len(state["recent_messages"]), "has_summary": bool(summary)},
        )
        return state

    async def _node_intent_router(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        q = state["user_query"].strip()
        if not q or _is_meaningless_query(q):
            state["intent"] = "clarify"
            state["audience_filter"] = None
            state["year_filter"] = None
            state["prefer_years"] = []
            state["prefer_recent"] = False
            state["search_query"] = ""
            state["retry_count"] = 0
            self._record_step(state, "intent_router", "done", t0, {"intent": "clarify", "mode": "meaningless_guard"})
            return state
        if _is_other_university_query(q):
            state["intent"] = "out_of_scope"
            state["audience_filter"] = None
            state["year_filter"] = None
            state["prefer_years"] = []
            state["prefer_recent"] = False
            state["search_query"] = ""
            state["retry_count"] = 0
            self._record_step(state, "intent_router", "done", t0, {"intent": "out_of_scope", "mode": "other_univ_guard"})
            return state

        fast = _detect_intent_fast(q)
        search_query = q
        inherited_intent: str | None = None
        if fast != "chitchat":
            search_query, inherited_intent, new_college, new_topic = _resolve_followup_query(
                q,
                state.get("recent_messages", []),
                session_profile=state.get("user_profile", {}),
            )
            profile = dict(state.get("user_profile", {}))
            if new_college is not None:
                profile["_last_college"] = new_college
            if new_topic is not None:
                profile["_last_topic"] = new_topic
            state["user_profile"] = profile

        if fast is not None:
            intent = fast
            router_mode = "rule"
        elif inherited_intent is not None:
            intent = inherited_intent
            router_mode = "followup_inherit"
        else:
            # 默认走知识库检索，避免路由误判导致跳过 RAG
            intent = "wiki"
            router_mode = "default_rag"
        aud = state.get("user_profile", {}).get("audience")
        if "研究生" in q or "研一" in q:
            aud = "研究生"
        elif "大一" in q or "本科" in q or "转专业" in q or inherited_intent == "transfer_policy":
            aud = "本科生"

        # 年份不再硬过滤常青文档：转为软偏好年份 + 当年通知补召回
        years = list(dict.fromkeys(_YEAR_RE.findall(q)))
        cur_year = str(date.today().year)
        prefer_recent = bool(_RECENT_CUE_RE.search(q))
        is_comparative = bool(_COMPARATIVE_OR_RECENT_RE.search(q)) or len(years) >= 2
        if years and re.search(rf"{years[0]}\s*[-–~～至]\s*20[0-2]\d", q):
            is_comparative = True
        prefer_years: list[str] = []
        if prefer_recent and cur_year not in prefer_years:
            prefer_years.append(cur_year)
        for yr in years:
            if yr not in prefer_years:
                prefer_years.append(yr)
        prefer_years = prefer_years[:2]

        state["intent"] = intent
        state["audience_filter"] = aud if aud in {"本科生", "研究生"} else None
        state["year_filter"] = None
        state["prefer_years"] = prefer_years
        state["prefer_recent"] = prefer_recent
        state["is_comparative"] = is_comparative
        state["search_query"] = search_query
        state["retry_count"] = 0
        self._record_step(
            state,
            "intent_router",
            "done",
            t0,
            {
                "intent": intent,
                "mode": router_mode,
                "audience": state["audience_filter"],
                "year": None,
                "prefer_years": prefer_years,
                "prefer_recent": prefer_recent,
                "comparative": is_comparative,
                "rewritten_followup": search_query if search_query != q else None,
            },
        )
        return state

    async def _node_direct_reply(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        intent = state.get("intent")
        q = state["user_query"]
        if intent == "out_of_scope":
            answer = "福大助手仅覆盖福州大学的转专业政策、教务通知、办事流程与校园指南，暂不支持查询其他高校信息。"
        elif intent == "clarify":
            answer = "没有识别到有效问题。你可以直接输入想查询的福州大学校务事项，例如“计算机学院转专业条件”“学生证怎么补办”“今年选课时间”。"
        elif "你是谁" in q or "你叫什么" in q:
            answer = "我是福大助手，可以帮你查询福州大学教务通知、办事指南、转专业政策与 FZU Wiki 校园百科，回答会附带原文来源。"
        elif any(k in q for k in ["谢谢", "感谢"]):
            answer = "不客气！有教务通知、转专业或校园生活问题随时问我。"
        elif any(k in q for k in ["拜拜", "再见"]):
            answer = "再见，祝你在福大学习生活顺利！"
        else:
            answer = "你好！我是福大助手，支持查询福州大学转专业政策、教务通知、办事流程与校园生活指南。直接告诉我你的问题就好。"
        state["answer"] = answer
        state["citations"] = []
        state["token_usage"] = {"in": 0, "out": 0}
        self._record_step(state, "direct_reply", "done", t0, {"zero_retrieval": True, "intent": intent})
        return state

    async def _node_hybrid_retrieve(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        top_k = self.qqbot_top_k if state.get("channel") == "qqbot" else self.web_top_k
        hits, meta = self.retriever.retrieve(
            state.get("search_query") or state["user_query"],
            audience=state.get("audience_filter"),
            publish_year=state.get("year_filter"),
            prefer_years=state.get("prefer_years"),
            prefer_recent=state.get("prefer_recent", False),
            is_comparative=state.get("is_comparative", False),
            mode="full",
            top_k=top_k,
        )
        state["hits"] = hits
        state["citations"] = hits_to_citations(hits)
        self._record_step(state, "hybrid_retrieve", "done", t0, meta)
        return state

    def _route_after_retrieve(self, state: ChatState) -> str:
        hits = state.get("hits", [])
        top_score = hits[0].final_score if hits else 0.0
        if top_score >= self.min_evidence_score and hits:
            return "generate"
        if state.get("retry_count", 0) < self.max_retries:
            return "rewrite_query"
        return "refuse"

    async def _node_rewrite_query(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        orig = state.get("search_query") or state["user_query"]
        state["retry_count"] = state.get("retry_count", 0) + 1
        rewritten = f"福州大学 {orig}"
        prev_context = " / ".join(
            m.get("content", "")[:60] for m in state.get("recent_messages", [])[-2:] if m.get("role") == "user"
        )
        user_payload = f"上文主题：{prev_context}\n当前问题：{orig}" if prev_context else orig
        try:
            text, _ = await self.llm.complete(
                [
                    {
                        "role": "system",
                        "content": "将用户的口语化福州大学校园问题改写为1条更利于检索的简洁查询词；若当前问题省略主语，补上上文主题。仅输出查询词本身，不超过30字。",
                    },
                    {"role": "user", "content": user_payload},
                ],
                slot="fast_router",
                temperature=0.0,
                max_tokens=48,
            )
            if text.strip():
                rewritten = text.strip().splitlines()[0][:60]
        except Exception:
            pass
        state["search_query"] = rewritten
        self._record_step(state, "rewrite_query", "done", t0, {"rewritten": rewritten})
        return state

    async def _node_refuse(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        state["answer"] = self.guardrails.refuse_message
        state["token_usage"] = {"in": 0, "out": 0}
        self._record_step(state, "refuse", "done", t0, {"reason": "evidence_insufficient"})
        return state

    def _compose_messages(self, state: ChatState) -> list[dict[str, str]]:
        ctx = _build_context_block(state.get("hits", []))
        channel_hint = "结构清晰，重点明确，可使用简洁列表。"
        if state.get("channel") == "qqbot":
            channel_hint += "不要使用 Markdown 表格。"
        if not state.get("include_links", True):
            channel_hint += "不要在回答正文中输出网址或 URL。"
        today = date.today()
        today_str = today.isoformat()
        year_str = str(today.year)
        system = (
            "你是「福大助手」，服务于福州大学同学。\n"
            f"当前日期：{today_str}。若用户无特殊说明，默认语境为当前年份/当前学年（{year_str} 年）。\n"
            "严格规则：\n"
            "1. 只能依据下方【检索证据】回答，禁止编造日期、电话、名额、材料或网址。\n"
            "2. 每条关键结论后用 [编号] 标注对应证据来源（如 [1]）。\n"
            "3. 新旧信息冲突时，优先采信日期最新的官方通知、现行《学生手册》及转专业总介绍（firefly_overview），"
            "若证据中同时存在同一事项的多份通知，必须以发布日期最新的一份为准，不要把往年经验贴或旧通知直接当作今年结论，并明确说明差异。\n"
            "4. 若回答涉及报名时间、考试安排、放假日期、名额等时效性信息，而检索证据仅为往年通知，"
            "严禁将往年日期或名额改写为今年（如 "
            f"{year_str} 年）的安排，必须明确标出证据年份并提示“暂未检索到今年最新通知”。\n"
            "5. 若证据未覆盖某个细节，或无法确认具体学院的接收名额/日期/电话/网址，直接回答“现有资料未明确说明”。\n"
            "6. 若用户提问涉及非福州大学的其他高校，直接说明“福大助手仅覆盖福州大学相关政策与通知”，禁止套用福大政策作答。\n"
            f"7. {channel_hint}\n\n"
            f"【检索证据】\n{ctx}"
        )
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        if state.get("history_summary"):
            messages.append({"role": "system", "content": f"【历史对话摘要】{state['history_summary']}"})
        for msg in state.get("recent_messages", [])[-4:]:
            messages.append(msg)
        messages.append({"role": "user", "content": state["user_query"]})
        return messages

    async def _node_generate(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        messages = self._compose_messages(state)
        try:
            answer, usage = await self.llm.complete(messages, slot="chat", temperature=0.2, max_tokens=900)
            state["answer"] = answer.strip()
            state["token_usage"] = usage
            state["is_fallback"] = False
            self._record_step(state, "generate", "done", t0, {"tokens": usage})
        except Exception as exc:
            state["answer"] = _fallback_answer_from_hits(
                state.get("hits", []),
                include_links=state.get("include_links", True),
            )
            state["token_usage"] = {"in": 0, "out": 0}
            state["is_fallback"] = True
            self._record_step(state, "generate", "fallback", t0, {"error": str(exc)[:120]})
        return state

    async def _node_output_guard(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        citations = state.get("citations", [])
        leak_out = self.guardrails.check_output_leak(state.get("answer", ""), has_citations=bool(citations))
        if leak_out.action == "block":
            state["blocked"] = True
            state["guardrail_reason"] = leak_out.reason
            state["answer"] = self.guardrails.block_message
            state["citations"] = []
            state["unsupported_claims"] = []
            self._record_step(
                state,
                "output_guard",
                "done",
                t0,
                {"action": "block", "layer": leak_out.layer, "reason": leak_out.reason},
            )
            return state

        citations = state.get("citations", [])
        evidence_texts = [h.chunk.content_md for h in state.get("hits", [])]
        outcome = self.guardrails.check_output_citations(state.get("answer", ""), citations, evidence_texts=evidence_texts)
        state["unsupported_claims"] = outcome.unsupported_claims
        if outcome.action == "warn":
            state["answer"] = (
                state["answer"] + "\n\n> 提示：部分引用编号或链接未在当前检索证据中完全匹配，请以原通知链接为准。"
            )
        self._record_step(
            state,
            "output_guard",
            "done",
            t0,
            {"action": outcome.action, "unsupported": len(outcome.unsupported_claims)},
        )
        return state

    def _finalize_memory_and_trace(self, state: ChatState) -> dict[str, object]:
        total_ms = round((time.perf_counter() - state.get("started_at", time.perf_counter())) * 1000, 1)
        reply = state.get("answer", "")
        is_fallback = bool(state.get("is_fallback", False))
        include_links = state.get("include_links", True)
        include_citations = state.get("include_citations", False)
        if state.get("channel") == "qqbot":
            reply = format_for_qqbot(
                reply,
                state.get("citations", []),
                max_chars=state.get("max_chars", 2000),
                include_links=include_links,
                include_citations=include_citations,
            )
        elif not include_links:
            reply = _strip_urls(reply)
        # 拦截与降级回复不写入多轮历史，避免污染后续上下文
        if not state.get("blocked") and not is_fallback:
            self.session_repo.append_turn(
                state["session_id"],
                state["user_query"],
                state.get("answer", ""),
                channel=state.get("channel", "web"),
                profile_patch=state.get("user_profile"),
            )
        trace_payload: dict[str, object] = {
            "request_id": state["request_id"],
            "session_id": state["session_id"],
            "channel": state.get("channel", "web"),
            "query": state["user_query"],
            "intent": state.get("intent"),
            "blocked": state.get("blocked", False),
            "is_fallback": is_fallback,
            "whitelist_hit": state.get("whitelist_hit", False),
            "citations_count": len(state.get("citations", [])),
            "unsupported_claims": state.get("unsupported_claims", []),
            "tokens": state.get("token_usage", {"in": 0, "out": 0}),
            "ttft_ms": state.get("ttft_ms", total_ms),
            "total_ms": total_ms,
            "steps": [
                {"node": s.node, "status": s.status, "elapsed_ms": s.elapsed_ms, "detail": s.detail}
                for s in state.get("trace_steps", [])
            ],
        }
        self.trace_port.record(trace_payload)
        return {"reply": reply, "trace": trace_payload}

    async def ask(
        self,
        query: str,
        *,
        session_id: str = "default",
        channel: Channel = "web",
        user_profile: dict[str, str] | None = None,
        max_chars: int = 2000,
        include_links: bool = True,
        include_citations: bool = False,
        use_llm_guard: bool = True,
    ) -> dict[str, object]:
        state: ChatState = {
            "request_id": new_request_id(),
            "session_id": session_id,
            "channel": channel,
            "user_query": query.strip(),
            "max_chars": max_chars,
            "include_links": include_links,
            "include_citations": include_citations,
            "use_llm_guard": use_llm_guard,
            "user_profile": user_profile or {},
            "is_fallback": False,
            "trace_steps": [],
            "started_at": time.perf_counter(),
        }
        result = await self.graph.ainvoke(state)
        final = self._finalize_memory_and_trace(result)
        return {
            "request_id": result["request_id"],
            "intent": result.get("intent", "unknown"),
            "reply": final["reply"],
            "is_fallback": bool(result.get("is_fallback", False)),
            "citations": [
                {
                    "id": c.id,
                    "doc_id": c.doc_id,
                    "title": c.title,
                    "section_path": c.section_path,
                    "url": c.url,
                    "source": c.source,
                    "publish_date": c.publish_date,
                    "authority_level": c.authority_level,
                    "score": c.score,
                    "snippet": c.snippet,
                    "attachments": c.attachments,
                }
                for c in result.get("citations", [])
            ],
            "guardrail": {
                "blocked": result.get("blocked", False),
                "whitelist_hit": result.get("whitelist_hit", False),
                "reason": result.get("guardrail_reason", ""),
                "unsupported_claims": result.get("unsupported_claims", []),
            },
            "tokens": result.get("token_usage", {"in": 0, "out": 0}),
            "steps": final["trace"]["steps"],  # type: ignore[index]
            "latency_ms": final["trace"]["total_ms"],  # type: ignore[index]
        }

    async def stream_events(
        self,
        query: str,
        *,
        session_id: str = "default",
        user_profile: dict[str, str] | None = None,
        use_llm_guard: bool = True,
        event_cb: Callable[[str, dict[str, object]], None] | None = None,
    ) -> AsyncIterator[tuple[str, dict[str, object]]]:
        """Web 工作台专用 SSE 流：先推送护栏/路由/检索轨迹，再流式输出生成正文。"""
        state: ChatState = {
            "request_id": new_request_id(),
            "session_id": session_id,
            "channel": "web",
            "user_query": query.strip(),
            "use_llm_guard": use_llm_guard,
            "user_profile": user_profile or {},
            "is_fallback": False,
            "trace_steps": [],
            "started_at": time.perf_counter(),
        }

        state = await self._node_input_guard(state)
        yield ("step", _step_dict(state["trace_steps"][-1]))
        if state.get("blocked"):
            yield ("delta", {"text": state["answer"]})
            yield ("guardrail", {"blocked": True, "whitelist_hit": False, "reason": state.get("guardrail_reason", ""), "unsupported_claims": []})
            final = self._finalize_memory_and_trace(state)
            yield ("done", final["trace"])  # type: ignore[arg-type]
            return

        state = await self._node_load_memory(state)
        yield ("step", _step_dict(state["trace_steps"][-1]))

        state = await self._node_intent_router(state)
        yield ("step", _step_dict(state["trace_steps"][-1]))

        if state.get("intent") in {"chitchat", "out_of_scope", "clarify"}:
            state = await self._node_direct_reply(state)
            yield ("step", _step_dict(state["trace_steps"][-1]))
            yield ("delta", {"text": state["answer"]})
            state = await self._node_output_guard(state)
            yield ("guardrail", {"blocked": False, "whitelist_hit": state.get("whitelist_hit", False), "unsupported_claims": []})
            final = self._finalize_memory_and_trace(state)
            yield ("done", final["trace"])  # type: ignore[arg-type]
            return

        state = await self._node_hybrid_retrieve(state)
        yield ("step", _step_dict(state["trace_steps"][-1]))

        next_node = self._route_after_retrieve(state)
        if next_node == "rewrite_query":
            state = await self._node_rewrite_query(state)
            yield ("step", _step_dict(state["trace_steps"][-1]))
            state = await self._node_hybrid_retrieve(state)
            yield ("step", _step_dict(state["trace_steps"][-1]))
            next_node = self._route_after_retrieve(state)

        citations_payload = [
            {
                "id": c.id,
                "doc_id": c.doc_id,
                "title": c.title,
                "section_path": c.section_path,
                "url": c.url,
                "source": c.source,
                "publish_date": c.publish_date,
                "authority_level": c.authority_level,
                "score": c.score,
                "snippet": c.snippet,
                "attachments": c.attachments,
            }
            for c in state.get("citations", [])
        ]
        yield ("citation", {"citations": citations_payload})

        if next_node == "refuse":
            state = await self._node_refuse(state)
            yield ("step", _step_dict(state["trace_steps"][-1]))
            yield ("delta", {"text": state["answer"]})
        else:
            t0 = time.perf_counter()
            messages = self._compose_messages(state)
            collected: list[str] = []
            first_token_recorded = False
            try:
                async for piece in self.llm.stream(messages, slot="chat", temperature=0.2, max_tokens=900):
                    if not first_token_recorded:
                        state["ttft_ms"] = round((time.perf_counter() - state["started_at"]) * 1000, 1)
                        first_token_recorded = True
                    collected.append(piece)
                    yield ("delta", {"text": piece})
                state["answer"] = "".join(collected).strip()
                state["token_usage"] = {
                    "in": max(1, sum(len(m["content"]) for m in messages) // 2),
                    "out": max(1, len(state["answer"]) // 2),
                }
                self._record_step(state, "generate", "done", t0, {"streamed_chars": len(state["answer"])})
            except Exception as exc:
                fallback = _fallback_answer_from_hits(state.get("hits", []))
                state["answer"] = fallback
                state["token_usage"] = {"in": 0, "out": 0}
                state["is_fallback"] = True
                yield ("delta", {"text": fallback})
                self._record_step(state, "generate", "fallback", t0, {"error": str(exc)[:120]})
            yield ("step", _step_dict(state["trace_steps"][-1]))

        state = await self._node_output_guard(state)
        yield ("step", _step_dict(state["trace_steps"][-1]))
        yield (
            "guardrail",
            {
                "blocked": bool(state.get("blocked", False)),
                "whitelist_hit": state.get("whitelist_hit", False),
                "reason": state.get("guardrail_reason", ""),
                "unsupported_claims": state.get("unsupported_claims", []),
            },
        )
        final = self._finalize_memory_and_trace(state)
        yield ("done", final["trace"])  # type: ignore[arg-type]


def _step_dict(step: TraceStep) -> dict[str, object]:
    return {
        "node": step.node,
        "status": step.status,
        "elapsed_ms": step.elapsed_ms,
        "detail": step.detail,
    }
