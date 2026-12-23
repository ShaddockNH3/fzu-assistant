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
_YEAR_RE = re.compile(r"(20[0-2]\d)\s*年")


class ChatState(TypedDict, total=False):
    request_id: str
    session_id: str
    channel: Channel
    user_query: str
    max_chars: int
    use_llm_guard: bool
    user_profile: dict[str, str]
    history_summary: str
    recent_messages: list[dict[str, str]]
    blocked: bool
    guardrail_reason: str
    whitelist_hit: bool
    intent: str
    search_query: str
    audience_filter: str | None
    year_filter: str | None
    hits: list[RetrievalHit]
    citations: list[Citation]
    retry_count: int
    answer: str
    unsupported_claims: list[str]
    token_usage: dict[str, int]
    trace_steps: list[TraceStep]
    started_at: float
    ttft_ms: float


def format_for_qqbot(text: str, citations: list[Citation], max_chars: int = 380) -> str:
    """将 Markdown 回答转化为适合 QQ 群聊的干净短文本，避免刷屏。"""
    cleaned = re.sub(r"#{1,6}\s*", "", text)
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"`([^`]+)`", r"\1", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 3].rstrip() + "..."
    if citations:
        top = citations[:2]
        refs = "\n".join(f"[{c.id}] {c.title[:36]} {c.url}" for c in top if c.url)
        if refs:
            cleaned = f"{cleaned}\n\n来源：\n{refs}"
    return cleaned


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
    blocks: list[str] = []
    for idx, h in enumerate(hits, start=1):
        c = h.chunk
        date_str = c.publish_date or "未知日期"
        blocks.append(
            f"[{idx}] 标题：{c.title}\n"
            f"来源：{c.source} | 权威等级：{c.authority_level:.2f} | 日期：{date_str} | 链接：{c.url}\n"
            f"内容：{c.content_md}"
        )
    return "\n\n---\n\n".join(blocks)


def _fallback_answer_from_hits(hits: list[RetrievalHit]) -> str:
    if not hits:
        return "当前知识库中暂未检索到足够可靠的依据，建议查阅福州大学教务处官网（https://jwch.fzu.edu.cn/）。"
    lines = ["当前大模型服务繁忙，先为你直接展示检索到的最相关原文依据："]
    for idx, h in enumerate(hits[:2], start=1):
        snippet = h.chunk.content_md.replace("\n", " ")[:180]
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
        self.qqbot_top_k = int(retrieval_cfg.get("qqbot_top_k", 5))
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
            lambda s: "direct" if s.get("intent") in {"chitchat", "out_of_scope"} else "rag",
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
        outcome = await self.guardrails.check_input(
            state["user_query"], use_llm=state.get("use_llm_guard", True)
        )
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
        q = state["user_query"]
        fast = _detect_intent_fast(q)
        if fast is not None:
            intent = fast
            router_mode = "rule"
        else:
            # 默认走知识库检索，避免路由误判导致跳过 RAG
            intent = "wiki"
            router_mode = "default_rag"
        aud = state.get("user_profile", {}).get("audience")
        if "研究生" in q or "研一" in q:
            aud = "研究生"
        elif "大一" in q or "本科" in q or "转专业" in q:
            aud = "本科生"
        ym = _YEAR_RE.search(q)
        year_filter = ym.group(1) if ym else None
        # 如果提问中明确指定了单个历史年份（如“2018年的考试安排”），则启用年份精确过滤
        if year_filter and re.search(rf"{year_filter}\s*[-–~～至]\s*20[0-2]\d", q):
            year_filter = None
        state["intent"] = intent
        state["audience_filter"] = aud if aud in {"本科生", "研究生"} else None
        state["year_filter"] = year_filter
        state["search_query"] = q
        state["retry_count"] = 0
        self._record_step(
            state,
            "intent_router",
            "done",
            t0,
            {"intent": intent, "mode": router_mode, "audience": state["audience_filter"], "year": year_filter},
        )
        return state

    async def _node_direct_reply(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        q = state["user_query"]
        if "你是谁" in q or "你叫什么" in q:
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
        self._record_step(state, "direct_reply", "done", t0, {"zero_retrieval": True})
        return state

    async def _node_hybrid_retrieve(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
        top_k = self.qqbot_top_k if state.get("channel") == "qqbot" else self.web_top_k
        hits, meta = self.retriever.retrieve(
            state.get("search_query") or state["user_query"],
            audience=None if state.get("year_filter") else state.get("audience_filter"),
            publish_year=state.get("year_filter"),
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
        orig = state["user_query"]
        state["retry_count"] = state.get("retry_count", 0) + 1
        rewritten = f"福州大学 {orig}"
        try:
            text, _ = await self.llm.complete(
                [
                    {
                        "role": "system",
                        "content": "将用户的口语化福州大学校园问题改写为1条更利于检索的简洁查询词，仅输出查询词本身，不超过30字。",
                    },
                    {"role": "user", "content": orig},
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
        channel_hint = (
            "输出给 QQ 群聊：请简洁直白、分点简述、不要使用 Markdown 表格，尽量控制在 300 字以内。"
            if state.get("channel") == "qqbot"
            else "输出给 Web 界面：结构清晰，重点明确，可使用简洁列表。"
        )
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
            "不要把往年经验贴或旧通知直接当作今年结论，并明确说明差异。\n"
            "4. 若回答涉及报名时间、考试安排、放假日期、名额等时效性信息，而检索证据仅为往年通知，"
            "必须明确标出证据年份并提示“暂未检索到今年最新通知”。\n"
            "5. 若证据未覆盖某个细节，直接回答“现有资料未明确说明”。\n"
            f"6. {channel_hint}\n\n"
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
            self._record_step(state, "generate", "done", t0, {"tokens": usage})
        except Exception as exc:
            state["answer"] = _fallback_answer_from_hits(state.get("hits", []))
            state["token_usage"] = {"in": 0, "out": 0}
            self._record_step(state, "generate", "fallback", t0, {"error": str(exc)[:120]})
        return state

    async def _node_output_guard(self, state: ChatState) -> ChatState:
        t0 = time.perf_counter()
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
        if state.get("channel") == "qqbot":
            reply = format_for_qqbot(reply, state.get("citations", []), max_chars=state.get("max_chars", 380))
        if not state.get("blocked"):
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
        max_chars: int = 380,
        use_llm_guard: bool = True,
    ) -> dict[str, object]:
        state: ChatState = {
            "request_id": new_request_id(),
            "session_id": session_id,
            "channel": channel,
            "user_query": query,
            "max_chars": max_chars,
            "use_llm_guard": use_llm_guard,
            "user_profile": user_profile or {},
            "trace_steps": [],
            "started_at": time.perf_counter(),
        }
        result = await self.graph.ainvoke(state)
        final = self._finalize_memory_and_trace(result)
        return {
            "request_id": result["request_id"],
            "intent": result.get("intent", "unknown"),
            "reply": final["reply"],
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
            "user_query": query,
            "use_llm_guard": use_llm_guard,
            "user_profile": user_profile or {},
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

        if state.get("intent") in {"chitchat", "out_of_scope"}:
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
                yield ("delta", {"text": fallback})
                self._record_step(state, "generate", "fallback", t0, {"error": str(exc)[:120]})
            yield ("step", _step_dict(state["trace_steps"][-1]))

        state = await self._node_output_guard(state)
        yield ("step", _step_dict(state["trace_steps"][-1]))
        yield (
            "guardrail",
            {
                "blocked": False,
                "whitelist_hit": state.get("whitelist_hit", False),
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
