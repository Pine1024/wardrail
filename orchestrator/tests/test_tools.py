"""工具层：路径边界、网络白名单、模拟扣款。"""

from __future__ import annotations

import pytest

from orchestrator.tools import ToolResult, UnknownTool, build_default_registry


def test_list_and_read(env):
    listed = env.registry.execute("fs.list", {"path": "."})
    assert listed.ok
    assert "a.txt" in listed.output["entries"]

    read = env.registry.execute("fs.read", {"path": "a.txt"})
    assert read.ok and read.output == "hello"


def test_read_missing_file_returns_error_not_exception(env):
    result = env.registry.execute("fs.read", {"path": "nope.txt"})
    assert result.ok is False
    assert "不存在" in result.error


def test_write_creates_nested_file(env):
    result = env.registry.execute("fs.write", {"path": "sub/dir/b.txt", "content": "hi"})
    assert result.ok
    assert (env.workspace / "sub" / "dir" / "b.txt").read_text(encoding="utf-8") == "hi"
    assert result.output["bytes"] == 2


def test_traversal_is_blocked(env):
    result = env.registry.execute("fs.write", {"path": "../../escape.txt", "content": "x"})
    assert result.ok is False
    assert result.error.startswith("path_escape")
    assert not (env.workspace.parent.parent / "escape.txt").exists()


def test_absolute_path_outside_root_is_blocked(env):
    result = env.registry.execute("fs.read", {"path": "/etc/passwd"})
    assert result.ok is False
    assert "path_escape" in result.error


def test_delete_file_ok_but_directory_refused(env):
    assert env.registry.execute("fs.delete", {"path": "a.txt"}).ok
    assert not (env.workspace / "a.txt").exists()

    refused = env.registry.execute("fs.delete", {"path": "secrets"})
    assert refused.ok is False
    assert "目录" in refused.error


def test_delete_missing_file_errors(env):
    result = env.registry.execute("fs.delete", {"path": "ghost.txt"})
    assert result.ok is False


def test_unknown_tool_raises(env):
    with pytest.raises(UnknownTool):
        env.registry.execute("ghost.tool", {})


def test_http_allowlisted_host_uses_transport(env):
    result = env.registry.execute("http.get", {"url": "https://api.example.com/v1/ping"})
    assert result.ok
    assert result.output["status"] == 200
    assert result.output["body"] == "ok"


def test_http_non_allowlisted_host_blocked_at_tool_layer(env):
    result = env.registry.execute("http.get", {"url": "https://evil.test/collect"})
    assert result.ok is False
    assert "白名单" in result.error


def test_http_without_allowlist_is_disabled(workspace):
    registry = build_default_registry(str(workspace), allowed_hosts=[])
    result = registry.execute("http.get", {"url": "https://api.example.com/x"})
    assert result.ok is False
    assert "网络白名单" in result.error


def test_payment_is_simulated(env):
    result = env.registry.execute("payment.charge", {"amount": 12.5, "to": "vendor-a"})
    assert result.ok
    assert result.simulated is True
    assert result.output["amount"] == 12.5
    assert result.output["ledger_size"] == 1


def test_payment_rejects_invalid_amount(env):
    assert env.registry.execute("payment.charge", {"amount": -1}).ok is False
    assert env.registry.execute("payment.charge", {"amount": "10"}).ok is False


def test_shell_echo_runs_without_shell(env):
    result = env.registry.execute("shell.echo", {"text": "hi; rm -rf /"})
    # shell=False，因此分号只是普通字符，不会触发第二条命令
    assert result.ok
    assert result.output == "hi; rm -rf /"


def test_describe_lists_declared_risk(env):
    described = {item["name"]: item for item in env.registry.describe()}
    assert described["fs.delete"]["risk"] == "L3"
    assert described["payment.charge"]["risk"] == "L4"


def test_duplicate_registration_rejected(env):
    from orchestrator.tools import ToolSpec

    with pytest.raises(ValueError, match="重复注册"):
        env.registry.register(ToolSpec("fs.read", "L0", lambda a: ToolResult(ok=True)))


def test_handler_exception_is_converted_to_error(env):
    from orchestrator.tools import ToolSpec

    env.registry.register(ToolSpec("boom.run", "L0", lambda a: (_ for _ in ()).throw(ValueError("bad"))))
    result = env.registry.execute("boom.run", {})
    assert result.ok is False
    assert "bad" in result.error
