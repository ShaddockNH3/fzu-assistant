from __future__ import annotations

import json
from pathlib import Path

from app.domain.entities import now_iso


class LocalJsonlTracer:
    """本地 JSONL Trace 记录器（配置 Langfuse 密钥后可无感扩展远端上报）。"""

    def __init__(self, trace_path: Path) -> None:
        self.trace_path = trace_path
        self.trace_path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, payload: dict[str, object]) -> None:
        entry = {"ts": now_iso(), **payload}
        with self.trace_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def recent(self, limit: int = 30) -> list[dict[str, object]]:
        if not self.trace_path.exists():
            return []
        lines = self.trace_path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, object]] = []
        for line in reversed(lines[-limit:]):
            try:
                out.append(json.loads(line))
            except Exception:
                continue
        return out
