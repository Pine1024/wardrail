"""wardrail.orchestrator —— 最小可用的 agent 执行器。

它不聪明：只按计划一步步走，每一步都先向 gateway 要一个明确裁决，
拿到 allow 才动手。所有副作用都收敛在 orchestrator.tools 里。
"""

from .executor import (
    BUDGET_EXCEEDED,
    COMPLETED,
    HALTED,
    PENDING_APPROVAL,
    Budget,
    Executor,
    Plan,
    PlanError,
    RunResult,
    Step,
    StepRecord,
)
from .gateway_client import GatewayClient, GatewayError, HttpGateway, InProcessGateway
from .tools import ToolRegistry, ToolResult, ToolSpec, UnknownTool, build_default_registry

__all__ = [
    "BUDGET_EXCEEDED",
    "Budget",
    "COMPLETED",
    "Executor",
    "GatewayClient",
    "GatewayError",
    "HALTED",
    "HttpGateway",
    "InProcessGateway",
    "PENDING_APPROVAL",
    "Plan",
    "PlanError",
    "RunResult",
    "Step",
    "StepRecord",
    "ToolRegistry",
    "ToolResult",
    "ToolSpec",
    "UnknownTool",
    "build_default_registry",
]
