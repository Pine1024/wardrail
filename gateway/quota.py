"""按 actor 的日配额：步数 / 金额两个维度，超限直接拒绝。

边界（与 ROADMAP M2 一致）：
- 单实例内存记账，不做分布式配额，不做计费；
- 日界按 UTC 日期切分，跨日自动重置；
- 每次 decide 消耗 1 步与请求声明的成本（`context.declared_cost`），
  无论该次裁决最终放行与否——配额是资源闸门，不是放行计数器。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping

from .audit import AuditRecord

QUOTA_EVENT = "quota_consumed"
QUOTA_EXCEEDED_EVENT = "quota_exceeded"


class QuotaError(ValueError):
    """配额配置非法。"""


@dataclass(frozen=True)
class ActorQuota:
    """单个 actor 的日配额上限。字段为 None 表示该维度不限。"""

    max_cost_per_day: float | None = None
    max_steps_per_day: int | None = None

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.max_cost_per_day is not None:
            data["max_cost_per_day"] = self.max_cost_per_day
        if self.max_steps_per_day is not None:
            data["max_steps_per_day"] = self.max_steps_per_day
        return data


_ALLOWED_LIMIT_KEYS = {"max_cost_per_day", "max_steps_per_day"}


def parse_quotas(data: Any) -> dict[str, ActorQuota]:
    """校验并解析配额配置。任何一处非法都报错，错误一次性报全。"""
    if data is None:
        return {}
    if not isinstance(data, Mapping):
        raise QuotaError("quotas 必须是 JSON 对象")
    errors: list[str] = []
    parsed: dict[str, ActorQuota] = {}
    for actor, limits in data.items():
        if not isinstance(actor, str) or not actor.strip():
            errors.append(f"配额 actor 非法: {actor!r}")
            continue
        if not isinstance(limits, Mapping) or not limits:
            errors.append(f"actor {actor} 的配额必须是含至少一个上限的对象")
            continue
        unknown = set(limits) - _ALLOWED_LIMIT_KEYS
        if unknown:
            errors.append(f"actor {actor} 配额含未知字段: {sorted(unknown)}")
        max_cost = limits.get("max_cost_per_day")
        max_steps = limits.get("max_steps_per_day")
        if max_cost is not None:
            if not isinstance(max_cost, (int, float)) or isinstance(max_cost, bool) or max_cost < 0:
                errors.append(f"actor {actor} max_cost_per_day 必须是非负数字")
                max_cost = None
            else:
                max_cost = float(max_cost)
        if max_steps is not None:
            if not isinstance(max_steps, int) or isinstance(max_steps, bool) or max_steps < 1:
                errors.append(f"actor {actor} max_steps_per_day 必须是 >= 1 的整数")
                max_steps = None
        if limits and not unknown and max_cost is None and max_steps is None:
            # 有未知字段或取值非法导致的 None，不额外报"全空"错
            if all(k in _ALLOWED_LIMIT_KEYS for k in limits):
                errors.append(f"actor {actor} 配额至少要设一个上限")
        if actor and (max_cost is not None or max_steps is not None):
            parsed[actor] = ActorQuota(max_cost_per_day=max_cost, max_steps_per_day=max_steps)
    if errors:
        raise QuotaError("; ".join(errors))
    return parsed


def _day_of(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).date().isoformat()


@dataclass
class _Usage:
    cost: float = 0.0
    steps: int = 0


class QuotaStore:
    """线程安全的日配额记账。check + consume 在同一把锁内完成，并发不超发。"""

    def __init__(
        self,
        quotas: Mapping[str, ActorQuota] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._quotas = dict(quotas or {})
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._usage: dict[tuple[str, str], _Usage] = {}

    # -- 配置 ---------------------------------------------------------
    def limits(self, actor: str) -> ActorQuota | None:
        return self._quotas.get(actor)

    def __contains__(self, actor: str) -> bool:
        return actor in self._quotas

    # -- 记账 ---------------------------------------------------------
    def try_consume(self, actor: str, cost: float = 0.0, steps: int = 1) -> tuple[bool, str]:
        """原子地检查并消耗配额。返回 (是否允许, 超限说明)。"""
        quota = self._quotas.get(actor)
        if quota is None:
            return True, ""
        day = _day_of(self._clock())
        with self._lock:
            usage = self._usage.get((actor, day), _Usage())
            reasons: list[str] = []
            if quota.max_steps_per_day is not None and usage.steps + steps > quota.max_steps_per_day:
                reasons.append(f"今日步数 {usage.steps + steps} 超过上限 {quota.max_steps_per_day}")
            if quota.max_cost_per_day is not None and usage.cost + cost > quota.max_cost_per_day:
                reasons.append(f"今日成本 {usage.cost + cost:.2f} 超过上限 {quota.max_cost_per_day:.2f}")
            if reasons:
                return False, f"actor={actor} {day} " + "；".join(reasons)
            slot = self._usage.setdefault((actor, day), _Usage())
            slot.cost += cost
            slot.steps += steps
            return True, ""

    def usage(self, actor: str) -> dict[str, Any]:
        """当前 UTC 日的消耗情况，供运维查看与测试断言。"""
        day = _day_of(self._clock())
        with self._lock:
            slot = self._usage.get((actor, day), _Usage())
            return {"actor": actor, "date": day, "cost": slot.cost, "steps": slot.steps}


def aggregate_usage(
    records: Iterable[AuditRecord],
    actor: str | None = None,
    day: str | None = None,
) -> dict[str, dict[str, float]]:
    """按 actor（可再加 UTC 日）聚合审计链上的 quota_consumed 事件。

    输入是 AuditRecord 可迭代对象；返回 {actor: {"cost": x, "steps": n, "events": k}}。
    只认 event == quota_consumed 的记录，与裁决用同一条哈希链，可逐条复核。
    """
    totals: dict[str, dict[str, float]] = {}
    for record in records:
        if record.event != QUOTA_EVENT:
            continue
        payload = record.payload
        who = str(payload.get("actor", ""))
        if actor is not None and who != actor:
            continue
        if day is not None and not record.ts.startswith(day):
            continue
        slot = totals.setdefault(who, {"cost": 0.0, "steps": 0, "events": 0})
        slot["cost"] = round(slot["cost"] + float(payload.get("cost", 0.0)), 6)
        slot["steps"] = int(slot["steps"] + int(payload.get("steps", 0)))
        slot["events"] = int(slot["events"]) + 1
    return totals


__all__ = [
    "ActorQuota",
    "QuotaError",
    "QuotaStore",
    "aggregate_usage",
    "parse_quotas",
    "QUOTA_EVENT",
    "QUOTA_EXCEEDED_EVENT",
]
