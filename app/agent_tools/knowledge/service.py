"""Knowledge facade: six flat operations with one response envelope."""
from __future__ import annotations
import logging
import re
import time
from typing import cast
from pydantic import JsonValue, ValidationError
from .cache import Cache
from .client import CallBudget, DifyClient
from .config import KnowledgeSettings
from .content import document_version
from .cursor import CursorCodec, digest
from .models import DatasetItem, DocumentItem, DownloadItem, KnowledgeError, KnowledgeMeta, KnowledgeResponse

logger = logging.getLogger(__name__)

def object_value(value: JsonValue, label: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise KnowledgeError("UPSTREAM_PROTOCOL", f"上游 {label} 不是对象。")
    return value

def rows_value(payload: dict[str, JsonValue], key: str = "data") -> list[dict[str, JsonValue]]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise KnowledgeError("UPSTREAM_PROTOCOL", f"上游缺少有效的 {key} 列表。")
    return [object_value(row, key) for row in value]

def pagination(payload: dict[str, JsonValue]) -> tuple[bool, int | None]:
    more = payload.get("has_more")
    total = payload.get("total")
    if not isinstance(more, bool) or (total is not None and (type(total) is not int or total < 0)):
        raise KnowledgeError("UPSTREAM_PROTOCOL", "上游分页信息无效，无法确认读取完成。")
    return more, cast(int | None, total)

class KnowledgeService:
    def __init__(self, config: KnowledgeSettings, *, client: DifyClient | None = None, cache: Cache | None = None) -> None:
        self.config = config
        self.client = client or DifyClient(config)
        self.cache = cache
        self.cursors = CursorCodec(config)

    async def aclose(self) -> None:
        await self.client.aclose()

    def cache_key(self, kind: str, values: list[JsonValue]) -> str:
        return "kb:v1:" + self.cursors.scope + ":" + kind + ":" + digest(values)

    async def get_json(
        self, path: str, budget: CallBudget, *,
        params: dict[str, str | int] | None = None, ttl: int = 0,
    ) -> dict[str, JsonValue]:
        key = self.cache_key("get", [path, cast(JsonValue, params)])
        if ttl and self.cache:
            cached = await self.cache.get(key, budget)
            if isinstance(cached, dict):
                return cached
        result = await self.client.request("GET", path, budget, params=params)
        if ttl and self.cache:
            await self.cache.set(key, result, ttl, budget)
        return result

    async def document(self, dataset_id: str, document_id: str, budget: CallBudget) -> DocumentItem:
        result = await self.get_json(f"/datasets/{dataset_id}/documents/{document_id}", budget)
        doc = DocumentItem.model_validate(result)
        if doc.id != document_id or (doc.dataset_id is not None and doc.dataset_id != dataset_id):
            raise KnowledgeError("SCOPE_MISMATCH", "文档不属于请求的知识库。")
        return doc

    async def verify_document(self, dataset_id: str, doc: DocumentItem, budget: CallBudget) -> None:
        current = await self.document(dataset_id, doc.id, budget)
        if document_version(current) != document_version(doc):
            raise KnowledgeError("DOCUMENT_CHANGED", "读取期间文档发生变化，请清空游标重新读取。")

    async def execute(
        self, tool: str, *, dataset_id: str = "", document_id: str = "", chunk_id: str = "",
        keyword: str = "", cursor: str = "", query: str = "", top_k: int = 5, resource_type: str = "any",
    ) -> KnowledgeResponse:
        start = time.monotonic()
        budget = CallBudget.seconds(self.config.call_timeout_seconds)
        result = KnowledgeResponse(tool=tool, meta=KnowledgeMeta(found=False))
        result.meta.scope = {k: v for k, v in {"dataset_id": dataset_id, "document_id": document_id, "chunk_id": chunk_id}.items() if v}
        try:
            if not self.config.dify_base_url or not self.config.dify_api_key.get_secret_value():
                raise KnowledgeError("KB_NOT_CONFIGURED", "服务端尚未配置 KB_DIFY_BASE_URL 和 KB_DIFY_API_KEY。")
            if not self.config.dify_base_url.startswith(("https://", "http://")):
                raise KnowledgeError("KB_NOT_CONFIGURED", "KB_DIFY_BASE_URL 必须是 HTTP(S) Service API 地址。")
            if tool != "kb_list":
                self.validate_id(dataset_id, "dataset_id")
            if tool in {"kb_documents", "kb_list"}:
                result = await self.catalogue(tool, dataset_id, keyword, cursor, budget)
            elif tool == "kb_search":
                if document_id:
                    self.validate_id(document_id, "document_id")
                query = query.strip()
                if not 1 <= len(query) <= 250 or type(top_k) is not int or not 1 <= top_k <= 10:
                    raise KnowledgeError("INVALID_ARGUMENT", "query 去除首尾空白后须为 1～250 字符，top_k 须为 1～10 的整数。")
                if resource_type not in ("", "any", "video"):
                    raise KnowledgeError("INVALID_ARGUMENT", "resource_type 仅支持 any 或 video。")
                from .search import search
                result = await search(self, dataset_id, document_id, query, top_k, budget, video_only=resource_type == "video")
            elif tool in {"kb_read_document", "kb_read_chunk"}:
                self.validate_id(document_id, "document_id")
                if tool == "kb_read_chunk":
                    self.validate_id(chunk_id, "chunk_id")
                from .reading import read
                result = await read(self, tool, dataset_id, document_id, chunk_id, cursor, budget)
            elif tool == "kb_download_document":
                self.validate_id(document_id, "document_id")
                result = await self.download(dataset_id, document_id, budget)
            else:
                raise KnowledgeError("INVALID_ARGUMENT", "未知知识库工具。")
        except KnowledgeError as exc:
            result.ok = False
            result.error = str(exc)
            result.meta.error_code = exc.code
            result.meta.retryable = exc.retryable
            if tool == "kb_search" and document_id:
                result.meta.scan_complete = False
                result.meta.retrieval_method = "document_bm25"
                result.meta.partial = exc.code == "DOCUMENT_SEARCH_LIMIT"
        except (ValidationError, TypeError, KeyError, ValueError) as exc:
            result.ok = False
            result.error = "上游响应字段与知识库接口约定不符。"
            result.meta.error_code = "UPSTREAM_PROTOCOL"
            logger.warning("kb invalid payload type=%s", type(exc).__name__)
        result.meta.elapsed_ms = round((time.monotonic() - start) * 1000)
        result.meta.pages_fetched = budget.pages
        result.meta.upstream_calls = budget.calls
        result.meta.warnings.extend(w for w in budget.warnings if w not in result.meta.warnings)
        logger.info("kb tool=%s ms=%s returned=%s pages=%s calls=%s code=%s",
                    tool, result.meta.elapsed_ms, result.meta.returned, budget.pages, budget.calls, result.meta.error_code)
        return result

    @staticmethod
    def validate_id(value: str, name: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise KnowledgeError("INVALID_ARGUMENT", f"{name} 必须是真实有效的 ID。")

    async def catalogue(self, tool: str, dataset_id: str, keyword: str, cursor: str, budget: CallBudget) -> KnowledgeResponse:
        binding = digest([tool, dataset_id, keyword])
        state = self.cursors.decode(cursor, binding) if cursor else self.cursors.fresh(binding)
        path = "/datasets" if tool == "kb_list" else f"/datasets/{dataset_id}/documents"
        payload = await self.get_json(path, budget, params={"page": state.page, "limit": 20, "keyword": keyword},
                                      ttl=self.config.catalogue_ttl_seconds if tool == "kb_list" else 0)
        budget.pages += 1
        rows = rows_value(payload)
        more, total = pagination(payload)
        if len(rows) > 20 or (not rows and more):
            raise KnowledgeError("UPSTREAM_PROTOCOL", "目录分页未前进。")
        state.traversed += len(rows)
        if not more and total is not None and state.traversed != total:
            raise KnowledgeError("UPSTREAM_PROTOCOL", "目录分页未前进。")
        result = KnowledgeResponse(tool=tool, meta=KnowledgeMeta(
            found=bool(rows), returned=len(rows), total=total, limit=20, offset=(state.page-1)*20,
            scope={"dataset_id": dataset_id} if dataset_id else {},
            has_more=more, complete=not more,
        ))
        if tool == "kb_list":
            result.data = [DatasetItem.model_validate(row) for row in rows]
            for item in result.data:
                if item.available_document_count is not None:
                    item.available = item.available_document_count > 0
        else:
            documents = [DocumentItem.model_validate(row) for row in rows]
            if any(d.dataset_id not in {None, dataset_id} for d in documents):
                raise KnowledgeError("SCOPE_MISMATCH", "目录包含其他知识库文档。")
            result.data = documents
        if more:
            state.page += 1
            result.meta.next_cursor = self.cursors.encode(state)
        return result

    async def download(self, dataset_id: str, document_id: str, budget: CallBudget) -> KnowledgeResponse:
        doc = await self.document(dataset_id, document_id, budget)
        if doc.data_source_type != "upload_file":
            raise KnowledgeError("DOWNLOAD_UNSUPPORTED", "该文档不是原始上传文件，无法提供原文件下载。")
        try:
            payload = await self.get_json(f"/datasets/{dataset_id}/documents/{document_id}/download", budget)
        except KnowledgeError as exc:
            if exc.code == "NOT_FOUND":
                raise KnowledgeError("DOWNLOAD_UNAVAILABLE", "原文件不存在，或当前 Dify 版本未提供下载接口。") from exc
            raise
        url = payload.get("url")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise KnowledgeError("DOWNLOAD_UNAVAILABLE", "上游未提供可用的原文件签名地址。")
        return KnowledgeResponse(tool="kb_download_document",
            data=DownloadItem(dataset_id=dataset_id, document_id=document_id, document_name=doc.name,
                              url=url, file_info=doc.data_source_info, expires_at=payload.get("expires_at")),
            meta=KnowledgeMeta(found=True, returned=1, scope={"dataset_id": dataset_id, "document_id": document_id},
                               warnings=["返回的是临时下载链接，尚未读取文件；链接失效时重新调用本工具。"]))

