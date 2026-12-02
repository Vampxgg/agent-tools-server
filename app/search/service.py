import asyncio
from datetime import datetime, timedelta, timezone
import json
import re
from typing import Literal

import aiohttp
import httpx
from pydantic import BaseModel, JsonValue

from app.settings import Settings
from . import video
from .fetch import article, public_url


class SearchResponse(BaseModel):
    status: Literal["success", "error"]
    error_code: str | None
    message: str
    data: dict[str, list[dict[str, JsonValue]]]
    meta: dict[str, JsonValue] | None = None


def web_result(code: str = "", message: str = "", results: list | None = None) -> dict:
    return {"status": "error" if code and code != "NO_RESULT" else "success",
            "error_code": code or None, "message": message, "data": {"results": results or []}}


def domain_list(value: str) -> list[str]:
    if value.strip().startswith("["):
        values = json.loads(value)
    else:
        values = re.split(r"[,，\s]+", value.strip())
    if not isinstance(values, list) or any(not isinstance(x, str) for x in values):
        raise ValueError("invalid domains")
    domains = [x.strip().encode("idna").decode().lower() for x in values if x.strip()]
    if len(domains) > 25 or any(not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}", d) for d in domains):
        raise ValueError("invalid domains")
    return list(dict.fromkeys(domains))


class SearchService:
    def __init__(self, config: Settings, http: httpx.AsyncClient, pages: aiohttp.ClientSession):
        self.config = config
        self.http = http
        self.pages = pages

    async def upstream(self, method: str, url: str, **options) -> tuple[int, dict]:
        try:
            async with asyncio.timeout(15):
                response = await self.http.request(method, url, **options)
            if response.status_code != 200:
                return response.status_code, {}
            payload = response.json()
            return 200, payload if isinstance(payload, dict) else {}
        except ValueError:
            return 200, {}
        except (httpx.RequestError, TimeoutError):
            return 0, {}

    async def google(self, engine: str, query: str, count: int) -> tuple[int, dict]:
        return await self.upstream("GET", "https://www.searchapi.io/api/v1/search",
            headers={"Authorization": "Bearer " + self.config.searchapi_io_api_key.get_secret_value()},
            params={"q": query, "engine": engine, "gl": "cn", "hl": "zh-cn", "num": count})

    async def videos(self, query: str, top_k: int, platform: str, enabled: int) -> dict:
        args = video.prepare(query, top_k, platform, enabled)
        if not args["valid"]:
            return args["error"]
        if not self.config.searchapi_io_api_key.get_secret_value():
            return video.envelope("SEARCH_NOT_CONFIGURED", "请配置 SEARCHAPI_IO_API_KEY。")
        previous = None
        for engine in ("google_videos", "google"):
            status, body = await self.google(engine, args["search_query"], args["top_k"])
            attempt = video.normalize(status, body, query, top_k, args["platform"], engine, previous)
            previous = attempt["result"]
            if not attempt["needs_fallback"]:
                break
        return previous

    async def websites(self, query: str, top_k: int, time_range: str, include_domains: str) -> dict:
        windows = {"any": 0, "day": 1, "week": 7, "month": 30, "year": 365}
        query = query.strip()
        if not query or time_range not in windows:
            return web_result("INVALID_INPUT", "请填写 query 并检查 time_range。")
        try:
            domains = domain_list(include_domains)
        except (ValueError, UnicodeError):
            return web_result("INVALID_INPUT", "请用域名填写 include_domains。")
        providers = ["tavily", "searchapi"]
        if self.config.default_provider != "tavily":
            providers.reverse()
        errors = []
        completed = False
        for provider in providers:
            if provider == "tavily":
                key = self.config.tavily_api_key.get_secret_value()
                if not key:
                    continue
                payload = {"query": query, "max_results": top_k, "search_depth": "basic"}
                if domains:
                    payload["include_domains"] = domains
                if windows[time_range]:
                    payload["days"] = windows[time_range]
                status, body = await self.upstream("POST", "https://api.tavily.com/search",
                    headers={"Authorization": "Bearer " + key}, json=payload)
                rows_key, url_key, snippet_key, date_key = "results", "url", "content", "published_date"
            else:
                if not self.config.searchapi_io_api_key.get_secret_value():
                    continue
                decorated = query
                if domains:
                    decorated += " (" + " OR ".join("site:" + d for d in domains) + ")"
                if windows[time_range]:
                    after = datetime.now(timezone.utc).date() - timedelta(days=windows[time_range])
                    decorated += " after:" + after.isoformat()
                status, body = await self.google("google", decorated, top_k)
                rows_key, url_key, snippet_key, date_key = "organic_results", "link", "snippet", "date"
            code, message = video.http_error(status, body)
            if code:
                errors.append((code, message))
                continue
            rows = body.get(rows_key)
            if rows is None and body.get("search_information"):
                rows = []
            if not isinstance(rows, list):
                errors.append(("INVALID_RESPONSE", "上游结果列表无效。"))
                continue
            completed = True
            hits = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                url = row.get(url_key)
                if not isinstance(url, str) or not public_url(url):
                    continue
                source_id = re.sub(r"[^a-zA-Z0-9]+", "-", re.sub(r"^https?://", "", url))
                hits.append({"source_id": ("web-" + source_id).strip("-")[:120], "url": url,
                             "title": row.get("title") or "", "snippet": row.get(snippet_key) or "",
                             "published_at": row.get(date_key) or "", "provider": provider})
                if len(hits) == top_k:
                    break
            if hits:
                contents = await asyncio.gather(*(article(self.pages, hit["url"]) for hit in hits))
                for hit, content in zip(hits, contents, strict=True):
                    hit.update(content=content or hit["snippet"], content_status="full_text" if content else "snippet_only")
                return web_result(results=hits)
        if completed:
            return web_result("NO_RESULT", "未命中搜索结果。")
        if errors:
            return web_result(*errors[0])
        return web_result("SEARCH_NOT_CONFIGURED", "请配置 SEARCHAPI_IO_API_KEY 或 TAVILY_API_KEY。")

