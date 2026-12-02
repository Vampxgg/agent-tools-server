"""agent_tools 的统一响应契约与实体 item 强类型 schema。

设计约定：
- 字段一律 snake_case；时间统一为 ISO8601 字符串（date -> 'YYYY-MM-DD'，datetime -> 带时区/秒）。
- 所有工具都返回 ToolResponse[...]，带 meta（found/total/returned/limit/offset/hint），
  让 agent 能自检"有没有命中、要不要收窄查询、要不要翻页"。
"""

from __future__ import annotations

from typing import Generic, TypeVar

from pydantic import BaseModel, Field, JsonValue

T = TypeVar("T")


# ============================== 统一响应契约 ==============================


class ToolMeta(BaseModel):
    """工具调用的元信息；面向 agent 的自检与下一步引导。"""

    found: bool = Field(description="是否命中至少一条结果")
    total: int = Field(0, description="满足条件的总条数（未分页）")
    returned: int = Field(0, description="本次实际返回的条数")
    limit: int = Field(0, description="本次分页大小")
    offset: int = Field(0, description="本次分页偏移")
    query_echo: dict[str, JsonValue] = Field(default_factory=dict, description="回显解析后的实际过滤条件")
    elapsed_ms: int = Field(0, description="服务端处理耗时（毫秒）")
    hint: str | None = Field(None, description="给 agent 的下一步提示，如结果过多建议收窄过滤")


class ToolResponse(BaseModel, Generic[T]):
    """所有 agent 工具的统一返回包裹。

    - data 为列表（检索类）或单对象（详情/聚合类）或 None（无结果/降级）。
    - ok=false 时 error 给出可读原因；业务"查无结果"仍是 ok=true + meta.found=false。
    """

    ok: bool = True
    tool: str = Field(description="工具名")
    data: T | list[T] | None = None
    meta: ToolMeta
    error: str | None = None
