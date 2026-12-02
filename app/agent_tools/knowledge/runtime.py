"""Lazy service lifetime; importing routes does not require KB configuration."""
from functools import lru_cache
from .config import get_knowledge_settings
from .service import KnowledgeService

@lru_cache
def get_knowledge_service() -> KnowledgeService:
    return KnowledgeService(get_knowledge_settings())

async def close_knowledge_service() -> None:
    if get_knowledge_service.cache_info().currsize:
        await get_knowledge_service().aclose()
        get_knowledge_service.cache_clear()

