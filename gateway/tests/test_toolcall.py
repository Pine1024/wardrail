"""M6 工具调用格式适配：OpenAI / Anthropic tool-call ↔ ActionRequest。

测试断言语义：无损往返、畸形输入给结构化错误（不是任意异常栈）。
样例取自两家官方文档的 tool_call / tool_use 结构。
"""

from __future__ import annotations

import json

import pytest

from gateway.decide import ActionRequest
from gateway.toolcall import (
    ToolCallFormatError,
    from_anthropic,
    from_openai,
    to_anthropic,
    to_openai,
)

# 两家官方文档样例（字段结构一致，值为代表性示例）
OPENAI_SAMPLE = {
    "id": "call_abc123",
    "type": "function",
    "function": {
        "name": "get_current_weather",
        "arguments": '{"location": "Tokyo", "unit": "celsius"}',
    },
}

ANTHROPIC_SAMPLE = {
    "type": "tool_use",
    "id": "toolu_01A09q90qw90lq917835lq9",
    "name": "get_weather",
    "input": {"location": "San Francisco, CA", "unit": "celsius"},
}


# ------------------------------------------------------------- OpenAI 输入 --


def test_openai_sample_parses_all_fields():
    req = from_openai(OPENAI_SAMPLE, actor="agent-7", task_id="t1", step=3)
    assert req.tool == "get_current_weather"
    assert req.args == {"location": "Tokyo", "unit": "celsius"}
    assert req.actor == "agent-7"
    assert req.task_id == "t1"
    assert req.step == 3
    # 元数据进 context，供回写还原
    assert req.context["toolcall"] == {"provider": "openai", "id": "call_abc123"}


def test_openai_arguments_json_string_becomes_object():
    req = from_openai(OPENAI_SAMPLE)
    assert isinstance(req.args, dict)


def test_openai_round_trip_is_lossless():
    req = from_openai(OPENAI_SAMPLE)
    rebuilt = to_openai(req)
    # 数据级无损：回写再解析，得到同样的请求
    again = from_openai(rebuilt)
    assert again.tool == req.tool
    assert again.args == req.args
    assert again.context["toolcall"] == req.context["toolcall"]


def test_openai_missing_optional_id_still_parses():
    payload = {"type": "function", "function": {"name": "fs.read", "arguments": "{}"}}
    req = from_openai(payload)
    assert req.tool == "fs.read"
    assert req.args == {}


def test_openai_write_back_without_meta_uses_deterministic_id():
    req = ActionRequest(tool="fs.read", args={"path": "a.txt"})
    out = to_openai(req)
    out2 = to_openai(req)
    assert out["id"] == out2["id"] and out["id"].startswith("call_")
    assert json.loads(out["function"]["arguments"]) == {"path": "a.txt"}
    assert out["function"]["name"] == "fs.read"


# ------------------------------------------------------------ OpenAI 畸形 --


@pytest.mark.parametrize(
    "payload",
    [
        "not a dict",
        42,
        None,
        {"type": "function"},  # 缺 function
        {"type": "function", "function": "oops"},  # function 不是对象
        {"type": "web_search", "function": {"name": "x", "arguments": "{}"}},  # type 不符
        {"type": "function", "function": {"arguments": "{}"}},  # 缺 name
        {"type": "function", "function": {"name": "", "arguments": "{}"}},  # 空 name
        {"type": "function", "function": {"name": "x"}},  # 缺 arguments
        {"type": "function", "function": {"name": "x", "arguments": 123}},  # arguments 非字符串
        {"type": "function", "function": {"name": "x", "arguments": "{bad json"}},  # 非法 JSON
        {"type": "function", "function": {"name": "x", "arguments": "[1,2]"}},  # JSON 但非对象
    ],
)
def test_openai_malformed_inputs_return_structured_error(payload):
    with pytest.raises(ToolCallFormatError) as exc_info:
        from_openai(payload)
    err = exc_info.value
    assert err.code in {"not_an_object", "missing_field", "bad_type", "bad_json"}
    d = err.to_dict()
    assert d["error"] == "toolcall_format"
    assert d["code"] == err.code
    assert d["message"]


def test_openai_toolcall_error_is_value_error_subclass():
    # 调用方可以按 ValueError 统一捕获
    with pytest.raises(ValueError):
        from_openai(42)


# --------------------------------------------------------- Anthropic 输入 --


def test_anthropic_sample_parses_all_fields():
    req = from_anthropic(ANTHROPIC_SAMPLE, actor="agent-7", task_id="t1", step=1)
    assert req.tool == "get_weather"
    assert req.args == {"location": "San Francisco, CA", "unit": "celsius"}
    assert req.actor == "agent-7"
    assert req.context["toolcall"] == {
        "provider": "anthropic",
        "id": "toolu_01A09q90qw90lq917835lq9",
    }


def test_anthropic_round_trip_is_lossless():
    req = from_anthropic(ANTHROPIC_SAMPLE)
    rebuilt = to_anthropic(req)
    again = from_anthropic(rebuilt)
    assert again.tool == req.tool
    assert again.args == req.args
    assert again.context["toolcall"] == req.context["toolcall"]


def test_anthropic_empty_input_object_is_allowed():
    payload = {"type": "tool_use", "id": "toolu_x", "name": "ping", "input": {}}
    req = from_anthropic(payload)
    assert req.args == {}


def test_anthropic_write_back_without_meta_uses_deterministic_id():
    req = ActionRequest(tool="fs.write", args={"path": "b.txt"})
    out = to_anthropic(req)
    out2 = to_anthropic(req)
    assert out["id"] == out2["id"] and out["id"].startswith("toolu_")
    assert out == {
        "type": "tool_use",
        "id": out["id"],
        "name": "fs.write",
        "input": {"path": "b.txt"},
    }


# -------------------------------------------------------- Anthropic 畸形 --


@pytest.mark.parametrize(
    "payload",
    [
        [1, 2, 3],
        {"type": "tool_result", "id": "t", "name": "x", "input": {}},  # type 不符
        {"type": "tool_use", "id": "t", "input": {}},  # 缺 name
        {"type": "tool_use", "name": "x", "input": {}},  # 缺 id
        {"type": "tool_use", "id": "", "name": "x", "input": {}},  # 空 id
        {"type": "tool_use", "id": "t", "name": "x"},  # 缺 input
        {"type": "tool_use", "id": "t", "name": "x", "input": "[1]"},  # input 非对象
    ],
)
def test_anthropic_malformed_inputs_return_structured_error(payload):
    with pytest.raises(ToolCallFormatError) as exc_info:
        from_anthropic(payload)
    assert exc_info.value.code in {"not_an_object", "missing_field", "bad_type", "bad_json"}


# ------------------------------------------------------------- 通用语义 ----


def test_parse_errors_never_leak_other_exceptions():
    # 除 ToolCallFormatError（ValueError 子类）外不允许任何异常逃逸
    weird = [
        {"type": "function", "function": {"name": 1, "arguments": "{}"}},
        {"type": "function", "function": {"name": "x", "arguments": None}},
        {"type": "tool_use", "id": [], "name": "x", "input": {}},
        {"type": "tool_use", "id": "t", "name": {}, "input": {}},
    ]
    for payload in weird:
        with pytest.raises(ToolCallFormatError):
            from_openai(payload) if "function" in payload else from_anthropic(payload)


def test_openai_and_anthropic_map_to_same_action_semantics():
    """同一动作在两种格式下应解析出相同的 tool/args（映射不改变语义）。"""
    args = {"path": "/tmp/x", "mode": "w"}
    oai = from_openai(
        {"id": "c1", "type": "function", "function": {"name": "fs.write", "arguments": json.dumps(args)}}
    )
    ant = from_anthropic({"type": "tool_use", "id": "t1", "name": "fs.write", "input": args})
    assert oai.tool == ant.tool == "fs.write"
    assert oai.args == ant.args
    # 指纹只由 tool/args/actor/task_id/step 决定，与来源格式无关
    assert oai.fingerprint == ant.fingerprint
