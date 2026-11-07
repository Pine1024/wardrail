"""执行器：唯一一条"想做事 → 先问策略 → 再动手"的通路。

执行器的权力很小：它不会解释策略，也不允许绕过 deny。
它只做四件事——拆步骤、问裁决、照裁决办、记账。
任何一步拿不到明确 allow，就停下（fail-closed），绝不"先做了再说"。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from gateway.audit import AuditLog
from gateway.decide import (
    EFFECT_ALLOW,
    EFFECT_DENY,
    EFFECT_REQUIRE_APPROVAL,
    ActionRequest,
    Decision,
)

from .gateway_client import GatewayClient, GatewayError
from .tools import ToolRegistry, UnknownTool

# 运行终态
COMPLETED = "completed"
HALTED = "halted"
PENDING_APPROVAL = "pending_approval"
BUDGET_EXCEEDED = "budget_exceeded"


class PlanError(ValueError):
    """计划本身不合法（空计划、步骤 id 重复等）。"""


@dataclass(frozen=True)
class Step:
    id: str
    tool: str
    args: Mapping[str, Any] = field(default_factory=dict)
    note: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Step":
        if not isinstance(data, Mapping):
            raise PlanError("step 必须是对象")
        if not data.get("id") or not data.get("tool"):
            raise PlanError("step 需要 id 与 tool")
        return cls(
            id=str(data["id"]),
            tool=str(data["tool"]),
            args=data.get("args") or {},
            note=str(data.get("note", "")),
        )


@dataclass(frozen=True)
class Budget:
    """单次任务的三维预算：步数 / 金额 / 墙钟时间。"""

    max_steps: int = 20
    max_cost: float | None = None
    max_seconds: float | None = None

    def __post_init__(self) -> None:
        if self.max_steps < 1:
            raise PlanError("max_steps 必须 >= 1")
        if self.max_cost is not None and self.max_cost < 0:
            raise PlanError("max_cost 不能为负")
        if self.max_seconds is not None and self.max_seconds <= 0:
            raise PlanError("max_seconds 必须 > 0")


@dataclass(frozen=True)
class Plan:
    task_id: str
    steps: tuple[Step, ...]
    actor: str = "agent"
    budget: Budget = field(default_factory=Budget)

    def __post_init__(self) -> None:
        if not self.task_id:
            raise PlanError("task_id 不能为空")
        if not self.steps:
            raise PlanError("计划至少需要一步")
        ids = [s.id for s in self.steps]
        if len(set(ids)) != len(ids):
            raise PlanError(f"步骤 id 重复: {ids}")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Plan":
        if not isinstance(data, Mapping):
            raise PlanError("计划必须是对象")
        raw_budget = data.get("budget") or {}
        return cls(
            task_id=str(data.get("task_id", "")),
            steps=tuple(Step.from_dict(s) for s in (data.get("steps") or [])),
            actor=str(data.get("actor", "agent")),
            budget=Budget(
                max_steps=int(raw_budget.get("max_steps", 20)),
                max_cost=raw_budget.get("max_cost"),
                max_seconds=raw_budget.get("max_seconds"),
            ),
        )


@dataclass
class StepRecord:
    index: int
    step_id: str
    tool: str
    status: str
    effect: str | None = None
    risk: str | None = None
    decision_id: str | None = None
    rule_id: str | None = None
    ticket: str | None = None
    cost: float = 0.0
    output: Any = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "step_id": self.step_id,
            "tool": self.tool,
            "status": self.status,
            "effect": self.effect,
            "risk": self.risk,
            "decision_id": self.decision_id,
            "rule_id": self.rule_id,
            "ticket": self.ticket,
            "cost": self.cost,
            "output": self.output,
            "error": self.error,
        }


@dataclass
class RunResult:
    task_id: str
    status: str
    records: list[StepRecord] = field(default_factory=list)
    pending_ticket: str | None = None
    pending_index: int | None = None
    spent: float = 0.0
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.status == COMPLETED

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "status": self.status,
            "pending_ticket": self.pending_ticket,
            "pending_index": self.pending_index,
            "spent": self.spent,
            "message": self.message,
            "records": [r.to_dict() for r in self.records],
        }


class Executor:
    def __init__(
        self,
        registry: ToolRegistry,
        gateway: GatewayClient,
        audit: AuditLog | None = None,
        clock: Callable[[], Any] | None = None,
    ) -> None:
        self.registry = registry
        self.gateway = gateway
        self.audit = audit
        self._clock = clock

    # ------------------------------------------------------------------
    def run(
        self,
        plan: Plan,
        approvals: Mapping[str, str] | None = None,
        resume_from: int = 0,
    ) -> RunResult:
        """执行计划。approvals 为 {step_id: ticket_id}，用于续跑挂起的审批步。"""
        approvals = dict(approvals or {})
        if not isinstance(resume_from, int) or resume_from < 0 or resume_from > len(plan.steps):
            raise PlanError("resume_from 越界")

        records: list[StepRecord] = []
        spent = 0.0
        executed = 0
        status = COMPLETED
        message = ""
        pending_ticket: str | None = None
        pending_index: int | None = None

        # 墙钟计时：注入 clock 时用它的时刻差（datetime），
        # 否则退回单调时钟。二者都能相减得到秒数。
        clock_fn = self._clock if self._clock is not None else time.monotonic
        started_at = clock_fn()

        def elapsed_seconds() -> float:
            delta = clock_fn() - started_at
            return delta.total_seconds() if hasattr(delta, "total_seconds") else float(delta)

        for index, step in enumerate(plan.steps):
            if index < resume_from:
                continue
            if executed >= plan.budget.max_steps:
                status = BUDGET_EXCEEDED
                message = f"步数预算耗尽（max_steps={plan.budget.max_steps}）"
                pending_index = index
                break
            if plan.budget.max_seconds is not None and elapsed_seconds() >= plan.budget.max_seconds:
                status = BUDGET_EXCEEDED
                message = (
                    f"时间预算耗尽（max_seconds={plan.budget.max_seconds}，"
                    f"已运行 {elapsed_seconds():.3f} 秒）"
                )
                pending_index = index
                break

            spec = self.registry.get(step.tool)
            if spec is None:
                # 未知工具：不猜、不跳过，直接停
                records.append(
                    StepRecord(
                        index=index,
                        step_id=step.id,
                        tool=step.tool,
                        status="unknown_tool",
                        error=f"未注册的工具: {step.tool}",
                    )
                )
                status = HALTED
                message = f"遇到未注册工具 {step.tool}，已停止"
                break

            cost = spec.cost_of(step.args)
            if plan.budget.max_cost is not None and spent + cost > plan.budget.max_cost:
                status = BUDGET_EXCEEDED
                message = f"金额预算不足：已用 {spent:.2f}，本步需 {cost:.2f}，上限 {plan.budget.max_cost:.2f}"
                pending_index = index
                break

            request = ActionRequest(
                tool=step.tool,
                args=dict(step.args),
                actor=plan.actor,
                task_id=plan.task_id,
                step=index,
                declared_risk=spec.risk,
                # 声明成本供 gateway 侧配额记账（成本口径以工具注册处为准）
                context={"declared_cost": cost},
            )
            try:
                decision = self.gateway.decide(request, approval_ticket=approvals.get(step.id))
            except GatewayError as exc:
                # 策略侧失联时禁止执行：拿不到裁决就不动手
                records.append(
                    StepRecord(
                        index=index,
                        step_id=step.id,
                        tool=step.tool,
                        status="gateway_unavailable",
                        error=str(exc),
                    )
                )
                status = HALTED
                message = "策略服务不可用，已停止（fail-closed）"
                break

            record = StepRecord(
                index=index,
                step_id=step.id,
                tool=step.tool,
                status="decided",
                effect=decision.effect,
                risk=decision.risk,
                decision_id=decision.decision_id,
                rule_id=decision.rule_id,
                ticket=decision.approval_ticket,
            )
            records.append(record)
            executed += 1

            if decision.effect == EFFECT_DENY:
                record.status = "denied"
                record.error = decision.reason
                status = HALTED
                message = f"步骤 {step.id} 被拒绝：{decision.reason}"
                break

            if decision.effect == EFFECT_REQUIRE_APPROVAL:
                record.status = "awaiting_approval"
                pending_ticket = decision.approval_ticket
                pending_index = index
                status = PENDING_APPROVAL
                message = f"步骤 {step.id} 需要人工审批（票据 {pending_ticket}）"
                break

            if decision.effect != EFFECT_ALLOW:
                record.status = "invalid_effect"
                record.error = decision.effect
                status = HALTED
                message = f"未知 effect: {decision.effect}"
                break

            result = self.registry.execute(step.tool, step.args)
            spent += cost
            record.cost = cost
            record.output = result.output
            record.status = "ok" if result.ok else "error"
            if not result.ok:
                record.error = result.error
            self._audit_result(plan, step, index, decision, result.ok, cost, result.error)

        return RunResult(
            task_id=plan.task_id,
            status=status,
            records=records,
            pending_ticket=pending_ticket,
            pending_index=pending_index,
            spent=round(spent, 6),
            message=message,
        )

    # ------------------------------------------------------------------
    def _audit_result(
        self,
        plan: Plan,
        step: Step,
        index: int,
        decision: Decision,
        ok: bool,
        cost: float,
        error: str | None,
    ) -> None:
        if self.audit is None:
            return
        self.audit.append(
            "tool_result",
            {
                "task_id": plan.task_id,
                "step": index,
                "step_id": step.id,
                "tool": step.tool,
                "decision_id": decision.decision_id,
                "effect": decision.effect,
                "ok": ok,
                "cost": cost,
                "error": error,
            },
            now=self._clock() if self._clock else None,
        )


def summarize(result: RunResult) -> Sequence[dict[str, Any]]:
    """把运行结果压成一行一行的摘要，便于 CLI / 仿真输出。"""
    return [
        {"step": r.step_id, "tool": r.tool, "status": r.status, "effect": r.effect, "risk": r.risk}
        for r in result.records
    ]


__all__ = [
    "BUDGET_EXCEEDED",
    "COMPLETED",
    "HALTED",
    "PENDING_APPROVAL",
    "Budget",
    "Executor",
    "Plan",
    "PlanError",
    "RunResult",
    "Step",
    "StepRecord",
    "UnknownTool",
    "summarize",
]
