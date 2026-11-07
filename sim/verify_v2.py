#!/usr/bin/env python3
"""v2 语义仿真：不测"能不能跑通"，只测"治理承诺是否真的成立"。

每条 check 对应 ROADMAP M1 里的一个可验证承诺：
    复核升级 / 显式豁免 / 风险上限 / 票据绑定 / 一次性 / 过期 /
    审计篡改可见 / 策略确定性 / 默认拒绝 / 接入层防护 / 失联即停
运行：python3 sim/verify_v2.py
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.approvals import ApprovalStore  # noqa: E402
from gateway.audit import AuditLog  # noqa: E402
from gateway.decide import ActionRequest  # noqa: E402
from gateway.engine import DecisionEngine  # noqa: E402
from gateway.policy import PolicySet  # noqa: E402
from gateway.risk import RiskClassifier  # noqa: E402
from gateway.server import make_server, stop_server  # noqa: E402
from orchestrator.executor import Budget, Executor, HALTED, Plan, Step  # noqa: E402
from orchestrator.gateway_client import GatewayError, HttpGateway, InProcessGateway  # noqa: E402
from orchestrator.tools import build_default_registry  # noqa: E402

checks: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    checks.append((name, bool(condition), detail))
    print(f"[{'PASS' if condition else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


@dataclass
class Clock:
    now: datetime = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def make_engine(rules: list[dict], *, review_floor="L3", ceiling="L4", clock=None, ttl=900, audit=None):
    policy = PolicySet.from_dict(
        {
            "name": "v2",
            "default_effect": "deny",
            "review_floor": review_floor,
            "risk_ceiling": ceiling,
            "rules": rules,
        }
    )
    clock = clock or Clock()
    return DecisionEngine(
        policy=policy,
        classifier=RiskClassifier(),
        audit=audit or AuditLog(),
        approvals=ApprovalStore(ttl_seconds=ttl, clock=clock),
        clock=clock,
    )


def req(tool: str, args: dict, risk: str, step: int = 0) -> ActionRequest:
    return ActionRequest(tool=tool, args=args, task_id="v2", step=step, declared_risk=risk)


class BoomGateway:
    def decide(self, request, approval_ticket=None):
        raise GatewayError("simulated outage")

    def ticket(self, ticket_id):
        return None


def main() -> int:
    print("-" * 68)

    # 1) 规则写 allow，但风险到复核线仍必须人工确认
    engine = make_engine([{"id": "del-allow", "effect": "allow", "tools": ["fs.delete"]}], review_floor="L3")
    decision = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"))
    check(
        "allow 规则在复核线上升级为审批",
        decision.effect == "require_approval" and "escalated_review" in decision.obligations,
        f"effect={decision.effect} obligations={list(decision.obligations)}",
    )

    # 2) 显式豁免必须写在策略里，不能靠"参数好看"
    engine = make_engine(
        [{"id": "del-allow", "effect": "allow", "tools": ["fs.delete"], "bypass_review": True}], review_floor="L3"
    )
    decision = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"))
    check(
        "bypass_review 是唯一豁免通道",
        decision.effect == "allow" and "escalated_review" not in decision.obligations,
        f"effect={decision.effect}",
    )

    # 3) 风险上限高于规则优先级：审批也救不回来
    engine = make_engine(
        [{"id": "del-allow", "priority": 999, "effect": "allow", "tools": ["fs.delete"]}],
        review_floor="L2",
        ceiling="L2",
    )
    decision = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"))
    check(
        "超过风险上限的动作不可审批",
        decision.effect == "deny" and decision.approval_ticket is None,
        f"effect={decision.effect} reason={decision.reason}",
    )

    # 4) 票据绑定具体动作，换参数即失效
    engine = make_engine([{"id": "del", "effect": "require_approval", "tools": ["fs.delete"]}])
    approved = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"))
    engine.approve(approved.approval_ticket, "alice")
    moved = engine.decide(req("fs.delete", {"path": "b.txt"}, "L3"), approval_ticket=approved.approval_ticket)
    check(
        "票据不能挪用给另一个动作",
        moved.effect == "require_approval" and any("fingerprint_mismatch" in o for o in moved.obligations),
        f"obligations={list(moved.obligations)}",
    )

    # 5) 一次性
    same = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"), approval_ticket=approved.approval_ticket)
    replay = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"), approval_ticket=approved.approval_ticket)
    check(
        "票据只放行一次",
        same.effect == "allow" and replay.effect == "require_approval",
        f"first={same.effect} replay={replay.effect}",
    )

    # 6) 过期
    clock = Clock()
    engine = make_engine([{"id": "del", "effect": "require_approval", "tools": ["fs.delete"]}], clock=clock, ttl=60)
    ticket = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3")).approval_ticket
    engine.approve(ticket, "alice")
    clock.advance(61)
    expired = engine.decide(req("fs.delete", {"path": "a.txt"}, "L3"), approval_ticket=ticket)
    check(
        "过期票据按未批准处理",
        expired.effect == "require_approval" and any("expired" in o for o in expired.obligations),
        f"obligations={list(expired.obligations)}",
    )

    # 7) 两人会签：一个人点两次不算数
    engine = make_engine([{"id": "pay", "effect": "require_approval", "tools": ["payment.charge"], "approvers_required": 2}])
    ticket = engine.decide(req("payment.charge", {"amount": 10}, "L4")).approval_ticket
    engine.approve(ticket, "alice")
    engine.approve(ticket, "alice")
    half = engine.decide(req("payment.charge", {"amount": 10}, "L4"), approval_ticket=ticket)
    engine.approve(ticket, "bob")
    full = engine.decide(req("payment.charge", {"amount": 10}, "L4"), approval_ticket=ticket)
    check(
        "两人会签需两个不同审批人",
        half.effect == "require_approval" and full.effect == "allow",
        f"half={half.effect} full={full.effect}",
    )

    # 8) 默认拒绝
    engine = make_engine([{"id": "read", "effect": "allow", "tools": ["fs.read"]}])
    decision = engine.decide(req("db.drop", {}, "L3"))
    check("未命中规则即拒绝", decision.effect == "deny" and decision.rule_id is None, decision.reason)

    # 9) 策略求值确定性：规则顺序不影响结果
    rules_a = [
        {"id": "b-rule", "priority": 100, "effect": "deny", "tools": ["fs.*"]},
        {"id": "a-rule", "priority": 100, "effect": "allow", "tools": ["fs.read"]},
    ]
    left = make_engine(rules_a).decide(req("fs.read", {"path": "x"}, "L0"))
    right = make_engine(list(reversed(rules_a))).decide(req("fs.read", {"path": "x"}, "L0"))
    check(
        "同优先级按 id 定序，与书写顺序无关",
        left.rule_id == right.rule_id == "a-rule",
        f"{left.rule_id} == {right.rule_id}",
    )

    # 10) 审计篡改可见
    workspace = Path(tempfile.mkdtemp(prefix="wardrail-v2-"))
    try:
        audit_path = workspace / "audit.jsonl"
        log = AuditLog(audit_path)
        log.append("decision", {"effect": "allow"})
        log.append("decision", {"effect": "deny"})
        lines = audit_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["payload"]["effect"] = "deny"
        lines[0] = json.dumps(record, ensure_ascii=False, sort_keys=True)
        audit_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        valid, message = AuditLog(audit_path).verify()
        check("审计就地篡改可被发现", valid is False and "内容被改动" in message, message)

        # 11) 执行器在策略服务失联时停手
        registry = build_default_registry(str(workspace), allowed_hosts=[])
        executor = Executor(registry, BoomGateway())
        run = executor.run(
            Plan(task_id="outage", steps=(Step("s1", "fs.write", {"path": "x.txt", "content": "x"}),), budget=Budget())
        )
        check(
            "策略服务失联即停（fail-closed）",
            run.status == HALTED and not (workspace / "x.txt").exists(),
            f"status={run.status}",
        )

        # 12) 接入层：鉴权 / 非法 JSON / 超大请求体
        engine = DecisionEngine(
            policy=PolicySet.from_dict(
                {"rules": [{"id": "read", "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L0"}]}
            ),
            classifier=RiskClassifier(),
            audit=AuditLog(),
        )
        server, thread = make_server(engine, port=0, token="v2-token")
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}"

        import http.client

        def raw_call(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection(host, port, timeout=5)
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            payload = resp.read()
            conn.close()
            return resp.status, payload

        status_noauth, _ = raw_call("GET", "/v1/health")
        status_auth, _ = raw_call("GET", "/v1/health", headers={"Authorization": "Bearer v2-token"})
        status_bad, _ = raw_call(
            "POST", "/v1/decide", body=b"{oops", headers={"Authorization": "Bearer v2-token", "Content-Type": "application/json"}
        )
        status_big, _ = raw_call(
            "POST",
            "/v1/decide",
            body=b"",
            headers={"Authorization": "Bearer v2-token", "Content-Length": str(2 * 1024 * 1024)},
        )
        check("无令牌请求被拒", status_noauth == 401 and status_auth == 200, f"{status_noauth}/{status_auth}")
        check("非法 JSON 与超大请求体被拒", status_bad == 400 and status_big == 413, f"{status_bad}/{status_big}")

        client = HttpGateway(base, token="v2-token")
        allow = client.decide(req("fs.read", {"path": "x"}, "L0"))
        deny = client.decide(req("fs.write", {"path": "x", "content": "y"}, "L1"))
        check(
            "HTTP 与进程内裁决一致（allow/deny 双通道）",
            allow.effect == "allow" and deny.effect == "deny",
            f"allow={allow.effect} deny={deny.effect}",
        )
        stop_server(server, thread)
    finally:
        shutil.rmtree(workspace, ignore_errors=True)

    print("-" * 68)
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    if passed == total:
        print(f"V2 PASS ({passed}/{total})")
        return 0
    print(f"V2 FAIL ({passed}/{total})")
    for name, ok, detail in checks:
        if not ok:
            print(f"  - 未通过: {name} {detail}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
