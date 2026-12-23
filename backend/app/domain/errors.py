from __future__ import annotations


class DomainError(Exception):
    """领域层异常基类，不携带 HTTP 状态码。"""


class ConfigError(DomainError):
    """配置缺失或非法。"""


class UnauthorizedError(DomainError):
    """接口鉴权失败。"""


class RateLimitError(DomainError):
    """请求超过限流阈值。"""


class NotFoundError(DomainError):
    """请求的资源不存在。"""


class ProviderError(DomainError):
    """模型或外部服务调用失败。"""


class IngestError(DomainError):
    """离线抓取或解析失败。"""
