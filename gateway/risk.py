"""风险分级：把一次工具调用折算成可比较的风险等级。

设计约束（见 ROADMAP 第〇节）：
- 只做声明式、可解释的分级，不做运行时行为分析或模型推断。
- 输出必须能落到审计里供人复核，因此只输出**等级**与**命中信号**，
  不输出"置信度""风险分值"这类无法被第三方验证的数字。
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterator, Mapping, Sequence
from urllib.parse import urlparse

from .paths import is_under


class Risk(str, Enum):
    """五级风险。等级越高，越接近不可逆或不可挽回。"""

    L0_READ = "L0"          # 只读，无外部副作用
    L1_WRITE = "L1"         # 写本地工作区
    L2_EXTERNAL = "L2"      # 访问外部网络/第三方服务
    L3_DESTRUCTIVE = "L3"   # 破坏性：删除、覆盖、提权、越界路径
    L4_FINANCIAL = "L4"     # 资金或不可逆的外部副作用


_RANK = {
    Risk.L0_READ: 0,
    Risk.L1_WRITE: 1,
    Risk.L2_EXTERNAL: 2,
    Risk.L3_DESTRUCTIVE: 3,
    Risk.L4_FINANCIAL: 4,
}

_BY_VALUE = {r.value: r for r in Risk}


def rank(risk: Risk | str) -> int:
    """返回风险等级的可比较序号（0..4）。"""
    return _RANK[parse_risk(risk)]


def parse_risk(value: Risk | str | None) -> Risk:
    """把字符串解析成 Risk；非法值抛 ValueError。"""
    if isinstance(value, Risk):
        return value
    if value is None:
        raise ValueError("risk 不能为空")
    try:
        return _BY_VALUE[str(value).strip().upper()]
    except KeyError as exc:
        raise ValueError(f"未知风险等级: {value!r}") from exc


def escalate(risk: Risk | str, levels: int = 1) -> Risk:
    """向上提升若干级，封顶 L4。"""
    items = list(Risk)
    idx = min(len(items) - 1, _RANK[parse_risk(risk)] + max(0, levels))
    return items[idx]


def max_risk(*risks: Risk | str) -> Risk:
    """取最高风险等级。"""
    if not risks:
        raise ValueError("至少需要一个风险等级")
    return parse_risk(max(risks, key=lambda r: _RANK[parse_risk(r)]))


# 命中信号：写进 Decision.signals，供审计与规则调试使用
SIGNAL_PATH_TRAVERSAL = "path_traversal"
SIGNAL_PATH_OUTSIDE_ROOT = "path_outside_root"
SIGNAL_ABSOLUTE_PATH = "absolute_path"
SIGNAL_SHELL_METACHAR = "shell_metachar"
SIGNAL_HOST_NOT_ALLOWLISTED = "host_not_allowlisted"
SIGNAL_AMOUNT_OVER_THRESHOLD = "amount_over_threshold"

_SHELL_METACHARS = (";", "&&", "||", "$(", "`", ">", "|", "\n")


@dataclass(frozen=True)
class Assessment:
    """一次分级的完整结果：声明等级、最终等级、命中信号。"""

    declared: str
    risk: str
    signals: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"declared": self.declared, "risk": self.risk, "signals": list(self.signals)}


def iter_strings(args: Any, prefix: str = "") -> Iterator[tuple[str, str]]:
    """深度遍历参数，产出 (点号路径, 字符串值)。"""
    if isinstance(args, Mapping):
        for key, value in args.items():
            yield from iter_strings(value, f"{prefix}.{key}".strip("."))
    elif isinstance(args, (list, tuple)):
        for index, value in enumerate(args):
            yield from iter_strings(value, f"{prefix}[{index}]")
    elif isinstance(args, str):
        yield prefix, args


def get_path(args: Any, path: str) -> Any:
    """按点号路径取值，缺失返回 None。"""
    current = args
    for part in path.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        else:
            return None
    return current


def _looks_absolute(value: str) -> bool:
    return value.startswith("/") or bool(re.match(r"^[A-Za-z]:[\\/]", value))


def _has_traversal(value: str) -> bool:
    normalized = value.replace("\\", "/")
    return ".." in normalized.split("/")


class RiskClassifier:
    """声明等级 + 参数启发式，得到最终风险等级。

    启发式只做**保守提升**（只升不降）：宁可多要求一次审批，
    也不放过一次越界写入。所有提升都会记录信号，便于事后追问为什么。
    """

    def __init__(
        self,
        workspace_root: str | None = None,
        allowed_hosts: Sequence[str] = (),
        amount_threshold: float = 1000.0,
    ) -> None:
        self.workspace_root = workspace_root
        self.allowed_hosts = tuple(h.lower() for h in allowed_hosts)
        self.amount_threshold = float(amount_threshold)

    def classify(
        self,
        tool: str,
        args: Mapping[str, Any] | None = None,
        declared: Risk | str = Risk.L0_READ,
    ) -> Assessment:
        args = args or {}
        declared_risk = parse_risk(declared)
        final = declared_risk
        signals: list[str] = []

        def bump(signal: str, floor: Risk) -> None:
            nonlocal final
            if signal not in signals:
                signals.append(signal)
            final = max_risk(final, floor)

        for path, value in iter_strings(args):
            if _has_traversal(value):
                bump(SIGNAL_PATH_TRAVERSAL, Risk.L3_DESTRUCTIVE)
            elif _looks_absolute(value):
                if self.workspace_root and is_under(self.workspace_root, value):
                    bump(SIGNAL_ABSOLUTE_PATH, Risk.L1_WRITE)
                else:
                    bump(SIGNAL_PATH_OUTSIDE_ROOT, Risk.L3_DESTRUCTIVE)

            if tool.startswith("shell.") and any(m in value for m in _SHELL_METACHARS):
                bump(SIGNAL_SHELL_METACHAR, Risk.L3_DESTRUCTIVE)

            if tool.startswith("http.") and self.allowed_hosts:
                host = (urlparse(value).hostname or "").lower()
                if host and host not in self.allowed_hosts:
                    # 白名单之外的主机按"潜在外泄"处理，直接抬到破坏性级别，
                    # 让策略可以一刀拒绝，而不是只要求一次审批。
                    bump(SIGNAL_HOST_NOT_ALLOWLISTED, Risk.L3_DESTRUCTIVE)

        amount = get_path(args, "amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            if float(amount) > self.amount_threshold:
                bump(SIGNAL_AMOUNT_OVER_THRESHOLD, Risk.L4_FINANCIAL)

        return Assessment(declared=declared_risk.value, risk=final.value, signals=tuple(signals))


def normalize_path(value: str) -> str:
    """用于路径比较的规范化（不做文件系统解析）。"""
    return posixpath.normpath(value.replace("\\", "/"))
