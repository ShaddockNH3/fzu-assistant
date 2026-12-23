from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from openai import APIConnectionError, APIStatusError, AsyncOpenAI, RateLimitError

from app.core.config import get_env_value
from app.domain.errors import ProviderError


class OpenAISlotProvider:
    """基于原生 openai AsyncOpenAI 的多槽位服务商适配器（支持云端与本地混搭 + 退避重试 + fallback）。"""

    def __init__(self, providers_cfg: dict[str, Any]) -> None:
        self._cfg = providers_cfg
        self._clients: dict[tuple[str, str], AsyncOpenAI] = {}

    def reload(self, providers_cfg: dict[str, Any]) -> None:
        self._cfg = providers_cfg
        self._clients.clear()

    def _resolve_provider(self, provider_id: str) -> tuple[str, str]:
        p = self._cfg.get("providers", {}).get(provider_id)
        if not p:
            raise ProviderError(f"未配置的服务商: {provider_id}")
        base_url = get_env_value(p.get("base_url_env", ""), p.get("default_base_url", "")).strip()
        if not base_url:
            base_url = str(p.get("default_base_url", "")).strip()
        api_key = get_env_value(p.get("api_key_env", ""), "")
        if not api_key and p.get("mode") == "local":
            api_key = "local"
        if not api_key:
            raise ProviderError(f"服务商 {provider_id} 缺少环境变量 {p.get('api_key_env')}")
        return base_url, api_key

    def _get_client(self, base_url: str, api_key: str) -> AsyncOpenAI:
        key = (base_url, api_key)
        client = self._clients.get(key)
        if client is None:
            client = AsyncOpenAI(base_url=base_url, api_key=api_key, max_retries=0)
            self._clients[key] = client
        return client

    def _slot_targets(self, slot: str) -> list[tuple[str, str, float]]:
        s = self._cfg.get("slots", {}).get(slot)
        if not s:
            raise ProviderError(f"未配置的任务槽位: {slot}")
        timeout_s = float(s.get("timeout_s", 30))
        targets = [(str(s["provider"]), str(s["model"]), timeout_s)]
        fb = s.get("fallback")
        if fb and fb.get("provider") and fb.get("model"):
            targets.append((str(fb["provider"]), str(fb["model"]), timeout_s))
        return targets

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        slot: str = "chat",
        temperature: float = 0.2,
        max_tokens: int = 1024,
        json_mode: bool = False,
    ) -> tuple[str, dict[str, int]]:
        last_err: Exception | None = None
        for provider_id, model, timeout_s in self._slot_targets(slot):
            base_url, api_key = self._resolve_provider(provider_id)
            client = self._get_client(base_url, api_key)
            for attempt in range(2):
                try:
                    kwargs: dict[str, Any] = {
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "timeout": timeout_s,
                    }
                    if json_mode:
                        kwargs["response_format"] = {"type": "json_object"}
                    resp = await client.chat.completions.create(**kwargs)
                    text = resp.choices[0].message.content or ""
                    usage = {
                        "in": int(resp.usage.prompt_tokens) if resp.usage else 0,
                        "out": int(resp.usage.completion_tokens) if resp.usage else 0,
                    }
                    return text, usage
                except (RateLimitError, APIConnectionError, APIStatusError) as exc:
                    last_err = exc
                    if attempt == 0 and isinstance(exc, RateLimitError):
                        await asyncio.sleep(0.8)
                        continue
                    break
                except Exception as exc:
                    last_err = exc
                    break
        raise ProviderError(f"槽位 {slot} 全部服务商调用失败: {last_err}")

    async def stream(
        self,
        messages: list[dict[str, str]],
        *,
        slot: str = "chat",
        temperature: float = 0.2,
        max_tokens: int = 1200,
    ) -> AsyncIterator[str]:
        last_err: Exception | None = None
        for provider_id, model, timeout_s in self._slot_targets(slot):
            base_url, api_key = self._resolve_provider(provider_id)
            client = self._get_client(base_url, api_key)
            try:
                stream = await client.chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=True,
                    timeout=timeout_s,
                )
                yielded = False
                async for chunk in stream:
                    if not chunk.choices:
                        continue
                    delta = chunk.choices[0].delta.content or ""
                    if delta:
                        yielded = True
                        yield delta
                if yielded:
                    return
            except Exception as exc:
                last_err = exc
                continue
        raise ProviderError(f"槽位 {slot} 流式调用失败: {last_err}")

    async def probe(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        timeout_s: float = 15.0,
    ) -> tuple[bool, float, str | None]:
        """直接用传入参数（支持前端未保存的输入值）探测模型连通性与真实延迟。"""
        t0 = time.perf_counter()
        try:
            client = AsyncOpenAI(base_url=base_url.strip(), api_key=(api_key.strip() or "local"), max_retries=0)
            resp = await client.chat.completions.create(
                model=model.strip(),
                messages=[{"role": "user", "content": "回复OK"}],
                max_tokens=8,
                temperature=0.0,
                timeout=timeout_s,
            )
            ok = bool(resp.choices)
            return ok, round((time.perf_counter() - t0) * 1000, 1), None
        except Exception as exc:
            return False, round((time.perf_counter() - t0) * 1000, 1), str(exc)[:300]
