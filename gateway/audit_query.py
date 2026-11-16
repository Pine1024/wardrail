"""审计查询 CLI（M9）。

    python3 -m gateway audit query --audit audit.jsonl [--actor a] [--day YYYY-MM-DD]
                                    [--effect allow|deny|require_approval]
                                    [--rule-id r] [--event e] [--limit n]
                                    [--out out.jsonl]

按 actor / UTC 日 / effect / 规则 / 事件类型过滤审计链，输出命中的完整记录
（JSONL，与源链逐字段一致）。查询结果用于事后复核，因此**链不完好就拒绝查询**：
与 export 同一原则，不把坏链当证据。

退出码（沿用 M4 语义，无 4——查询不涉及锚定）：
    0  查询完成（含 0 条命中——空结果是有效答案）
    2  输入错误（文件缺失 / JSONL 损坏 / 过滤参数非法）
    3  哈希链损坏（拒绝返回任何记录）

边界：只做本地 JSONL 的确定性过滤，不做检索服务、不做正则/模糊匹配、
不解析 payload 内嵌套字段（actor / effect / rule_id 取 payload 顶层键，
decision 类事件均带这些键）；时间过滤按记录 ts 的 UTC 日期前缀精确匹配。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Iterator

from .audit_cli import (
    EXIT_CHAIN_BROKEN,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    InputError,
    ChainBrokenError,
)

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_EFFECTS = ("allow", "deny", "require_approval")


def _iter_records(path: str | Path) -> Iterator[dict[str, Any]]:
    """逐行解析审计 JSONL，解析错误语义与 audit_cli._recompute 一致。"""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"无法读取审计文件 {file}: {exc}") from exc
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
            if not isinstance(data, dict):
                raise ValueError("记录不是 JSON 对象")
        except (json.JSONDecodeError, ValueError) as exc:
            raise InputError(f"第 {line_no} 行损坏，无法解析: {exc}") from exc
        yield data


def _validate_filters(args: argparse.Namespace) -> None:
    """加载期全量校验过滤参数，非法项一次报全。"""
    problems: list[str] = []
    if args.day and not _DAY_RE.match(args.day):
        problems.append(f"--day 需为 UTC 日期 YYYY-MM-DD，得到 {args.day!r}")
    if args.effect and args.effect not in _EFFECTS:
        problems.append(f"--effect 只接受 {'/'.join(_EFFECTS)}，得到 {args.effect!r}")
    if args.limit is not None and args.limit < 0:
        problems.append(f"--limit 不能为负数，得到 {args.limit}")
    if problems:
        raise InputError("；".join(problems))


def _matches(record: dict[str, Any], args: argparse.Namespace) -> bool:
    payload = record.get("payload") or {}
    if args.actor and payload.get("actor") != args.actor:
        return False
    if args.day and not str(record.get("ts", "")).startswith(args.day):
        return False
    if args.effect and payload.get("effect") != args.effect:
        return False
    if args.rule_id and payload.get("rule_id") != args.rule_id:
        return False
    if args.event and record.get("event") != args.event:
        return False
    return True


def query_records(path: str | Path, args: argparse.Namespace) -> list[dict[str, Any]]:
    """返回按链序排列、过滤后的完整记录（调用方需先验链）。"""
    limit = args.limit
    matched: list[dict[str, Any]] = []
    for record in _iter_records(path):
        if _matches(record, args):
            matched.append(record)
            if limit is not None and len(matched) >= limit:
                break
    return matched


def cmd_query(args: argparse.Namespace) -> int:
    from .audit_cli import _load_chain  # 局部导入避免循环依赖

    try:
        _validate_filters(args)
    except InputError as exc:
        print(f"query: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    try:
        head, total = _load_chain(args.audit, "源审计")
    except ChainBrokenError:
        print("拒绝查询：链不完好的审计不能作为复核依据（先修复或从锚定过的导出件查询）。",
              file=sys.stderr)
        return EXIT_CHAIN_BROKEN
    except InputError:
        # 文件缺失 / JSONL 损坏：输入问题，不是链被改
        return EXIT_INPUT_ERROR

    try:
        matched = query_records(args.audit, args)
    except InputError as exc:
        print(f"query: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    lines = [json.dumps(rec, ensure_ascii=False, sort_keys=True) for rec in matched]
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    elif lines:
        sys.stdout.write("".join(line + "\n" for line in lines))
    print(f"query: {len(matched)}/{total} 条命中（过滤条件已应用），head={head}",
          file=sys.stderr)
    return EXIT_OK


def register_query_subcommand(sub: Any) -> None:
    """把 query 子命令挂到 audit CLI 的子解析器上。"""
    query_cmd = sub.add_parser("query", help="按条件查询审计记录（链完好才允许查询）")
    query_cmd.add_argument("--audit", required=True, help="审计 JSONL 路径")
    query_cmd.add_argument("--actor", default=None, help="按 payload.actor 精确匹配")
    query_cmd.add_argument("--day", default=None, help="按记录 ts 的 UTC 日期（YYYY-MM-DD）过滤")
    query_cmd.add_argument("--effect", default=None, help="按 payload.effect 精确匹配")
    query_cmd.add_argument("--rule-id", default=None, dest="rule_id", help="按 payload.rule_id 精确匹配")
    query_cmd.add_argument("--event", default=None, help="按事件类型精确匹配")
    query_cmd.add_argument("--limit", type=int, default=None, help="最多返回前 N 条命中记录")
    query_cmd.add_argument("--out", default=None, help="结果写入文件；缺省输出到 stdout（JSONL）")
    query_cmd.set_defaults(handler=cmd_query)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="wardrail-audit-query")
    register_query_subcommand(parser.add_subparsers(dest="command", required=True))
    _args = parser.parse_args()
    raise SystemExit(_args.handler(_args))
