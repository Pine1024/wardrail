"""M11：审计取证解释 CLI 的语义测试。

断言的是行为语义（解释字段正确 / 关联规则确定 / 坏链拒绝解释 /
参数校验一次报全 / 指定对象缺失是输入错误 / 确定性），不是"函数返回了某个值"。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gateway.audit import AuditLog
from gateway.audit_cli import main as audit_cli_main

BASE = datetime(2026, 11, 12, 10, 0, 0, tzinfo=timezone.utc)


def _append_decision(log: AuditLog, decision_id: str, *, fingerprint: str | None,
                     actor: str = "agent-1", tool: str = "fs.delete",
                     effect: str = "require_approval", task_id: str = "t1",
                     step: int = 1, rule_id: str | None = "delete-review") -> None:
    log.append("decision", {
        "decision_id": decision_id, "effect": effect, "risk": "L3",
        "rule_id": rule_id, "tool": tool, "actor": actor, "task_id": task_id,
        "step": step, "signals": ["declared:delete"], "obligations": [],
        "policy_hash": "abc123", "fingerprint": fingerprint,
    }, now=BASE)


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    """落盘的审计链：一条 require_approval 决策 + 完整审批闭环 + 干扰事件。

    干扰项：别人的审批事件（不同指纹）、别的票据的签署、别的 actor 的配额事件、
    别的 task 的 tool_result——都不应被关联进来。
    """
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    _append_decision(log, "dec_target0001", fingerprint="fp-target")
    # 与目标决策关联的审批闭环
    log.append("approval_requested", {"ticket": "tk-1", "tool": "fs.delete", "risk": "L3",
                                      "rule_id": "delete-review", "actor": "agent-1",
                                      "task_id": "t1", "step": 1,
                                      "fingerprint": "fp-target"}, now=BASE)
    log.append("approval_signed", {"ticket": "tk-1", "approver": "alice",
                                   "status": "pending", "note": "ok",
                                   "signature_sha256": "sig1"}, now=BASE)
    log.append("approval_granted", {"ticket": "tk-1", "approver": "alice",
                                    "status": "approved", "note": "ok",
                                    "signature_sha256": "sig1"}, now=BASE)
    log.append("approval_consumed", {"ticket": "tk-1", "tool": "fs.delete",
                                     "task_id": "t1", "step": 1,
                                     "fingerprint": "fp-target"}, now=BASE)
    # 干扰：不同指纹的审批事件、别的票据的签署
    log.append("approval_requested", {"ticket": "tk-other", "tool": "fs.read", "risk": "L0",
                                      "rule_id": "read-allow", "actor": "agent-2",
                                      "task_id": "t9", "step": 1,
                                      "fingerprint": "fp-other"}, now=BASE)
    log.append("approval_signed", {"ticket": "tk-other", "approver": "bob",
                                   "status": "approved", "note": "",
                                   "signature_sha256": "sig2"}, now=BASE)
    # 干扰：别的 actor 的配额消耗
    log.append("quota_consume", {"actor": "agent-2", "tool": "fs.delete",
                                 "task_id": "t1", "step": 1, "cost": 0.0,
                                 "steps": 1}, now=BASE)
    # 与目标同 actor+tool+task 的配额消耗
    log.append("quota_consume", {"actor": "agent-1", "tool": "fs.delete",
                                 "task_id": "t1", "step": 1, "cost": 0.0,
                                 "steps": 1}, now=BASE)
    # 干扰：别的 task 的 tool_result；与目标同 task+tool 的 tool_result
    log.append("tool_result", {"task_id": "t9", "tool": "fs.delete", "ok": True}, now=BASE)
    log.append("tool_result", {"task_id": "t1", "tool": "fs.delete", "ok": True}, now=BASE)
    return path


def _stdout_doc(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def _explain(audit_file: Path, *extra: str) -> int:
    return audit_cli_main(["explain", "--audit", str(audit_file), *extra])


# -- 解释语义 ---------------------------------------------------------------

def test_explain_returns_decision_with_rule_and_signals(audit_file: Path, capsys) -> None:
    assert _explain(audit_file, "--decision-id", "dec_target0001") == 0
    doc = _stdout_doc(capsys)
    assert doc["kind"] == "wardrail-audit-explain"
    assert doc["explanation"]["rule_id"] == "delete-review"
    assert doc["explanation"]["effect"] == "require_approval"
    assert doc["explanation"]["risk"] == "L3"
    assert doc["explanation"]["signals"] == ["declared:delete"]
    assert doc["explanation"]["policy_hash"] == "abc123"
    assert doc["decision"]["payload"]["decision_id"] == "dec_target0001"


def test_related_approval_events_correlated_by_fingerprint_and_ticket(
        audit_file: Path, capsys) -> None:
    """审批事件按指纹关联，签署/批准按票据号串联；别人的审批不串进来。"""
    assert _explain(audit_file, "--decision-id", "dec_target0001") == 0
    related = _stdout_doc(capsys)["related"]
    assert [r["payload"]["ticket"] for r in related["approval_requested"]] == ["tk-1"]
    assert [r["payload"]["ticket"] for r in related["approval_signed"]] == ["tk-1"]
    assert [r["payload"]["ticket"] for r in related["approval_granted"]] == ["tk-1"]
    assert [r["payload"]["ticket"] for r in related["approval_consumed"]] == ["tk-1"]


def test_quota_and_tool_result_correlated_by_task_actor_tool(audit_file: Path, capsys) -> None:
    assert _explain(audit_file, "--decision-id", "dec_target0001") == 0
    related = _stdout_doc(capsys)["related"]
    # 配额：只关联同 actor+tool+task 的事件，agent-2 的消耗被排除
    assert [r["payload"]["actor"] for r in related["quota_consume"]] == ["agent-1"]
    # tool_result：只关联同 task_id+tool 的事件，t9 的被排除
    assert [r["payload"]["task_id"] for r in related["tool_result"]] == ["t1"]


def test_seq_selector_selects_decision_event(audit_file: Path, capsys) -> None:
    assert _explain(audit_file, "--seq", "1") == 0
    assert _stdout_doc(capsys)["explanation"]["decision_id"] == "dec_target0001"


def test_seq_pointing_to_non_decision_is_input_error(audit_file: Path, capsys) -> None:
    # 第 2 条是 approval_requested，不是 decision
    assert _explain(audit_file, "--seq", "2") == 2
    assert "decision" in capsys.readouterr().err


def test_decision_id_not_found_is_input_error(audit_file: Path, capsys) -> None:
    assert _explain(audit_file, "--decision-id", "dec_nope") == 2
    assert "dec_nope" in capsys.readouterr().err


# -- 参数加载期校验，错误一次报全 --------------------------------------------

def test_selector_required_exactly_once_all_at_once(audit_file: Path, capsys) -> None:
    assert _explain(audit_file) == 2
    err = capsys.readouterr().err
    assert "--decision-id" in err and "--seq" in err
    assert _explain(audit_file, "--decision-id", "dec_target0001", "--seq", "1") == 2
    err = capsys.readouterr().err
    assert "--decision-id" in err and "--seq" in err


def test_invalid_selector_values_reported_all_at_once(audit_file: Path, capsys) -> None:
    assert _explain(audit_file, "--decision-id", "  ") == 2
    assert "--decision-id" in capsys.readouterr().err
    assert _explain(audit_file, "--seq", "0") == 2
    assert "--seq" in capsys.readouterr().err


# -- 坏链拒绝解释（不把坏链当证据） ------------------------------------------

def test_tampered_chain_rejects_explain(audit_file: Path, capsys) -> None:
    text = audit_file.read_text(encoding="utf-8").splitlines()
    record = json.loads(text[0])
    record["payload"]["effect"] = "allow"
    text[0] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    audit_file.write_text("\n".join(text) + "\n", encoding="utf-8")
    assert _explain(audit_file, "--decision-id", "dec_target0001") == 3
    captured = capsys.readouterr()
    assert captured.out.strip() == ""
    assert "拒绝" in captured.err


def test_broken_sequence_rejects_explain(audit_file: Path) -> None:
    text = audit_file.read_text(encoding="utf-8").splitlines()
    del text[2]  # 抽掉中间一条，序号断裂
    audit_file.write_text("\n".join(text) + "\n", encoding="utf-8")
    assert _explain(audit_file, "--decision-id", "dec_target0001") == 3


# -- 输入错误边界 ------------------------------------------------------------

def test_corrupt_jsonl_is_input_error(tmp_path: Path, capsys) -> None:
    path = tmp_path / "broken.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    assert _explain(path, "--seq", "1") == 2
    assert "损坏" in capsys.readouterr().err


def test_missing_file_is_input_error(tmp_path: Path) -> None:
    assert _explain(tmp_path / "nope.jsonl", "--seq", "1") == 2


def test_empty_chain_is_input_error(tmp_path: Path, capsys) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("", encoding="utf-8")
    assert _explain(path, "--seq", "1") == 2
    assert "decision" in capsys.readouterr().err


# -- 输出形态 ---------------------------------------------------------------

def test_explain_is_deterministic_and_out_file(audit_file: Path, tmp_path: Path, capsys) -> None:
    out1 = tmp_path / "e1.json"
    out2 = tmp_path / "e2.json"
    assert _explain(audit_file, "--decision-id", "dec_target0001", "--out", str(out1)) == 0
    assert _explain(audit_file, "--decision-id", "dec_target0001", "--out", str(out2)) == 0
    assert out1.read_text(encoding="utf-8") == out2.read_text(encoding="utf-8")
    # 写文件时 stdout 不重复输出解释正文
    captured = capsys.readouterr()
    assert captured.out.strip() == ""


def test_explain_works_on_exported_file(audit_file: Path, tmp_path: Path, capsys) -> None:
    """export 出的 JSONL（无 gateway、无策略）同样可出取证解释。"""
    export = tmp_path / "export.jsonl"
    assert audit_cli_main(["export", "--audit", str(audit_file), "--out", str(export)]) == 0
    capsys.readouterr()  # 排掉 export 的摘要输出
    assert _explain(export, "--decision-id", "dec_target0001") == 0
    related = _stdout_doc(capsys)["related"]
    assert len(related["approval_granted"]) == 1


def test_gateway_entry_dispatches_audit_explain(audit_file: Path, capsys) -> None:
    """统一入口 python3 -m gateway audit explain 可达。"""
    from gateway import __main__ as gateway_main
    assert gateway_main.main(["audit", "explain", "--audit", str(audit_file),
                              "--decision-id", "dec_target0001"]) == 0
    assert _stdout_doc(capsys)["explanation"]["decision_id"] == "dec_target0001"
