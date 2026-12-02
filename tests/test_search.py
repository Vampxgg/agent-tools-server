from contextlib import asynccontextmanager
import socket
from unittest.mock import AsyncMock

import httpx
import pytest

from app.search.fetch import article, public_socket
from app.search.service import SearchService
from app.settings import Settings


@pytest.fixture
def search(monkeypatch):
    pages = object()
    config = Settings(_env_file=None, tavily_api_key="unit-tavily", searchapi_io_api_key="unit-google")
    extract = AsyncMock(return_value="正文")
    monkeypatch.setattr("app.search.service.article", extract)

    @asynccontextmanager
    async def make(handler):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            yield SearchService(config, http, pages), extract
    return make


async def test_web_fallback_params_and_content(search):
    seen = []
    def handler(req):
        seen.append(req.url.host)
        if req.url.host == "api.tavily.com":
            assert req.headers["authorization"] == "Bearer unit-tavily"
            return httpx.Response(503)
        assert "after:" in req.url.params["q"] and "site:example.org" in req.url.params["q"]
        assert "api_key" not in req.url.params
        return httpx.Response(200, json={"organic_results": [
            {"link": "https://example.org/doc", "title":"文章", "snippet":"摘要", "date":"today"}]})
    async with search(handler) as (svc, extract):
        for full_text in ("正文", ""):
            extract.return_value = full_text
            result = await svc.websites("  检索  ", 3, "week", '["example.org"]')
            row = result["data"]["results"][0]
            assert row["content"] == (full_text or "摘要")
            assert row["content_status"] == ("full_text" if full_text else "snippet_only")
            assert row["provider"] == "searchapi" and row["source_id"] == "web-example-org-doc"
    assert seen == ["api.tavily.com", "www.searchapi.io"] * 2


@pytest.mark.parametrize(("status","body","code"), [
    (200, {"results":[], "organic_results":[]}, "NO_RESULT"),
    (401, {}, "AUTH_ERROR"), (429, {}, "RATE_LIMITED"), (200, {"unknown": 1}, "INVALID_RESPONSE"),
    (200, {"error": "failed"}, "UPSTREAM_ERROR"), (0, {}, "UPSTREAM_UNAVAILABLE")])
async def test_web_errors(search, status, body, code):
    def handler(req):
        if not status:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(status, json=body)
    async with search(handler) as (svc, extract):
        result = await svc.websites("kw", 5, "any", "")
        assert result["error_code"] == code
        assert result["status"] == ("success" if code == "NO_RESULT" else "error")
        extract.assert_not_awaited()


async def test_video_fallback_metadata_and_disabled(search):
    engines = []
    def handler(req):
        engine = req.url.params["engine"]
        engines.append(engine)
        assert "site:youtube.com" in req.url.params["q"]
        if engine == "google_videos":
            return httpx.Response(200, json={"videos":[]})
        item = {"title":"演示", "link":"https://youtu.be/abcdefghijk", "thumbnail":"https://example.org/img"}
        return httpx.Response(200,json={"organic_results":[item, item,
            {"title":"频道", "link":"https://youtube.com/@channel"}]})
    async with search(handler) as (svc, extract):
        assert (await svc.videos("演示", 3, "all", 0))["error_code"] == "DISABLED"
        assert (await svc.videos("演示", 3, "unknown", 1))["error_code"] == "INVALID_INPUT"
        assert engines == []
        result = await svc.videos("演示", 3, "youtube", 1)
        assert engines == ["google_videos", "google"]
        assert result["meta"]["returned"] == 1
        row, = result["data"]["results"]
        assert row["url"] == "https://www.youtube.com/watch?v=abcdefghijk"
        assert not row["playback_verified"] and not result["meta"]["playback_checked"]
        extract.assert_not_awaited()


@pytest.mark.parametrize("status,code", [(403, "AUTH_ERROR"), (429, "RATE_LIMITED")])
async def test_video_no_retry_on_auth_or_quota(search, status, code):
    def handler(req):
        assert req.url.params["engine"] == "google_videos"
        return httpx.Response(status)
    async with search(handler) as (svc, _):
        assert (await svc.videos("演示", 3, "all", 1))["error_code"] == code


@pytest.mark.parametrize("ip", ["127.0.0.1","10.0.0.4","169.254.169.254","::1","::ffff:127.0.0.1","ff02::1"])
def test_fetch_checks_actual_socket_destination(ip):
    with pytest.raises(OSError):
        public_socket((socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 80)))


async def test_redirect_must_pass_url_checks():
    class Session:
        @asynccontextmanager
        async def get(self, url, *, allow_redirects):
            assert url == "https://example.org/x" and allow_redirects is False
            class Redirect:
                status = 302
                headers = {"Location":"file:///opaque"}
            yield Redirect()
    assert await article(Session(), "https://example.org/x") == ""

