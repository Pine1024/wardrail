"""M10：审计日报 CLI 的语义测试。

断言的是行为语义（聚合正确 / 坏链拒绝出报告 / 参数校验一次报全 /
空结果是有效答案 / 确定性），不是"函数返回了某个值"。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gateway.audit import AuditLog
from gateway.audit_cli import main as audit_cli_main


FIXTURE_BASE = datetime(2026, 11, 12, 10, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    """落盘的审计链：决策（两 actor 三种 effect）、quota 超限、tool_result，链完好。

    用显式 now 保证 ts 跨两个 UTC 日，day 过滤可断言。
    """
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    base = FIXTURE_BASE
    next_day = base + timedelta(days=1)
    log.append("decision", {"actor": "agent-1", "tool": "fs.read", "effect": "allow",
                            "rule_id": "read-allow"}, now=base)
    log.append("decision", {"actor": "agent-1", "tool": "fs.delete", "effect": "deny",
                            "rule_id": "delete-deny"}, now=base)
    log.append("decision", {"actor": "agent-2", "tool": "payment.charge", "effect": "deny",
                            "rule_id": "delete-deny"}, now=base)
    log.append("decision", {"actor": "agent-2", "tool": "fs.write", "effect": "require_approval",
                            "rule_id": "write-review"}, now=base)
    log.append("quota_exceeded", {"actor": "agent-1", "tool": "fs.read", "cost": 1.0},
               now=base)
    log.append("tool_result", {"task_id": "t1", "tool": "fs.read", "ok": True}, now=base)
    log.append("tool_result", {"task_id": "t1", "tool": "fs.delete", "ok": False}, now=base)
    log.append("decision", {"actor": "agent-1", "tool": "fs.read", "effect": "allow",
                            "rule_id": "read-allow"}, now=next_day)
    return path


def _stdout_report(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


# -- 聚合语义 ------------------------------------------------------------

def test_report_aggregates_decisions_events_and_actors(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["report", "--audit", str(audit_file)]) == 0
    report = _stdout_report(capsys)
    assert report["kind"] == "wardrail-audit-report"
    assert report["records_in_scope"] == 8
    assert report["decisions"] == {"allow": 2, "deny": 2, "require_approval": 1}
    assert report["events"]["tool_result"] == 2
    assert report["events"]["quota_exceeded"] == 1
    # 按 actor 聚合：agent-1 两个 allow、一个 deny、一次配额超限
    assert report["actors"]["agent-1"] == {
        "total": 3, "allow": 2, "deny": 1, "require_approval": 0, "quota_exceeded": 1,
    }
    assert report["actors"]["agent-2"]["require_approval"] == 1


def test_top_rules_sorted_by_count_then_rule_id(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["report", "--audit", str(audit_file), "--top", "2"]) == 0
    rules = _stdout_report(capsys)["top_rules"]
    # read-allow 2 次 > delete-deny 2 次（按 rule_id 升序决并列）> write-review 1 次
    assert rules == [{"rule_id": "delete-deny", "count": 2},
                     {"rule_id": "read-allow", "count": 2}]
    # top 截断：write-review 被截掉
    assert all(r["rule_id"] != "write-review" for r in rules)


def test_tool_result_counts_strict_ok(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["report", "--audit", str(audit_file)]) == 0
    assert _stdout_report(capsys)["tool_results"] == {"ok": 1, "failed": 1}


def test_report_includes_chain_head(audit_file: Path, capsys) -> None:
    head = AuditLog(audit_file).head
    assert audit_cli_main(["report", "--audit", str(audit_file)]) == 0
    assert _stdout_report(capsys)["head"] == head


# -- 过滤语义 ------------------------------------------------------------

def test_day_filter_scopes_to_that_utc_day(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["report", "--audit", str(audit_file), "--day", "2026-11-12"]) == 0
    report = _stdout_report(capsys)
    assert report["records_in_scope"] == 7  # 次日的第 8 条决策被排除
    assert report["decisions"] == {"allow": 1, "deny": 2, "require_approval": 1}


def test_actor_filter_scopes_and_excludes_actorless_records(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["report", "--audit", str(audit_file), "--actor", "agent-1"]) == 0
    report = _stdout_report(capsys)
    # agent-1 的决策 + 配额超限；tool_result 无 actor，被排除
    assert report["records_in_scope"] == 4
    assert set(report["actors"]) == {"agent-1"}
    assert report["tool_results"] == {"ok": 0, "failed": 0}


def test_combined_filters_narrow_down(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["report", "--audit", str(audit_file),
                           "--actor", "agent-2", "--day", "2026-11-12"]) == 0
    report = _stdout_report(capsys)
    assert report["records_in_scope"] == 2
    assert report["decisions"] == {"allow": 0, "deny": 1, "require_approval": 1}


def test_day_miss_is_exit_zero_with_zero_counts(audit_file: Path, capsys) -> None:
    # 从夹具固定基准日推导"必然未命中"的日期，不依赖墙钟（否则随真实日期漂移会偶发命中夹具日期）
    day = (FIXTURE_BASE - timedelta(days=3)).strftime("%Y-%m-%d")
    assert audit_cli_main(["report", "--audit", str(audit_file), "--day", day]) == 0
    report = _stdout_report(capsys)
    assert report["records_in_scope"] == 0
    assert report["decisions"] == {"allow": 0, "deny": 0, "require_approval": 0}
    assert report["actors"] == {}


# -- 空链是有效答案 --------------------------------------------------------

def test_empty_chain_is_valid(tmp_path: Path, capsys) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    assert audit_cli_main(["report", "--audit", str(path)]) == 0
    report = _stdout_report(capsys)
    assert report["records_in_scope"] == 0
    assert report["head"] == "0" * 64  # GENESIS


# -- 坏链拒绝出报告（不把坏链当证据） ----------------------------------------

def test_tampered_record_rejects_report(audit_file: Path, capsys) -> None:
    """就地篡改一条记录：日报必须退出码 3，且不输出任何报告。"""
    text = audit_file.read_text(encoding="utf-8").splitlines()
    record = json.loads(text[1])
    record["payload"]["effect"] = "allow"  # 把 deny 改成 allow
    text[1] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    audit_file.write_text("\n".join(text) + "\n", encoding="utf-8")

    assert audit_cli_main(["report", "--audit", str(audit_file)]) == 3
    captured = capsys.readouterr()
    assert captured.out.strip() == ""
    assert "拒绝" in captured.err


def test_broken_sequence_rejects_report(audit_file: Path) -> None:
    text = audit_file.read_text(encoding="utf-8").splitlines()
    del text[1]  # 抽掉中间一条，序号断裂
    audit_file.write_text("\n".join(text) + "\n", encoding="utf-8")
    assert audit_cli_main(["report", "--audit", str(audit_file)]) == 3


def test_corrupt_jsonl_is_input_error(tmp_path: Path, capsys) -> None:
    path = tmp_path / "broken.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    assert audit_cli_main(["report", "--audit", str(path)]) == 2
    assert "损坏" in capsys.readouterr().err


def test_missing_file_is_input_error(tmp_path: Path) -> None:
    assert audit_cli_main(["report", "--audit", str(tmp_path / "nope.jsonl")]) == 2


# -- 参数加载期校验，错误一次报全 ------------------------------------------

def test_invalid_filters_reported_all_at_once(audit_file: Path, capsys) -> None:
    code = audit_cli_main(["report", "--audit", str(audit_file),
                           "--day", "20261112", "--top", "-1", "--actor", "  "])
    assert code == 2
    err = capsys.readouterr().err
    assert "--day" in err and "--top" in err and "--actor" in err


# -- 输出形态 ------------------------------------------------------------

def test_out_file_writes_json_report(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "report.json"
    assert audit_cli_main(["report", "--audit", str(audit_file), "--out", str(out)]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == ""  # 写文件时 stdout 不重复输出
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["records_in_scope"] == 8


def test_report_is_deterministic(audit_file: Path, tmp_path: Path) -> None:
    out1 = tmp_path / "r1.json"
    out2 = tmp_path / "r2.json"
    assert audit_cli_main(["report", "--audit", str(audit_file), "--out", str(out1)]) == 0
    assert audit_cli_main(["report", "--audit", str(audit_file), "--out", str(out2)]) == 0
    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")


def test_report_works_on_exported_file(audit_file: Path, tmp_path: Path, capsys) -> None:
    """export 出的 JSONL（无 gateway、无策略）同样可出日报。"""
    export = tmp_path / "export.jsonl"
    assert audit_cli_main(["export", "--audit", str(audit_file), "--out", str(export)]) == 0
    capsys.readouterr()  # 排掉 export 的摘要输出
    assert audit_cli_main(["report", "--audit", str(export), "--actor", "agent-2"]) == 0
    report = _stdout_report(capsys)
    assert report["decisions"]["deny"] == 1
    assert report["decisions"]["require_approval"] == 1


def test_gateway_entry_dispatches_audit_report(audit_file: Path, capsys) -> None:
    """统一入口 python3 -m gateway audit report 可达。"""
    from gateway import __main__ as gateway_main
    assert gateway_main.main(["audit", "report", "--audit", str(audit_file),
                              "--actor", "agent-2"]) == 0
    report = _stdout_report(capsys)
    assert report["decisions"]["deny"] == 1
