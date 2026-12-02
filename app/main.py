from contextlib import asynccontextmanager
import hmac
import io
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
import zipfile

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import httpx

from .agent_tools.knowledge.runtime import close_knowledge_service
from .api import knowledge_tools, public_search
from .catalog import catalog, openapi_export, workflow_yaml
from .search.fetch import page_session
from .search.service import SearchService, web_result
from .search.video import envelope
from .settings import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient(timeout=15) as http, page_session() as pages:
        app.state.search = SearchService(settings(), http, pages)
        try:
            yield
        finally:
            await close_knowledge_service()


app = FastAPI(title="Agent 数据工具", version="1.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
bearer = HTTPBearer(auto_error=False, scheme_name="ServiceBearer")


def require_key(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> None:
    expected = settings().service_api_key.get_secret_value()
    if not expected:
        raise HTTPException(503, "请先配置 SERVICE_API_KEY。")
    if not credentials or not hmac.compare_digest(credentials.credentials.encode(), expected.encode()):
        raise HTTPException(401, "访问密钥无效。", headers={"WWW-Authenticate": "Bearer"})


for router in (knowledge_tools.router, public_search.router):
    app.include_router(router, prefix="/api", dependencies=[Depends(require_key)])


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    builder = envelope if request.url.path.endswith("/video/search") else web_result
    return JSONResponse(builder("INVALID_INPUT", "参数缺失或格式无效，请检查工具说明。"), status_code=422)


@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse("/agent-tools")


@app.get("/healthz", include_in_schema=False)
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/agent-tools", include_in_schema=False)
async def console() -> FileResponse:
    return FileResponse(Path(__file__).with_name("static") / "agent-tools.html")


def base_url(request: Request, backend_base_url: str = "") -> str:
    value = (backend_base_url or settings().public_base_url or str(request.base_url)).strip().rstrip("/")
    try:
        parts = urlsplit(value)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and parts.password is None and not parts.query and not parts.fragment
                and not any(c.isspace() or ord(c) < 32 or c in "\\{}" for c in value)):
            _ = parts.port
            return value
    except ValueError:
        pass
    raise HTTPException(422, "服务基地址应为完整的 HTTP(S) 地址。")


BaseUrl = Annotated[str, Depends(base_url)]
EXPORT = "/api/agent-tools/export"


@app.get(EXPORT + "/list", include_in_schema=False)
async def export_list(base: BaseUrl) -> dict:
    return {"tools": catalog(app.openapi()), "default_backend_base_url": base}


@app.get(EXPORT + "/openapi", include_in_schema=False)
async def export_schema(base: BaseUrl) -> dict:
    schema = app.openapi()
    return openapi_export(schema, base, catalog(schema))


@app.get(EXPORT + "/dify/{tool_name}", include_in_schema=False)
async def single_yaml(tool_name: str, base: BaseUrl) -> Response:
    for tool in catalog(app.openapi()):
        if tool["name"] == tool_name:
            return Response(workflow_yaml(tool, base), media_type="application/yaml",
                            headers={"Content-Disposition": f'attachment; filename="{tool_name}.yml"'})
    raise HTTPException(404, "工具不存在。")


@app.get(EXPORT + "/dify-all.zip", include_in_schema=False)
async def all_yaml(base: BaseUrl) -> Response:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for tool in catalog(app.openapi()):
            archive.writestr(tool["name"] + ".yml", workflow_yaml(tool, base))
    return Response(buffer.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="agent-tools.zip"'})

