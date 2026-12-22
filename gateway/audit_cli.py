"""审计导出与离线校验 CLI（M4）+ 审计查询（M9）。

    python3 -m gateway audit export --audit audit.jsonl --out export.jsonl --anchor-out anchor.json
    python3 -m gateway audit anchor --audit audit.jsonl --anchor-out anchor.json
    python3 -m gateway audit verify --file export.jsonl --anchor anchor.json
    python3 -m gateway audit query --audit audit.jsonl --actor agent-1 --day 2026-11-13

退出码：
    0  校验通过（链完好且锚定一致）
    2  输入错误（文件缺失 / JSONL 损坏 / 参数非法）
    3  哈希链损坏（重算不通过）
    4  链完好但**无法证明未被重算**（未提供锚定 / 锚定缺失或损坏 / head 或 count 不匹配）

verify 只用 stdlib 重算哈希链：不需要起 gateway 服务，也不需要策略文件，
导出的 JSONL 拷到任何一台有 Python 的机器上都能校验。

边界（哈希链 ≠ 防篡改存储）：
锚定文件只是"某个时刻 head 是 X"的一张纸条。它能发现**就地改写后重算**，
前提是纸条本身存放在别处且可信——锚定存在同一台机器同一账号下，
有写权限的一方照样可以连纸条一起重写。真正的抗抵赖靠运维把 anchor 文件
同步到独立存储（WORM / 对象存储 / 另一台机器），wardrail 不代管。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audit import GENESIS, _digest

ANCHOR_KIND = "wardrail-audit-anchor"
ANCHOR_VERSION = 1

# 退出码语义
EXIT_OK = 0
EXIT_INPUT_ERROR = 2
EXIT_CHAIN_BROKEN = 3
EXIT_CANNOT_PROVE = 4


class InputError(Exception):
    """文件缺失、JSONL 损坏等输入问题。"""


class ChainBrokenError(Exception):
    """哈希链重算不通过。"""


def _recompute(path: str | Path) -> tuple[str, int]:
    """从零重算 JSONL 哈希链，不经过 AuditLog。

    返回 (head 哈希, 记录数)。任何一步对不上都抛 ChainBrokenError / InputError。
    """
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"无法读取审计文件 {file}: {exc}") from exc

    prev = GENESIS
    count = 0
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
            seq = int(data["seq"])
            ts = str(data["ts"])
            event = str(data["event"])
            payload: dict[str, Any] = dict(data.get("payload") or {})
            rec_prev = str(data["prev"])
            rec_hash = str(data["hash"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise InputError(f"第 {line_no} 行损坏，无法解析: {exc}") from exc
        count += 1
        if seq != count:
            raise ChainBrokenError(f"序号断裂：第 {count} 条记录 seq={seq}（第 {line_no} 行）")
        if rec_prev != prev:
            raise ChainBrokenError(f"链接断裂：seq={seq} 的 prev 不匹配（第 {line_no} 行）")
        expected = _digest(seq, ts, event, payload, rec_prev)
        if expected != rec_hash:
            raise ChainBrokenError(f"内容被改动：seq={seq} 的哈希不匹配（第 {line_no} 行）")
        prev = rec_hash
    return prev, count


def _write_anchor(path: str | Path, head: str, count: int) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    anchor = {
        "kind": ANCHOR_KIND,
        "version": ANCHOR_VERSION,
        "head": head,
        "count": count,
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
    }
    target.write_text(json.dumps(anchor, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")


def _read_anchor(path: str | Path) -> dict[str, Any]:
    file = Path(path)
    try:
        raw = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"锚定文件不存在或不可读 {file}: {exc}") from exc
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("锚定内容不是 JSON 对象")
        return data
    except (json.JSONDecodeError, ValueError) as exc:
        raise InputError(f"锚定文件损坏 {file}: {exc}") from exc


def _load_chain(path: str | Path, what: str) -> tuple[str, int]:
    """重算并归一错误：链损坏 -> exit 3，输入问题 -> exit 2。"""
    try:
        return _recompute(path)
    except ChainBrokenError as exc:
        print(f"{what}校验失败：{exc}", file=sys.stderr)
        raise
    except InputError as exc:
        print(f"{what}：{exc}", file=sys.stderr)
        raise


def cmd_export(args: argparse.Namespace) -> int:
    try:
        head, count = _load_chain(args.audit, "源审计")
    except (ChainBrokenError, InputError):
        print("拒绝导出：只有在链完好时才允许导出，否则会把坏链固化成假证据。",
              file=sys.stderr)
        return EXIT_CHAIN_BROKEN
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(Path(args.audit).read_text(encoding="utf-8"), encoding="utf-8")
    if args.anchor_out:
        _write_anchor(args.anchor_out, head, count)
    print(f"export: {count} 条记录 -> {out}  head={head}")
    if args.anchor_out:
        print(f"export: 锚定文件 -> {args.anchor_out}（请存放到独立存储）")
    return EXIT_OK


def cmd_anchor(args: argparse.Namespace) -> int:
    try:
        head, count = _load_chain(args.audit, "源审计")
    except (ChainBrokenError, InputError):
        return EXIT_CHAIN_BROKEN
    _write_anchor(args.anchor_out, head, count)
    print(f"anchor: count={count} head={head} -> {args.anchor_out}")
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    try:
        head, count = _recompute(args.file)
    except ChainBrokenError as exc:
        print(f"verify: 哈希链损坏：{exc}", file=sys.stderr)
        return EXIT_CHAIN_BROKEN
    except InputError as exc:
        print(f"verify: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    if not args.anchor:
        print(f"verify: 链完好（{count} 条，head={head}），但未提供锚定文件："
              f"无法证明未被重算。", file=sys.stderr)
        return EXIT_CANNOT_PROVE

    try:
        data = _read_anchor(args.anchor)
    except InputError as exc:
        print(f"verify: {exc}：无法证明未被重算。", file=sys.stderr)
        return EXIT_CANNOT_PROVE

    if data.get("kind") != ANCHOR_KIND or int(data.get("version", 0)) != ANCHOR_VERSION:
        print(f"verify: 锚定文件格式不认识（kind={data.get('kind')!r}）：无法证明未被重算。",
              file=sys.stderr)
        return EXIT_CANNOT_PROVE
    if data.get("head") != head or int(data.get("count", -1)) != count:
        print(f"verify: 锚定不匹配：锚定 head={data.get('head')} count={data.get('count')}，"
              f"实际 head={head} count={count}。审计可能被整体重算：无法证明未被重算。",
              file=sys.stderr)
        return EXIT_CANNOT_PROVE

    print(f"verify: PASS 链完好且与锚定一致（{count} 条，head={head}）")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wardrail-audit",
                                     description="wardrail 审计导出与离线校验")
    sub = parser.add_subparsers(dest="command", required=True)

    export_cmd = sub.add_parser("export", help="导出审计 JSONL（链完好才允许导出）")
    export_cmd.add_argument("--audit", required=True, help="源审计 JSONL 路径")
    export_cmd.add_argument("--out", required=True, help="导出 JSONL 路径")
    export_cmd.add_argument("--anchor-out", default=None,
                            help="同时写出 head 锚定文件（建议存放到独立存储）")

    anchor_cmd = sub.add_parser("anchor", help="只写 head 锚定文件，不导出记录")
    anchor_cmd.add_argument("--audit", required=True, help="源审计 JSONL 路径")
    anchor_cmd.add_argument("--anchor-out", required=True, help="锚定文件输出路径")

    verify_cmd = sub.add_parser("verify", help="离线校验导出的审计 JSONL")
    verify_cmd.add_argument("--file", required=True, help="待校验的审计 JSONL 路径")
    verify_cmd.add_argument("--anchor", default=None,
                            help="head 锚定文件；缺省时报'无法证明未被重算'（退出码 4）")

    # M9：审计查询（实现见 audit_query.py）
    from .audit_query import register_query_subcommand
    register_query_subcommand(sub)

    # M10：审计日报（实现见 audit_report.py）
    from .audit_report import register_report_subcommand
    register_report_subcommand(sub)

    # M11：审计取证解释（实现见 audit_explain.py）
    from .audit_explain import register_explain_subcommand
    register_explain_subcommand(sub)

    # M14：审计时间窗切片（实现见 audit_slice.py）
    from .audit_slice import register_slice_subcommand
    register_slice_subcommand(sub)

    args = parser.parse_args(argv)
    if args.command == "query":
        # M9：query 子命令实现在 audit_query.py，这里只负责挂载
        from .audit_query import cmd_query
        return cmd_query(args)
    if args.command == "report":
        # M10：report 子命令实现在 audit_report.py，这里只负责挂载
        from .audit_report import cmd_report
        return cmd_report(args)
    if args.command == "explain":
        # M11：explain 子命令实现在 audit_explain.py，这里只负责挂载
        from .audit_explain import cmd_explain
        return cmd_explain(args)
    if args.command == "slice":
        # M14：slice 子命令实现在 audit_slice.py，这里只负责挂载
        from .audit_slice import cmd_slice
        return cmd_slice(args)
    handlers = {"export": cmd_export, "anchor": cmd_anchor, "verify": cmd_verify}
    return handlers[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
