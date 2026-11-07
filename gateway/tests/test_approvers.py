"""审批人身份与角色（M5）：白名单、动作签名、自审禁止。

测试断言的是治理语义：未登记的批不下来、签名错的批不下来、
发起人批不了自己的动作、审计里留得下身份与签名摘要。
"""

from __future__ import annotations

import http.client
import json
import threading

import pytest

from gateway.approvals import (
    ApprovalStore,
    BadSignatureError,
    SelfApprovalError,
    UnknownApproverError,
)
from gateway.approvers import ApproverRegistry, parse_approvers, signature_message
from gateway.audit import AuditLog
from gateway.decide import ActionRequest
from gateway.engine import DecisionEngine
from gateway.policy import PolicyError, PolicySet
from gateway.server import build_server, stop_server


def _request(actor: str = "agent-7", path: str = "a.txt", step: int = 0) -> ActionRequest:
    return ActionRequest(
        tool="fs.delete", args={"path": path}, actor=actor, task_id="t1", step=step, declared_risk="L3"
    )


APPROVER_CONFIG = {
    "alice": {"secret": "alice-key"},
    "bob": {"secret": "bob-key"},
}


def _store(clock, **kwargs) -> ApprovalStore:
    return ApprovalStore(
        ttl_seconds=600,
        clock=clock,
        approvers=ApproverRegistry(parse_approvers(APPROVER_CONFIG)),
        **kwargs,
    )


# -- 白名单 -----------------------------------------------------------

def test_unregistered_approver_is_rejected(clock):
    store = _store(clock)
    ticket = store.create(_request())
    with pytest.raises(UnknownApproverError, match="未在策略"):
        store.approve(ticket.id, "mallory", note="我是管理员")


def test_unregistered_approver_cannot_deny(clock):
    store = _store(clock)
    ticket = store.create(_request())
    with pytest.raises(UnknownApproverError):
        store.deny(ticket.id, "mallory", reason="不")


def test_registered_approver_with_correct_signature_is_accepted(clock):
    store = _store(clock)
    ticket = store.create(_request())
    sig = store.approvers.signature("alice", ticket.id, "approve", "确认")
    approved = store.approve(ticket.id, "alice", note="确认", signature=sig)
    assert approved.status == "approved"
    ok, why = store.consume(ticket.id, _request().fingerprint)
    assert ok and why == "consumed"


# -- 签名 -------------------------------------------------------------

def test_missing_signature_is_rejected(clock):
    store = _store(clock)
    ticket = store.create(_request())
    with pytest.raises(BadSignatureError, match="签名"):
        store.approve(ticket.id, "alice", note="没带签名")


def test_wrong_signature_is_rejected(clock):
    store = _store(clock)
    ticket = store.create(_request())
    wrong = store.approvers.signature("alice", ticket.id, "approve", "别的备注")
    with pytest.raises(BadSignatureError):
        store.approve(ticket.id, "alice", note="确认", signature=wrong)


def test_signature_is_bound_to_action_and_note(clock):
    """approve 与 deny 的签名不能互相挪用。"""
    store = _store(clock)
    ticket = store.create(_request())
    approve_sig = store.approvers.signature("alice", ticket.id, "approve", "")
    with pytest.raises(BadSignatureError):
        store.deny(ticket.id, "alice", reason="", signature=approve_sig)


def test_signature_is_bound_to_ticket(clock):
    """给票据 A 签的名不能拿去批票据 B。"""
    store = _store(clock)
    first = store.create(_request(path="a.txt"))
    second = store.create(_request(path="b.txt"))
    sig = store.approvers.signature("alice", first.id, "approve", "")
    with pytest.raises(BadSignatureError):
        store.approve(second.id, "alice", signature=sig)


def test_two_person_rule_requires_two_registered_signers(clock):
    store = _store(clock)
    ticket = store.create(_request(), approvers_required=2)
    sig_a = store.approvers.signature("alice", ticket.id, "approve", "")
    first = store.approve(ticket.id, "alice", signature=sig_a)
    assert first.status == "pending"
    # bob 不能拿 alice 的签名冒充第二票
    with pytest.raises(BadSignatureError):
        store.approve(ticket.id, "bob", signature=sig_a)
    sig_b = store.approvers.signature("bob", ticket.id, "approve", "")
    second = store.approve(ticket.id, "bob", signature=sig_b)
    assert second.status == "approved"


# -- 自审禁止 ---------------------------------------------------------

def test_actor_cannot_approve_own_action(clock):
    """发起人 == 审批人时拒绝，无论是否配置白名单。"""
    store = _store(clock)
    ticket = store.create(_request(actor="alice"))
    sig = store.approvers.signature("alice", ticket.id, "approve", "")
    with pytest.raises(SelfApprovalError, match="自审"):
        store.approve(ticket.id, "alice", signature=sig)


def test_actor_cannot_approve_own_action_without_whitelist(clock):
    """未配置白名单时自审禁止依然生效。"""
    store = ApprovalStore(ttl_seconds=600, clock=clock)
    ticket = store.create(_request(actor="alice"))
    with pytest.raises(SelfApprovalError):
        store.approve(ticket.id, "alice")


def test_other_registered_approver_can_approve(clock):
    store = _store(clock)
    ticket = store.create(_request(actor="alice"))
    sig_b = store.approvers.signature("bob", ticket.id, "approve", "")
    approved = store.approve(ticket.id, "bob", signature=sig_b)
    assert approved.status == "approved"


# -- 策略配置 ---------------------------------------------------------

def _policy_dict(approvers) -> dict:
    return {
        "name": "test",
        "default_effect": "deny",
        "review_floor": "L3",
        "risk_ceiling": "L4",
        "approvers": approvers,
        "rules": [
            {"id": "delete", "priority": 200, "effect": "require_approval", "tools": ["fs.delete"]},
        ],
    }


def _engine(clock, approvers=APPROVER_CONFIG):
    policy = PolicySet.from_dict(_policy_dict(approvers))
    return DecisionEngine(policy=policy, audit=AuditLog(), clock=clock, approvals=ApprovalStore(clock=clock))


def test_engine_injects_whitelist_from_policy(clock):
    engine = _engine(clock)
    ticket = engine.decide(_request()).approval_ticket
    with pytest.raises(UnknownApproverError):
        engine.approve(ticket, "mallory")


def test_engine_round_trip_with_signature(clock):
    engine = _engine(clock)
    ticket = engine.decide(_request()).approval_ticket
    sig = engine.approvals.approvers.signature("alice", ticket, "approve", "确认")
    view = engine.approve(ticket, "alice", note="确认", signature=sig)
    assert view["status"] == "approved"
    assert view["signature_digest"]
    replay = engine.decide(_request(), approval_ticket=ticket)
    assert replay.effect == "allow"


def test_engine_audit_records_identity_and_signature_digest(clock):
    engine = _engine(clock)
    ticket = engine.decide(_request()).approval_ticket
    sig = engine.approvals.approvers.signature("alice", ticket, "approve", "确认")
    engine.approve(ticket, "alice", note="确认", signature=sig)
    events = [r for r in engine.audit.records() if r.event in ("approval_granted", "approval_signed")]
    assert events, "审批事件必须进审计链"
    payload = events[-1].payload
    assert payload["approver"] == "alice"
    assert payload["signature_sha256"]
    assert sig not in json.dumps([r.to_dict() for r in engine.audit.records()]), "原始签名不得落审计"


def test_engine_without_approvers_config_keeps_legacy_behavior(clock):
    engine = _engine(clock, approvers={})
    ticket = engine.decide(_request()).approval_ticket
    view = engine.approve(ticket, "alice", note="无需签名")
    assert view["status"] == "approved"


def test_policy_approvers_validation_errors(clock):
    for bad in (
        {"alice": {}},                      # 缺 secret
        {"alice": {"secret": ""}},          # 空 secret
        {"": {"secret": "x"}},              # 空审批人名
        {"alice": {"secret": "x", "role": "admin"}},  # 未知字段
        ["alice"],                          # 不是对象
    ):
        with pytest.raises(PolicyError, match="approvers 非法"):
            PolicySet.from_dict(_policy_dict(bad))


def test_whitelist_survives_engine_with_prebuilt_store(clock):
    """显式传入 ApprovalStore 时，白名单同样按策略注入。"""
    engine = _engine(clock)
    assert engine.approvals.approvers is not None
    assert engine.approvals.approvers.is_registered("alice")


# -- HTTP 语义 --------------------------------------------------------

def _http(server, method, path, payload=None):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=5)
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, (json.loads(data) if data else None)


def test_http_unregistered_approver_is_403(clock):
    engine = _engine(clock)
    server = build_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _, decision = _http(server, "POST", "/v1/decide", {"request": _request().to_dict()})
        ticket = decision["approval_ticket"]
        status, data = _http(server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "mallory"})
        assert status == 403
        assert "白名单" in data["error"]
    finally:
        stop_server(server, thread)


def test_http_wrong_signature_is_401(clock):
    engine = _engine(clock)
    server = build_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _, decision = _http(server, "POST", "/v1/decide", {"request": _request().to_dict()})
        ticket = decision["approval_ticket"]
        status, data = _http(
            server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "alice", "signature": "deadbeef"}
        )
        assert status == 401
        assert "签名" in data["error"]
    finally:
        stop_server(server, thread)


def test_http_self_approval_is_403(clock):
    engine = _engine(clock)
    server = build_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _, decision = _http(server, "POST", "/v1/decide", {"request": _request(actor="alice").to_dict()})
        ticket = decision["approval_ticket"]
        sig = engine.approvals.approvers.signature("alice", ticket, "approve", "")
        status, data = _http(
            server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "alice", "signature": sig}
        )
        assert status == 403
        assert "自审" in data["error"]
    finally:
        stop_server(server, thread)


def test_http_correct_signature_is_200(clock):
    engine = _engine(clock)
    server = build_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _, decision = _http(server, "POST", "/v1/decide", {"request": _request().to_dict()})
        ticket = decision["approval_ticket"]
        sig = engine.approvals.approvers.signature("bob", ticket, "approve", "批")
        status, view = _http(
            server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "bob", "note": "批", "signature": sig}
        )
        assert status == 200 and view["status"] == "approved"
    finally:
        stop_server(server, thread)
