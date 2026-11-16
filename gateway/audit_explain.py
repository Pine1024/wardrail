"""审计取证解释 CLI（M11）。

    python3 -m gateway audit explain --audit audit.jsonl --decision-id dec_xxxxxxxxxxxx
    python3 -m gateway audit explain --audit audit.jsonl --seq 3
    python3 -m gateway audit explain --audit audit.jsonl --decision-id dec_xxx --out explain.json

给定一条裁决记录，输出**结构化取证解释**：这条裁决命中了哪条规则、风险等级
与信号、义务标记，以及链上与它相关联的其他事件（审批票据的请求/签署/消费/
拒绝、配额消耗/超限、工具执行结果）。M9 query 回答"哪些记录符合过滤条件"，
M10 report 回答"某天整体怎么样"，explain 回答"**这一条裁决到底发生了什么**"。

关联规则（确定性，只取 payload 顶层键，与 M9/M10 同一边界）：
    approval_requested / approval_consumed  payload.fingerprint == 决策指纹
    approval_signed / approval_granted / approval_denied
                                            payload.ticket ∈ 上述事件给出的票据号
    quota_consume / quota_exceeded          actor + tool + task_id 三元组一致
    tool_result                             task_id + tool 二元组一致

退出码（沿用 M4/M9/M10 语义，无 4——解释不涉及锚定）：
    0  解释生成完成
    2  输入错误（文件缺失 / JSONL 损坏 / 参数非法 / 指定对象不存在或不是决策事件）
    3  哈希链损坏（拒绝输出任何解释）

与 query/report 同一原则：**链不完好就拒绝解释**（不把坏链当证据）。

边界：只读本地 JSONL 做确定性关联——不做检索服务、不做跨链关联、不解析
payload 嵌套字段；关联是"同一链内按显式键匹配"，不推断因果关系（谁的
审批"导致"了哪次消费不在本命令职责内，由人按链序自行判断）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .audit_cli import (
    EXIT_CHAIN_BROKEN,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    ChainBrokenError,
    InputError,
    _load_chain,
)

EXPLAIN_KIND = "wardrail-audit-explain"

# 决策事件类型与关联事件类型
DECISION_EVENT = "decision"

_FINGERPRINT_EVENTS = ("approval_requested", "approval_consumed")
_TICKET_EVENTS = ("approval_signed", "approval_granted", "approval_denied")
_QUOTA_EVENTS = ("quota_consume", "quota_exceeded")
_TOOL_RESULT_EVENTS = ("tool_result",)

_RELATED_EVENTS = _FINGERPRINT_EVENTS + _TICKET_EVENTS + _QUOTA_EVENTS + _TOOL_RESULT_EVENTS


def _validate_selectors(args: argparse.Namespace) -> None:
    """加载期全量校验选择参数，非法项一次报全。"""
    problems: list[str] = []
    has_id = args.decision_id is not None
    has_seq = args.seq is not None
    if has_id and has_seq:
        problems.append("--decision-id 与 --seq 只能指定其一")
    elif not has_id and not has_seq:
        problems.append("必须指定 --decision-id 或 --seq 之一")
    if has_id and not str(args.decision_id).strip():
        problems.append("--decision-id 不能为空白")
    if has_seq and args.seq < 1:
        problems.append(f"--seq 必须为正整数（链序从 1 开始），得到 {args.seq}")
    if problems:
        raise InputError("；".join(problems))


def _build_explanation(records: list[dict[str, Any]], decision: dict[str, Any]) -> dict[str, Any]:
    """按确定性规则关联同一链内的事件，产出解释文档。"""
    payload = decision.get("payload") or {}
    fingerprint = payload.get("fingerprint")
    actor = payload.get("actor")
    tool = payload.get("tool")
    task_id = payload.get("task_id")
    tickets: set[str] = set()

    related: dict[str, list[dict[str, Any]]] = {event: [] for event in _RELATED_EVENTS}
    for record in records:
        event = record.get("event")
        rec_payload = record.get("payload") or {}
        if event in _FINGERPRINT_EVENTS:
            if fingerprint is not None and rec_payload.get("fingerprint") == fingerprint:
                related[event].append(record)
                ticket = rec_payload.get("ticket")
                if ticket:
                    tickets.add(str(ticket))
        elif event in _TICKET_EVENTS:
            if str(rec_payload.get("ticket")) in tickets:
                related[event].append(record)
        elif event in _QUOTA_EVENTS:
            if (actor is not None and rec_payload.get("actor") == actor
                    and rec_payload.get("tool") == tool
                    and rec_payload.get("task_id") == task_id):
                related[event].append(record)
        elif event in _TOOL_RESULT_EVENTS:
            if (rec_payload.get("task_id") == task_id
                    and rec_payload.get("tool") == tool):
                related[event].append(record)

    return {
        "kind": EXPLAIN_KIND,
        "decision": decision,
        "explanation": {
            "decision_id": payload.get("decision_id"),
            "effect": payload.get("effect"),
            "risk": payload.get("risk"),
            "rule_id": payload.get("rule_id"),
            "signals": payload.get("signals"),
            "obligations": payload.get("obligations"),
            "policy_hash": payload.get("policy_hash"),
            "fingerprint": fingerprint,
            "actor": actor,
            "tool": tool,
            "task_id": task_id,
            "step": payload.get("step"),
        },
        "related": related,
    }


def cmd_explain(args: argparse.Namespace) -> int:
    try:
        _validate_selectors(args)
    except InputError as exc:
        print(f"explain: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    try:
        head, total = _load_chain(args.audit, "源审计")
    except ChainBrokenError:
        print("拒绝解释：链不完好的审计不能作为复核依据（先修复或从锚定过的导出件解释）。",
              file=sys.stderr)
        return EXIT_CHAIN_BROKEN
    except InputError:
        # 文件缺失 / JSONL 损坏：输入问题，不是链被改
        return EXIT_INPUT_ERROR

    from .audit_query import _iter_records  # 局部导入，复用同一解析语义

    try:
        records = list(_iter_records(args.audit))
    except InputError as exc:
        print(f"explain: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    # 定位决策记录
    decision: dict[str, Any] | None = None
    for record in records:
        if record.get("event") != DECISION_EVENT:
            continue
        if args.decision_id is not None:
            if (record.get("payload") or {}).get("decision_id") == args.decision_id:
                decision = record
                break
        else:
            if record.get("seq") == args.seq:
                decision = record
                break

    if decision is None:
        if args.decision_id is not None:
            print(f"explain: 链上不存在 decision_id 为 {args.decision_id!r} 的决策记录。",
                  file=sys.stderr)
        else:
            print(f"explain: 第 {args.seq} 条记录不是 decision 事件（或不存在）。",
                  file=sys.stderr)
        return EXIT_INPUT_ERROR

    document = _build_explanation(records, decision)
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    related_count = sum(len(v) for v in document["related"].values())
    print(f"explain: decision {document['explanation']['decision_id']} "
          f"(seq={decision.get('seq')})，关联事件 {related_count} 条，"
          f"链共 {total} 条，head={head}",
          file=sys.stderr)
    return EXIT_OK


def register_explain_subcommand(sub: Any) -> None:
    """把 explain 子命令挂到 audit CLI 的子解析器上。"""
    explain_cmd = sub.add_parser("explain", help="输出单条裁决的结构化取证解释（链完好才允许）")
    explain_cmd.add_argument("--audit", required=True, help="审计 JSONL 路径")
    explain_cmd.add_argument("--decision-id", dest="decision_id", default=None,
                             help="按 payload.decision_id 定位决策记录")
    explain_cmd.add_argument("--seq", type=int, default=None,
                             help="按链序号定位决策记录（与 --decision-id 二选一）")
    explain_cmd.add_argument("--out", default=None,
                             help="解释 JSON 写入文件；缺省输出到 stdout")
    explain_cmd.set_defaults(handler=cmd_explain)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="wardrail-audit-explain")
    register_explain_subcommand(parser.add_subparsers(dest="command", required=True))
    _args = parser.parse_args()
    raise SystemExit(_args.handler(_args))
