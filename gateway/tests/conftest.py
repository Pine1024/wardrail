"""gateway 测试公共夹具。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from gateway.approvals import ApprovalStore
from gateway.audit import AuditLog
from gateway.engine import DecisionEngine
from gateway.policy import PolicySet
from gateway.risk import RiskClassifier

BASE_RULES = [
    {"id": "read", "priority": 100, "effect": "allow", "tools": ["fs.read", "fs.list"], "risk_at_most": "L0"},
    {"id": "write", "priority": 100, "effect": "allow", "tools": ["fs.write"], "risk_at_most": "L1"},
    {"id": "delete", "priority": 200, "effect": "require_approval", "tools": ["fs.delete"], "risk_at_most": "L3"},
    {"id": "pay", "priority": 300, "effect": "require_approval", "tools": ["payment.charge"]},
]


class FakeClock:
    """可推进的时钟，避免测试里 sleep。"""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> datetime:
        self.now = self.now + timedelta(seconds=seconds)
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def policy_dict() -> dict:
    return {
        "name": "test",
        "version": 1,
        "default_effect": "deny",
        "review_floor": "L3",
        "risk_ceiling": "L4",
        "rules": [dict(rule) for rule in BASE_RULES],
    }


@pytest.fixture
def build_engine(clock):
    def _build(rules=None, *, review_floor="L3", ceiling="L4", **kwargs):
        policy = PolicySet.from_dict(
            {
                "name": "test",
                "default_effect": "deny",
                "review_floor": review_floor,
                "risk_ceiling": ceiling,
                "rules": rules if rules is not None else [dict(r) for r in BASE_RULES],
            }
        )
        audit = kwargs.pop("audit", None) or AuditLog()
        approvals = ApprovalStore(clock=clock, ttl_seconds=kwargs.pop("ttl", 900))
        classifier = kwargs.pop("classifier", None) or RiskClassifier()
        return DecisionEngine(
            policy=policy,
            classifier=classifier,
            audit=audit,
            approvals=approvals,
            clock=clock,
        )

    return _build
