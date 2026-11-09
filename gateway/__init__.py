"""wardrail.gateway —— 策略裁决与审计内核。

对外的四个稳定原语：
    PolicySet       策略即数据（JSON），加载即校验
    DecisionEngine  decide(request) -> Decision
    ApprovalStore   一次性、绑定动作指纹的审批票据
    AuditLog        仅追加的哈希链

orchestrator 只依赖本包的这几个类型，不反向依赖。
"""

from .approvals import ApprovalError, ApprovalStore, Ticket
from .audit import AuditLog, AuditRecord
from .decide import (
    EFFECT_ALLOW,
    EFFECT_DENY,
    EFFECT_REQUIRE_APPROVAL,
    ActionRequest,
    ContractError,
    Decision,
)
from .engine import DecisionEngine
from .policy import PolicyError, PolicySet, Rule
from .risk import Risk, RiskClassifier, escalate, max_risk, rank
from .toolcall import ToolCallFormatError, from_anthropic, from_openai, to_anthropic, to_openai

__version__ = "0.1.0"

__all__ = [
    "ActionRequest",
    "ApprovalError",
    "ApprovalStore",
    "AuditLog",
    "AuditRecord",
    "ContractError",
    "Decision",
    "DecisionEngine",
    "EFFECT_ALLOW",
    "EFFECT_DENY",
    "EFFECT_REQUIRE_APPROVAL",
    "PolicyError",
    "PolicySet",
    "Risk",
    "RiskClassifier",
    "Rule",
    "Ticket",
    "ToolCallFormatError",
    "escalate",
    "from_anthropic",
    "from_openai",
    "max_risk",
    "rank",
    "to_anthropic",
    "to_openai",
    "__version__",
]
