"""Optional knowledge cache protocol. The standalone service runs without a cache."""
from __future__ import annotations
from typing import Protocol
from pydantic import JsonValue
from .client import CallBudget

class Cache(Protocol):
    async def get(self, key: str, budget: CallBudget) -> JsonValue: ...
    async def set(self, key: str, value: JsonValue, ttl: int, budget: CallBudget) -> None: ...
