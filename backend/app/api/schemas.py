from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ChatOptions(BaseModel):
    max_chars: int = Field(default=2000, ge=60, le=4000)
    include_links: bool = True
    include_citations: bool = False
    use_llm_guard: bool = True


class ChatRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    channel: Literal["web", "qqbot", "api"] = "web"
    session_id: str = Field(default="default", min_length=1, max_length=128)
    user_profile: dict[str, str] = Field(default_factory=dict)
    options: ChatOptions = Field(default_factory=ChatOptions)

    @field_validator("query")
    @classmethod
    def _reject_blank_query(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("query 不能为空白字符")
        return cleaned


class IngestRequest(BaseModel):
    sources: list[str] | None = None
    force_reindex: bool = False


class ReviewActionRequest(BaseModel):
    status: Literal["approved", "rejected", "needs_review"]


class ProviderTestRequest(BaseModel):
    base_url: str = Field(min_length=4, max_length=500)
    api_key: str = Field(default="", max_length=500)
    model: str = Field(min_length=1, max_length=200)
    timeout_s: float = Field(default=15.0, ge=2.0, le=60.0)


class SlotUpdateRequest(BaseModel):
    slot: str = Field(min_length=1, max_length=64)
    provider: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=200)
