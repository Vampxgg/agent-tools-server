"""Knowledge-only configuration; missing credentials never prevent app startup."""
from functools import lru_cache
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

class KnowledgeSettings(BaseSettings):
    dify_base_url: str = ""
    dify_api_key: SecretStr = SecretStr("")
    cursor_secret: SecretStr = SecretStr("")
    cursor_ttl_seconds: int = Field(86400, ge=60)
    rerank_url: str = ""
    rerank_api_key: SecretStr = SecretStr("")
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    connect_timeout_seconds: float = Field(5, gt=0)
    read_timeout_seconds: float = Field(20, gt=0)
    call_timeout_seconds: float = Field(55, gt=0)
    read_budget_seconds: float = Field(40, gt=0)
    scan_timeout_seconds: float = Field(45, gt=0)
    max_concurrency: int = Field(8, ge=1)
    retry_backoff_seconds: float = Field(0.5, ge=0)
    max_retries: int = Field(2, ge=0, le=2)
    read_char_budget: int = Field(12000, ge=1, le=12000)
    read_max_pages: int = Field(5, ge=1, le=5)
    scan_max_chunks: int = Field(2000, ge=1, le=2000)
    scan_max_chars: int = Field(2000000, ge=1, le=2000000)
    catalogue_ttl_seconds: int = Field(300, ge=1, le=300)
    retrieval_ttl_seconds: int = Field(60, ge=1, le=300)
    candidate_ttl_seconds: int = Field(600, ge=1, le=600)
    model_config = SettingsConfigDict(env_prefix="KB_", env_file=".env", env_file_encoding="utf-8", extra="ignore")

@lru_cache
def get_knowledge_settings() -> KnowledgeSettings:
    return KnowledgeSettings()

