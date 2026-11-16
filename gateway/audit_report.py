"""审计日报 CLI（M10）。

    python3 -m gateway audit report --audit audit.jsonl [--day YYYY-MM-DD] [--actor a]
                                    [--top n] [--out report.json]

对一条**完好的**审计链按范围聚合输出摘要：事件类型分布、决策 effect 分布、
按 actor 的聚合（含 quota_exceeded）、Top 命中规则、tool_result 成败计数。
与 M9 query 互补：query 是"过滤明细"，report 是"聚合摘要"——都是事后复核的
离线工具，因此共用同一原则：**链不完好就拒绝出报告**（不把坏链当证据）。

退出码（沿用 M4/M9 语义，无 4——日报不涉及锚定）：
    0  报告生成（含空链 / 0 条在范围内——空结果是有效答案）
    2  输入错误（文件缺失 / JSONL 损坏 / 参数非法）
    3  哈希链损坏（拒绝生成任何报告）

边界：只做本地确定性聚合，不做实时监控、不做推送/告警、不做图表；
聚合键只取 payload 顶层字段（actor / effect / rule_id），不解析嵌套结构；
`tool_result` 的成败按 payload.ok 严格为 True 计成功，其余计失败；
--actor 过滤会排除 payload 无 actor 的记录（如 tool_result）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from .audit_cli import (
    EXIT_CHAIN_BROKEN,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    InputError,
    ChainBrokenError,
)

REPORT_KIND = "wardrail-audit-report"
REPORT_VERSION = 1

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EFFECTS = ("allow", "deny", "require_approval")


def _validate_filters(args: argparse.Namespace) -> None:
    """加载期全量校验参数，非法项一次报全。"""
    problems: list[str] = []
    if args.day and not _DAY_RE.match(args.day):
        problems.append(f"--day 需为 UTC 日期 YYYY-MM-DD，得到 {args.day!r}")
    if args.actor is not None and not args.actor.strip():
        problems.append("--actor 不能为空白字符串")
    if args.top < 0:
        problems.append(f"--top 不能为负数，得到 {args.top}")
    if problems:
        raise InputError("；".join(problems))


def _in_scope(record: dict[str, Any], args: argparse.Namespace) -> bool:
    payload = record.get("payload") or {}
    if args.day and not str(record.get("ts", "")).startswith(args.day):
        return False
    if args.actor is not None and payload.get("actor") != args.actor:
        return False
    return True


def build_report(
    records: list[dict[str, Any]],
    head: str,
    args: argparse.Namespace,
) -> dict[str, Any]:
    """对在范围内的记录做确定性聚合。聚合键只取 payload 顶层字段。"""
    events: Counter[str] = Counter()
    decisions: Counter[str] = Counter()
    actors: dict[str, Counter[str]] = {}
    rules: Counter[str] = Counter()
    tool_results: Counter[str] = Counter()

    for record in records:
        event = str(record.get("event", ""))
        payload = record.get("payload") or {}
        events[event] += 1
        actor = payload.get("actor")
        effect = payload.get("effect")
        if actor is not None and effect in _EFFECTS:
            decisions[effect] += 1
            per_actor = actors.setdefault(actor, Counter())
            per_actor["total"] += 1
            per_actor[effect] += 1
            rule_id = payload.get("rule_id")
            if rule_id is not None:
                rules[str(rule_id)] += 1
        if event == "quota_exceeded" and actor is not None:
            actors.setdefault(actor, Counter())["quota_exceeded"] += 1
        if event == "tool_result":
            tool_results["ok" if payload.get("ok") is True else "failed"] += 1

    return {
        "kind": REPORT_KIND,
        "version": REPORT_VERSION,
        "head": head,
        "records_in_scope": len(records),
        "filters": {"day": args.day, "actor": args.actor},
        "events": dict(sorted(events.items())),
        "decisions": {effect: decisions.get(effect, 0) for effect in _EFFECTS},
        "actors": {
            actor: {
                "total": counter.get("total", 0),
                "allow": counter.get("allow", 0),
                "deny": counter.get("deny", 0),
                "require_approval": counter.get("require_approval", 0),
                "quota_exceeded": counter.get("quota_exceeded", 0),
            }
            for actor, counter in sorted(actors.items())
        },
        "top_rules": [
            {"rule_id": rule_id, "count": count}
            for rule_id, count in sorted(rules.items(), key=lambda kv: (-kv[1], kv[0]))[: args.top]
        ],
        "tool_results": {"ok": tool_results.get("ok", 0), "failed": tool_results.get("failed", 0)},
    }


def cmd_report(args: argparse.Namespace) -> int:
    from .audit_cli import _load_chain  # 局部导入避免循环依赖
    from .audit_query import _iter_records  # 与 query 共用同一解析语义

    try:
        _validate_filters(args)
    except InputError as exc:
        print(f"report: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    try:
        head, _total = _load_chain(args.audit, "源审计")
    except ChainBrokenError:
        print("拒绝出报告：链不完好的审计不能作为复核依据（先修复或从锚定过的导出件出报告）。",
              file=sys.stderr)
        return EXIT_CHAIN_BROKEN
    except InputError:
        # 文件缺失 / JSONL 损坏：输入问题，不是链被改
        return EXIT_INPUT_ERROR

    try:
        in_scope = [record for record in _iter_records(args.audit) if _in_scope(record, args)]
    except InputError as exc:
        print(f"report: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    report = build_report(in_scope, head, args)
    text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    print(f"report: {len(in_scope)} 条记录在范围内（过滤条件已应用），head={head}",
          file=sys.stderr)
    return EXIT_OK


def register_report_subcommand(sub: Any) -> None:
    """把 report 子命令挂到 audit CLI 的子解析器上。"""
    report_cmd = sub.add_parser("report", help="按范围聚合审计链，输出摘要报告（链完好才允许）")
    report_cmd.add_argument("--audit", required=True, help="审计 JSONL 路径")
    report_cmd.add_argument("--day", default=None, help="只统计记录 ts 的 UTC 日期（YYYY-MM-DD）")
    report_cmd.add_argument("--actor", default=None, help="只统计 payload.actor 精确匹配的记录")
    report_cmd.add_argument("--top", type=int, default=5, help="Top 命中规则条数（默认 5，非负）")
    report_cmd.add_argument("--out", default=None, help="报告写入文件；缺省输出到 stdout（JSON）")
    report_cmd.set_defaults(handler=cmd_report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="wardrail-audit-report")
    register_report_subcommand(parser.add_subparsers(dest="command", required=True))
    _args = parser.parse_args()
    raise SystemExit(_args.handler(_args))
