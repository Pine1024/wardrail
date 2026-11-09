"""工具调用格式适配：OpenAI / Anthropic tool-call JSON ↔ ActionRequest。

只做**双向映射**，不引入任何 SDK、不做网络请求（ROADMAP 禁止事项与 0.3 筛子）。

- OpenAI（chat completions tool_calls）：`arguments` 是 JSON 字符串；
- Anthropic（tool_use 内容块）：`input` 是 JSON 对象。

两家样例都可无损转成 ActionRequest 并回写：`id` / `type` 等元数据存入
`request.context["toolcall"]`，回写时优先还原；没有元数据时回退到确定性
派生 ID（`call_`/`toolu_` + 动作指纹前缀），同一动作回写结果稳定。

畸形输入统一抛 `ToolCallFormatError`（带结构化 code / message / detail），
不泄漏其他异常栈。
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from .decide import ActionRequest, ContractError, canonical_json

META_KEY = "toolcall"


class ToolCallFormatError(ContractError):
    """畸形 tool-call 输入的结构化错误。

    code 取值（保证可断言）：
    - ``not_an_object``        输入不是 JSON 对象
    - ``missing_field``        必填字段缺失
    - ``bad_type``             字段类型不符
    - ``bad_json``             字符串字段不是合法 JSON / 不是对象
    """

    def __init__(self, code: str, message: str, *, detail: str = "") -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, str]:
        return {"error": "toolcall_format", "code": self.code, "message": self.message, "detail": self.detail}


def _require_object(payload: Any) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        raise ToolCallFormatError("not_an_object", "输入必须是 JSON 对象")
    return payload


def _require_str(obj: Mapping[str, Any], key: str) -> str:
    if key not in obj:
        raise ToolCallFormatError("missing_field", f"缺少必填字段: {key}")
    value = obj[key]
    if not isinstance(value, str) or not value.strip():
        raise ToolCallFormatError("bad_type", f"字段 {key} 必须是非空字符串")
    return value


def _meta(request: ActionRequest) -> dict[str, Any]:
    meta = request.context.get(META_KEY)
    return dict(meta) if isinstance(meta, Mapping) else {}


def _build_request(
    tool: str,
    args: Mapping[str, Any],
    call_id: str,
    provider: str,
    *,
    actor: str,
    task_id: str,
    step: int,
) -> ActionRequest:
    context = {META_KEY: {"provider": provider, "id": call_id}}
    return ActionRequest(
        tool=tool,
        args=dict(args),
        actor=actor,
        task_id=task_id,
        step=step,
        context=context,
    )


# ---------------------------------------------------------------- OpenAI ----


def from_openai(
    payload: Any,
    *,
    actor: str = "unknown",
    task_id: str = "",
    step: int = 0,
) -> ActionRequest:
    """OpenAI chat-completions tool_call → ActionRequest。

    样例形如::

        {"id": "call_abc", "type": "function",
         "function": {"name": "get_weather", "arguments": "{\\"location\\": \\"Tokyo\\", \\"unit\\": \\"celsius\\"}"}}
    """
    obj = _require_object(payload)
    function = obj.get("function")
    if not isinstance(function, Mapping):
        raise ToolCallFormatError("missing_field", "缺少 function 对象")
    call_type = obj.get("type", "function")
    if call_type != "function":
        raise ToolCallFormatError("bad_type", f"type 必须是 function，得到 {call_type!r}")
    name = _require_str(function, "name")
    if "arguments" not in function:
        raise ToolCallFormatError("missing_field", "function 缺少必填字段: arguments")
    raw_args = function["arguments"]
    if not isinstance(raw_args, str):
        raise ToolCallFormatError("bad_type", "function.arguments 必须是 JSON 字符串")
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except (json.JSONDecodeError, ValueError) as exc:
        raise ToolCallFormatError("bad_json", "function.arguments 不是合法 JSON", detail=str(exc)) from exc
    if not isinstance(args, dict):
        raise ToolCallFormatError("bad_json", "function.arguments 必须是 JSON 对象")
    call_id = obj.get("id", "")
    if not isinstance(call_id, str):
        raise ToolCallFormatError("bad_type", "id 必须是字符串")
    return _build_request(name, args, call_id, "openai", actor=actor, task_id=task_id, step=step)


def to_openai(request: ActionRequest, *, call_id: str = "") -> dict[str, Any]:
    """ActionRequest → OpenAI tool_call。

    ID 优先级：显式参数 > context 元数据 > `call_` + 指纹前缀（确定性）。
    """
    meta = _meta(request)
    resolved_id = call_id or str(meta.get("id", "")) or "call_" + request.fingerprint[:24]
    return {
        "id": resolved_id,
        "type": "function",
        "function": {
            "name": request.tool,
            "arguments": canonical_json(dict(request.args)),
        },
    }


# ------------------------------------------------------------- Anthropic ----


def from_anthropic(
    payload: Any,
    *,
    actor: str = "unknown",
    task_id: str = "",
    step: int = 0,
) -> ActionRequest:
    """Anthropic tool_use 内容块 → ActionRequest。

    样例形如::

        {"type": "tool_use", "id": "toolu_01A...",
         "name": "get_weather", "input": {"location": "Tokyo"}}
    """
    obj = _require_object(payload)
    call_type = obj.get("type", "tool_use")
    if call_type != "tool_use":
        raise ToolCallFormatError("bad_type", f"type 必须是 tool_use，得到 {call_type!r}")
    name = _require_str(obj, "name")
    block_id = _require_str(obj, "id")
    if "input" not in obj:
        raise ToolCallFormatError("missing_field", "缺少必填字段: input")
    args = obj["input"]
    if not isinstance(args, dict):
        raise ToolCallFormatError("bad_type", "input 必须是 JSON 对象")
    return _build_request(name, args, block_id, "anthropic", actor=actor, task_id=task_id, step=step)


def to_anthropic(request: ActionRequest, *, tool_use_id: str = "") -> dict[str, Any]:
    """ActionRequest → Anthropic tool_use 内容块。

    ID 优先级：显式参数 > context 元数据 > `toolu_` + 指纹前缀（确定性）。
    """
    meta = _meta(request)
    resolved_id = tool_use_id or str(meta.get("id", "")) or "toolu_" + request.fingerprint[:24]
    return {
        "type": "tool_use",
        "id": resolved_id,
        "name": request.tool,
        "input": dict(request.args),
    }


__all__ = ["ToolCallFormatError", "from_openai", "to_openai", "from_anthropic", "to_anthropic"]
