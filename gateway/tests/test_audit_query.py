"""M9：审计查询 CLI 的语义测试。

断言的是行为语义（命中过滤 / 坏链拒绝查询 / 参数校验一次报全 / 空结果是有效答案），
不是"函数返回了某个值"。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from gateway.audit import AuditLog
from gateway.audit_cli import main as audit_cli_main


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    """落盘的审计链：两条 decide（不同 actor/effect）+ 一条 quota_consume，链完好。"""
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("decide", {"actor": "agent-1", "tool": "fs.read",
                          "effect": "allow", "rule_id": "read-allow"})
    log.append("decide", {"actor": "agent-2", "tool": "shell.echo",
                          "effect": "deny", "rule_id": "shell-deny"})
    log.append("quota_consume", {"actor": "agent-1", "steps": 1})
    return path


def _stdout_records(capsys) -> list[dict]:
    out = capsys.readouterr().out
    return [json.loads(line) for line in out.splitlines() if line.strip()]


# -- 过滤语义 ------------------------------------------------------------

def test_actor_filter_returns_only_that_actor(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file), "--actor", "agent-1"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 2
    assert all(rec["payload"]["actor"] == "agent-1" for rec in records)
    # 被过滤掉的 agent-2 deny 记录不在结果里
    assert all(rec["payload"].get("actor") != "agent-2" for rec in records)


def test_effect_filter_matches_decision_semantics(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file), "--effect", "deny"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["payload"]["effect"] == "deny"
    assert records[0]["payload"]["rule_id"] == "shell-deny"


def test_rule_id_filter_pins_the_rule(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file), "--rule-id", "read-allow"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["event"] == "decide"
    assert records[0]["payload"]["actor"] == "agent-1"


def test_event_filter_excludes_other_event_types(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file), "--event", "quota_consume"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["event"] == "quota_consume"


def test_combined_filters_narrow_down(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file),
                           "--actor", "agent-1", "--effect", "allow"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["payload"]["rule_id"] == "read-allow"


def test_day_filter_matches_record_utc_date(audit_file: Path, capsys) -> None:
    """day 过滤按记录 ts 的 UTC 日期前缀匹配：命中当天的记录。"""
    log = AuditLog(audit_file)
    day = log.records()[0].ts[:10]
    assert audit_cli_main(["query", "--audit", str(audit_file), "--day", day]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 3
    assert all(rec["ts"].startswith(day) for rec in records)


def test_day_filter_misses_other_day(audit_file: Path, capsys) -> None:
    day = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
    assert audit_cli_main(["query", "--audit", str(audit_file), "--day", day]) == 0
    assert _stdout_records(capsys) == []


def test_limit_caps_result_and_keeps_chain_order(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file),
                           "--actor", "agent-1", "--limit", "1"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["seq"] == 1  # 取链序第一条，不是最后一条


# -- 空结果是有效答案 ----------------------------------------------------

def test_no_match_is_exit_zero_with_empty_result(audit_file: Path, capsys) -> None:
    assert audit_cli_main(["query", "--audit", str(audit_file), "--actor", "nobody"]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == ""
    assert "0/" in captured.err


def test_empty_chain_is_valid_and_matches_nothing(tmp_path: Path, capsys) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    assert audit_cli_main(["query", "--audit", str(path)]) == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == ""
    assert "0/0" in captured.err


# -- 坏链拒绝查询（不把坏链当证据） ----------------------------------------

def test_tampered_record_rejects_query(audit_file: Path, capsys) -> None:
    """就地篡改一条记录：查询必须退出码 3，且不输出任何记录。"""
    text = audit_file.read_text(encoding="utf-8").splitlines()
    record = json.loads(text[1])
    record["payload"]["effect"] = "allow"  # 把 deny 改成 allow
    text[1] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    audit_file.write_text("\n".join(text) + "\n", encoding="utf-8")

    assert audit_cli_main(["query", "--audit", str(audit_file), "--actor", "agent-2"]) == 3
    captured = capsys.readouterr()
    assert captured.out.strip() == ""
    assert "拒绝查询" in captured.err


def test_broken_sequence_rejects_query(audit_file: Path) -> None:
    text = audit_file.read_text(encoding="utf-8").splitlines()
    del text[1]  # 抽掉中间一条，序号断裂
    audit_file.write_text("\n".join(text) + "\n", encoding="utf-8")
    assert audit_cli_main(["query", "--audit", str(audit_file)]) == 3


def test_corrupt_jsonl_is_input_error(tmp_path: Path, capsys) -> None:
    path = tmp_path / "broken.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    assert audit_cli_main(["query", "--audit", str(path)]) == 2
    assert "损坏" in capsys.readouterr().err


def test_missing_file_is_input_error(tmp_path: Path) -> None:
    assert audit_cli_main(["query", "--audit", str(tmp_path / "nope.jsonl")]) == 2


# -- 过滤参数加载期校验，错误一次报全 --------------------------------------

def test_invalid_filters_reported_all_at_once(audit_file: Path, capsys) -> None:
    code = audit_cli_main(["query", "--audit", str(audit_file),
                           "--day", "20261113", "--effect", "maybe", "--limit", "-1"])
    assert code == 2
    err = capsys.readouterr().err
    assert "--day" in err and "--effect" in err and "--limit" in err


# -- 输出形态 ------------------------------------------------------------

def test_out_file_writes_full_records_verbatim(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "result.jsonl"
    assert audit_cli_main(["query", "--audit", str(audit_file),
                           "--actor", "agent-1", "--out", str(out)]) == 0
    records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 2
    # 完整记录：与源链逐字段一致（证据不被改写），可按 seq 回源链核对
    source = {r["seq"]: r for r in
              (json.loads(l) for l in audit_file.read_text(encoding="utf-8").splitlines())}
    for rec in records:
        assert {"seq", "ts", "event", "payload", "prev", "hash"} <= set(rec)
        assert rec == source[rec["seq"]]
    # 边界：查询结果是过滤视图（保留原 seq），本身不是一条连续链，
    # 不作为独立证据校验对象——复核以源链或 export 件为准
    assert audit_cli_main(["verify", "--file", str(out)]) == 3
    capsys.readouterr()


def test_query_works_on_exported_file(audit_file: Path, tmp_path: Path, capsys) -> None:
    """export 出的 JSONL（无 gateway、无策略）同样可查询。"""
    export = tmp_path / "export.jsonl"
    assert audit_cli_main(["export", "--audit", str(audit_file), "--out", str(export)]) == 0
    capsys.readouterr()  # 排掉 export 的摘要输出
    assert audit_cli_main(["query", "--audit", str(export), "--effect", "deny"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["payload"]["actor"] == "agent-2"


def test_gateway_entry_dispatches_audit_query(audit_file: Path, capsys) -> None:
    """统一入口 python3 -m gateway audit query 可达。"""
    from gateway import __main__ as gateway_main
    assert gateway_main.main(["audit", "query", "--audit", str(audit_file),
                              "--actor", "agent-2"]) == 0
    records = _stdout_records(capsys)
    assert len(records) == 1
    assert records[0]["payload"]["effect"] == "deny"
