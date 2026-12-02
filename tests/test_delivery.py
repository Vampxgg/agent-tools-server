import io
import zipfile

import pytest
import yaml
from fastapi.testclient import TestClient


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SERVICE_API_KEY", "acceptance-only")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://tools.example.org")
    from app.main import app
    from app.settings import settings
    settings.cache_clear()
    with TestClient(app) as client:
        yield client
    settings.cache_clear()


def test_delivery_surface(client):
    prefix = "/api/agent-tools"
    catalog = client.get(prefix + "/export/list").json()
    tools = {tool["name"]: tool for tool in catalog["tools"]}
    assert len(tools) == 8
    assert catalog["default_backend_base_url"] == "https://tools.example.org"
    schema = client.get(prefix + "/export/openapi").json()
    assert {op["get"]["operationId"] for op in schema["paths"].values()} == set(tools)
    assert client.get("/control").status_code == 404
    assert client.get(prefix + "/positions").status_code == 404
    assert client.get(prefix + "/export/dify/positions").status_code == 404
    for tool in tools.values():
        assert client.get(tool["path"]).status_code == 401
    archive = client.get(prefix + "/export/dify-all.zip", params={"backend_base_url":"https://client.example.org"})
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        assert set(bundle.namelist()) == {name + ".yml" for name in tools}
        for name in tools:
            raw = bundle.read(name + ".yml")
            assert b"acceptance-only" not in raw
            flow = yaml.safe_load(raw)
            assert flow["version"] == "0.6.0" and flow["app"]["name"] == name
            env = {item["name"]:item["value"] for item in flow["workflow"]["environment_variables"]}
            assert env == {"BACKEND_BASE_URL":"https://client.example.org", "SERVICE_API_KEY":""}
            assert all(n["data"]["outputs"][0]["value_type"] == "object" for n in flow["workflow"]["graph"]["nodes"] if n["data"]["type"] == "end")


def test_isolated_missing_upstreams(client, monkeypatch):
    headers = {"Authorization":"Bearer acceptance-only"}
    assert client.get("/").url.path == "/agent-tools"
    result = client.get("/api/agent-tools/video/search", params={"query":"教学", "enabled":"0"},headers=headers).json()
    assert result["error_code"] == "DISABLED"
    result = client.get("/api/agent-tools/kb/list",headers=headers).json()
    assert result["meta"]["error_code"] == "KB_NOT_CONFIGURED"
    result = client.get("/api/agent-tools/web/search",params={"query":"课例","top_k":""},headers=headers).json()
    assert result["error_code"] == "SEARCH_NOT_CONFIGURED"

