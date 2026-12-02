"""Typed public contracts and validated upstream objects."""
from __future__ import annotations
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, computed_field
from app.agent_tools.schemas import ToolMeta, ToolResponse

def normalize_metadata(value: JsonValue) -> dict[str, JsonValue]:
    if isinstance(value, str):
        try:
            value = TypeAdapter(JsonValue).validate_json(value)
        except ValueError:
            return {"raw": value}
    if isinstance(value, dict):
        return value
    result: dict[str, JsonValue] = {}
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                name = item["name"]
                field_value = item.get("value")
                if name in result:
                    previous = result[name]
                    result[name] = [previous, field_value]
                else:
                    result[name] = field_value
    return result

class KnowledgeError(Exception):
    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable

class DatasetItem(BaseModel):
    id: str
    name: str
    description: str | None = None
    document_count: int | None = None
    available_document_count: int | None = None
    provider: str | None = None
    permission: str | None = None
    available: bool | None = None

class DocumentItem(BaseModel):
    id: str
    name: str
    dataset_id: str | None = None
    indexing_status: str | None = None
    enabled: bool | None = None
    archived: bool | None = None
    doc_form: str | None = None
    doc_type: str | None = None
    doc_metadata: JsonValue = None
    data_source_type: str | None = None
    data_source_info: JsonValue = None
    updated_at: JsonValue = None
    created_at: JsonValue = None
    completed_at: JsonValue = None
    segment_count: int | None = None
    word_count: int | None = None
    tokens: int | None = None
    error: str | None = None

    @computed_field
    @property
    def metadata(self) -> dict[str, JsonValue]:
        return normalize_metadata(self.doc_metadata)

class ChildReference(BaseModel):
    id: str
    segment_id: str | None = None
    position: int | None = None
    type: str | None = None
    updated_at: JsonValue = None
    word_count: int | None = None

class Chunk(BaseModel):
    id: str
    document_id: str
    position: int
    content: str
    answer: str | None = None
    status: str | None = None
    enabled: bool | None = None
    updated_at: JsonValue = None
    index_node_hash: str | None = None
    child_chunks: list[ChildReference] = Field(default_factory=list)
    attachments: list[dict[str, JsonValue]] = Field(default_factory=list)
    summary: str | None = None

class Evidence(BaseModel):
    dataset_id: str
    document_id: str
    document_name: str
    chunk_id: str
    position: int
    content: str
    answer: str | None = None
    score: float | None = None
    score_type: str | None = None
    truncated: bool = False
    original_characters: int = 0
    char_start: int = 0
    char_end: int = 0
    doc_form: str | None = None
    metadata: JsonValue = None
    child_chunks: list[ChildReference] = Field(default_factory=list)
    attachments: list[dict[str, JsonValue]] = Field(default_factory=list)
    video_clips: list[dict[str, str]] = Field(default_factory=list)
    media: dict[str, JsonValue] = Field(default_factory=dict)

class DownloadItem(BaseModel):
    dataset_id: str
    document_id: str
    document_name: str
    url: str
    file_info: JsonValue = None
    expires_at: JsonValue = None
    file_read: bool = False

class KnowledgeMeta(ToolMeta):
    # Unknown search totals must not masquerade as an exact count.
    total: int | None = None
    query_echo: dict[str, JsonValue] = Field(default_factory=dict)
    error_code: str | None = None
    retryable: bool = False
    scope: dict[str, str] = Field(default_factory=dict)
    retrieval_method: str | None = None
    scan_complete: bool | None = None
    degraded_reason: str | None = None
    partial: bool = False
    has_more: bool = False
    next_cursor: str = ""
    complete: bool = False
    traversal_complete: bool = False
    content_complete: bool = False
    document_version: str | None = None
    version_check: str | None = None
    pages_fetched: int = 0
    upstream_calls: int = 0
    output_characters: int = 0
    traversed_count: int = 0
    excluded_count: int = 0
    exclusions: list[dict[str, JsonValue]] = Field(default_factory=list)
    coverage: list[dict[str, JsonValue]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

class KnowledgeResponse(ToolResponse[JsonValue]):
    data: list[DatasetItem] | list[DocumentItem] | list[Evidence] | DownloadItem | None = None
    meta: KnowledgeMeta

class Cursor(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str
    binding: str
    expires: int
    version: str = ""
    page: int = Field(1, ge=1)
    index: int = Field(0, ge=0)
    offset: int = Field(0, ge=0)
    page_hash: str = ""
    traversed: int = Field(0, ge=0)
    excluded: int = Field(0, ge=0)
    last_position: int = Field(0, ge=0)
    last_id: str = ""
    total: int | None = None

