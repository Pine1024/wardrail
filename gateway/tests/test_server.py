"""HTTP 接入层：状态码语义、鉴权、请求体上限。

一条约定必须被测试锁死：**200 不等于放行**，只有 decision.effect=="allow" 才是。
"""

from __future__ import annotations

import http.client
import json
import threading

import pytest

from gateway.server import build_server, stop_server


def call(server, method, path, payload=None, token=None, raw=None, content_length=None, headers=None):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=5)
    body = raw if raw is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
    hdrs = {"Content-Type": "application/json"}
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    if content_length is not None:
        hdrs["Content-Length"] = str(content_length)
    hdrs.update(headers or {})
    conn.request(method, path, body=body, headers=hdrs)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response.status, (json.loads(data) if data else None)


@pytest.fixture
def live(build_engine):
    engine = build_engine()
    server = build_server(engine, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server, engine
    stop_server(server, thread)


def test_health_exposes_policy_hash(live):
    server, engine = live
    status, data = call(server, "GET", "/v1/health")
    assert status == 200
    assert data["status"] == "ok"
    assert data["policy"]["hash"] == engine.policy.hash
    assert data["audit"]["count"] == 0


def test_decide_returns_allow(live):
    server, _ = live
    status, data = call(
        server, "POST", "/v1/decide",
        {"request": {"tool": "fs.read", "args": {"path": "a.txt"}, "task_id": "t", "step": 0, "declared_risk": "L0"}},
    )
    assert status == 200
    assert data["effect"] == "allow"
    assert data["risk"] == "L0"


def test_decide_returns_deny_for_unmatched_tool(live):
    server, _ = live
    status, data = call(server, "POST", "/v1/decide", {"request": {"tool": "shell.rm", "args": {}, "declared_risk": "L3"}})
    assert status == 200  # 裁决完成，不是"执行成功"
    assert data["effect"] == "deny"


def test_approval_round_trip_over_http(live):
    server, _ = live
    _, decision = call(
        server, "POST", "/v1/decide",
        {"request": {"tool": "fs.delete", "args": {"path": "a.txt"}, "task_id": "t", "step": 1, "declared_risk": "L3"}},
    )
    assert decision["effect"] == "require_approval"
    ticket = decision["approval_ticket"]

    status, approved = call(server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "alice"})
    assert status == 200 and approved["status"] == "approved"

    _, replay = call(
        server, "POST", "/v1/decide",
        {
            "request": {"tool": "fs.delete", "args": {"path": "a.txt"}, "task_id": "t", "step": 1, "declared_risk": "L3"},
            "approval_ticket": ticket,
        },
    )
    assert replay["effect"] == "allow"


def test_requires_token_when_configured(build_engine):
    engine = build_engine()
    server = build_server(engine, port=0, token="s3cret")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, data = call(server, "GET", "/v1/health")
        assert status == 401
        assert "error" in data
        status, _ = call(server, "GET", "/v1/health", token="wrong")
        assert status == 401
        status, _ = call(server, "GET", "/v1/health", token="s3cret")
        assert status == 200
    finally:
        stop_server(server, thread)


def test_invalid_json_is_400(live):
    server, _ = live
    status, data = call(server, "POST", "/v1/decide", raw=b"{oops")
    assert status == 400
    assert "JSON" in data["error"]


def test_missing_tool_is_400(live):
    server, _ = live
    status, data = call(server, "POST", "/v1/decide", {"request": {"args": {}}})
    assert status == 400


def test_unknown_path_is_404(live):
    server, _ = live
    status, _ = call(server, "GET", "/v1/nope")
    assert status == 404


def test_oversized_body_is_413(live):
    server, _ = live
    status, data = call(server, "POST", "/v1/decide", content_length=2 * 1024 * 1024)
    assert status == 413
    assert "上限" in data["error"]


def test_unknown_ticket_is_404(live):
    server, _ = live
    status, _ = call(server, "GET", "/v1/approvals/tk_missing")
    assert status == 404


def test_double_approve_is_409(live):
    server, _ = live
    _, decision = call(
        server, "POST", "/v1/decide",
        {"request": {"tool": "fs.delete", "args": {"path": "a.txt"}, "task_id": "t", "step": 0, "declared_risk": "L3"}},
    )
    ticket = decision["approval_ticket"]
    assert call(server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "alice"})[0] == 200
    status, data = call(server, "POST", f"/v1/approvals/{ticket}/approve", {"approver": "bob"})
    assert status == 409
    assert "不可再审批" in data["error"]


def test_audit_verify_endpoint(live):
    server, _ = live
    call(server, "POST", "/v1/decide", {"request": {"tool": "fs.read", "args": {"path": "a.txt"}, "declared_risk": "L0"}})
    status, data = call(server, "GET", "/v1/audit/verify")
    assert status == 200
    assert data["valid"] is True
    assert data["count"] >= 1


def test_audit_tail_respects_limit(live):
    server, _ = live
    for index in range(3):
        call(
            server, "POST", "/v1/decide",
            {"request": {"tool": "fs.read", "args": {"path": f"{index}.txt"}, "step": index, "declared_risk": "L0"}},
        )
    status, data = call(server, "GET", "/v1/audit/tail?n=2")
    assert status == 200
    assert len(data["records"]) == 2
    assert data["records"][-1]["seq"] > data["records"][0]["seq"]
