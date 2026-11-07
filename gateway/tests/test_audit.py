"""审计哈希链：能发现就地篡改、能续写、能并发。"""

from __future__ import annotations

import json
import threading

import pytest

from gateway.audit import GENESIS, AuditLog


def test_empty_log_is_valid():
    log = AuditLog()
    assert len(log) == 0
    assert log.head == GENESIS
    assert log.verify() == (True, "链完好，共 0 条")


def test_append_links_records():
    log = AuditLog()
    first = log.append("decision", {"effect": "allow"})
    second = log.append("tool_result", {"ok": True})
    assert first.seq == 1 and second.seq == 2
    assert first.prev == GENESIS
    assert second.prev == first.hash
    assert log.head == second.hash
    assert log.verify()[0] is True


def test_tail_returns_latest_in_order():
    log = AuditLog()
    for index in range(5):
        log.append("e", {"i": index})
    tail = log.tail(2)
    assert [r.payload["i"] for r in tail] == [3, 4]


def test_persistence_and_reload(tmp_path):
    path = tmp_path / "audit.jsonl"
    first = AuditLog(path)
    first.append("decision", {"n": 1})
    first.append("decision", {"n": 2})

    reopened = AuditLog(path)
    assert len(reopened) == 2
    assert reopened.head == first.head
    assert reopened.verify()[0] is True

    reopened.append("decision", {"n": 3})
    assert reopened.verify()[0] is True
    assert [r.seq for r in reopened.records()] == [1, 2, 3]


def test_tampered_payload_is_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("decision", {"effect": "allow"})
    log.append("decision", {"effect": "deny"})

    lines = path.read_text(encoding="utf-8").splitlines()
    record = json.loads(lines[0])
    record["payload"]["effect"] = "deny"  # 把"放行"改成"拒绝"
    lines[0] = json.dumps(record, ensure_ascii=False, sort_keys=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    valid, message = AuditLog(path).verify()
    assert valid is False
    assert "内容被改动" in message


def test_deleted_record_breaks_sequence(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for _ in range(3):
        log.append("decision", {"x": 1})
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")

    valid, message = AuditLog(path).verify()
    assert valid is False
    assert "序号断裂" in message


def test_corrupted_line_raises_on_load(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"seq": 1, "ts": "x"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="损坏"):
        AuditLog(path)


def test_concurrent_appends_keep_chain_valid():
    log = AuditLog()
    errors: list[Exception] = []

    def worker(tag: str) -> None:
        try:
            for index in range(20):
                log.append("decision", {"tag": tag, "i": index})
        except Exception as exc:  # pragma: no cover - 只在并发出错时触发
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(log) == 160
    assert [r.seq for r in log.records()] == list(range(1, 161))
    assert log.verify()[0] is True


def test_empty_event_is_rejected():
    with pytest.raises(ValueError):
        AuditLog().append("", {})
