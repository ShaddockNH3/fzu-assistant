from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent
CONFIG_DIR = BACKEND_DIR / "configs"
RUNTIME_DIR = PROJECT_ROOT / "runtime"

# 同步加载 .env 至进程环境变量，供 OpenAI 槽位解析器按变量名读取
load_dotenv(PROJECT_ROOT / ".env", override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "dev"
    app_host: str = "0.0.0.0"
    app_port: int = 8008
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    bot_api_key: str = ""
    admin_api_key: str = ""

    zhipu_api_key: str = ""
    zhipu_base_url: str = "https://open.bigmodel.cn/api/paas/v4"
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_api_key: str = "ollama"
    vllm_base_url: str = "http://localhost:8000/v1"
    vllm_api_key: str = "EMPTY"

    embedding_backend: str = "local"
    local_embedding_model: str = "BAAI/bge-small-zh-v1.5"
    qdrant_url: str = ""
    qdrant_api_key: str = ""

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    firefly_fzu_dir: str = ""
    fzu_wiki_dir: str = "./sources/fzu-wiki/content"
    fzu_run_cm_dir: str = "./sources/fzu-run/docs/change-major"
    legacy_guides_dir: str = "./data/seed"

    enable_scheduler: bool = False
    crawl_cron_hour: int = 2
    crawl_cron_minute: int = 0

    index_pack_url: str = ""
    index_pack_fallback_url: str = ""
    index_pack_path: str = ""
    index_pack_sha256: str = ""
    index_collection_name: str = "fzu_knowledge_v2"

    runtime_dir: Path = Field(default=RUNTIME_DIR)

    def resolve_path(self, raw: str) -> Path:
        p = Path(raw)
        return p if p.is_absolute() else (PROJECT_ROOT / p).resolve()

    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def sqlite_path(self) -> Path:
        return self.runtime_dir / "fzu_assistant.db"

    @property
    def qdrant_path(self) -> Path:
        return self.runtime_dir / "qdrant"

    @property
    def bm25_path(self) -> Path:
        return self.runtime_dir / "bm25_index.json"

    @property
    def trace_path(self) -> Path:
        return self.runtime_dir / "traces.jsonl"


def load_yaml(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def save_yaml(name: str, data: dict[str, Any]) -> None:
    path = CONFIG_DIR / name
    with path.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, allow_unicode=True, sort_keys=False)


def get_env_value(env_name: str, default: str = "") -> str:
    if not env_name:
        return default
    return os.getenv(env_name, default)


def init_empty_packages() -> None:
    for pkg in [
        "app",
        "app/domain",
        "app/application",
        "app/application/ports",
        "app/application/services",
        "app/infrastructure",
        "app/infrastructure/sources",
        "app/api",
        "app/core",
    ]:
        (BACKEND_DIR / pkg / "__init__.py").touch(exist_ok=True)
