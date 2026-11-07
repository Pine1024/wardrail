"""审批票据的状态机：一次性、绑定指纹、按时过期。"""

from __future__ import annotations

import pytest

from gateway.approvals import ApprovalError, ApprovalStore
from gateway.decide import ActionRequest


def _request(path: str = "a.txt", step: int = 0) -> ActionRequest:
    return ActionRequest(tool="fs.delete", args={"path": path}, task_id="t1", step=step, declared_risk="L3")


@pytest.fixture
def store(clock) -> ApprovalStore:
    return ApprovalStore(ttl_seconds=600, clock=clock)


def test_new_ticket_is_pending(store):
    ticket = store.create(_request(), risk="L3", rule_id="delete")
    assert ticket.status == "pending"
    assert ticket.approvers_required == 1
    assert ticket.summary["risk"] == "L3"
    assert ticket.expires_at > ticket.created_at


def test_single_approver_flow(store):
    ticket = store.create(_request())
    approved = store.approve(ticket.id, "alice", "确认")
    assert approved.status == "approved"
    assert approved.decided_by == "alice"
    ok, why = store.consume(ticket.id, _request().fingerprint)
    assert ok and why == "consumed"
    assert store.get(ticket.id).status == "consumed"


def test_two_person_rule(store):
    ticket = store.create(_request(), approvers_required=2)
    first = store.approve(ticket.id, "alice")
    assert first.status == "pending"
    second = store.approve(ticket.id, "bob")
    assert second.status == "approved"
    assert sorted(second.approvals) == ["alice", "bob"]


def test_duplicate_approver_does_not_count_twice(store):
    ticket = store.create(_request(), approvers_required=2)
    store.approve(ticket.id, "alice")
    again = store.approve(ticket.id, "alice")
    assert again.status == "pending"
    assert again.approvals == ["alice"]


def test_consume_is_single_use(store):
    ticket = store.create(_request())
    store.approve(ticket.id, "alice")
    assert store.consume(ticket.id, _request().fingerprint)[0] is True
    ok, why = store.consume(ticket.id, _request().fingerprint)
    assert ok is False and why == "already_consumed"


def test_consume_rejects_other_action(store):
    ticket = store.create(_request("a.txt"))
    store.approve(ticket.id, "alice")
    ok, why = store.consume(ticket.id, _request("b.txt").fingerprint)
    assert ok is False and why == "fingerprint_mismatch"
    # 指纹不匹配不应消耗票据
    assert store.get(ticket.id).status == "approved"


def test_unapproved_ticket_cannot_be_consumed(store):
    ticket = store.create(_request())
    ok, why = store.consume(ticket.id, _request().fingerprint)
    assert ok is False and why == "not_approved"


def test_unknown_ticket(store):
    ok, why = store.consume("tk_missing", "abc")
    assert ok is False and why == "unknown_ticket"


def test_expiry(store, clock):
    ticket = store.create(_request())
    store.approve(ticket.id, "alice")
    clock.advance(601)
    ok, why = store.consume(ticket.id, _request().fingerprint)
    assert ok is False and why == "expired"
    assert store.get(ticket.id).status == "expired"


def test_cannot_approve_expired_ticket(store, clock):
    ticket = store.create(_request())
    clock.advance(601)
    with pytest.raises(ApprovalError, match="过期"):
        store.approve(ticket.id, "alice")


def test_deny_blocks_consumption(store):
    ticket = store.create(_request())
    store.deny(ticket.id, "bob", "不允许")
    ok, why = store.consume(ticket.id, _request().fingerprint)
    assert ok is False and why == "denied"


def test_cannot_redecide_after_consumption(store):
    ticket = store.create(_request())
    store.approve(ticket.id, "alice")
    store.consume(ticket.id, _request().fingerprint)
    with pytest.raises(ApprovalError, match="不可再审批"):
        store.approve(ticket.id, "carol")


def test_approver_cannot_be_blank(store):
    ticket = store.create(_request())
    with pytest.raises(ApprovalError, match="审批人"):
        store.approve(ticket.id, "  ")


def test_list_pending_excludes_decided(store):
    pending = store.create(_request("a.txt"))
    decided = store.create(_request("b.txt"))
    store.approve(decided.id, "alice")
    ids = [t.id for t in store.list_pending()]
    assert ids == [pending.id]


def test_ticket_serialization_has_no_raw_secrets(store):
    ticket = store.create(ActionRequest(tool="fs.write", args={"path": "a", "content": "x" * 500}, task_id="t", declared_risk="L1"))
    view = ticket.to_dict()
    assert "content" not in view["summary"]
    assert len(view["summary"]["args_preview"]) <= 400
