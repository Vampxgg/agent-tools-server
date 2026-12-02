"""Dataset retrieval and strictly isolated document retrieval are separate paths."""
from __future__ import annotations
import time
from typing import TYPE_CHECKING, cast
from pydantic import JsonValue, ValidationError
from .client import CallBudget
from .content import available, bm25, check_scope, document_ready, document_version, evidence, is_video, text_length
from .models import ChildReference, Chunk, DocumentItem, Evidence, KnowledgeError, KnowledgeMeta, KnowledgeResponse
from .service import object_value, pagination, rows_value
if TYPE_CHECKING:
    from .service import KnowledgeService

async def retrieve_candidates(svc: KnowledgeService, dataset_id: str, query: str,
                              config: dict[str, JsonValue], top_k: int, video_only: bool,
                              budget: CallBudget, meta: KnowledgeMeta) -> list[dict[str, JsonValue]]:
    async def retrieve(model: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
        payload = await svc.client.request("POST", f"/datasets/{dataset_id}/retrieve", budget,
                                           body={"query": query, "retrieval_model": model})
        return rows_value(payload, "records")

    if not video_only:
        return await retrieve({**config, "top_k": top_k})

    # Keep pre-existing dataset filters intact when widening the legacy candidate pool.
    mixed = await retrieve({**config, "top_k": min(10, top_k * 3)})
    tagged: list[dict[str, JsonValue]] = []
    if not config.get("metadata_filtering_conditions"):
        conditions = {"logical_operator": "and", "conditions": [
            {"name": "source_type", "comparison_operator": "is", "value": "video"}]}
        try:
            tagged = await retrieve({**config, "top_k": top_k, "metadata_filtering_conditions": conditions})
        except KnowledgeError as exc:
            if exc.code != "UPSTREAM_HTTP":
                raise
            meta.warnings.append("视频元数据筛选不可用，已在有限候选中识别视频。")
    meta.scan_complete = False
    meta.warnings.append("历史视频按有限候选识别；未命中不表示库中没有视频。")
    records: list[dict[str, JsonValue]] = []
    for index in range(max(len(mixed), len(tagged))):
        if index < len(tagged):
            records.append(tagged[index])
        if index < len(mixed):
            records.append(mixed[index])
    return records

async def search(svc: KnowledgeService, dataset_id: str, document_id: str, query: str,
                 top_k: int, budget: CallBudget, *, video_only: bool = False) -> KnowledgeResponse:
    meta = KnowledgeMeta(found=False, total=None, limit=top_k, scope={"dataset_id": dataset_id})
    if video_only:
        meta.scope["resource_type"] = "video"
    selected: list[tuple[DocumentItem, Chunk, float | None, str]] = []
    if not document_id:
        dataset = await svc.get_json(f"/datasets/{dataset_id}", budget, ttl=svc.config.retrieval_ttl_seconds)
        if dataset.get("id") != dataset_id:
            raise KnowledgeError("SCOPE_MISMATCH", "上游知识库 ID 不匹配。")
        config = object_value(dataset.get("retrieval_model_dict"), "retrieval_model_dict").copy()
        if not config.get("search_method"):
            raise KnowledgeError("RETRIEVAL_CONFIG_UNAVAILABLE", "知识库缺少检索配置，未擅自替换检索策略。")
        records = await retrieve_candidates(svc, dataset_id, query, config, top_k, video_only, budget, meta)
        meta.retrieval_method = str(config["search_method"])
        seen: set[tuple[str, str]] = set()
        for record in records:
            raw = object_value(record.get("segment"), "segment")
            row = Chunk.model_validate(raw)
            doc = DocumentItem.model_validate(raw.get("document"))
            check_scope(row, doc.id)
            if doc.dataset_id is not None and doc.dataset_id != dataset_id:
                raise KnowledgeError("SCOPE_MISMATCH", "召回返回其他知识库文档。")
            if video_only and not is_video(doc, row):
                continue
            identity = (row.document_id, row.id)
            if identity in seen:
                continue
            seen.add(identity)
            score = record.get("score")
            if score is not None and (type(score) not in {int, float}):
                raise KnowledgeError("UPSTREAM_PROTOCOL", "召回分数不是数值。")
            if isinstance(record.get("files"), list):
                row.attachments.extend(object_value(f, "files") for f in record["files"])
            if isinstance(record.get("child_chunks"), list):
                children = {child.id: child for child in row.child_chunks}
                for raw_child in record["child_chunks"]:
                    child = ChildReference.model_validate(raw_child)
                    if child.segment_id is not None and child.segment_id != row.id:
                        raise KnowledgeError("SCOPE_MISMATCH", "子切片不属于返回的父切片。")
                    children[child.id] = child
                row.child_chunks = list(children.values())
            selected.append((doc, row, cast(float | None, score), "dify_retrieval_score"))
        selected = selected[:top_k]
    else:
        meta.scope["document_id"] = document_id
        doc = await svc.document(dataset_id, document_id, budget)
        if not document_ready(doc):
            raise KnowledgeError("DOCUMENT_NOT_READY", "指定文档被禁用、归档或索引尚未完成；请先检查文档状态。")
        candidates, excluded = await document_candidates(svc, dataset_id, doc, budget)
        meta.document_version = document_version(doc)
        meta.scan_complete = True
        meta.excluded_count = excluded
        if excluded:
            meta.warnings.append("部分切片不可用，召回范围仅包含可用切片。")
        if video_only:
            candidates = [row for row in candidates if is_video(doc, row)]
        ranked = bm25(query, candidates)
        budget.remaining()
        meta.retrieval_method = "document_bm25"
        meta.degraded_reason = None if (svc.config.rerank_url and svc.config.rerank_api_key.get_secret_value()) else "RERANK_NOT_CONFIGURED"
        if not ranked:
            meta.warnings.append("NO_LEXICAL_CANDIDATES: 文档已扫描，BM25 未找到匹配词元。")
        scores: list[tuple[int, float, str]] = [(i, score, "bm25") for i, score in ranked[:top_k]]
        if ranked and svc.config.rerank_url and svc.config.rerank_api_key.get_secret_value():
            try:
                # Reserve time for the final scope/version check and response.
                rerank_budget = CallBudget(min(budget.deadline - 2, time.monotonic() + svc.config.read_timeout_seconds))
                try:
                    payload = await svc.client.request("POST", "", rerank_budget, rerank=True, body={
                        "model": svc.config.rerank_model, "query": query, "top_n": top_k,
                        "documents": [candidates[i].content + "\n" + (candidates[i].answer or "") for i, _ in ranked],
                        "return_documents": False,
                    })
                finally:
                    budget.calls += rerank_budget.calls
                scores = []
                used: set[int] = set()
                for item in rows_value(payload, "results"):
                    index, score = item.get("index"), item.get("relevance_score")
                    if type(index) is not int or not 0 <= index < len(ranked) or index in used or type(score) not in {int, float}:
                        raise KnowledgeError("RERANK_PROTOCOL", "重排结果索引或分数无效。")
                    used.add(index)
                    scores.append((ranked[index][0], float(score), "reranker_relevance"))
                if not scores:
                    raise KnowledgeError("RERANK_PROTOCOL", "重排返回了空候选列表。")
                scores = sorted(scores, key=lambda item: -item[1])[:top_k]
                meta.retrieval_method = "document_bm25_rerank"
                meta.degraded_reason = None
            except (KnowledgeError, ValidationError) as exc:
                meta.degraded_reason = exc.code if isinstance(exc, KnowledgeError) else "RERANK_PROTOCOL"
                scores = [(i, score, "bm25") for i, score in ranked[:top_k]]
        await svc.verify_document(dataset_id, doc, budget)
        selected = [(doc, candidates[i], score, kind) for i, score, kind in scores]
    output: list[Evidence] = []
    remaining = 18000
    for doc, row, score, score_type in selected:
        if remaining <= 0:
            break
        item = evidence(dataset_id, doc, row, budget=min(3000, remaining), score=score, score_type=score_type)
        remaining -= item.char_end
        output.append(item)
    meta.found = bool(output)
    meta.returned = len(output)
    meta.output_characters = 18000 - remaining
    if len(output) < len(selected):
        meta.warnings.append("SEARCH_OUTPUT_BUDGET: 受 18000 字符总预算限制，返回证据条数减少。")
    return KnowledgeResponse(tool="kb_search", data=output, meta=meta)

async def document_candidates(svc: KnowledgeService, dataset_id: str, doc: DocumentItem,
                              budget: CallBudget) -> tuple[list[Chunk], int]:
    version = document_version(doc)
    key = svc.cache_key("document-candidates", [dataset_id, doc.id, version])
    if svc.cache:
        cached = await svc.cache.get(key, budget)
        if isinstance(cached, dict):
            try:
                chunks = [Chunk.model_validate(c) for c in rows_value(cached)]
                excluded = cached.get("excluded", 0)
                if type(excluded) is not int:
                    raise ValueError("excluded")
                for row in chunks:
                    check_scope(row, doc.id)
                return chunks, excluded
            except (KnowledgeError, ValidationError, ValueError):
                budget.warnings.append("CANDIDATE_CACHE_INVALID")
    deadline = min(budget.deadline, time.monotonic() + svc.config.scan_timeout_seconds)
    scan = CallBudget(deadline, warnings=budget.warnings)
    chunks: list[Chunk] = []
    scanned = characters = excluded = page = 0
    last_position = (0, "")
    total_expected: int | None = None
    try:
        while True:
            page += 1
            payload = await svc.get_json(f"/datasets/{dataset_id}/documents/{doc.id}/segments", scan,
                                        params={"page": page, "limit": 100})
            budget.pages += 1
            rows = rows_value(payload)
            more, total = pagination(payload)
            if len(rows) > 100 or (not rows and more):
                raise KnowledgeError("UPSTREAM_PROTOCOL", "切片分页未前进。")
            if total_expected is not None and total is not None and total != total_expected:
                raise KnowledgeError("DOCUMENT_CHANGED", "扫描期间切片数量发生变化。")
            total_expected = total
            if total is not None and total > svc.config.scan_max_chunks:
                raise KnowledgeError("DOCUMENT_SEARCH_LIMIT", "文档超过切片扫描预算，请改用连续阅读。")
            for raw in rows:
                row = Chunk.model_validate(raw)
                check_scope(row, doc.id)
                scanned += 1
                characters += text_length(row)
                if (row.position, row.id) <= last_position:
                    raise KnowledgeError("UPSTREAM_PROTOCOL", "扫描出现重复或倒序切片。")
                last_position = (row.position, row.id)
                if scanned > svc.config.scan_max_chunks or characters > svc.config.scan_max_chars or time.monotonic() >= deadline:
                    raise KnowledgeError("DOCUMENT_SEARCH_LIMIT", "文档扫描超过切片、字符或时间预算，请改用连续阅读。")
                if available(row):
                    chunks.append(row)
                else:
                    excluded += 1
            if not more:
                if total is not None and scanned != total:
                    raise KnowledgeError("COVERAGE_GAP", "候选扫描数量与上游总量不符。")
                break
            if scanned >= svc.config.scan_max_chunks:
                # Dify uses len(page)==limit even on an exact last page.
                if total is not None and scanned == total:
                    break
                raise KnowledgeError("DOCUMENT_SEARCH_LIMIT", "文档扫描达到切片预算，尚未确认结束，请改用连续阅读。")
    except KnowledgeError as exc:
        if exc.code == "CALL_TIMEOUT":
            raise KnowledgeError("DOCUMENT_SEARCH_LIMIT", "文档扫描超时，未完成候选扫描，请改用连续阅读。") from exc
        raise
    finally:
        budget.calls += scan.calls
    await svc.verify_document(dataset_id, doc, budget)
    if svc.cache:
        await svc.cache.set(key, {"data": [c.model_dump(mode="json") for c in chunks], "excluded": excluded},
                            svc.config.candidate_ttl_seconds, budget)
    return chunks, excluded

