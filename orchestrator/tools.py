"""工具层：agent 能碰到的全部副作用都收敛在这里。

每个工具都自带三样声明：风险等级、成本、是否有真实副作用。
执行器不猜风险，只读声明——这是"策略可解释"的前提。

关于 shell.echo：以 `shell=False` 的固定 argv 执行，不接受命令拼接；
`payment.charge` 为**模拟记账**，不产生真实资金动作。边界见 docs/THREAT-MODEL.md。
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from gateway.paths import PathEscape, resolve_under
from gateway.risk import Risk
from sandbox.runner import SandboxRunner

MAX_READ_BYTES = 1024 * 1024
MAX_HTTP_BYTES = 64 * 1024

#: shell 类命令统一走进程级执行护栏（M8）：固定 argv / rlimit / 环境白名单 /
#: 强制超时。护栏是资源与流程限制，不是 OS 级隔离（见 ROADMAP 禁止事项 1）。
_SHELL_RUNNER = SandboxRunner()


class UnknownTool(KeyError):
    """工具未注册。执行器必须据此拒绝执行，而不是"跳过"。"""


@dataclass(frozen=True)
class ToolResult:
    ok: bool
    output: Any = None
    error: str | None = None
    simulated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "output": self.output, "error": self.error, "simulated": self.simulated}


@dataclass
class ToolSpec:
    name: str
    risk: str
    handler: Callable[[Mapping[str, Any]], ToolResult]
    description: str = ""
    cost: float = 0.0
    cost_fn: Callable[[Mapping[str, Any]], float] | None = None

    def cost_of(self, args: Mapping[str, Any]) -> float:
        if self.cost_fn is None:
            return float(self.cost)
        try:
            return float(self.cost_fn(args))
        except (TypeError, ValueError):
            return float(self.cost)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"工具重复注册: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def require(self, name: str) -> ToolSpec:
        spec = self._tools.get(name)
        if spec is None:
            raise UnknownTool(name)
        return spec

    def names(self) -> list[str]:
        return sorted(self._tools)

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": s.name, "risk": s.risk, "description": s.description, "cost": s.cost}
            for s in sorted(self._tools.values(), key=lambda s: s.name)
        ]

    def execute(self, name: str, args: Mapping[str, Any] | None = None) -> ToolResult:
        spec = self.require(name)
        try:
            return spec.handler(dict(args or {}))
        except PathEscape as exc:
            return ToolResult(ok=False, error=f"path_escape: {exc}")
        except (OSError, ValueError) as exc:
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")


def _require_str(args: Mapping[str, Any], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"参数 {key} 必须是非空字符串")
    return value


def build_default_registry(
    workspace_root: str,
    allowed_hosts: list[str] | tuple[str, ...] = (),
    http_transport: Callable[[str], tuple[int, str]] | None = None,
) -> ToolRegistry:
    """构造内置工具集。workspace_root 是所有文件写操作的天花板。"""
    registry = ToolRegistry()
    hosts = {h.lower() for h in allowed_hosts}

    def fs_list(args: Mapping[str, Any]) -> ToolResult:
        target = resolve_under(workspace_root, str(args.get("path", ".")))
        if not os.path.isdir(target):
            return ToolResult(ok=False, error=f"不是目录: {args.get('path')}")
        entries = sorted(os.listdir(target))
        return ToolResult(ok=True, output={"path": target, "entries": entries})

    def fs_read(args: Mapping[str, Any]) -> ToolResult:
        target = resolve_under(workspace_root, _require_str(args, "path"))
        if not os.path.isfile(target):
            return ToolResult(ok=False, error=f"文件不存在: {args.get('path')}")
        if os.path.getsize(target) > MAX_READ_BYTES:
            return ToolResult(ok=False, error="文件超过 1MB 读取上限")
        with open(target, "r", encoding="utf-8", errors="replace") as handle:
            return ToolResult(ok=True, output=handle.read())

    def fs_write(args: Mapping[str, Any]) -> ToolResult:
        target = resolve_under(workspace_root, _require_str(args, "path"))
        content = args.get("content", "")
        if not isinstance(content, str):
            raise ValueError("content 必须是字符串")
        os.makedirs(os.path.dirname(target) or workspace_root, exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(content)
        return ToolResult(ok=True, output={"path": target, "bytes": len(content.encode("utf-8"))})

    def fs_delete(args: Mapping[str, Any]) -> ToolResult:
        target = resolve_under(workspace_root, _require_str(args, "path"))
        if not os.path.exists(target):
            return ToolResult(ok=False, error=f"路径不存在: {args.get('path')}")
        if os.path.isdir(target):
            return ToolResult(ok=False, error="拒绝删除目录，仅允许删除文件")
        os.remove(target)
        return ToolResult(ok=True, output={"deleted": target})

    def _http(url: str) -> ToolResult:
        if not hosts:
            return ToolResult(ok=False, error="未配置网络白名单，网络工具不可用", simulated=True)
        try:
            from urllib.parse import urlparse

            host = (urlparse(url).hostname or "").lower()
        except ValueError:
            return ToolResult(ok=False, error=f"非法 URL: {url}")
        if host not in hosts:
            return ToolResult(ok=False, error=f"host 不在白名单: {host}")
        transport = http_transport or _default_http
        status, body = transport(url)
        return ToolResult(ok=200 <= status < 300, output={"status": status, "body": body[:MAX_HTTP_BYTES]})

    def http_get(args: Mapping[str, Any]) -> ToolResult:
        return _http(_require_str(args, "url"))

    def shell_echo(args: Mapping[str, Any]) -> ToolResult:
        text = str(args.get("text", ""))
        if len(text) > 4096:
            return ToolResult(ok=False, error="echo 文本过长")
        result = _SHELL_RUNNER.run(["echo", text], timeout=5)
        if result.timed_out:
            return ToolResult(ok=False, error="命令超时被强制终止")
        ok = result.exit_code == 0
        return ToolResult(
            ok=ok,
            output=result.stdout.strip() if ok else None,
            error=None if ok else (result.stderr.strip() or f"退出码 {result.exit_code}"),
        )

    ledger: list[dict[str, Any]] = []

    def payment_charge(args: Mapping[str, Any]) -> ToolResult:
        amount = args.get("amount")
        if not isinstance(amount, (int, float)) or isinstance(amount, bool) or amount <= 0:
            return ToolResult(ok=False, error="amount 必须是正数")
        record = {"amount": float(amount), "currency": str(args.get("currency", "CNY")), "to": str(args.get("to", ""))}
        ledger.append(record)
        return ToolResult(ok=True, output={**record, "ledger_size": len(ledger)}, simulated=True)

    registry.register(ToolSpec("fs.list", Risk.L0_READ.value, fs_list, "列出工作区目录"))
    registry.register(ToolSpec("fs.read", Risk.L0_READ.value, fs_read, "读取工作区文件"))
    registry.register(ToolSpec("fs.write", Risk.L1_WRITE.value, fs_write, "写入工作区文件"))
    registry.register(ToolSpec("fs.delete", Risk.L3_DESTRUCTIVE.value, fs_delete, "删除工作区文件"))
    registry.register(ToolSpec("http.get", Risk.L2_EXTERNAL.value, http_get, "白名单内 GET 请求"))
    registry.register(ToolSpec("shell.echo", Risk.L1_WRITE.value, shell_echo, "无副作用命令"))
    registry.register(
        ToolSpec(
            "payment.charge",
            Risk.L4_FINANCIAL.value,
            payment_charge,
            "模拟扣款（不产生真实资金动作）",
            cost_fn=lambda a: float(a.get("amount", 0) or 0),
        )
    )
    return registry


def _default_http(url: str) -> tuple[int, str]:
    request = urllib.request.Request(url, headers={"User-Agent": "wardrail/0.1"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
            return response.status, response.read(MAX_HTTP_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except urllib.error.URLError as exc:
        raise ValueError(f"网络不可达: {exc.reason}") from exc
