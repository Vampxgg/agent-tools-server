"""Build a Dify workflow that calls a single local tool."""
from __future__ import annotations
from pydantic import BaseModel, Field, JsonValue
class Parameter(BaseModel):
    name: str
    required: bool = False
    type: str = "string"
    description: str = ""
    default: JsonValue = None
    max_length: int | None = None

class Tool(BaseModel):
    name: str
    path: str
    method: str
    summary: str
    description: str
    category: str
    parameters: list[Parameter] = Field(default_factory=list)

def node(node_id: str, kind: str, title: str, x: int, y: int, **fields: JsonValue) -> dict[str, JsonValue]:
    return {"id": node_id, "type": "custom", "data": {"type": kind, "title": title, "desc": "", **fields},
            "position": {"x": x, "y": y}, "positionAbsolute": {"x": x, "y": y},
            "sourcePosition": "right", "targetPosition": "left", "width": 242, "height": 120}

def edge(source: str, target: str, source_type: str, target_type: str, handle: str = "source") -> dict[str, JsonValue]:
    return {"id": source + "-" + target, "source": source, "target": target,
            "sourceHandle": handle, "targetHandle": "target", "type": "custom",
            "data": {"sourceType": source_type, "targetType": target_type, "isInLoop": False}}

def build_workflow(raw: dict[str, JsonValue], *, backend_base_url: str) -> dict[str, JsonValue]:
    tool = Tool.model_validate(raw)
    variables: list[JsonValue] = []
    for parameter in tool.parameters:
        variables.append({"variable": parameter.name, "label": parameter.name, "required": parameter.required,
                          "type": "number" if parameter.type in {"integer", "number"} else "text-input",
                          "max_length": parameter.max_length or 1000,
                          "default": parameter.default if parameter.default is not None else "",
                          "hint": parameter.description, "options": []})
    knowledge = tool.category == "knowledge"
    failure = ({"ok": False, "tool": tool.name, "data": None,
                "meta": {"found": False, "error_code": "BACKEND_NETWORK", "retryable": True, "has_more": False},
                "error": "无法连接工具服务，请检查地址和网络。"} if knowledge else
               {"status": "error", "error_code": "BACKEND_NETWORK", "message": "无法连接工具服务。",
                "data": {"results": []}})
    if tool.name == "video_search":
        failure["meta"] = {"found": False, "returned": 0, "warnings": []}
    fail_code = "def main(error_type: str) -> dict:\n    return {'result': " + repr(failure) + "}"
    invalid = dict(failure)
    if knowledge:
        invalid.update(error="工具响应无效，请检查服务地址及访问密钥。",
                       meta={"found": False, "error_code": "BACKEND_RESPONSE_INVALID", "has_more": False})
        check = "isinstance(result.get('ok'), bool) and isinstance(result.get('meta'), dict)"
    else:
        invalid.update(error_code="BACKEND_RESPONSE_INVALID", message="工具响应无效，请检查服务地址及访问密钥。")
        check = "result.get('status') in ('success', 'error') and isinstance(result.get('data'), dict)"
    parse_code = ("import json\ndef main(body: str, status_code: int) -> dict:\n"
                  "    try:\n        result = json.loads(body)\n"
                  "        if isinstance(result, dict) and (" + check + "):\n"
                  "            return {'result': result}\n    except (ValueError, TypeError):\n        pass\n"
                  "    return {'result': " + repr(invalid) + "}")
    nodes = [
        node("start_node", "start", "开始", 0, 200, variables=variables),
        node("call_backend", "http-request", "调用工具服务", 300, 200,
             method="get", url="{{#env.BACKEND_BASE_URL#}}" + tool.path,
             params="\n".join(p.name + ":{{#start_node." + p.name + "#}}" for p in tool.parameters),
             headers="Authorization:Bearer {{#env.SERVICE_API_KEY#}}", authorization={"type": "no-auth", "config": None},
             body={"type": "none", "data": []}, ssl_verify=True, variables=[],
             timeout={"connect": 10, "read": 65, "write": 10}, error_strategy="fail-branch",
             retry_config={"retry_enabled": False, "max_retries": 0, "retry_interval": 0}),
        node("parse_response", "code", "解析工具响应", 600, 100, code_language="python3", code=parse_code,
             variables=[{"variable": "body", "value_selector": ["call_backend", "body"]},
                        {"variable": "status_code", "value_selector": ["call_backend", "status_code"]}],
             outputs={"result": {"type": "object", "children": None}}),
        node("network_error", "code", "网络错误", 600, 400, code_language="python3", code=fail_code,
             variables=[{"variable": "error_type", "value_selector": ["call_backend", "error_type"]}],
             outputs={"result": {"type": "object", "children": None}}),
        node("end_node", "end", "结束", 900, 100,
             outputs=[{"variable": "result", "value_type": "object", "value_selector": ["parse_response", "result"]}]),
        node("error_end", "end", "错误出口", 900, 400,
             outputs=[{"variable": "result", "value_type": "object", "value_selector": ["network_error", "result"]}]),
    ]
    return {
        "kind": "app", "version": "0.6.0", "dependencies": [],
        "app": {"mode": "workflow", "name": tool.name, "description": tool.description,
                "icon": "📚", "icon_background": "#E0E7FF", "use_icon_as_answer_icon": False},
        "workflow": {
            "conversation_variables": [], "rag_pipeline_variables": [],
            "environment_variables": [{"id": "kb-backend-url", "name": "BACKEND_BASE_URL",
                "selector": ["env", "BACKEND_BASE_URL"], "value_type": "string",
                "value": backend_base_url.rstrip("/"), "description": "Dify 可达的独立工具服务地址"},
                {"id": "service-access-key", "name": "SERVICE_API_KEY", "selector": ["env", "SERVICE_API_KEY"],
                 "value_type": "secret", "value": "", "description": "导入后填写服务访问密钥"}],
            "features": {"file_upload": {"enabled": False}, "opening_statement": "",
                "retriever_resource": {"enabled": False}, "sensitive_word_avoidance": {"enabled": False},
                "speech_to_text": {"enabled": False}, "suggested_questions": [],
                "suggested_questions_after_answer": {"enabled": False}, "text_to_speech": {"enabled": False}},
            "graph": {"nodes": nodes, "edges": [
                edge("start_node", "call_backend", "start", "http-request"),
                edge("call_backend", "parse_response", "http-request", "code", "success-branch"),
                edge("call_backend", "network_error", "http-request", "code", "fail-branch"),
                edge("parse_response", "end_node", "code", "end"),
                edge("network_error", "error_end", "code", "end"),
            ], "viewport": {"x": 0, "y": 0, "zoom": 0.8}},
        },
    }

