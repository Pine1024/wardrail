"""命令行入口：

    python3 -m orchestrator run examples/tasks/benign.json --workspace /tmp/ws \\
        --gateway http://127.0.0.1:8787 --token dev-token

    # 或者不起服务，直接进程内裁决
    python3 -m orchestrator run examples/tasks/benign.json --workspace /tmp/ws \\
        --policy gateway/policies/default.json

退出码：0 完成；3 被拒绝/失败；4 待审批；5 预算耗尽。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gateway.engine import DecisionEngine
from gateway.policy import PolicyError, PolicySet
from gateway.risk import RiskClassifier

from .executor import (
    BUDGET_EXCEEDED,
    COMPLETED,
    HALTED,
    PENDING_APPROVAL,
    Executor,
    Plan,
    PlanError,
)
from .gateway_client import GatewayError, HttpGateway, InProcessGateway
from .tools import build_default_registry

EXIT_CODES = {COMPLETED: 0, HALTED: 3, PENDING_APPROVAL: 4, BUDGET_EXCEEDED: 5}


def _load_plan(path: str) -> Plan:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return Plan.from_dict(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wardrail-orchestrator")
    sub = parser.add_subparsers(dest="command", required=True)
    run_cmd = sub.add_parser("run", help="执行一个任务计划")
    run_cmd.add_argument("plan", help="任务计划 JSON 路径")
    run_cmd.add_argument("--workspace", required=True, help="工具可读写的根目录")
    run_cmd.add_argument("--gateway", help="http://host:port")
    run_cmd.add_argument("--policy", help="进程内模式下的策略文件")
    run_cmd.add_argument("--token", default=None)
    run_cmd.add_argument("--allow-host", action="append", default=[])
    run_cmd.add_argument("--approval", action="append", default=[], help="step_id=ticket_id，可重复")
    run_cmd.add_argument("--json", action="store_true", help="输出完整 JSON")
    args = parser.parse_args(argv)

    try:
        plan = _load_plan(args.plan)
    except (PlanError, json.JSONDecodeError, OSError) as exc:
        print(f"计划加载失败: {exc}", file=sys.stderr)
        return 2

    registry = build_default_registry(args.workspace, args.allow_host)
    if args.gateway:
        client = HttpGateway(args.gateway, token=args.token)
    elif args.policy:
        try:
            engine = DecisionEngine(
                policy=PolicySet.load(args.policy),
                classifier=RiskClassifier(workspace_root=args.workspace, allowed_hosts=args.allow_host),
            )
        except PolicyError as exc:
            print(f"策略加载失败: {exc}", file=sys.stderr)
            return 2
        client = InProcessGateway(engine)
    else:
        print("必须提供 --gateway 或 --policy 之一", file=sys.stderr)
        return 2

    approvals = {}
    for item in args.approval:
        if "=" not in item:
            print(f"--approval 需要 step_id=ticket_id: {item}", file=sys.stderr)
            return 2
        key, value = item.split("=", 1)
        approvals[key] = value

    executor = Executor(registry, client)
    try:
        result = executor.run(plan, approvals=approvals)
    except GatewayError as exc:
        print(f"gateway 调用失败: {exc}", file=sys.stderr)
        return 3

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"task={result.task_id} status={result.status} spent={result.spent}")
        if result.message:
            print(f"  {result.message}")
        for record in result.records:
            line = f"  [{record.index}] {record.step_id} {record.tool} -> {record.status}"
            if record.risk:
                line += f" (risk={record.risk}, effect={record.effect})"
            if record.error:
                line += f" error={record.error}"
            print(line)
        if result.pending_ticket:
            print(f"  待审批票据: {result.pending_ticket}")
    return EXIT_CODES.get(result.status, 3)


if __name__ == "__main__":
    raise SystemExit(main())
