"""M14：审计时间窗切片 CLI 的语义测试。

断言的是行为语义（切片重链/可独立校验/空窗口/坏链拒切片/参数校验/锚定/确定性/入口可达），
不是"函数返回了某个值"。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from gateway.audit import GENESIS, AuditLog, _digest
from gateway.audit_cli import main as audit_cli_main
from gateway.audit_slice import cmd_slice


def _ts(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def audit_file(tmp_path: Path) -> Path:
    """落盘审计链：11-05 / 11-15 / 11-25 三条（跨三个月度窗口）。"""
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("decide", {"actor": "agent-1", "tool": "fs.read", "effect": "allow",
                          "rule_id": "read-allow"}, now=_ts(5))
    log.append("decide", {"actor": "agent-2", "tool": "shell.echo", "effect": "deny",
                          "rule_id": "shell-deny"}, now=_ts(15))
    log.append("quota_consume", {"actor": "agent-1", "steps": 1}, now=_ts(25))
    return path


def _records(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# -- 1. 切片从 genesis 重链 -------------------------------------------------

def test_slice_relinks_from_genesis(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "slice.jsonl"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-11-01T00:00:00Z", "--to", "2026-11-30T23:59:59Z",
                         "--out", str(out)])
    assert rc == 0
    records = _records(out)
    assert len(records) == 3
    # seq 重编号为 1..N，prev 从 GENESIS 起逐条重新链接，hash 用 _digest 重算
    prev = GENESIS
    for i, rec in enumerate(records, 1):
        assert rec["seq"] == i
        assert rec["prev"] == prev
        expected = _digest(i, rec["ts"], rec["event"], rec["payload"], rec["prev"])
        assert rec["hash"] == expected
        prev = rec["hash"]


def test_slice_windows_filter_by_time(audit_file: Path, tmp_path: Path) -> None:
    """11-01 到 11-20 窗口：只含 11-05 与 11-15 两条，不含 11-25。"""
    out = tmp_path / "slice.jsonl"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-11-01T00:00:00Z", "--to", "2026-11-20T23:59:59Z",
                         "--out", str(out)])
    assert rc == 0
    records = _records(out)
    assert len(records) == 2
    assert [r["payload"]["actor"] for r in records] == ["agent-1", "agent-2"]
    # 重编号 + 从 GENESIS 重新链接
    assert [r["seq"] for r in records] == [1, 2]
    assert records[0]["prev"] == GENESIS
    # 11-25 的 quota_consume 不在窗口内
    assert all(r["event"] != "quota_consume" for r in records)


# -- 2. 切片可独立校验（不依赖原链） ----------------------------------------

def test_slice_verifies_standalone(audit_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "slice.jsonl"
    anchor = tmp_path / "slice-anchor.json"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-11-01T00:00:00Z", "--to", "2026-11-30T23:59:59Z",
                         "--out", str(out), "--anchor-out", str(anchor)])
    assert rc == 0
    # 用 verify 独立校验切片（不提供原审计文件）
    rc_v = audit_cli_main(["verify", "--file", str(out), "--anchor", str(anchor)])
    assert rc_v == 0


# -- 3. 空窗口是有效答案 ---------------------------------------------------

def test_empty_window_yields_empty_slice(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "empty.jsonl"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-12-01T00:00:00Z", "--to", "2026-12-31T23:59:59Z",
                         "--out", str(out)])
    assert rc == 0
    assert out.read_text(encoding="utf-8") == ""
    err = capsys.readouterr().err
    assert "0 条" in err or "空切片" in err


# -- 4. 坏链拒绝切片 -------------------------------------------------------

def test_refuses_to_slice_broken_chain(audit_file: Path, tmp_path: Path) -> None:
    # 就地篡改：改一条 payload 的 actor 但不重算 hash -> 链坏
    lines = audit_file.read_text(encoding="utf-8").splitlines()
    broken = []
    for line in lines:
        rec = json.loads(line)
        if rec["payload"].get("actor") == "agent-2":
            rec["payload"]["actor"] = "tampered"
            line = json.dumps(rec, ensure_ascii=False, sort_keys=True)
        broken.append(line)
    audit_file.write_text("\n".join(broken) + "\n", encoding="utf-8")

    out = tmp_path / "slice.jsonl"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-11-01T00:00:00Z",
                         "--out", str(out)])
    assert rc == 3
    assert not out.exists() or out.read_text(encoding="utf-8") == ""


# -- 5. 参数校验一次报全 & 缺 --to 视为到最新 -------------------------------

def test_bad_window_is_input_error(audit_file: Path, tmp_path: Path, capsys) -> None:
    out = tmp_path / "x.jsonl"
    # 非 ISO 格式
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "not-a-time", "--out", str(out)])
    assert rc == 2
    # from > to
    rc2 = audit_cli_main(["slice", "--audit", str(audit_file),
                          "--from", "2026-11-30T00:00:00Z", "--to", "2026-11-01T00:00:00Z",
                          "--out", str(out)])
    assert rc2 == 2


def test_open_ended_to_slice(audit_file: Path, tmp_path: Path) -> None:
    """缺 --to 视为到最新：11-20 之后还有 11-25，应包含进去。"""
    out = tmp_path / "open.jsonl"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-11-20T00:00:00Z", "--out", str(out)])
    assert rc == 0
    records = _records(out)
    assert len(records) == 1
    assert records[0]["event"] == "quota_consume"


# -- 6. 锚定文件与尾部一致 -------------------------------------------------

def test_slice_anchor_matches_tail(audit_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "slice.jsonl"
    anchor = tmp_path / "anchor.json"
    rc = audit_cli_main(["slice", "--audit", str(audit_file),
                         "--from", "2026-11-01T00:00:00Z", "--out", str(out),
                         "--anchor-out", str(anchor)])
    assert rc == 0
    data = json.loads(anchor.read_text(encoding="utf-8"))
    records = _records(out)
    assert data["kind"] == "wardrail-audit-anchor"
    assert data["count"] == len(records)
    assert data["head"] == records[-1]["hash"]


# -- 7. 确定性 -------------------------------------------------------------

def test_slice_is_deterministic_bytes(audit_file: Path, tmp_path: Path) -> None:
    out1, out2 = tmp_path / "a.jsonl", tmp_path / "b.jsonl"
    args = ["slice", "--audit", str(audit_file),
            "--from", "2026-11-01T00:00:00Z", "--to", "2026-11-30T23:59:59Z"]
    assert audit_cli_main(args + ["--out", str(out1)]) == 0
    assert audit_cli_main(args + ["--out", str(out2)]) == 0
    assert out1.read_bytes() == out2.read_bytes()


# -- 8. 统一入口可达 -------------------------------------------------------

def test_gateway_entry_dispatches_audit_slice(audit_file: Path, tmp_path: Path) -> None:
    """python3 -m gateway audit slice 走 __main__ 分发可达。"""
    import subprocess
    import sys

    out = tmp_path / "via_entry.jsonl"
    proc = subprocess.run(
        [sys.executable, "-m", "gateway", "audit", "slice",
         "--audit", str(audit_file),
         "--from", "2026-11-01T00:00:00Z", "--to", "2026-11-30T23:59:59Z",
         "--out", str(out)],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert len(_records(out)) == 3
