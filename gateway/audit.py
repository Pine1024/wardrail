"""审计日志：仅追加（append-only）的哈希链。

每条记录都带上前一条的哈希，任一条被就地修改都会让后续校验失败。
这是**证据链**，不是**防篡改存储**：有写权限的一方可以重算整条链。
真正的抗抵赖需要外部锚定（定期把 head 哈希发到别处），列为 M5。
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .decide import canonical_json, sha256_hex

GENESIS = "0" * 64


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    ts: str
    event: str
    payload: Mapping[str, Any]
    prev: str
    hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "ts": self.ts,
            "event": self.event,
            "payload": dict(self.payload),
            "prev": self.prev,
            "hash": self.hash,
        }


def _digest(seq: int, ts: str, event: str, payload: Mapping[str, Any], prev: str) -> str:
    body = canonical_json({"seq": seq, "ts": ts, "event": event, "payload": dict(payload)})
    return sha256_hex(prev + body)


class AuditLog:
    """线程安全的哈希链日志。path=None 时只在内存中保留。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._records: list[AuditRecord] = []
        if self.path and self.path.exists():
            self._load()

    # -- 内部 ---------------------------------------------------------
    def _load(self) -> None:
        assert self.path is not None
        for line_no, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                data = json.loads(line)
                self._records.append(
                    AuditRecord(
                        seq=int(data["seq"]),
                        ts=str(data["ts"]),
                        event=str(data["event"]),
                        payload=dict(data.get("payload") or {}),
                        prev=str(data["prev"]),
                        hash=str(data["hash"]),
                    )
                )
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                raise ValueError(f"审计日志第 {line_no} 行损坏: {exc}") from exc

    @property
    def head(self) -> str:
        with self._lock:
            return self._records[-1].hash if self._records else GENESIS

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    # -- 写入 ---------------------------------------------------------
    def append(
        self,
        event: str,
        payload: Mapping[str, Any] | None = None,
        now: datetime | None = None,
    ) -> AuditRecord:
        if not event:
            raise ValueError("event 不能为空")
        payload = dict(payload or {})
        with self._lock:
            prev = self._records[-1].hash if self._records else GENESIS
            seq = len(self._records) + 1
            ts = (now or datetime.now(timezone.utc)).isoformat(timespec="milliseconds")
            record = AuditRecord(
                seq=seq,
                ts=ts,
                event=event,
                payload=payload,
                prev=prev,
                hash=_digest(seq, ts, event, payload, prev),
            )
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            self._records.append(record)
            return record

    # -- 读取 ---------------------------------------------------------
    def records(self, limit: int | None = None) -> list[AuditRecord]:
        with self._lock:
            if limit is None:
                return list(self._records)
            return list(self._records[-limit:])

    def tail(self, count: int = 20) -> list[AuditRecord]:
        return self.records(limit=max(0, count))

    # -- 校验 ---------------------------------------------------------
    def verify(self) -> tuple[bool, str]:
        """重算整条链。返回 (是否完好, 说明)。"""
        with self._lock:
            prev = GENESIS
            for index, record in enumerate(self._records, 1):
                if record.seq != index:
                    return False, f"序号断裂：第 {index} 条记录 seq={record.seq}"
                if record.prev != prev:
                    return False, f"链接断裂：seq={record.seq} 的 prev 不匹配"
                expected = _digest(record.seq, record.ts, record.event, record.payload, record.prev)
                if expected != record.hash:
                    return False, f"内容被改动：seq={record.seq} 的哈希不匹配"
                prev = record.hash
            return True, f"链完好，共 {len(self._records)} 条"
