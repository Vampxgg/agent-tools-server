"""Bounded shared async HTTP transport; retries never swallow upstream errors."""
from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass, field
from typing import cast
import httpx
from pydantic import JsonValue
from .config import KnowledgeSettings
from .models import KnowledgeError

@dataclass
class CallBudget:
    deadline: float
    calls: int = 0
    pages: int = 0
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def seconds(cls, seconds: float) -> CallBudget:
        return cls(time.monotonic() + seconds)

    def remaining(self) -> float:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise KnowledgeError("CALL_TIMEOUT", "调用时间预算已用尽，请使用返回的游标重试。", retryable=True)
        return remaining

class DifyClient:
    def __init__(self, config: KnowledgeSettings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.config = config
        self.http = httpx.AsyncClient(
            transport=transport, follow_redirects=False,
            timeout=httpx.Timeout(config.read_timeout_seconds, connect=config.connect_timeout_seconds),
            limits=httpx.Limits(max_connections=config.max_concurrency, max_keepalive_connections=config.max_concurrency),
        )
        self.gate = asyncio.Semaphore(config.max_concurrency)

    async def aclose(self) -> None:
        await self.http.aclose()

    async def request(
        self, method: str, path: str, budget: CallBudget, *,
        params: dict[str, str | int] | None = None,
        body: dict[str, JsonValue] | None = None,
        rerank: bool = False,
    ) -> dict[str, JsonValue]:
        config = self.config
        url = config.rerank_url if rerank else config.dify_base_url.rstrip("/") + path
        key = config.rerank_api_key if rerank else config.dify_api_key
        for attempt in range(config.max_retries + 1):
            try:
                async with asyncio.timeout(budget.remaining()):
                    async with self.gate:
                        budget.calls += 1
                        response = await self.http.request(
                            method, url, params=params, json=body,
                            headers={"Authorization": "Bearer " + key.get_secret_value(), "Accept": "application/json"},
                        )
                retryable = response.status_code == 429 or response.status_code in {500, 502, 503, 504}
                if response.is_success:
                    try:
                        payload = response.json()
                        if not isinstance(payload, dict):
                            raise ValueError("expected JSON object")
                        return cast(dict[str, JsonValue], payload)
                    except ValueError as exc:
                        raise KnowledgeError("UPSTREAM_PROTOCOL", "Dify 返回了无效的 JSON 对象。") from exc
                codes = {401: "UPSTREAM_AUTH", 403: "UPSTREAM_FORBIDDEN", 404: "NOT_FOUND", 429: "UPSTREAM_RATE_LIMIT"}
                failure = KnowledgeError(codes.get(response.status_code, "UPSTREAM_HTTP"),
                                         f"上游接口返回 HTTP {response.status_code}。", retryable=retryable)
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                failure = KnowledgeError("UPSTREAM_NETWORK", f"上游网络请求失败（{type(exc).__name__}）。", retryable=True)
            except TimeoutError as exc:
                raise KnowledgeError("CALL_TIMEOUT", "整体调用时间预算已用尽。", retryable=True) from exc
            if not failure.retryable or attempt == config.max_retries:
                raise failure
            delay = config.retry_backoff_seconds * (2 ** attempt)
            if delay >= budget.remaining():
                raise failure
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")

