"""M4：审计导出与离线校验 CLI 的语义测试。

断言的是行为语义（PASS / 拒绝导出 / 无法证明未被重算 / 链损坏），
不是"函数返回了某个值"。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gateway import __main__ as gateway_main
from gateway.audit import AuditLog
from gateway.audit_cli import main as audit_cli_main


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    """落盘的审计链：3 条记录，链完好。"""
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("decide", {"actor": "agent-1", "tool": "fs.read"})
    log.append("decide", {"actor": "agent-1", "tool": "fs.write"})
    log.append("quota_consume", {"actor": "agent-1", "steps": 1})
    return path


# -- export -> verify 主链路 -------------------------------------------

def test_export_then_verify_pass(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "export.jsonl"
    anchor = tmp_path / "anchor.json"
    assert audit_cli_main(["export", "--audit", str(audit_file),
                           "--out", str(out), "--anchor-out", str(anchor)]) == 0
    assert audit_cli_main(["verify", "--file", str(out), "--anchor", str(anchor)]) == 0
    assert "PASS" in capsys.readouterr().out


def test_anchor_data_is_external_head_fingerprint(audit_file: Path, tmp_path: Path) -> None:
    """锚定文件记录的是 head 指纹，与审计链自身的 head 一致。"""
    out = tmp_path / "export.jsonl"
    anchor = tmp_path / "anchor.json"
    audit_cli_main(["export", "--audit", str(audit_file),
                    "--out", str(out), "--anchor-out", str(anchor)])
    data = json.loads(anchor.read_text(encoding="utf-8"))
    log = AuditLog(audit_file)
    assert data["head"] == log.head
    assert data["count"] == len(log)


# -- "无法证明未被重算"（退出码 4） -------------------------------------

def test_verify_without_anchor_reports_cannot_prove(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "export.jsonl"
    audit_cli_main(["export", "--audit", str(audit_file), "--out", str(out)])
    code = audit_cli_main(["verify", "--file", str(out)])
    assert code == 4
    assert "无法证明未被重算" in capsys.readouterr().err


def test_verify_with_missing_anchor_file_reports_cannot_prove(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "export.jsonl"
    audit_cli_main(["export", "--audit", str(audit_file), "--out", str(out)])
    code = audit_cli_main(["verify", "--file", str(out),
                           "--anchor", str(tmp_path / "nope.json")])
    assert code == 4
    assert "无法证明未被重算" in capsys.readouterr().err


def test_stale_anchor_head_mismatch_reports_cannot_prove(audit_file: Path, tmp_path: Path, capsys) -> None:
    """导出后源链又追加了记录：旧锚定对不上新 head，必须报"无法证明未被重算"。"""
    out = tmp_path / "export.jsonl"
    anchor = tmp_path / "anchor.json"
    audit_cli_main(["export", "--audit", str(audit_file),
                    "--out", str(out), "--anchor-out", str(anchor)])
    AuditLog(audit_file).append("decide", {"actor": "agent-2", "tool": "fs.read"})
    audit_cli_main(["export", "--audit", str(audit_file), "--out", str(out)])
    code = audit_cli_main(["verify", "--file", str(out), "--anchor", str(anchor)])
    assert code == 4
    assert "无法证明未被重算" in capsys.readouterr().err


def test_tampered_anchor_head_reports_cannot_prove(audit_file: Path, tmp_path: Path, capsys) -> None:
    """有人把锚定文件里的 head 换成别的值：格式仍合法，但与链对不上。"""
    out = tmp_path / "export.jsonl"
    anchor = tmp_path / "anchor.json"
    audit_cli_main(["export", "--audit", str(audit_file),
                    "--out", str(out), "--anchor-out", str(anchor)])
    data = json.loads(anchor.read_text(encoding="utf-8"))
    data["head"] = "f" * 64
    anchor.write_text(json.dumps(data), encoding="utf-8")
    code = audit_cli_main(["verify", "--file", str(out), "--anchor", str(anchor)])
    assert code == 4
    assert "无法证明未被重算" in capsys.readouterr().err


# -- 哈希链损坏（退出码 3） ---------------------------------------------

def test_tampered_export_detected_as_broken_chain(audit_file: Path, tmp_path: Path, capsys) -> None:
    """导出文件里就地改一条 payload：重算不通过，报链损坏而不是笼统失败。"""
    out = tmp_path / "export.jsonl"
    anchor = tmp_path / "anchor.json"
    audit_cli_main(["export", "--audit", str(audit_file),
                    "--out", str(out), "--anchor-out", str(anchor)])
    lines = out.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[1])
    record["payload"]["tool"] = "fs.delete"  # 就地篡改
    lines[1] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    code = audit_cli_main(["verify", "--file", str(out), "--anchor", str(anchor)])
    assert code == 3
    assert "哈希不匹配" in capsys.readouterr().err


def test_export_refuses_broken_chain(audit_file: Path, tmp_path: Path, capsys) -> None:
    """源链本身被就地篡改：拒绝导出，不把坏链固化成假证据。"""
    lines = audit_file.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["payload"]["actor"] = "agent-9"
    lines[0] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    audit_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    code = audit_cli_main(["export", "--audit", str(audit_file),
                           "--out", str(tmp_path / "export.jsonl")])
    assert code == 3
    assert "拒绝导出" in capsys.readouterr().err


# -- 输入错误（退出码 2） -----------------------------------------------

def test_corrupt_jsonl_is_input_error(tmp_path: Path, capsys) -> None:
    bad = tmp_path / "bad.jsonl"
    bad.write_text("this is not json\n", encoding="utf-8")
    assert audit_cli_main(["verify", "--file", str(bad)]) == 2
    assert "损坏" in capsys.readouterr().err


def test_missing_file_is_input_error(tmp_path: Path) -> None:
    assert audit_cli_main(["verify", "--file", str(tmp_path / "ghost.jsonl")]) == 2


# -- 离线校验不依赖 AuditLog -------------------------------------------

def test_verify_recomputes_handwritten_chain_without_auditlog(tmp_path: Path, capsys) -> None:
    """手工按哈希链规则写出的 JSONL（不经 AuditLog）也能离线校验——
    这正是"无 gateway、无策略的机器上校验"的语义。"""
    from gateway.audit import _digest

    path = tmp_path / "hand.jsonl"
    prev = "0" * 64
    with path.open("w", encoding="utf-8") as handle:
        for seq, (event, tool) in enumerate([("decide", "fs.read"), ("decide", "fs.write")], 1):
            ts = "2026-01-01T00:00:0%d.000+00:00" % (seq - 1)
            payload = {"actor": "agent-1", "tool": tool}
            digest = _digest(seq, ts, event, payload, prev)
            handle.write(json.dumps({"seq": seq, "ts": ts, "event": event,
                                     "payload": payload, "prev": prev, "hash": digest},
                                    ensure_ascii=False, sort_keys=True) + "\n")
            prev = digest

    anchor = tmp_path / "anchor.json"
    assert audit_cli_main(["anchor", "--audit", str(path), "--anchor-out", str(anchor)]) == 0
    assert audit_cli_main(["verify", "--file", str(path), "--anchor", str(anchor)]) == 0
    assert "PASS" in capsys.readouterr().out


def test_empty_chain_verifies_with_genesis_anchor(tmp_path: Path) -> None:
    audit = tmp_path / "empty.jsonl"
    audit.write_text("", encoding="utf-8")
    anchor = tmp_path / "anchor.json"
    assert audit_cli_main(["anchor", "--audit", str(audit), "--anchor-out", str(anchor)]) == 0
    data = json.loads(anchor.read_text(encoding="utf-8"))
    assert data["head"] == "0" * 64 and data["count"] == 0
    assert audit_cli_main(["verify", "--file", str(audit), "--anchor", str(anchor)]) == 0


# -- 接入 `python3 -m gateway audit ...` --------------------------------

def test_gateway_entry_dispatches_audit_subcommand(audit_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "export.jsonl"
    anchor = tmp_path / "anchor.json"
    assert gateway_main.main(["audit", "export", "--audit", str(audit_file),
                              "--out", str(out), "--anchor-out", str(anchor)]) == 0
    assert gateway_main.main(["audit", "verify", "--file", str(out),
                              "--anchor", str(anchor)]) == 0
