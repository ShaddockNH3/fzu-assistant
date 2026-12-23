from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque

from app.domain.errors import RateLimitError

logger = logging.getLogger("fzu_assistant")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex[:16]}"


class SlidingWindowRateLimiter:
    """轻量内存滑动窗口限流器（适用于 QQBot 群聊防刷）。"""

    def __init__(self, max_requests: int = 12, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._hits[key]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= self.max_requests:
            raise RateLimitError(
                f"请求过于频繁，请 {self.window_seconds} 秒后再试（上限 {self.max_requests} 次）。"
            )
        bucket.append(now)
