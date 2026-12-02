import json
from urllib.parse import parse_qs, urlencode

import yaml

from app.catalog import catalog, workflow_yaml
from app.main import app


def test_every_export_has_valid_edges_credentials_and_object_result():
    for tool in catalog(app.openapi()):
        flow = yaml.safe_load(workflow_yaml(tool, "https://deploy.example"))
        graph = flow["workflow"]["graph"]
        nodes = {node["id"]: node["data"] for node in graph["nodes"]}
        for edge in graph["edges"]:
            assert edge["data"]["sourceType"] == nodes[edge["source"]]["type"]
            assert edge["data"]["targetType"] == nodes[edge["target"]]["type"]
        call = nodes["call_backend"]
        assert call["headers"] == "Authorization:Bearer {{#env.SERVICE_API_KEY#}}"
        assert call["url"] == "{{#env.BACKEND_BASE_URL#}}" + tool["path"]
        assert call["retry_config"]["retry_enabled"] is False
        pairs = []
        for line in call["params"].splitlines():
            key, expr = line.split(":", 1)
            assert expr == "{{#start_node." + key + "#}}"
            pairs.append((key, "中文 &+?#:=\n"))
        assert set(dict(pairs)) == {p["name"] for p in tool["parameters"]}
        assert all(v == ["中文 &+?#:=\n"] for v in parse_qs(urlencode(pairs)).values())
        kb = tool["category"] == "knowledge"
        response = ({"ok": True, "tool":tool["name"], "data":[], "meta":{"found":False}}
                    if kb else {"status":"success","data":{"results":[]},"error_code":"NO_RESULT","message":""})
        parse = {}
        exec(nodes["parse_response"]["code"], parse)
        assert parse["main"](json.dumps(response), 200) == {"result": response}
        invalid = parse["main"]("<html>", 502)["result"]
        assert (invalid["meta"] if kb else invalid)["error_code"] == "BACKEND_RESPONSE_INVALID"
        failure = {}
        exec(nodes["network_error"]["code"], failure)
        failed = failure["main"]("timeout")["result"]
        assert (failed["meta"] if kb else failed)["error_code"] == "BACKEND_NETWORK"

