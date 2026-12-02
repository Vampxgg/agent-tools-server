"""Six independent read-only GET tools; no database or LLM dependency."""
from __future__ import annotations
from collections.abc import Awaitable, Callable
from typing import Annotated
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BeforeValidator
from app.agent_tools.knowledge.models import KnowledgeMeta, KnowledgeResponse
from app.agent_tools.knowledge.runtime import get_knowledge_service
from app.agent_tools.knowledge.service import KnowledgeService

class KnowledgeRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        original = super().get_route_handler()
        async def handler(request: Request) -> Response:
            try:
                return await original(request)
            except RequestValidationError:
                response = KnowledgeResponse(ok=False, tool=self.operation_id or "kb",
                    meta=KnowledgeMeta(found=False, error_code="INVALID_ARGUMENT"),
                    error="参数缺失或格式无效，请检查工具参数说明。")
                return JSONResponse(status_code=422, content=response.model_dump(mode="json"))
        return handler

router = APIRouter(prefix="/agent-tools/kb", tags=["knowledge-tools"], route_class=KnowledgeRoute)
Service = Annotated[KnowledgeService, Depends(get_knowledge_service)]
TopK = Annotated[int, Query(ge=1, le=10, description="证据条数，默认 5，范围 1～10"), BeforeValidator(lambda value: 5 if value == "" else value)]

@router.get("/list", operation_id="kb_list", response_model=KnowledgeResponse,
            summary="发现可访问知识库；空关键词遍历目录，按 next_cursor 续页")
async def kb_list(svc: Service, keyword: str = Query("", description="仅按知识库名称筛选；空串列出全部可见目录"),
                  cursor: str = Query("", description="上一页 meta.next_cursor；第一页留空", max_length=8192)) -> KnowledgeResponse:
    return await svc.execute("kb_list", keyword=keyword, cursor=cursor)

@router.get("/documents", operation_id="kb_documents", response_model=KnowledgeResponse,
            summary="在知识库内查找文档名称和元数据；不搜索正文")
async def kb_documents(svc: Service, dataset_id: str = Query(..., description="真实知识库 ID"),
                       keyword: str = Query("", description="文档名称关键词，保留重名和未就绪文档"),
                       cursor: str = Query("", description="上一页 meta.next_cursor", max_length=8192)) -> KnowledgeResponse:
    return await svc.execute("kb_documents", dataset_id=dataset_id, keyword=keyword, cursor=cursor)

@router.get("/search", operation_id="kb_search", response_model=KnowledgeResponse,
            summary="召回知识证据；指定 document_id 时严格限制在该文档内")
async def kb_search(svc: Service, dataset_id: str = Query(..., description="真实知识库 ID"),
                    query: str = Query(..., description="去除首尾空白后 1～250 字符，不静默截断"),
                    document_id: str = Query("", description="可选：严格限定文档 ID；使用文档 BM25 候选和服务端重排"),
                    resource_type: str = Query("any", description="可选：video 仅召回知识库视频，默认 any"),
                    top_k: TopK = 5) -> KnowledgeResponse:
    return await svc.execute("kb_search", dataset_id=dataset_id, document_id=document_id, query=query, top_k=top_k,
                             resource_type=resource_type)

@router.get("/read-document", operation_id="kb_read_document", response_model=KnowledgeResponse,
            summary="按顺序读取文档存储正文；按 next_cursor 连续阅读，检查覆盖状态")
async def kb_read_document(svc: Service, dataset_id: str = Query(..., description="真实知识库 ID"),
                           document_id: str = Query(..., description="真实文档 ID"),
                           cursor: str = Query("", description="精确续读游标；从头读留空", max_length=8192)) -> KnowledgeResponse:
    return await svc.execute("kb_read_document", dataset_id=dataset_id, document_id=document_id, cursor=cursor)

@router.get("/read-chunk", operation_id="kb_read_chunk", response_model=KnowledgeResponse,
            summary="核验一个真实切片的完整正文；截短时按 next_cursor 续读")
async def kb_read_chunk(svc: Service, dataset_id: str = Query(..., description="真实知识库 ID"),
                       document_id: str = Query(..., description="切片所属文档 ID"),
                       chunk_id: str = Query(..., description="搜索结果中的真实 chunk_id"),
                       cursor: str = Query("", description="该切片的精确续读游标", max_length=8192)) -> KnowledgeResponse:
    return await svc.execute("kb_read_chunk", dataset_id=dataset_id, document_id=document_id, chunk_id=chunk_id, cursor=cursor)

@router.get("/download-document", operation_id="kb_download_document", response_model=KnowledgeResponse,
            summary="获取原始上传文件的临时下载链接；返回链接不代表读取文件")
async def kb_download_document(svc: Service, dataset_id: str = Query(..., description="真实知识库 ID"),
                              document_id: str = Query(..., description="原始上传文件对应文档 ID")) -> KnowledgeResponse:
    return await svc.execute("kb_download_document", dataset_id=dataset_id, document_id=document_id)
