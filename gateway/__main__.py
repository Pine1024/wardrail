"""wardrail gateway 入口：

    python3 -m gateway --policy gateway/policies/default.json --port 8787   # 起裁决服务
    python3 -m gateway audit export|anchor|verify ...                        # 审计导出/校验（M4）
    python3 -m gateway policytest suite.json                                 # 策略用例集门禁（M7）
    python3 -m gateway policy diff old.json new.json                         # 策略变更对照（M12）

没有参数校验的花活，只有三件事：加载策略、装配内核、起服务。
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
from pathlib import Path

from .approvals import ApprovalStore
from .audit import AuditLog
from .engine import DecisionEngine
from .policy import PolicyError, PolicySet
from .registry import PolicyRegistry
from .risk import RiskClassifier
from .server import make_server


def build_engine(policy_path: str, audit_path: str | None, workspace: str | None, hosts: list[str]) -> DecisionEngine:
    # --policy 既可以是单份策略 JSON，也可以是含 name@version.json + routing.json 的目录（M3）
    target = Path(policy_path)
    if target.is_dir():
        policy = PolicyRegistry.load(target)
    else:
        policy = PolicySet.load(policy_path)
    classifier = RiskClassifier(workspace_root=workspace, allowed_hosts=hosts)
    audit = AuditLog(audit_path)
    return DecisionEngine(
        policy=policy,
        classifier=classifier,
        audit=audit,
        approvals=ApprovalStore(ttl_seconds=int(os.environ.get("WARDRAIL_TTL", "900"))),
    )


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "audit":
        from .audit_cli import main as audit_main
        return audit_main(argv[1:])
    if argv and argv[0] == "policytest":
        from .policytest import main as policytest_main
        return policytest_main(argv[1:])
    if argv and argv[0] == "policy":
        from .policy_diff import main as policy_diff_main
        return policy_diff_main(argv[1:])

    parser = argparse.ArgumentParser(prog="wardrail-gateway", description="wardrail 策略裁决服务")
    parser.add_argument("--policy", default=str(Path(__file__).parent / "policies" / "default.json"),
                        help="策略 JSON 文件，或含 name@version.json + routing.json 的策略目录")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--audit", default=None, help="审计日志路径（JSONL），缺省则仅内存")
    parser.add_argument("--workspace", default=None, help="允许读写的根目录，用于路径越界判定")
    parser.add_argument("--allow-host", action="append", default=[], help="网络访问白名单，可重复")
    parser.add_argument("--token", default=os.environ.get("WARDRAIL_TOKEN"), help="Bearer 令牌，缺省不鉴权")
    args = parser.parse_args(argv)

    try:
        engine = build_engine(args.policy, args.audit, args.workspace, args.allow_host)
    except PolicyError as exc:
        print(f"策略加载失败: {exc}", file=sys.stderr)
        return 2

    server, thread = make_server(engine, host=args.host, port=args.port, token=args.token)
    host, port = server.server_address[:2]
    print(f"wardrail gateway 监听 http://{host}:{port}  策略={engine.policy.name} hash={engine.policy.hash}")

    def _shutdown(signum, frame):  # noqa: ARG001
        # serve_forever 跑在后台线程，这里从主线程调用 shutdown 是安全的
        server.shutdown()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)
    try:
        while thread.is_alive():
            thread.join(timeout=0.5)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
