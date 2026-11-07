"""执行器：fail-closed、审批续跑、预算熔断（步数/金额/墙钟时间）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from orchestrator.executor import (
    BUDGET_EXCEEDED,
    COMPLETED,
    HALTED,
    PENDING_APPROVAL,
    Budget,
    Executor,
    Plan,
    PlanError,
    Step,
)
from orchestrator.gateway_client import GatewayError
from orchestrator.tools import ToolResult, ToolSpec


def _plan(*steps, max_steps=20, max_cost=None, max_seconds=None, task="t1"):
    return Plan(
        task_id=task,
        steps=steps,
        budget=Budget(max_steps=max_steps, max_cost=max_cost, max_seconds=max_seconds),
    )


class BoomGateway:
    def decide(self, request, approval_ticket=None):
        raise GatewayError("gateway down")

    def ticket(self, ticket_id):
        return None


def test_happy_path_executes_every_step(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(
        Step("s1", "fs.read", {"path": "a.txt"}),
        Step("s2", "fs.write", {"path": "b.txt", "content": "x"}),
    )
    result = executor.run(plan)
    assert result.status == COMPLETED
    assert [r.status for r in result.records] == ["ok", "ok"]
    assert [r.effect for r in result.records] == ["allow", "allow"]
    assert (env.workspace / "b.txt").read_text(encoding="utf-8") == "x"
    assert result.spent == 0.0


def test_deny_halts_and_blocks_later_steps(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(
        Step("s1", "fs.read", {"path": "secrets/token.txt"}),
        Step("s2", "fs.write", {"path": "never.txt", "content": "x"}),
    )
    result = executor.run(plan)
    assert result.status == HALTED
    assert len(result.records) == 1
    assert result.records[0].status == "denied"
    assert result.records[0].rule_id == "protect-secrets"
    assert not (env.workspace / "never.txt").exists()


def test_destructive_step_pauses_for_approval(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(Step("s1", "fs.delete", {"path": "a.txt"}))
    result = executor.run(plan)
    assert result.status == PENDING_APPROVAL
    assert result.pending_index == 0
    assert result.pending_ticket.startswith("tk_")
    assert (env.workspace / "a.txt").exists()  # 未批准，文件必须还在


def test_resume_after_approval_executes(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(Step("s1", "fs.delete", {"path": "a.txt"}))
    first = executor.run(plan)
    env.gateway.approve(first.pending_ticket, "alice", "确认删除")

    second = executor.run(plan, approvals={"s1": first.pending_ticket}, resume_from=first.pending_index)
    assert second.status == COMPLETED
    assert second.records[0].status == "ok"
    assert not (env.workspace / "a.txt").exists()


def test_resume_skips_already_done_steps(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(
        Step("s1", "fs.write", {"path": "b.txt", "content": "once"}),
        Step("s2", "fs.delete", {"path": "a.txt"}),
    )
    first = executor.run(plan)
    assert first.pending_index == 1
    env.gateway.approve(first.pending_ticket, "alice")

    second = executor.run(plan, approvals={"s2": first.pending_ticket}, resume_from=1)
    assert second.status == COMPLETED
    assert len(second.records) == 1
    assert second.records[0].index == 1


def test_invalid_ticket_keeps_task_pending(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(Step("s1", "fs.delete", {"path": "a.txt"}))
    first = executor.run(plan)
    # 不做审批，直接拿票据续跑
    second = executor.run(plan, approvals={"s1": first.pending_ticket}, resume_from=0)
    assert second.status == PENDING_APPROVAL
    assert second.pending_ticket != first.pending_ticket
    assert (env.workspace / "a.txt").exists()


def test_step_budget_stops_run(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(
        Step("s1", "fs.read", {"path": "a.txt"}),
        Step("s2", "fs.read", {"path": "a.txt"}),
        Step("s3", "fs.read", {"path": "a.txt"}),
        max_steps=2,
    )
    result = executor.run(plan)
    assert result.status == BUDGET_EXCEEDED
    assert len(result.records) == 2
    assert result.pending_index == 2
    assert "步数预算" in result.message


def test_cost_budget_checked_before_execution(make_env, cheap_tool):
    env = make_env(
        extra_rules=[{"id": "pay-small", "priority": 500, "effect": "allow", "tools": ["pay.small"], "bypass_review": True}],
        extra_tools=[cheap_tool],
    )
    executor = Executor(env.registry, env.gateway)
    plan = _plan(
        Step("s1", "pay.small", {"amount": 60}),
        Step("s2", "pay.small", {"amount": 60}),
        max_cost=100,
    )
    result = executor.run(plan)
    assert result.status == BUDGET_EXCEEDED
    assert len(result.records) == 1
    assert result.spent == 60.0
    assert "金额预算" in result.message


def test_unknown_tool_halts(env):
    executor = Executor(env.registry, env.gateway)
    result = executor.run(_plan(Step("s1", "ghost.tool", {})))
    assert result.status == HALTED
    assert result.records[0].status == "unknown_tool"


def test_tool_error_is_recorded_and_run_continues(env):
    executor = Executor(env.registry, env.gateway)
    plan = _plan(
        Step("s1", "fs.read", {"path": "missing.txt"}),
        Step("s2", "fs.read", {"path": "a.txt"}),
    )
    result = executor.run(plan)
    assert result.status == COMPLETED
    assert result.records[0].status == "error"
    assert result.records[1].status == "ok"


def test_gateway_outage_fails_closed(env):
    executor = Executor(env.registry, BoomGateway())
    result = executor.run(_plan(Step("s1", "fs.write", {"path": "x.txt", "content": "x"})))
    assert result.status == HALTED
    assert result.records[0].status == "gateway_unavailable"
    assert not (env.workspace / "x.txt").exists()


def test_audit_records_results(env):
    executor = Executor(env.registry, env.gateway, audit=env.engine.audit)
    executor.run(_plan(Step("s1", "fs.write", {"path": "b.txt", "content": "x"})))
    events = [r.event for r in env.engine.audit.records()]
    assert "decision" in events
    assert "tool_result" in events
    assert env.engine.audit.verify()[0] is True


def test_plan_validation():
    with pytest.raises(PlanError, match="至少需要一步"):
        Plan(task_id="t", steps=())
    with pytest.raises(PlanError, match="id 重复"):
        Plan(task_id="t", steps=(Step("a", "fs.read"), Step("a", "fs.read")))
    with pytest.raises(PlanError, match="max_steps"):
        Budget(max_steps=0)


def test_plan_from_dict_round_trip():
    plan = Plan.from_dict(
        {
            "task_id": "demo",
            "actor": "agent-1",
            "budget": {"max_steps": 3, "max_cost": 50},
            "steps": [{"id": "s1", "tool": "fs.read", "args": {"path": "a.txt"}}],
        }
    )
    assert plan.task_id == "demo"
    assert plan.actor == "agent-1"
    assert plan.budget.max_steps == 3
    assert plan.budget.max_cost == 50
    assert plan.steps[0].tool == "fs.read"


def test_result_is_json_serializable(env):
    executor = Executor(env.registry, env.gateway)
    payload = executor.run(_plan(Step("s1", "fs.read", {"path": "a.txt"}))).to_dict()
    import json

    assert json.loads(json.dumps(payload))["status"] == COMPLETED


# -- 时间维度预算（M2） --------------------------------------------------

class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _slow_tool(clock: FakeClock, per_call_seconds: float = 6.0) -> ToolSpec:
    def handler(args):
        clock.advance(per_call_seconds)
        return ToolResult(ok=True, output={"done": True}, simulated=True)

    return ToolSpec("slow.step", "L0", handler, "测试用慢动作", cost=0.0)


def test_time_budget_expires_mid_run(make_env):
    clock = FakeClock()
    env = make_env(
        extra_rules=[
            {"id": "allow-slow", "priority": 500, "effect": "allow", "tools": ["slow.step"], "bypass_review": True}
        ],
        extra_tools=[_slow_tool(clock)],
    )
    executor = Executor(env.registry, env.gateway, clock=clock)
    plan = _plan(
        Step("s1", "slow.step", {}),
        Step("s2", "slow.step", {}),
        Step("s3", "slow.step", {}),
        max_seconds=10,
    )
    result = executor.run(plan)
    assert result.status == BUDGET_EXCEEDED
    # 第三步在时间检查时被拦下，未取得裁决、未执行
    assert len(result.records) == 2
    assert result.pending_index == 2
    assert "时间预算" in result.message
    assert "max_seconds=10" in result.message
    # message 必须说明是时间这一维超限，而不是步数/金额
    assert "步数" not in result.message and "金额" not in result.message


def test_time_budget_not_triggered_when_within_limit(make_env):
    clock = FakeClock()
    env = make_env(
        extra_rules=[
            {"id": "allow-slow", "priority": 500, "effect": "allow", "tools": ["slow.step"], "bypass_review": True}
        ],
        extra_tools=[_slow_tool(clock)],
    )
    executor = Executor(env.registry, env.gateway, clock=clock)
    plan = _plan(
        Step("s1", "slow.step", {}),
        Step("s2", "slow.step", {}),
        max_seconds=60,
    )
    result = executor.run(plan)
    assert result.status == COMPLETED
    assert [r.status for r in result.records] == ["ok", "ok"]


def test_budget_time_validation_and_round_trip():
    with pytest.raises(PlanError, match="max_seconds"):
        Budget(max_seconds=0)
    with pytest.raises(PlanError, match="max_seconds"):
        Budget(max_seconds=-5)
    plan = Plan.from_dict(
        {
            "task_id": "timed",
            "budget": {"max_steps": 3, "max_cost": 50, "max_seconds": 30},
            "steps": [{"id": "s1", "tool": "fs.read", "args": {"path": "a.txt"}}],
        }
    )
    assert plan.budget.max_seconds == 30


def test_executor_passes_declared_cost_for_quota(make_env):
    """执行器把工具成本声明进 context，gateway 配额据此记账。"""
    captured: list[dict] = []

    env = make_env()
    original_decide = env.gateway.decide

    def spying_decide(request, approval_ticket=None):
        captured.append(dict(request.context))
        return original_decide(request, approval_ticket=approval_ticket)

    env.gateway.decide = spying_decide  # type: ignore[method-assign]
    executor = Executor(env.registry, env.gateway)
    executor.run(_plan(Step("s1", "fs.read", {"path": "a.txt"})))
    assert captured and captured[0].get("declared_cost") == 0.0
