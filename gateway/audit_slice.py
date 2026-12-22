"""审计时间窗切片 CLI（M14）。

    python3 -m gateway audit slice --audit audit.jsonl --from 2026-11-01T00:00:00Z \
                                    --to 2026-11-30T23:59:59Z \
                                    --out slice.jsonl --anchor-out slice-anchor.json

按 UTC 时间窗把审计链切出子链，**重新从 genesis 链接**（seq 重编号为 1..N、
prev 从 GENESIS 起逐条重算 hash），使导出的片段可以脱离原链独立校验：
`audit verify --file slice.jsonl --anchor slice-anchor.json` 能通过。

与 `audit query` 的区别：query 输出原链的散记录（prev/hash 指向原链，不能独立
校验），slice 输出的是自洽的一段，能证明"这一段本身是连续的、没被抽条"。

退出码（沿用 M4 语义）：
    0  切片完成（含 0 条命中的空窗口——空结果是有效答案）
    2  输入错误（文件缺失 / JSONL 损坏 / 时间参数非法）
    3  哈希链损坏（拒绝切片：坏链不能固化成证据）

边界：只做时间窗切片——按记录的 ts（UTC ISO 时间）过滤，`--from`/`--to` 均含边界；
不做按 actor/规则等其它维度的切片（那是 query 的职责）；输出保留原记录的
ts/event/payload，只重写 seq/prev/hash 使其自洽；切片锚点只声明"这个片段
从 genesis 重算是完整的"，不改变原链锚定语义（原链抗重算仍靠运维把 anchor
同步到独立存储，M4 边界不变）；不做跨片段拼回原链的连续性证明。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .audit import GENESIS, _digest
from .audit_cli import (
    EXIT_CHAIN_BROKEN,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    ChainBrokenError,
    InputError,
    _load_chain,
    _write_anchor,
)


def _parse_time(value: str, flag: str) -> datetime:
    """把 ISO 时间字符串解析成带时区的 datetime；无时区按 UTC 处理。"""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise InputError(f"{flag} 需为 ISO 8601 时间（如 2026-11-01T00:00:00Z），得到 {value!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_record_time(ts: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _validate_window(args: argparse.Namespace) -> tuple[datetime | None, datetime | None]:
    """校验时间窗参数，非法项一次报全。"""
    problems: list[str] = []
    start = end = None
    if getattr(args, "from_", None):
        try:
            start = _parse_time(args.from_, "--from")
        except InputError as exc:
            problems.append(str(exc))
    if args.to:
        try:
            end = _parse_time(args.to, "--to")
        except InputError as exc:
            problems.append(str(exc))
    if start is not None and end is not None and start > end:
        problems.append(f"--from 不能晚于 --to（from={args.from_} to={args.to}）")
    if problems:
        raise InputError("；".join(problems))
    return start, end


def _iter_records(path: str | Path) -> list[dict[str, Any]]:
    """读入 JSONL 记录（调用方已用 _load_chain 验证过链完好）。"""
    text = Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def slice_records(path: str | Path, start: datetime | None, end: datetime | None) -> list[dict[str, Any]]:
    """抽出时间窗内的记录，重新从 genesis 链接（seq 1..N，hash 逐条重算）。"""
    out: list[dict[str, Any]] = []
    prev = GENESIS
    seq = 0
    for record in _iter_records(path):
        ts = str(record.get("ts", ""))
        when = _parse_record_time(ts)
        if when is None:
            continue
        if start is not None and when < start:
            continue
        if end is not None and when > end:
            continue
        seq += 1
        event = str(record["event"])
        payload = dict(record.get("payload") or {})
        digest = _digest(seq, ts, event, payload, prev)
        out.append({
            "seq": seq,
            "ts": ts,
            "event": event,
            "payload": payload,
            "prev": prev,
            "hash": digest,
        })
        prev = digest
    return out


def cmd_slice(args: argparse.Namespace) -> int:
    try:
        start, end = _validate_window(args)
    except InputError as exc:
        print(f"slice: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    try:
        _load_chain(args.audit, "源审计")
    except ChainBrokenError:
        print("拒绝切片：坏链不能固化成证据（先修复或从锚定过的导出件切片）。", file=sys.stderr)
        return EXIT_CHAIN_BROKEN
    except InputError:
        return EXIT_INPUT_ERROR

    records = slice_records(args.audit, start, end)
    lines = [json.dumps(rec, ensure_ascii=False, sort_keys=True) for rec in records]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")

    head = records[-1]["hash"] if records else GENESIS
    if args.anchor_out:
        _write_anchor(args.anchor_out, head, len(records))

    if not records:
        print(f"slice: 时间窗内 0 条记录 -> {out}（空切片是有效结果）", file=sys.stderr)
    else:
        print(f"slice: {len(records)} 条记录 -> {out}  head={head}", file=sys.stderr)
    if args.anchor_out:
        print(f"slice: 锚定文件 -> {args.anchor_out}（请存放到独立存储）", file=sys.stderr)
    return EXIT_OK


def register_slice_subcommand(sub: Any) -> None:
    """把 slice 子命令挂到 audit CLI 的子解析器上。"""
    slice_cmd = sub.add_parser("slice", help="按时间窗切出可独立校验的审计子链")
    slice_cmd.add_argument("--audit", required=True, help="源审计 JSONL 路径")
    slice_cmd.add_argument("--from", dest="from_", default=None,
                           help="起始时间（ISO 8601，UTC，含边界）")
    slice_cmd.add_argument("--to", default=None,
                           help="结束时间（ISO 8601，UTC，含边界）；缺省视为到最新")
    slice_cmd.add_argument("--out", required=True, help="切片 JSONL 输出路径")
    slice_cmd.add_argument("--anchor-out", default=None,
                           help="同时写出切片 head 锚定文件（建议存放到独立存储）")
    slice_cmd.set_defaults(handler=cmd_slice)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="wardrail-audit-slice")
    register_slice_subcommand(parser.add_subparsers(dest="command", required=True))
    _args = parser.parse_args()
    raise SystemExit(_args.handler(_args))
