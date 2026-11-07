"""策略模型：规则集、匹配顺序与配置校验。

三条硬约束：
1. **失败即拒绝**：没有任何规则命中时按 default_effect 处理，默认 deny。
2. **顺序确定**：按 (priority 降序, id 升序) 排序后取第一条命中，
   同一条策略集在任何进程中求值结果一致，便于回放审计。
3. **配置即数据**：纯 JSON，加载时全量校验，错误一次性报全，
   不允许"能加载但行为未定义"的策略存在。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Mapping, Sequence

from .decide import (
    EFFECTS,
    ActionRequest,
    canonical_json,
    sha256_hex,
)
from .approvers import parse_approvers
from .quota import parse_quotas
from .risk import parse_risk, rank


class PolicyError(ValueError):
    """策略配置非法。"""


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(v) for v in value)


@dataclass
class Rule:
    """一条策略规则。命中即生效，不再继续求值。"""

    id: str
    effect: str
    priority: int = 0
    tools: tuple[str, ...] = ()
    risk_at_least: str | None = None
    risk_at_most: str | None = None
    arg_regex: Mapping[str, str] = field(default_factory=dict)
    arg_equals: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ""
    obligations: tuple[str, ...] = ()
    approvers_required: int = 1
    bypass_review: bool = False

    def __post_init__(self) -> None:
        self.tools = _as_tuple(self.tools)
        self.obligations = _as_tuple(self.obligations)
        self.arg_regex = dict(self.arg_regex or {})
        self.arg_equals = dict(self.arg_equals or {})
        # 正则错误不在构造期抛出：让 PolicySet.validate 一次性报全所有配置问题
        self._compiled: dict[str, "re.Pattern[str]"] = {}
        self._regex_error: str | None = None
        try:
            self._compiled = {key: re.compile(pattern) for key, pattern in self.arg_regex.items()}
        except re.error as exc:
            self._compiled = {}
            self._regex_error = str(exc)

    # -- 匹配 ---------------------------------------------------------
    def matches(self, request: ActionRequest, risk: str) -> bool:
        if not self.tools:
            return False
        if not any(fnmatchcase(request.tool, pattern) for pattern in self.tools):
            return False
        level = rank(risk)
        if self.risk_at_least is not None and level < rank(self.risk_at_least):
            return False
        if self.risk_at_most is not None and level > rank(self.risk_at_most):
            return False
        for path, expected in self.arg_equals.items():
            if _lookup(request.args, path) != expected:
                return False
        for path, pattern in self._compiled.items():
            value = _lookup(request.args, path)
            if value is None:
                return False
            if not pattern.search(str(value)):
                return False
        return True

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "effect": self.effect,
            "priority": self.priority,
            "tools": list(self.tools),
        }
        if self.risk_at_least:
            data["risk_at_least"] = self.risk_at_least
        if self.risk_at_most:
            data["risk_at_most"] = self.risk_at_most
        if self.arg_regex:
            data["arg_regex"] = dict(self.arg_regex)
        if self.arg_equals:
            data["arg_equals"] = dict(self.arg_equals)
        if self.reason:
            data["reason"] = self.reason
        if self.obligations:
            data["obligations"] = list(self.obligations)
        if self.approvers_required != 1:
            data["approvers_required"] = self.approvers_required
        if self.bypass_review:
            data["bypass_review"] = True
        return data


def _lookup(args: Mapping[str, Any], path: str) -> Any:
    current: Any = args
    for part in path.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return None
    return current


@dataclass
class PolicySet:
    """一组策略规则 + 全局兜底参数。"""

    name: str = "default"
    version: int = 1
    default_effect: str = "deny"
    review_floor: str = "L3"
    risk_ceiling: str = "L4"
    rules: Sequence[Rule] = field(default_factory=tuple)
    quotas: Mapping[str, Any] = field(default_factory=dict)
    # 审批人白名单：{审批人: {"secret": "..."}}。为空表示不启用身份校验（M5）。
    approvers: Mapping[str, Any] = field(default_factory=dict)
    source_path: str | None = None

    def __post_init__(self) -> None:
        self.rules = list(self.rules)
        self.quotas = dict(self.quotas or {})
        self.validate()
        # 求值顺序在此固定：优先级降序，id 升序（保证确定性）
        self._ordered = sorted(self.rules, key=lambda r: (-r.priority, r.id))
        self._hash = sha256_hex(canonical_json(self.to_dict()))[:16]

    # -- 校验 ---------------------------------------------------------
    def validate(self) -> None:
        errors: list[str] = []
        if self.default_effect not in EFFECTS:
            errors.append(f"default_effect 非法: {self.default_effect!r}")
        if self.default_effect == "allow":
            # 允许显式配置 allow-by-default，但必须写明理由，避免无声的宽松
            errors.append("default_effect=allow 被禁止：失败必须默认拒绝")
        for field_name in ("review_floor", "risk_ceiling"):
            try:
                parse_risk(getattr(self, field_name))
            except ValueError as exc:
                errors.append(f"{field_name} 非法: {exc}")
        if rank(self.review_floor) > rank(self.risk_ceiling):
            errors.append("review_floor 不得高于 risk_ceiling")
        try:
            parse_quotas(self.quotas)
        except ValueError as exc:
            errors.append(f"quotas 非法: {exc}")
        try:
            parse_approvers(self.approvers)
        except ValueError as exc:
            errors.append(f"approvers 非法: {exc}")

        seen: set[str] = set()
        for rule in self.rules:
            if not rule.id:
                errors.append("规则缺少 id")
                continue
            if rule.id in seen:
                errors.append(f"规则 id 重复: {rule.id}")
            seen.add(rule.id)
            if rule.effect not in EFFECTS:
                errors.append(f"规则 {rule.id} effect 非法: {rule.effect!r}")
            if not rule.tools:
                errors.append(f"规则 {rule.id} 未指定 tools")
            if rule.approvers_required < 1:
                errors.append(f"规则 {rule.id} approvers_required 必须 >= 1")
            try:
                if rule.risk_at_least:
                    parse_risk(rule.risk_at_least)
                if rule.risk_at_most:
                    parse_risk(rule.risk_at_most)
            except ValueError as exc:
                errors.append(f"规则 {rule.id} 风险区间非法: {exc}")
            if rule.risk_at_least and rule.risk_at_most:
                if rank(rule.risk_at_least) > rank(rule.risk_at_most):
                    errors.append(f"规则 {rule.id} 风险区间上下界颠倒")
            if rule._regex_error:
                errors.append(f"规则 {rule.id} 正则非法: {rule._regex_error}")
        if errors:
            raise PolicyError("; ".join(errors))

    # -- 求值 ---------------------------------------------------------
    def match(self, request: ActionRequest, risk: str) -> Rule | None:
        for rule in self._ordered:
            if rule.matches(request, risk):
                return rule
        return None

    @property
    def hash(self) -> str:
        return self._hash

    # -- 序列化 -------------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "version": self.version,
            "default_effect": self.default_effect,
            "review_floor": self.review_floor,
            "risk_ceiling": self.risk_ceiling,
            "rules": [rule.to_dict() for rule in self.rules],
        }
        if self.quotas:
            data["quotas"] = dict(self.quotas)
        if self.approvers:
            data["approvers"] = dict(self.approvers)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "PolicySet":
        if not isinstance(data, Mapping):
            raise PolicyError("策略必须是 JSON 对象")
        rules_data = data.get("rules")
        if not isinstance(rules_data, list) or not rules_data:
            raise PolicyError("策略必须包含非空 rules 数组")
        rules = []
        for index, item in enumerate(rules_data):
            if not isinstance(item, Mapping) or "id" not in item:
                raise PolicyError(f"第 {index} 条规则缺少 id")
            unknown = set(item) - {
                "id", "effect", "priority", "tools", "risk_at_least", "risk_at_most",
                "arg_regex", "arg_equals", "reason", "obligations",
                "approvers_required", "bypass_review",
            }
            if unknown:
                raise PolicyError(f"规则 {item.get('id')} 含未知字段: {sorted(unknown)}")
            rules.append(
                Rule(
                    id=str(item["id"]),
                    effect=str(item.get("effect", "deny")),
                    priority=int(item.get("priority", 0)),
                    tools=item.get("tools") or (),
                    risk_at_least=item.get("risk_at_least"),
                    risk_at_most=item.get("risk_at_most"),
                    arg_regex=item.get("arg_regex") or {},
                    arg_equals=item.get("arg_equals") or {},
                    reason=str(item.get("reason", "")),
                    obligations=item.get("obligations") or (),
                    approvers_required=int(item.get("approvers_required", 1)),
                    bypass_review=bool(item.get("bypass_review", False)),
                )
            )
        return cls(
            name=str(data.get("name", "default")),
            version=int(data.get("version", 1)),
            default_effect=str(data.get("default_effect", "deny")),
            review_floor=str(data.get("review_floor", "L3")),
            risk_ceiling=str(data.get("risk_ceiling", "L4")),
            rules=rules,
            quotas=data.get("quotas") or {},
            approvers=data.get("approvers") or {},
        )

    @classmethod
    def load(cls, path: str | Path) -> "PolicySet":
        file_path = Path(path)
        try:
            raw = json.loads(file_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise PolicyError(f"策略文件不存在: {file_path}") from exc
        except json.JSONDecodeError as exc:
            raise PolicyError(f"策略文件不是合法 JSON: {file_path}: {exc}") from exc
        policy = cls.from_dict(raw)
        policy.source_path = str(file_path)
        return policy
