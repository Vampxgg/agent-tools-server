from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BeforeValidator

from app.search.service import SearchResponse, SearchService


def search_service(request: Request) -> SearchService:
    return request.app.state.search


Service = Annotated[SearchService, Depends(search_service)]
Count = Annotated[int, Query(ge=1, le=10, description="结果条数，1 至 10"), BeforeValidator(lambda value: 3 if value == "" else value)]
Enabled = Annotated[int, Query(ge=0, le=1, description="本轮联网许可，0 关闭、1 允许"), BeforeValidator(lambda value: 1 if value == "" else value)]
router = APIRouter(prefix="/agent-tools")


@router.get("/web/search", operation_id="web_search", summary="联网检索并提取网页正文",
            response_model=SearchResponse, response_model_exclude_unset=True)
async def web_search(service: Service, query: str = Query(..., min_length=1, max_length=1000, description="检索问题"),
                     top_k: Count = 3,
                     time_range: str = Query("any", description="any / day / week / month / year"),
                     include_domains: str = Query("", max_length=2048, description="限定域名，可用逗号或空格分隔")) -> dict:
    return await service.websites(query, top_k, time_range or "any", include_domains)


@router.get("/video/search", operation_id="video_search", summary="检索公开视频详情页",
            response_model=SearchResponse, response_model_exclude_unset=True)
async def video_search(service: Service, query: str = Query(..., max_length=250, description="视频主题或演示动作"),
                       top_k: Count = 3,
                       platform: str = Query("all", description="all / bilibili / douyin / ixigua / youtube"),
                       enabled: Enabled = 1) -> dict:
    return await service.videos(query, top_k, platform or "all", enabled)

