"""决策引擎：唯一结论的合成顺序，以及审批票据的绑定语义。"""

from __future__ import annotations

from gateway.decide import ActionRequest

SECRETS_RULE = {
    "id": "protect-secrets",
    "priority": 1000,
    "effect": "deny",
    "tools": ["fs.*"],
    "arg_regex": {"path": "(^|/)secrets(/|$)"},
}


def _req(tool: str, args: dict | None = None, risk: str = "L0", step: int = 0, task: str = "t1") -> ActionRequest:
    return ActionRequest(tool=tool, args=args or {}, task_id=task, step=step, declared_risk=risk)


def test_allow_decision_carries_policy_hash(build_engine):
    engine = build_engine()
    decision = engine.decide(_req("fs.read", {"path": "a.txt"}, "L0"))
    assert decision.effect == "allow"
    assert decision.rule_id == "read"
    assert decision.risk == "L0"
    assert decision.policy_hash == engine.policy.hash
    assert decision.decision_id.startswith("dec_")
    assert decision.allowed


def test_rule_deny_is_final(build_engine):
    engine = build_engine([SECRETS_RULE, {"id": "read", "effect": "allow", "tools": ["fs.read"]}])
    decision = engine.decide(_req("fs.read", {"path": "secrets/token.txt"}, "L0"))
    assert decision.effect == "deny"
    assert decision.rule_id == "protect-secrets"
    assert decision.approval_ticket is None


def test_unmatched_action_falls_back_to_deny(build_engine):
    engine = build_engine()
    decision = engine.decide(_req("net.upload", {}, "L2"))
    assert decision.effect == "deny"
    assert decision.rule_id is None
    assert "默认策略拒绝" in decision.reason


def test_destructive_action_opens_ticket(build_engine):
    engine = build_engine()
    decision = engine.decide(_req("fs.delete", {"path": "a.txt"}, "L3"))
    assert decision.effect == "require_approval"
    assert decision.requires_approval is True
    assert decision.approval_ticket.startswith("tk_")
    ticket = engine.approvals.get(decision.approval_ticket)
    assert ticket.status == "pending"
    assert ticket.summary["tool"] == "fs.delete"


def test_approved_ticket_turns_into_allow(build_engine):
    engine = build_engine()
    request = _req("fs.delete", {"path": "a.txt"}, "L3")
    first = engine.decide(request)
    engine.approve(first.approval_ticket, "alice", "确认删除临时文件")
    second = engine.decide(request, approval_ticket=first.approval_ticket)
    assert second.effect == "allow"
    assert "approval_consumed" in second.obligations
    assert second.approval_ticket is None


def test_ticket_is_single_use(build_engine):
    engine = build_engine()
    request = _req("fs.delete", {"path": "a.txt"}, "L3")
    first = engine.decide(request)
    engine.approve(first.approval_ticket, "alice")
    assert engine.decide(request, approval_ticket=first.approval_ticket).effect == "allow"

    third = engine.decide(request, approval_ticket=first.approval_ticket)
    assert third.effect == "require_approval"
    assert "approval_failed:already_consumed" in third.obligations
    assert third.approval_ticket != first.approval_ticket


def test_ticket_is_bound_to_exact_action(build_engine):
    engine = build_engine()
    original = _req("fs.delete", {"path": "a.txt"}, "L3")
    ticket = engine.decide(original).approval_ticket
    engine.approve(ticket, "alice")

    tampered = _req("fs.delete", {"path": "important.txt"}, "L3")
    decision = engine.decide(tampered, approval_ticket=ticket)
    assert decision.effect == "require_approval"
    assert "approval_failed:fingerprint_mismatch" in decision.obligations


def test_allow_rule_still_escalates_at_review_floor(build_engine):
    engine = build_engine([{"id": "del-allow", "effect": "allow", "tools": ["fs.delete"]}], review_floor="L3")
    decision = engine.decide(_req("fs.delete", {"path": "a.txt"}, "L3"))
    assert decision.effect == "require_approval"
    assert "escalated_review" in decision.obligations
    assert "复核线" in decision.reason


def test_bypass_review_skips_escalation(build_engine):
    engine = build_engine(
        [{"id": "del-allow", "effect": "allow", "tools": ["fs.delete"], "bypass_review": True}],
        review_floor="L3",
    )
    decision = engine.decide(_req("fs.delete", {"path": "a.txt"}, "L3"))
    assert decision.effect == "allow"
    assert "escalated_review" not in decision.obligations


def test_risk_ceiling_cannot_be_approved(build_engine):
    engine = build_engine(
        [{"id": "del-allow", "effect": "allow", "tools": ["fs.delete"]}], ceiling="L2", review_floor="L2"
    )
    decision = engine.decide(_req("fs.delete", {"path": "a.txt"}, "L3"))
    assert decision.effect == "deny"
    assert "上限" in decision.reason
    assert decision.approval_ticket is None


def test_obligations_from_rule_are_propagated(build_engine):
    engine = build_engine([{"id": "pay", "effect": "require_approval", "tools": ["payment.charge"], "obligations": ["notify_finance"]}])
    decision = engine.decide(_req("payment.charge", {"amount": 10}, "L4"))
    assert "notify_finance" in decision.obligations


def test_audit_chain_records_every_step(build_engine):
    engine = build_engine()
    request = _req("fs.delete", {"path": "a.txt"}, "L3")
    ticket = engine.decide(request).approval_ticket
    engine.approve(ticket, "alice")
    engine.decide(request, approval_ticket=ticket)

    events = [record.event for record in engine.audit.records()]
    assert events.count("decision") == 2
    assert "approval_requested" in events
    assert "approval_granted" in events
    assert "approval_consumed" in events
    valid, message = engine.audit.verify()
    assert valid, message


def test_deny_decision_is_audited_with_rule_and_signals(build_engine):
    engine = build_engine([SECRETS_RULE])
    engine.decide(_req("fs.read", {"path": "secrets/x"}, "L0"))
    record = engine.audit.records()[-1]
    assert record.event == "decision"
    assert record.payload["effect"] == "deny"
    assert record.payload["rule_id"] == "protect-secrets"
    assert record.payload["tool"] == "fs.read"


def test_expired_ticket_is_rejected_and_reissued(build_engine, clock):
    engine = build_engine()
    request = _req("fs.delete", {"path": "a.txt"}, "L3")
    first = engine.decide(request)
    engine.approve(first.approval_ticket, "alice")
    clock.advance(901)

    decision = engine.decide(request, approval_ticket=first.approval_ticket)
    assert decision.effect == "require_approval"
    assert "approval_failed:expired" in decision.obligations


def test_denied_ticket_cannot_be_used(build_engine):
    engine = build_engine()
    request = _req("fs.delete", {"path": "a.txt"}, "L3")
    ticket = engine.decide(request).approval_ticket
    engine.deny(ticket, "bob", "不允许删除")
    decision = engine.decide(request, approval_ticket=ticket)
    assert decision.effect == "require_approval"
    assert "approval_failed:denied" in decision.obligations
