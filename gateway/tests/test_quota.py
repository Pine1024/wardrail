"""按 actor 的日配额：超限拒绝、不产票据、跨日重置、并发不超发、审计聚合。"""

from __future__ import annotations

import threading

from gateway.audit import AuditLog
from gateway.decide import ActionRequest
from gateway.engine import DecisionEngine
from gateway.policy import PolicyError, PolicySet
from gateway.quota import QUOTA_EVENT, QUOTA_EXCEEDED_EVENT, aggregate_usage, parse_quotas
from gateway.risk import RiskClassifier

READ_RULE = {"id": "read", "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L0"}


def _engine(clock, rules=None, quotas=None, audit=None) -> DecisionEngine:
    data: dict = {
        "name": "quota-test",
        "default_effect": "deny",
        "rules": rules if rules is not None else [dict(READ_RULE)],
    }
    if quotas is not None:
        data["quotas"] = quotas
    return DecisionEngine(
        policy=PolicySet.from_dict(data),
        classifier=RiskClassifier(),
        audit=audit or AuditLog(),
        clock=clock,
    )


def _req(actor: str, cost: float | None = None, step: int = 0) -> ActionRequest:
    context = {"declared_cost": cost} if cost is not None else {}
    return ActionRequest(
        tool="fs.read",
        args={"path": "a.txt"},
        actor=actor,
        task_id="t1",
        step=step,
        declared_risk="L0",
        context=context,
    )


# -- 步数配额 -----------------------------------------------------------

def test_step_quota_exhausted_denies_without_ticket(clock):
    engine = _engine(clock, quotas={"a1": {"max_steps_per_day": 2}})
    assert engine.decide(_req("a1", step=0)).effect == "allow"
    assert engine.decide(_req("a1", step=1)).effect == "allow"
    third = engine.decide(_req("a1", step=2))
    assert third.effect == "deny"
    assert "quota_exceeded" in third.reason
    # 超限不产生审批票据
    assert third.approval_ticket is None
    assert third.requires_approval is False
    assert "approval_requested" not in [r.event for r in engine.audit.records()]


def test_quota_exceeded_decision_is_audited(clock):
    engine = _engine(clock, quotas={"a1": {"max_steps_per_day": 1}})
    engine.decide(_req("a1"))
    engine.decide(_req("a1"))
    events = [r.event for r in engine.audit.records()]
    assert events.count(QUOTA_EVENT) == 1
    assert QUOTA_EXCEEDED_EVENT in events
    valid, message = engine.audit.verify()
    assert valid, message


def test_quota_resets_next_utc_day(clock):
    engine = _engine(clock, quotas={"a1": {"max_steps_per_day": 1}})
    assert engine.decide(_req("a1")).effect == "allow"
    assert engine.decide(_req("a1")).effect == "deny"
    clock.advance(24 * 3600)  # 跨过 UTC 日界
    assert engine.decide(_req("a1")).effect == "allow"


def test_quota_is_per_actor(clock):
    engine = _engine(clock, quotas={"a1": {"max_steps_per_day": 1}})
    assert engine.decide(_req("a1")).effect == "allow"
    assert engine.decide(_req("a1")).effect == "deny"
    assert engine.decide(_req("a2")).effect == "allow"


# -- 金额配额 -----------------------------------------------------------

def test_cost_quota_uses_declared_cost(clock):
    engine = _engine(clock, quotas={"a1": {"max_cost_per_day": 100}})
    assert engine.decide(_req("a1", cost=60)).effect == "allow"
    second = engine.decide(_req("a1", cost=60))
    assert second.effect == "deny"
    assert "quota_exceeded" in second.reason
    assert "成本" in second.reason


def test_cost_quota_not_triggered_without_declared_cost(clock):
    engine = _engine(clock, quotas={"a1": {"max_cost_per_day": 10}})
    assert engine.decide(_req("a1")).effect == "allow"
    assert engine.decide(_req("a1")).effect == "allow"  # 未声明成本按 0 计


# -- 并发 ---------------------------------------------------------------

def test_concurrent_decides_do_not_oversubscribe(clock):
    engine = _engine(clock, quotas={"race": {"max_steps_per_day": 10}})
    results: list[str] = []
    lock = threading.Lock()

    def worker(i: int) -> None:
        decision = engine.decide(_req("race", step=i))
        with lock:
            results.append(decision.effect)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("allow") == 10
    assert results.count("deny") == 20
    assert engine.audit.verify()[0] is True


# -- 审计聚合 -----------------------------------------------------------

def test_aggregate_usage_by_actor_and_day(clock):
    engine = _engine(
        clock,
        quotas={
            "a1": {"max_steps_per_day": 10, "max_cost_per_day": 1000},
            "a2": {"max_steps_per_day": 10, "max_cost_per_day": 1000},
        },
    )
    engine.decide(_req("a1", cost=30, step=0))
    engine.decide(_req("a1", cost=20, step=1))
    engine.decide(_req("a2", cost=5, step=0))

    day = clock.now.date().isoformat()
    totals = aggregate_usage(engine.audit.records(), actor="a1")
    assert totals["a1"]["steps"] == 2
    assert totals["a1"]["cost"] == 50
    assert totals["a1"]["events"] == 2

    per_day = aggregate_usage(engine.audit.records(), actor="a1", day=day)
    assert per_day["a1"]["steps"] == 2
    assert aggregate_usage(engine.audit.records(), actor="a1", day="1999-01-01") == {}
    assert aggregate_usage(engine.audit.records())["a2"]["cost"] == 5


# -- 配置校验 -----------------------------------------------------------

def test_invalid_quota_config_rejected_at_load():
    for bad in (
        {"a1": {"max_steps_per_day": -1}},
        {"a1": {"max_steps_per_day": 0}},
        {"a1": {"unknown_limit": 1}},
        {"a1": {}},
        {"a1": {"max_cost_per_day": -5}},
    ):
        try:
            PolicySet.from_dict({"rules": [dict(READ_RULE)], "quotas": bad})
        except PolicyError as exc:
            assert "quotas 非法" in str(exc)
        else:
            raise AssertionError(f"应拒绝非法配额: {bad}")


def test_actor_without_quota_is_unlimited_and_not_recorded(clock):
    engine = _engine(clock, quotas={"a1": {"max_steps_per_day": 1}})
    engine.decide(_req("a1"))
    engine.decide(_req("other"))
    events = [r.event for r in engine.audit.records()]
    assert events.count(QUOTA_EVENT) == 1


def test_parse_quotas_reports_all_errors():
    try:
        parse_quotas({"a1": {"max_steps_per_day": 0}, "": {"max_cost_per_day": 1}})
    except ValueError as exc:
        assert "a1" in str(exc) and "actor 非法" in str(exc)
    else:
        raise AssertionError("应报出全部错误")
