import json
from pathlib import Path

from .export_workflow import build_workflow

DESCRIPTIONS = json.loads(Path(__file__).with_name("descriptions.json").read_text(encoding="utf-8"))
GROUPS = {"knowledge": ("kb_list", "kb_documents", "kb_search", "kb_read_document", "kb_read_chunk", "kb_download_document"),
          "web": ("web_search",), "video": ("video_search",)}


def catalog(schema: dict) -> list[dict]:
    operations = {op["operationId"]: (path, op) for path, methods in schema["paths"].items()
                  for op in [methods["get"]]}
    tools = []
    for category, names in GROUPS.items():
        for name in names:
            path, operation = operations[name]
            parameters = []
            for parameter in operation.get("parameters", []):
                shape = parameter["schema"]
                parameters.append({"name": parameter["name"], "in": parameter["in"], "required": parameter["required"],
                                   "type": shape["type"], "description": parameter.get("description", ""),
                                   "default": shape.get("default"), "max_length": shape.get("maxLength")})
            tools.append({"name": name, "category": category, "path": path, "method": "get",
                          "summary": operation["summary"], "description": DESCRIPTIONS[name], "parameters": parameters})
    return tools


def openapi_export(schema: dict, base: str, tools: list[dict]) -> dict:
    paths = {tool["path"]: {"get": {**schema["paths"][tool["path"]]["get"], "description": tool["description"]}}
             for tool in tools}
    return {**schema, "servers": [{"url": base}], "paths": paths}


def workflow_yaml(tool: dict, base: str) -> str:
    import yaml
    data = build_workflow(tool, backend_base_url=base)
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=110).replace(
        "\nversion: 0.6.0\n", '\nversion: "0.6.0"\n', 1)

