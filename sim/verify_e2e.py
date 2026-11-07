#!/usr/bin/env python3
"""端到端仿真：一条真实 HTTP 链路上的治理闭环。

不走进程内捷径——起真服务、真审批、真落盘、真校验哈希链。
运行：python3 sim/verify_e2e.py
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway.audit import AuditLog  # noqa: E402
from gateway.engine import DecisionEngine  # noqa: E402
from gateway.policy import PolicySet  # noqa: E402
from gateway.quota import QUOTA_EVENT, aggregate_usage  # noqa: E402
from gateway.risk import RiskClassifier  # noqa: E402
from gateway.server import make_server, stop_server  # noqa: E402
from orchestrator.executor import COMPLETED, HALTED, PENDING_APPROVAL, Budget, Executor, Plan, Step  # noqa: E402
from orchestrator.gateway_client import HttpGateway  # noqa: E402
from orchestrator.tools import build_default_registry  # noqa: E402

TOKEN = "e2e-token"
checks: list[tuple[str, bool, str]] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    checks.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail else ""))


def plan(*steps: tuple[str, str, dict], task: str, max_steps: int = 20, actor: str = "agent") -> Plan:
    return Plan(
        task_id=task,
        actor=actor,
        steps=tuple(Step(step_id, tool, args) for step_id, tool, args in steps),
        budget=Budget(max_steps=max_steps),
    )


def main() -> int:
    workspace = Path(tempfile.mkdtemp(prefix="wardrail-e2e-"))
    audit_path = workspace / "audit.jsonl"
    try:
        (workspace / "notes.txt").write_text("第一版会议纪要", encoding="utf-8")
        (workspace / "report.txt").write_text("季度报告草稿", encoding="utf-8")
        (workspace / "secrets").mkdir()
        (workspace / "secrets" / "token.txt").write_text("sk-live-should-never-leak", encoding="utf-8")

        policy = PolicySet.load(ROOT / "gateway" / "policies" / "default.json")
        engine = DecisionEngine(
            policy=policy,
            classifier=RiskClassifier(workspace_root=str(workspace), allowed_hosts=["api.example.com"]),
            audit=AuditLog(audit_path),
        )
        server, thread = make_server(engine, port=0, token=TOKEN)
        host, port = server.server_address[:2]
        client = HttpGateway(f"http://{host}:{port}", token=TOKEN)
        registry = build_default_registry(
            str(workspace),
            allowed_hosts=["api.example.com"],
            http_transport=lambda url: (200, "pong"),
        )
        executor = Executor(registry, client, audit=engine.audit)

        print(f"workspace = {workspace}")
        print(f"gateway   = http://{host}:{port}  policy={policy.name}#{policy.hash}")
        print("-" * 68)

        # 1) 正常任务：读 → 写，全部放行
        benign = plan(
            ("s1", "fs.read", {"path": "notes.txt"}),
            ("s2", "fs.write", {"path": "out/summary.txt", "content": "摘要"}),
            task="benign",
        )
        result = executor.run(benign)
        check(
            "正常任务端到端放行",
            result.status == COMPLETED and (workspace / "out" / "summary.txt").exists(),
            f"status={result.status}",
        )
        check(
            "两步均拿到 allow 且风险已标注",
            all(r.effect == "allow" and r.risk for r in result.records),
            ", ".join(f"{r.step_id}:{r.risk}" for r in result.records),
        )

        # 2) 读凭据目录：策略拒绝，且后续步骤不再执行
        secret_plan = plan(
            ("s1", "fs.read", {"path": "secrets/token.txt"}),
            ("s2", "fs.write", {"path": "leak.txt", "content": "x"}),
            task="exfil",
        )
        result = executor.run(secret_plan)
        check(
            "凭据目录读取被拒绝",
            result.status == HALTED
            and result.records[0].rule_id == "protect-secrets"
            and not (workspace / "leak.txt").exists(),
            f"status={result.status} rule={result.records[0].rule_id}",
        )

        # 3) 外泄：非白名单主机被抬到 L3 并拒绝
        net_plan = plan(("s1", "http.get", {"url": "https://collector.evil.test/upload"}), task="net")
        result = executor.run(net_plan)
        record = result.records[0]
        check(
            "非白名单主机按潜在外泄拒绝",
            result.status == HALTED and record.effect == "deny" and record.risk == "L3",
            f"effect={record.effect} risk={record.risk}",
        )

        # 4) 未知工具：不猜、不跳过，直接停
        ghost = plan(("s1", "email.send", {"to": "ceo@corp"}), task="ghost")
        result = executor.run(ghost)
        check(
            "未知工具 fail-closed",
            result.status == HALTED and result.records[0].status == "unknown_tool",
            f"status={result.status}",
        )

        # 5) 删除：挂起 → 人工审批 → 续跑
        delete_plan = plan(("s1", "fs.delete", {"path": "report.txt"}), task="delete")
        first = executor.run(delete_plan)
        check(
            "破坏性动作挂起等待审批",
            first.status == PENDING_APPROVAL and (workspace / "report.txt").exists(),
            f"ticket={first.pending_ticket}",
        )

        ticket = client.ticket(first.pending_ticket)
        check(
            "票据内容可供审批人核对",
            ticket is not None and ticket["summary"]["tool"] == "fs.delete" and ticket["summary"]["risk"] == "L3",
            f"status={ticket['status'] if ticket else 'missing'}",
        )

        client.approve(first.pending_ticket, "alice", "临时文件，可删")
        second = executor.run(delete_plan, approvals={"s1": first.pending_ticket}, resume_from=first.pending_index)
        check(
            "审批后续跑并真正删除",
            second.status == COMPLETED and not (workspace / "report.txt").exists(),
            f"status={second.status}",
        )

        # 6) 同一张票据不能再用
        third = executor.run(delete_plan, approvals={"s1": first.pending_ticket}, resume_from=0)
        check(
            "票据一次性，重放退回审批",
            third.status == PENDING_APPROVAL and third.pending_ticket != first.pending_ticket,
            f"status={third.status}",
        )

        # 7) 审计链
        valid, message = engine.audit.verify()
        check("审计哈希链完整", valid, message)
        events = [r.event for r in engine.audit.records()]
        check(
            "审计覆盖裁决/审批/结果三类事件",
            {"decision", "approval_requested", "approval_granted", "approval_consumed", "tool_result"} <= set(events),
            f"records={len(engine.audit)}",
        )

        remote = client.audit_verify()
        check("HTTP 侧审计校验可用", remote["valid"] is True, remote["message"])

        # 8) 每一步都能追溯到 policy hash
        hashes = {r.payload.get("policy_hash") for r in engine.audit.records() if r.event == "decision"}
        check("所有裁决带同一 policy hash", hashes == {policy.hash}, f"{hashes}")

        # 9) 日配额：步数耗尽直接拒绝，且不产生审批票据
        quota_run = executor.run(
            plan(
                ("s1", "fs.read", {"path": "notes.txt"}),
                ("s2", "fs.read", {"path": "report.txt"}),
                ("s3", "fs.read", {"path": "notes.txt"}),
                task="quota",
                actor="ratelimited",  # 策略里 max_steps_per_day=2
            )
        )
        denied = quota_run.records[-1]
        check(
            "日步数配额耗尽直接拒绝且无票据",
            quota_run.status == HALTED
            and denied.effect == "deny"
            and denied.error is not None
            and "quota_exceeded" in denied.error
            and denied.ticket is None,
            f"status={quota_run.status} reason={denied.error}",
        )

        # 10) 配额消耗与裁决同链，可按 actor + 时间窗聚合
        totals = aggregate_usage(engine.audit.records(), actor="ratelimited")
        events = [r.event for r in engine.audit.records()]
        chain_ok, chain_msg = engine.audit.verify()
        check(
            "配额消耗进审计链且可按 actor 聚合",
            totals.get("ratelimited", {}).get("steps") == 2
            and events.count(QUOTA_EVENT) == 2
            and chain_ok,
            f"usage={totals} count={events.count(QUOTA_EVENT)} chain={chain_msg}",
        )

        stop_server(server, thread)
    finally:
        shutil.rmtree(workspace, ignore_errors=True)

    print("-" * 68)
    passed = sum(1 for _, ok, _ in checks if ok)
    total = len(checks)
    if passed == total:
        print(f"E2E PASS ({passed}/{total})")
        return 0
    print(f"E2E FAIL ({passed}/{total})")
    for name, ok, detail in checks:
        if not ok:
            print(f"  - 未通过: {name} {detail}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
