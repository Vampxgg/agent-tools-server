"""Knowledge tools contract tests using a mock Dify Service API."""
from __future__ import annotations
import json
import httpx
import pytest
from app.agent_tools.knowledge.client import DifyClient
from app.agent_tools.knowledge.config import KnowledgeSettings
from app.agent_tools.knowledge.service import KnowledgeService

def doc(**changes):
    return {"id": "doc", "name": "手册", "dataset_id": "kb", "updated_at": 1,
            "enabled": True, "archived": False, "indexing_status": "completed",
            "doc_form": "text_model", "data_source_type": "upload_file", **changes}

def chunk(i=1, text="电池 battery", **changes):
    return {"id": f"c{i}", "document_id": "doc", "position": i,
            "content": text, "status": "completed", "enabled": True, **changes}

def service(handler, **config):
    settings = KnowledgeSettings(_env_file=None, dify_base_url="https://dify.test/v1",
                                 dify_api_key="test-secret", retry_backoff_seconds=0, **config)
    return KnowledgeService(settings, client=DifyClient(settings, transport=httpx.MockTransport(handler)))

@pytest.mark.asyncio
async def test_catalog_pagination_encoding_and_scope():
    calls = []
    def api(req):
        calls.append(req)
        page = int(req.url.params["page"])
        return httpx.Response(200, json={"data": [{"id": str(page), "name": "A"}],
                                        "has_more": page == 1, "total": 2})
    svc = service(api)
    first = await svc.execute("kb_list", keyword="中 &+#\n?")
    assert first.ok and first.meta.has_more and not first.meta.complete
    assert calls[0].url.params["keyword"] == "中 &+#\n?"
    second = await svc.execute("kb_list", keyword="中 &+#\n?", cursor=first.meta.next_cursor)
    assert second.ok and second.meta.complete and second.data[0].id == "2"
    wrong = await svc.execute("kb_list", keyword="different", cursor=first.meta.next_cursor)
    assert wrong.meta.error_code == "INVALID_CURSOR"
    await svc.aclose()

@pytest.mark.asyncio
async def test_retrieval_preserves_dataset_configuration_and_has_no_fake_total():
    config = {"search_method": "hybrid_search", "reranking_enable": False,
              "score_threshold_enabled": True, "score_threshold": 0.2,
              "top_k": 7, "weights": {"weight_type": "customized", "keyword_setting": {"keyword_weight": 0.4}}}
    def api(req):
        if req.method == "GET":
            return httpx.Response(200, json={"id": "kb", "retrieval_model_dict": config})
        assert json.loads(req.content)["retrieval_model"] == {**config, "top_k": 3}
        return httpx.Response(200, json={"records": [{"segment": {**chunk(), "document": doc()}, "score": 0.8}]})
    svc = service(api)
    result = await svc.execute("kb_search", dataset_id="kb", query=" 电池 ", top_k=3)
    assert result.ok and result.meta.total is None
    assert result.data[0].document_id == "doc"
    assert result.meta.retrieval_method == "hybrid_search"
    invalid = await svc.execute("kb_search", dataset_id="kb", query="a" * 251)
    assert invalid.meta.error_code == "INVALID_ARGUMENT"
    await svc.aclose()

@pytest.mark.asyncio
async def test_read_exact_continuation_qa_and_exclusions():
    rows = [chunk(1, "问" * 13000, answer="答案" * 1000), chunk(2, "跳过", enabled=False), chunk(3, "末尾")]
    def api(req):
        if req.url.path.endswith("/segments"):
            return httpx.Response(200, json={"data": rows, "has_more": False, "total": len(rows)})
        return httpx.Response(200, json=doc(doc_form="qa_model"))
    svc = service(api)
    cursor, parts = "", []
    for _ in range(5):
        result = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc", cursor=cursor)
        assert result.ok
        assert sum(len(p.content) + len(p.answer or "") for p in result.data) <= 12000
        parts.extend(result.data)
        cursor = result.meta.next_cursor
        if not result.meta.has_more:
            break
    assert "".join(p.content for p in parts if p.chunk_id == "c1") == "问" * 13000
    assert "".join(p.answer or "" for p in parts if p.chunk_id == "c1") == "答案" * 1000
    assert result.meta.traversal_complete and not result.meta.content_complete
    assert result.meta.excluded_count == 1
    await svc.aclose()

@pytest.mark.asyncio
async def test_partial_failure_returns_safe_retry_cursor():
    fail = True
    def api(req):
        if req.url.path.endswith("/segments"):
            if req.url.params["page"] == "1":
                return httpx.Response(200, json={"data": [chunk()], "has_more": True, "total": 2})
            if fail:
                return httpx.Response(503)
            return httpx.Response(200, json={"data": [chunk(2, "第二页")], "has_more": False, "total": 2})
        return httpx.Response(200, json=doc())
    svc = service(api)
    result = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc")
    assert not result.ok and result.meta.partial and result.meta.has_more and len(result.data) == 1
    fail = False
    retry = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc", cursor=result.meta.next_cursor)
    assert retry.ok and [p.chunk_id for p in retry.data] == ["c2"] and retry.meta.content_complete
    await svc.aclose()

@pytest.mark.asyncio
async def test_document_change_and_cursor_tampering():
    version = 1
    def api(req):
        if req.url.path.endswith("/segments"):
            return httpx.Response(200, json={"data": [chunk(text="a" * 13000)], "has_more": False, "total": 1})
        return httpx.Response(200, json=doc(updated_at=version))
    svc = service(api)
    first = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc")
    broken = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc", cursor=first.meta.next_cursor + "x")
    assert broken.meta.error_code == "INVALID_CURSOR"
    version = 2
    changed = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc", cursor=first.meta.next_cursor)
    assert changed.meta.error_code == "DOCUMENT_CHANGED" and not changed.meta.complete
    await svc.aclose()

@pytest.mark.asyncio
async def test_document_search_scope_fallback_and_limit():
    rows = [chunk(), chunk(2, "nothing relevant")]
    def api(req):
        assert not req.url.path.endswith("/retrieve")
        if req.url.path.endswith("/segments"):
            return httpx.Response(200, json={"data": rows, "has_more": False, "total": len(rows)})
        return httpx.Response(200, json=doc())
    svc = service(api, scan_max_chunks=2)
    result = await svc.execute("kb_search", dataset_id="kb", document_id="doc", query="电池")
    assert result.ok and result.meta.scan_complete and result.meta.retrieval_method == "document_bm25"
    assert result.meta.degraded_reason == "RERANK_NOT_CONFIGURED"
    assert all(row.document_id == "doc" for row in result.data)
    rows.append(chunk(3))
    limited = await svc.execute("kb_search", dataset_id="kb", document_id="doc", query="电池")
    assert not limited.ok and limited.meta.error_code == "DOCUMENT_SEARCH_LIMIT"
    await svc.aclose()

@pytest.mark.asyncio
async def test_single_chunk_rejects_wrong_document_even_if_dify_returns_it():
    def api(req):
        if "/segments/" in req.url.path:
            return httpx.Response(200, json={"data": chunk(document_id="other")})
        return httpx.Response(200, json=doc())
    svc = service(api)
    result = await svc.execute("kb_read_chunk", dataset_id="kb", document_id="doc", chunk_id="c1")
    assert not result.ok and result.meta.error_code == "SCOPE_MISMATCH" and not result.data
    await svc.aclose()

@pytest.mark.asyncio
async def test_download_and_source_unavailable():
    source = "upload_file"
    def api(req):
        if req.url.path.endswith("/download"):
            return httpx.Response(200, json={"url": "https://files.test/original.pdf?signature=abc"})
        return httpx.Response(200, json=doc(data_source_type=source))
    svc = service(api)
    result = await svc.execute("kb_download_document", dataset_id="kb", document_id="doc")
    assert result.ok and "signature=abc" in result.data.url and result.data.file_read is False
    source = "website_crawl"
    result = await svc.execute("kb_download_document", dataset_id="kb", document_id="doc")
    assert result.meta.error_code == "DOWNLOAD_UNSUPPORTED"
    await svc.aclose()


@pytest.mark.asyncio
async def test_long_document_has_no_global_page_cap():
    def api(req):
        if req.url.path.endswith("/segments"):
            page = int(req.url.params["page"])
            return httpx.Response(200, json={"data": [chunk(page, f"page-{page}")], "has_more": page < 12, "total": 12})
        return httpx.Response(200, json=doc())
    svc = service(api)
    cursor, ids, calls = "", [], 0
    while True:
        result = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc", cursor=cursor)
        assert result.ok and result.meta.pages_fetched <= 5
        ids.extend(item.chunk_id for item in result.data)
        calls += 1
        if not result.meta.has_more:
            break
        cursor = result.meta.next_cursor
    assert ids == [f"c{i}" for i in range(1, 13)] and calls == 3
    assert result.meta.content_complete
    await svc.aclose()

@pytest.mark.asyncio
async def test_not_ready_document_and_parent_media():
    row = chunk(text="视频链接: https://video.test/a?sig=x&b=2;开始时间: 00:01;结束时间: 00:12;视频片段帧图片URL: https://img.test/f.jpg;视频片段描述: 电池",
                child_chunks=[{"id": "child", "segment_id": "c1", "content": "不应重复拼接的子片段", "position": 1}],
                attachments=[{"source_url": "https://img.test/raw?sig=keep"}])
    def api(req):
        if "/segments" in req.url.path:
            return httpx.Response(200, json={"data": [row], "total": 1, "has_more": False})
        return httpx.Response(200, json=doc(indexing_status="indexing", doc_form="hierarchical_model"))
    svc = service(api)
    result = await svc.execute("kb_read_document", dataset_id="kb", document_id="doc")
    assert result.meta.traversal_complete and not result.meta.content_complete
    assert result.data[0].child_chunks[0].id == "child"
    assert "子片段" not in result.data[0].content
    assert result.data[0].media["video_url"] == "https://video.test/a?sig=x&b=2"
    await svc.aclose()

@pytest.mark.asyncio
async def test_chunk_continuation_and_page_content_change():
    text = "a" * 25000
    def api(req):
        if "/segments/" in req.url.path:
            return httpx.Response(200, json={"data": chunk(text=text)})
        return httpx.Response(200, json=doc())
    svc = service(api)
    result = await svc.execute("kb_read_chunk", dataset_id="kb", document_id="doc", chunk_id="c1")
    assert result.meta.output_characters == 12000
    text = "b" * 25000
    changed = await svc.execute("kb_read_chunk", dataset_id="kb", document_id="doc", chunk_id="c1", cursor=result.meta.next_cursor)
    assert changed.meta.error_code == "DOCUMENT_CHANGED" and not changed.data
    await svc.aclose()

@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected_calls,code", [(401,1,"UPSTREAM_AUTH"), (403,1,"UPSTREAM_FORBIDDEN"),
                                                     (429,3,"UPSTREAM_RATE_LIMIT"),(503,3,"UPSTREAM_HTTP")])
async def test_retry_policy_and_errors_not_empty_success(status, expected_calls, code):
    calls = 0
    def api(req):
        nonlocal calls
        calls += 1
        return httpx.Response(status)
    svc = service(api)
    result = await svc.execute("kb_list")
    assert not result.ok and result.meta.error_code == code and calls == expected_calls
    await svc.aclose()

@pytest.mark.asyncio
async def test_rerank_failure_is_explicit_fallback():
    def api(req):
        if req.url.host == "rerank.test":
            return httpx.Response(502)
        if req.url.path.endswith("/segments"):
            return httpx.Response(200, json={"data": [chunk()], "has_more": False, "total": 1})
        return httpx.Response(200, json=doc())
    svc = service(api, rerank_url="https://rerank.test/v1/rerank", rerank_api_key="rerank-key")
    result = await svc.execute("kb_search", dataset_id="kb", document_id="doc", query="battery")
    assert result.ok and result.meta.degraded_reason == "UPSTREAM_HTTP"
    assert result.data[0].score_type == "bm25"
    await svc.aclose()

@pytest.mark.asyncio
async def test_rerank_success_and_output_budget():
    def api(req):
        if req.url.host == "rerank.test":
            return httpx.Response(200, json={"results": [{"index": i, "relevance_score": 1-i/10} for i in range(10)]})
        if req.url.path.endswith("/segments"):
            return httpx.Response(200, json={"data": [chunk(i, "电池"*2000) for i in range(1,11)], "has_more": False, "total": 10})
        return httpx.Response(200, json=doc())
    svc = service(api, rerank_url="https://rerank.test/v1/rerank", rerank_api_key="rerank-key")
    result = await svc.execute("kb_search", dataset_id="kb", document_id="doc", query="电池", top_k=10)
    assert result.ok and result.meta.retrieval_method == "document_bm25_rerank"
    assert sum(len(r.content) for r in result.data) == 18000
    assert all(r.truncated and len(r.content) == 3000 for r in result.data)
    await svc.aclose()

@pytest.mark.asyncio
async def test_documents_keep_duplicates_and_status():
    def api(req):
        return httpx.Response(200, json={"data":[doc(id="one"),doc(id="two",indexing_status="error")], "has_more":False,"total":2})
    svc = service(api)
    result = await svc.execute("kb_documents", dataset_id="kb")
    assert [d.id for d in result.data] == ["one","two"]
    assert result.data[1].indexing_status == "error"
    await svc.aclose()

@pytest.mark.asyncio
async def test_empty_success_and_malformed_response_are_distinct():
    payload = {"data": [], "has_more": False, "total": 0}
    def api(req):
        return httpx.Response(200, json=payload)
    svc = service(api)
    empty = await svc.execute("kb_list")
    assert empty.ok and not empty.meta.found and empty.data == []
    payload = {"message":"invalid"}
    invalid = await svc.execute("kb_list")
    assert not invalid.ok and invalid.meta.error_code == "UPSTREAM_PROTOCOL"
    await svc.aclose()

@pytest.mark.asyncio
async def test_cursor_credential_scope_and_expiry():
    import time
    from app.agent_tools.knowledge.cursor import digest
    svc = service(lambda r: httpx.Response(200, json={}))
    state = svc.cursors.fresh(digest(["kb_list", "", ""]))
    state.expires = int(time.time()) - 1
    expired = await svc.execute("kb_list", cursor=svc.cursors.encode(state))
    assert expired.meta.error_code == "INVALID_CURSOR"
    state.expires = int(time.time()) + 100
    state.scope = "another-credential"
    wrong = await svc.execute("kb_list", cursor=svc.cursors.encode(state))
    assert wrong.meta.error_code == "INVALID_CURSOR"
    await svc.aclose()

@pytest.mark.asyncio
async def test_client_network_timeout_and_scan_limit():
    import asyncio
    async def api(req):
        if req.url.path.endswith("/segments"):
            await asyncio.sleep(0.05)
            return httpx.Response(200, json={"data": [], "total":0,"has_more":False})
        return httpx.Response(200,json=doc())
    svc = service(api, scan_timeout_seconds=0.01)
    result = await svc.execute("kb_search", dataset_id="kb", document_id="doc", query="battery")
    assert not result.ok and result.meta.error_code == "DOCUMENT_SEARCH_LIMIT"
    await svc.aclose()

@pytest.mark.asyncio
async def test_candidate_cache_version_and_credentials():
    class MemoryCache:
        def __init__(self): self.values = {}
        async def get(self,key,budget): return self.values.get(key)
        async def set(self,key,value,ttl,budget): self.values[key] = value
    count, version = 0, 1
    def api(req):
        nonlocal count
        if req.url.path.endswith("/segments"):
            count += 1
            return httpx.Response(200,json={"data":[chunk()], "has_more":False,"total":1})
        return httpx.Response(200,json=doc(updated_at=version))
    svc = service(api)
    svc.cache = MemoryCache()
    for _ in range(2):
        result = await svc.execute("kb_search",dataset_id="kb",document_id="doc",query="电池")
        assert result.ok
    assert count == 1
    version = 2
    assert (await svc.execute("kb_search",dataset_id="kb",document_id="doc",query="电池")).ok
    assert count == 2
    svc.cursors.scope = "new-credential"
    assert (await svc.execute("kb_search",dataset_id="kb",document_id="doc",query="电池")).ok
    assert count == 3
    await svc.aclose()


@pytest.mark.asyncio
async def test_same_position_chunks_use_id_tiebreaker():
    rows = [chunk(1, "first", id="a"), chunk(1, "second", id="b")]
    def api(req):
        if "/segments" in req.url.path:
            return httpx.Response(200,json={"data":rows,"total":2,"has_more":False})
        return httpx.Response(200,json=doc())
    svc = service(api,read_char_budget=5)
    first = await svc.execute("kb_read_document",dataset_id="kb",document_id="doc")
    second = await svc.execute("kb_read_document",dataset_id="kb",document_id="doc",cursor=first.meta.next_cursor)
    assert first.ok and second.ok and second.data[0].chunk_id == "b"
    await svc.aclose()

@pytest.mark.asyncio
async def test_document_list_continues_across_pages():
    def api(req):
        page = int(req.url.params["page"])
        return httpx.Response(200,json={"data":[doc(id=str(page))],"has_more":page==1,"total":2})
    svc = service(api)
    first=await svc.execute("kb_documents",dataset_id="kb",keyword="same")
    second=await svc.execute("kb_documents",dataset_id="kb",keyword="same",cursor=first.meta.next_cursor)
    assert second.ok and second.meta.complete and second.data[0].id == "2"
    await svc.aclose()

@pytest.mark.asyncio
async def test_scan_character_limit_and_wrong_scope():
    rows=[chunk(text="电池"*20)]
    def api(req):
        if req.url.path.endswith("/segments"):
            return httpx.Response(200,json={"data":rows,"has_more":False,"total":1})
        return httpx.Response(200,json=doc())
    svc=service(api,scan_max_chars=20)
    limited=await svc.execute("kb_search",dataset_id="kb",document_id="doc",query="电池")
    assert limited.meta.error_code=="DOCUMENT_SEARCH_LIMIT" and limited.meta.scan_complete is False
    rows[0]=chunk(document_id="other")
    wrong=await svc.execute("kb_search",dataset_id="kb",document_id="doc",query="电池")
    assert wrong.meta.error_code=="SCOPE_MISMATCH"
    await svc.aclose()

@pytest.mark.asyncio
async def test_missing_configuration_only_fails_new_tool():
    from app.agent_tools.knowledge.models import KnowledgeResponse
    svc=KnowledgeService(KnowledgeSettings(_env_file=None))
    result=await svc.execute("kb_list")
    assert isinstance(result,KnowledgeResponse) and result.meta.error_code=="KB_NOT_CONFIGURED"
    await svc.aclose()

@pytest.mark.asyncio
async def test_original_download_missing_and_link_refresh():
    count=0
    missing=False
    def api(req):
        nonlocal count
        if req.url.path.endswith("/download"):
            if missing:
                return httpx.Response(404)
            count+=1
            return httpx.Response(200,json={"url":f"https://files.test/download?signature={count}"})
        return httpx.Response(200,json=doc())
    svc=service(api)
    first=await svc.execute("kb_download_document",dataset_id="kb",document_id="doc")
    # Caller reports an expired URL by calling the tool again; signed URLs are never cached.
    renewed=await svc.execute("kb_download_document",dataset_id="kb",document_id="doc")
    assert first.data.url != renewed.data.url
    missing=True
    result=await svc.execute("kb_download_document",dataset_id="kb",document_id="doc")
    assert result.meta.error_code=="DOWNLOAD_UNAVAILABLE"
    await svc.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", ["a.中文", "not-a-cursor", "a."+"0"*64])
async def test_malformed_cursor_is_always_invalid_cursor(cursor):
    svc=service(lambda req:httpx.Response(500))
    result=await svc.execute("kb_list",cursor=cursor)
    assert result.meta.error_code=="INVALID_CURSOR"
    await svc.aclose()


@pytest.mark.asyncio
async def test_retrieval_keeps_matched_child_references_and_parses_metadata():
    def api(req):
        if req.method=="GET":
            return httpx.Response(200,json={"id":"kb","retrieval_model_dict":{"search_method":"semantic_search","top_k":5}})
        return httpx.Response(200,json={"records":[{
            "segment":{**chunk(),"document":doc(doc_metadata=[{"name":"year","value":2026},{"name":"model","value":"A"}])},
            "child_chunks":[{"id":"child-1","position":1,"segment_id":"c1","content":"already in parent"}],
            "score":0.9}]})
    svc=service(api)
    result=await svc.execute("kb_search",dataset_id="kb",query="battery")
    assert result.ok and result.data[0].metadata["year"]==2026
    assert result.data[0].child_chunks[0].id=="child-1"
    await svc.aclose()


@pytest.mark.asyncio
async def test_video_results_keep_clip_boundaries_before_excerpt_truncation():
    a = '"序号":"1";"视频名称":"教程";"视频片段ID":"A";"视频片段描述":"' + "长" * 3300 + '";'
    a += '"视频字幕内容":"转向;请看\\"这里\\"";"开始时间":"0";"视频片段分段URL":"https://v.test/a?sig=x;y=z"'
    b = '"序号":"2";"视频片段ID":"B";"视频片段描述":"制动";"视频片段帧图片URL":"https://v.test/b.jpg"'
    def api(req):
        if req.method == "GET":
            return httpx.Response(200, json={"id": "kb", "retrieval_model_dict": {"search_method": "hybrid_search"}})
        model = json.loads(req.content)["retrieval_model"]
        rows = [chunk(1, "手册里提及视频"), chunk(2, a + "\n" + b)]
        return httpx.Response(200, json={"records": [
            {"segment": {**row, "document": doc()}, "score": 0.8} for row in rows[:model["top_k"]]
        ]})
    svc = service(api)
    result = await svc.execute("kb_search", dataset_id="kb", query="制动", top_k=1, resource_type="video")
    assert result.ok and len(result.data) == 1 and result.data[0].truncated
    first, second = result.data[0].video_clips
    assert first["clip_id"] == "A" and first["clip_url"] == "https://v.test/a?sig=x;y=z"
    assert first["start_time"] == "0" and first["screen_text"] == '转向;请看"这里"'
    assert second["clip_id"] == "B" and "clip_url" not in second
    assert result.data[0].media == {}
    await svc.aclose()

def test_playback_uses_time_range_for_expiring_tool_file_and_preserves_signature():
    from app.agent_tools.knowledge.content import playback
    url = "https://media.test/a.mp4?sig=a%2Fb+z"
    clip = {"clip_url": "https://dify.test/files/tools/asset.mp4?timestamp=1&sign=abc",
            "video_url": url, "start_time": "0", "end_time": "5.25"}
    assert playback(clip) == {"playback_url": url + "#t=0,5.25", "playback_kind": "original_interval"}
    assert playback({**clip, "clip_url": "", "end_time": "-1"})["playback_kind"] == "full_video"
    assert playback({"clip_url": "javascript:alert(1)", "frame_url": url}) == {}
    assert playback({"clip_url": clip["clip_url"]})["playback_kind"] == "temporary_clip"


@pytest.mark.asyncio
async def test_video_document_filter_and_legacy_dataset_settings():
    requests = []
    def api(req):
        if req.url.path.endswith("/segments"):
            return httpx.Response(200, json={"data": [chunk(text="电池手册")], "has_more": False, "total": 1})
        if req.url.path.endswith("/documents/doc"):
            return httpx.Response(200, json=doc())
        if req.method == "GET":
            return httpx.Response(200, json={"id": "kb", "retrieval_model_dict": {"search_method": "hybrid_search"}})
        model = json.loads(req.content)["retrieval_model"]
        requests.append(model)
        if "metadata_filtering_conditions" in model:
            return httpx.Response(400)
        return httpx.Response(200, json={"records": []})

    svc = service(api)
    scoped = await svc.execute("kb_search", dataset_id="kb", document_id="doc", query="电池", resource_type="video")
    assert scoped.ok and not scoped.meta.found and scoped.meta.scan_complete
    legacy = await svc.execute("kb_search", dataset_id="kb", query="电池", resource_type="video")
    assert legacy.ok and not legacy.meta.scan_complete and legacy.meta.warnings
    assert requests[1]["metadata_filtering_conditions"]["conditions"][0]["name"] == "source_type"
    invalid = await svc.execute("kb_search", dataset_id="kb", query="电池", resource_type="pdf")
    assert invalid.meta.error_code == "INVALID_ARGUMENT"
    await svc.aclose()
