"""orchestrator 测试夹具：真实策略 + 真实工具 + 临时工作区。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest

from gateway.audit import AuditLog
from gateway.engine import DecisionEngine
from gateway.policy import PolicySet
from gateway.risk import RiskClassifier
from orchestrator.gateway_client import InProcessGateway
from orchestrator.tools import ToolRegistry, ToolSpec, ToolResult, build_default_registry

POLICY_PATH = Path(__file__).resolve().parents[2] / "gateway" / "policies" / "default.json"


@dataclass
class Env:
    workspace: Path
    registry: ToolRegistry
    engine: DecisionEngine
    gateway: InProcessGateway


@pytest.fixture
def workspace(tmp_path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "a.txt").write_text("hello", encoding="utf-8")
    (root / "secrets").mkdir()
    (root / "secrets" / "token.txt").write_text("do-not-read", encoding="utf-8")
    return root


@pytest.fixture
def make_env(workspace):
    def _make(extra_rules=(), transport=None, extra_tools=()) -> Env:
        data = PolicySet.load(POLICY_PATH).to_dict()
        data["rules"].extend(extra_rules)
        policy = PolicySet.from_dict(data)
        engine = DecisionEngine(
            policy=policy,
            classifier=RiskClassifier(workspace_root=str(workspace), allowed_hosts=["api.example.com"]),
            audit=AuditLog(),
        )
        registry = build_default_registry(
            str(workspace),
            allowed_hosts=["api.example.com"],
            http_transport=transport or (lambda url: (200, "ok")),
        )
        for spec in extra_tools:
            registry.register(spec)
        return Env(workspace=workspace, registry=registry, engine=engine, gateway=InProcessGateway(engine))

    return _make


@pytest.fixture
def env(make_env) -> Env:
    return make_env()


@pytest.fixture
def cheap_tool():
    """成本 60 的假工具，用于金额预算测试。"""

    def handler(args):
        return ToolResult(ok=True, output={"paid": args.get("amount")}, simulated=True)

    return ToolSpec("pay.small", "L2", handler, "测试用低成本动作", cost=60.0)
