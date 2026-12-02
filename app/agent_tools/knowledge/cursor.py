"""Stateless authenticated cursors, separated by credentials and tool arguments."""
import base64
import hashlib
import hmac
import json
import re
import time
from pydantic import JsonValue, ValidationError
from .config import KnowledgeSettings
from .models import Cursor, KnowledgeError

def digest(value: JsonValue) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()

class CursorCodec:
    def __init__(self, config: KnowledgeSettings) -> None:
        key = config.dify_api_key.get_secret_value()
        self.scope = digest([config.dify_base_url.rstrip("/"), key])
        secret = config.cursor_secret.get_secret_value() or key
        self.key = hmac.digest(secret.encode(), b"data-server-kb-cursor-v1", "sha256")
        self.ttl = config.cursor_ttl_seconds

    def fresh(self, binding: str, version: str = "") -> Cursor:
        return Cursor(scope=self.scope, binding=binding, expires=int(time.time()) + self.ttl, version=version)

    def encode(self, cursor: Cursor) -> str:
        data = base64.urlsafe_b64encode(cursor.model_dump_json().encode()).rstrip(b"=")
        signature = hmac.new(self.key, data, "sha256").hexdigest()
        return data.decode() + "." + signature

    def decode(self, token: str, binding: str, version: str = "") -> Cursor:
        try:
            if len(token) > 8192 or not re.fullmatch(r"[A-Za-z0-9_-]+\.[0-9a-f]{64}", token):
                raise ValueError("length")
            data, signature = token.split(".")
            expected = hmac.new(self.key, data.encode(), "sha256").hexdigest()
            if not hmac.compare_digest(expected, signature):
                raise ValueError("signature")
            state = Cursor.model_validate_json(base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)))
            if state.scope != self.scope or state.binding != binding or state.expires < time.time():
                raise ValueError("scope or expiration")
        except (ValueError, ValidationError, UnicodeError) as exc:
            raise KnowledgeError("INVALID_CURSOR", "续读游标无效、过期或不属于本次调用；请从第一页重新读取。") from exc
        if state.version != version:
            raise KnowledgeError("DOCUMENT_CHANGED", "文档版本已变化，请清空游标重新读取。")
        return state

