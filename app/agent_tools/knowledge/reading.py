"""Ordered, bounded reading with exact intra-chunk continuation."""
from __future__ import annotations
import time
from typing import TYPE_CHECKING
from pydantic import ValidationError
from .client import CallBudget
from .content import available, check_scope, document_ready, document_version, evidence
from .cursor import digest
from .models import Chunk, Evidence, KnowledgeError, KnowledgeMeta, KnowledgeResponse
from .service import object_value, pagination, rows_value
if TYPE_CHECKING:
    from .service import KnowledgeService

async def read(
    svc: KnowledgeService, tool: str, dataset_id: str, document_id: str, chunk_id: str,
    cursor: str, budget: CallBudget,
) -> KnowledgeResponse:
    doc = await svc.document(dataset_id, document_id, budget)
    version = document_version(doc)
    binding = digest([tool, dataset_id, document_id, chunk_id])
    state = svc.cursors.decode(cursor, binding, version) if cursor else svc.cursors.fresh(binding, version)
    meta = KnowledgeMeta(found=False, scope={"dataset_id": dataset_id, "document_id": document_id},
                         document_version=version, version_check="document_metadata_and_active_page_hash",
                         excluded_count=state.excluded, traversed_count=state.traversed)
    if not document_ready(doc):
        meta.warnings.append("DOCUMENT_NOT_READY: 文档禁用、归档或索引尚未完成，不能声明内容完整。")
    if doc.updated_at is None:
        meta.warnings.append("VERSION_TIMESTAMP_UNAVAILABLE: 上游未提供更新时间。")
    parts: list[Evidence] = []
    result = KnowledgeResponse(tool=tool, data=parts, meta=meta)
    read_deadline = min(budget.deadline, time.monotonic() + svc.config.read_budget_seconds)
    remaining = svc.config.read_char_budget
    done = False
    prefix = f"/datasets/{dataset_id}/documents/{document_id}/segments"
    try:
        for _ in range(svc.config.read_max_pages):
            if time.monotonic() >= read_deadline or remaining <= 0:
                break
            page_budget = CallBudget(min(budget.deadline, read_deadline), warnings=budget.warnings)
            try:
                if chunk_id:
                    payload = await svc.get_json(prefix + "/" + chunk_id, page_budget)
                    rows = [object_value(payload.get("data"), "chunk")]
                    more, total = False, 1
                else:
                    payload = await svc.get_json(prefix, page_budget, params={"page": state.page, "limit": 100})
                    rows = rows_value(payload)
                    more, total = pagination(payload)
            finally:
                budget.calls += page_budget.calls
            budget.pages += 1
            chunks = [Chunk.model_validate(row) for row in rows]
            if len(chunks) > 100 or (not chunks and more):
                raise KnowledgeError("UPSTREAM_PROTOCOL", "切片分页未前进。")
            for row in chunks:
                check_scope(row, document_id)
            if chunk_id and chunks[0].id != chunk_id:
                raise KnowledgeError("SCOPE_MISMATCH", "上游返回了不同的切片 ID。")
            page_hash = digest([c.model_dump(mode="json", exclude={"attachments"}) for c in chunks])
            if state.page_hash and state.page_hash != page_hash:
                raise KnowledgeError("DOCUMENT_CHANGED", "当前续读页内容变化，请从头重新读取。")
            if state.total is not None and total is not None and state.total != total:
                raise KnowledgeError("DOCUMENT_CHANGED", "文档切片数量发生变化，请从头重新读取。")
            state.total = total
            state.page_hash = page_hash
            if state.index > len(chunks):
                raise KnowledgeError("DOCUMENT_CHANGED", "续读位置不再存在。")
            while state.index < len(chunks):
                row = chunks[state.index]
                if state.offset == 0 and (row.position, row.id) <= (state.last_position, state.last_id):
                    raise KnowledgeError("UPSTREAM_PROTOCOL", "切片顺序重复或倒退，无法保证无遗漏续读。")
                if not available(row):
                    state.excluded += 1
                    meta.exclusions.append({"chunk_id": row.id, "position": row.position,
                                            "enabled": row.enabled, "status": row.status})
                else:
                    item = evidence(dataset_id, doc, row, start=state.offset, budget=remaining)
                    parts.append(item)
                    used = item.char_end - item.char_start
                    remaining -= used
                    meta.output_characters += used
                    meta.coverage.append({"chunk_id": row.id, "position": row.position,
                                          "char_start": item.char_start, "char_end": item.char_end,
                                          "total_characters": item.original_characters})
                    state.offset = item.char_end
                    if item.char_end < item.original_characters:
                        break
                state.index += 1
                state.offset = 0
                state.last_position = row.position
                state.last_id = row.id
                state.traversed += 1
                if remaining <= 0:
                    break
            if state.index == len(chunks):
                if not more:
                    done = True
                    if total is not None and state.traversed != total:
                        raise KnowledgeError("COVERAGE_GAP", "遍历数量与上游总量不一致，无法声明完整。")
                    break
                state.page += 1
                state.index = 0
                state.page_hash = ""
            if remaining <= 0:
                break
        await svc.verify_document(dataset_id, doc, budget)
    except (KnowledgeError, ValidationError) as exc:
        if isinstance(exc, ValidationError):
            exc = KnowledgeError("UPSTREAM_PROTOCOL", "上游切片结构无效，无法确认完整性。")
        result.ok = False
        result.error = str(exc)
        meta.error_code = exc.code
        meta.retryable = exc.retryable
        meta.partial = bool(parts)
        done = False
        if exc.code in {"DOCUMENT_CHANGED", "SCOPE_MISMATCH"}:
            # Data from a potentially changed version must not be used as fresh evidence.
            result.data = []
            meta.output_characters = 0
            meta.coverage = []
            meta.has_more = False
            meta.next_cursor = ""
            return result
    result.data = parts
    meta.found = bool(parts)
    meta.returned = len(parts)
    meta.traversed_count = state.traversed
    meta.excluded_count = state.excluded
    meta.total = state.total
    meta.traversal_complete = done
    meta.content_complete = done and state.excluded == 0 and document_ready(doc)
    meta.complete = meta.content_complete
    meta.has_more = not done
    meta.partial = meta.partial or not done or state.excluded > 0 or not document_ready(doc)
    if not done:
        meta.next_cursor = svc.cursors.encode(state)
    return result


