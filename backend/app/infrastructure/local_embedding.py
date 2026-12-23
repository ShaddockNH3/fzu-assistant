from __future__ import annotations

import os
from pathlib import Path

from fastembed import TextEmbedding


class FastEmbedLocalProvider:
    """免 GPU、免 Key 的本地 ONNX 中文向量模型（默认 BAAI/bge-small-zh-v1.5，512 维）。"""

    def __init__(self, model_name: str = "BAAI/bge-small-zh-v1.5", cache_dir: Path | None = None) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        self._model: TextEmbedding | None = None
        self._dim = 512

    def _ensure_model(self) -> TextEmbedding:
        if self._model is None:
            # 优先设置国内 HF 镜像加速首次下载（如环境已指定则尊重环境）
            os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
            kwargs: dict[str, object] = {}
            if self.cache_dir is not None:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                kwargs["cache_dir"] = str(self.cache_dir)
            self._model = TextEmbedding(model_name=self.model_name, **kwargs)
            sample = list(self._model.embed(["维度探测"]))[0]
            self._dim = len(sample)
        return self._model

    @property
    def dimension(self) -> int:
        if self._model is None:
            self._ensure_model()
        return self._dim

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._ensure_model()
        return [vec.tolist() for vec in model.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        # BGE 中文检索标准 query 指令前缀，提升语义匹配精度
        prefix = "为这个句子生成表示以用于检索相关文章：" if "bge" in self.model_name.lower() else ""
        return self.embed_texts([f"{prefix}{text}"])[0]
