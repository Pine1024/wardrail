"""HTTP 客户端与进程内客户端的行为一致性。"""

from __future__ import annotations

import threading

import pytest

from gateway.server import build_server, stop_server
from orchestrator.gateway_client import GatewayError, HttpGateway


@pytest.fixture
def live(env):
    server = build_server(env.engine, port=0, token="tok")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    yield HttpGateway(f"http://{host}:{port}", token="tok")
    stop_server(server, thread)


def test_health(live, env):
    data = live.health()
    assert data["policy"]["hash"] == env.engine.policy.hash


def test_decide_matches_in_process(env, live):
    from gateway.decide import ActionRequest

    request = ActionRequest(tool="fs.read", args={"path": "a.txt"}, task_id="t", step=0, declared_risk="L0")
    local = env.gateway.decide(request)
    remote = live.decide(request)
    assert (local.effect, local.risk, local.rule_id) == (remote.effect, remote.risk, remote.rule_id)


def test_approval_flow_over_http(env, live):
    from gateway.decide import ActionRequest

    request = ActionRequest(tool="fs.delete", args={"path": "a.txt"}, task_id="t", step=0, declared_risk="L3")
    decision = live.decide(request)
    assert decision.effect == "require_approval"
    live.approve(decision.approval_ticket, "alice")
    assert live.decide(request, approval_ticket=decision.approval_ticket).effect == "allow"


def test_ticket_lookup(live):
    assert live.ticket("tk_missing") is None


def test_wrong_token_raises(env):
    server = build_server(env.engine, port=0, token="right")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        client = HttpGateway(f"http://{host}:{port}", token="wrong")
        with pytest.raises(GatewayError, match="401"):
            client.health()
    finally:
        stop_server(server, thread)


def test_unreachable_gateway_raises():
    client = HttpGateway("http://127.0.0.1:1", timeout=0.5)
    with pytest.raises(GatewayError, match="不可达"):
        client.health()
