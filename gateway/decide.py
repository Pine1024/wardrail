"""决策与请求的数据契约。

这两个结构是 gateway 与 orchestrator 之间唯一的数据边界：
- gateway 只认 ActionRequest，返回 Decision；
- orchestrator 不得自行解释策略，只能照 Decision 执行。

因此所有字段都必须能无损走一遍 JSON（HTTP 传输 / 审计落盘 / 回放）。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping

EFFECT_ALLOW = "allow"
EFFECT_DENY = "deny"
EFFECT_REQUIRE_APPROVAL = "require_approval"
EFFECTS = (EFFECT_ALLOW, EFFECT_DENY, EFFECT_REQUIRE_APPROVAL)

MAX_ARGS_BYTES = 256 * 1024


class ContractError(ValueError):
    """请求/决策不符合数据契约。"""


def canonical_json(value: Any) -> str:
    """稳定序列化：键排序、无多余空格，用于指纹与哈希链。"""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ActionRequest:
    """一次待裁决的工具调用。"""

    tool: str
    args: Mapping[str, Any] = field(default_factory=dict)
    actor: str = "unknown"
    task_id: str = ""
    step: int = 0
    declared_risk: str | None = None
    context: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.tool, str) or not self.tool.strip():
            raise ContractError("tool 必须是非空字符串")
        if not isinstance(self.args, Mapping):
            raise ContractError("args 必须是对象")
        size = len(canonical_json(dict(self.args)).encode("utf-8"))
        if size > MAX_ARGS_BYTES:
            raise ContractError(f"args 超过 {MAX_ARGS_BYTES} 字节上限: {size}")
        if not isinstance(self.step, int) or self.step < 0:
            raise ContractError("step 必须是非负整数")

    @property
    def fingerprint(self) -> str:
        """动作指纹：把"这一次具体动作"钉死，审批票据据此绑定。

        包含 actor / task_id / step，避免把 A 任务、A 步骤的审批
        挪用到 B 任务或同一任务的另一步上。
        """
        payload = {
            "tool": self.tool,
            "args": dict(self.args),
            "actor": self.actor,
            "task_id": self.task_id,
            "step": self.step,
        }
        return sha256_hex(canonical_json(payload))[:32]

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "args": dict(self.args),
            "actor": self.actor,
            "task_id": self.task_id,
            "step": self.step,
            "declared_risk": self.declared_risk,
            "context": dict(self.context),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ActionRequest":
        if not isinstance(data, Mapping):
            raise ContractError("请求必须是对象")
        return cls(
            tool=data.get("tool", ""),
            args=data.get("args") or {},
            actor=data.get("actor", "unknown"),
            task_id=data.get("task_id", ""),
            step=int(data.get("step", 0)),
            declared_risk=data.get("declared_risk"),
            context=data.get("context") or {},
        )


@dataclass(frozen=True)
class Decision:
    """一次裁决结果。effect 是唯一可执行指令。"""

    decision_id: str
    effect: str
    risk: str
    reason: str = ""
    rule_id: str | None = None
    obligations: tuple[str, ...] = ()
    requires_approval: bool = False
    approval_ticket: str | None = None
    signals: tuple[str, ...] = ()
    created_at: str = ""
    policy_hash: str = ""
    policy_version: int = 0
    fingerprint: str = ""

    def __post_init__(self) -> None:
        if self.effect not in EFFECTS:
            raise ContractError(f"未知 effect: {self.effect!r}")

    @property
    def allowed(self) -> bool:
        return self.effect == EFFECT_ALLOW

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "effect": self.effect,
            "risk": self.risk,
            "reason": self.reason,
            "rule_id": self.rule_id,
            "obligations": list(self.obligations),
            "requires_approval": self.requires_approval,
            "approval_ticket": self.approval_ticket,
            "signals": list(self.signals),
            "created_at": self.created_at,
            "policy_hash": self.policy_hash,
            "policy_version": self.policy_version,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Decision":
        if not isinstance(data, Mapping):
            raise ContractError("决策必须是对象")
        return cls(
            decision_id=str(data.get("decision_id", "")),
            effect=str(data.get("effect", "")),
            risk=str(data.get("risk", "L0")),
            reason=str(data.get("reason", "")),
            rule_id=data.get("rule_id"),
            obligations=tuple(data.get("obligations") or ()),
            requires_approval=bool(data.get("requires_approval", False)),
            approval_ticket=data.get("approval_ticket"),
            signals=tuple(data.get("signals") or ()),
            created_at=str(data.get("created_at", "")),
            policy_hash=str(data.get("policy_hash", "")),
            policy_version=int(data.get("policy_version", 0)),
            fingerprint=str(data.get("fingerprint", "")),
        )
