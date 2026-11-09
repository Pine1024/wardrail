"""策略测试框架（M7）：把"策略应该怎么裁决"写成 JSON 用例集，一条命令跑完。

用例集形态（纯 JSON）::

    {
      "name": "default-policy-tests",
      "policy": "../gateway/policies/default.json",
      "workspace": "/tmp/ws",
      "allow_hosts": ["api.example.com"],
      "cases": [
        {
          "name": "凭据目录拒绝",
          "given":  [ {"tool": "fs.read", "args": {"path": "secrets/k.txt"}, "actor": "bot"} ],
          "expect": [ {"effect": "deny", "rule_id": "protect-secrets"} ]
        }
      ]
    }

设计约束（与策略加载一致）：
- **纯 JSON、stdlib 实现**：不引入任何第三方依赖；
- **加载期全量校验，错误一次报全**：不允许"能跑但用例本身没被执行"的假绿；
- **每个用例用全新引擎**：配额计数、审批票据互不串扰，结果与用例顺序无关。

CLI（挂在 gateway 入口下）::

    python3 -m gateway policytest suite.json

退出码：0 全部通过 / 1 有断言失败 / 2 用例集或策略文件非法。
失败输出固定包含：用例名、第几条请求、期望 vs 实际、命中规则。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .decide import EFFECTS, ActionRequest
from .engine import DecisionEngine
from .policy import PolicyError, PolicySet
from .registry import PolicyRegistry
from .risk import RiskClassifier, parse_risk

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_INPUT_ERROR = 2

_EXPECT_KEYS = {"effect", "rule_id", "risk", "requires_approval"}
_SUITE_KEYS = {"name", "policy", "workspace", "allow_hosts", "cases"}
_CASE_KEYS = {"name", "given", "expect"}


class SuiteError(ValueError):
    """用例集文件非法。"""


# ----------------------------------------------------------------------
# 用例集模型
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class Expectation:
    effect: str
    rule_id: str | None = None
    risk: str | None = None
    requires_approval: bool | None = None

    def describe(self) -> str:
        parts = [f"effect={self.effect}"]
        if self.rule_id is not None:
            parts.append(f"rule_id={self.rule_id}")
        if self.risk is not None:
            parts.append(f"risk={self.risk}")
        if self.requires_approval is not None:
            parts.append(f"requires_approval={self.requires_approval}")
        return ", ".join(parts)


@dataclass(frozen=True)
class Case:
    name: str
    given: tuple[ActionRequest, ...]
    expect: tuple[Expectation, ...]


@dataclass(frozen=True)
class Suite:
    name: str
    policy_path: Path
    workspace: str | None
    allow_hosts: tuple[str, ...]
    cases: tuple[Case, ...]


def load_suite(path: str | Path) -> Suite:
    """加载并全量校验用例集；所有结构错误一次性报全（SuiteError）。"""
    file_path = Path(path)
    try:
        raw = json.loads(file_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SuiteError(f"用例集文件不存在: {file_path}") from exc
    except json.JSONDecodeError as exc:
        raise SuiteError(f"用例集文件不是合法 JSON: {file_path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise SuiteError("用例集必须是 JSON 对象")

    errors: list[str] = []
    unknown = set(raw) - _SUITE_KEYS
    if unknown:
        errors.append(f"用例集含未知字段: {sorted(unknown)}")
    if "policy" not in raw or not isinstance(raw["policy"], str) or not raw["policy"].strip():
        errors.append("用例集缺少 policy 字段（策略文件相对路径）")

    cases_raw = raw.get("cases")
    if not isinstance(cases_raw, list) or not cases_raw:
        errors.append("用例集必须包含非空 cases 数组")
        cases: list[Case] = []
    else:
        cases = []
        for index, item in enumerate(cases_raw):
            try:
                cases.append(_parse_case(index, item))
            except SuiteError as exc:
                errors.append(str(exc))

    allow_hosts_raw = raw.get("allow_hosts") or []
    if not isinstance(allow_hosts_raw, list) or any(not isinstance(h, str) for h in allow_hosts_raw):
        errors.append("allow_hosts 必须是字符串数组")

    if errors:
        raise SuiteError("; ".join(errors))

    policy_path = Path(raw["policy"])
    if not policy_path.is_absolute():
        policy_path = file_path.parent / policy_path
    return Suite(
        name=str(raw.get("name") or file_path.stem),
        policy_path=policy_path,
        workspace=raw.get("workspace"),
        allow_hosts=tuple(allow_hosts_raw),
        cases=tuple(cases),
    )


def _parse_case(index: int, item: Any) -> Case:
    if not isinstance(item, Mapping):
        raise SuiteError(f"第 {index} 条用例必须是对象")
    unknown = set(item) - _CASE_KEYS
    if unknown:
        raise SuiteError(f"用例 {item.get('name', index)} 含未知字段: {sorted(unknown)}")

    given_raw = item.get("given")
    expect_raw = item.get("expect")
    if not isinstance(given_raw, list) or not given_raw:
        raise SuiteError(f"用例 {item.get('name', index)} 缺少非空 given 数组")
    if not isinstance(expect_raw, list):
        raise SuiteError(f"用例 {item.get('name', index)} 缺少 expect 数组")
    if len(given_raw) != len(expect_raw):
        raise SuiteError(
            f"用例 {item.get('name', index)} given({len(given_raw)}) 与 "
            f"expect({len(expect_raw)}) 条数不一致"
        )

    errors: list[str] = []
    given: list[ActionRequest] = []
    for req_index, req in enumerate(given_raw):
        if not isinstance(req, Mapping):
            errors.append(f"第 {index} 条用例第 {req_index} 个请求必须是对象")
            continue
        try:
            given.append(ActionRequest.from_dict(req))
        except ValueError as exc:
            errors.append(f"第 {index} 条用例第 {req_index} 个请求非法: {exc}")

    expect: list[Expectation] = []
    for exp_index, exp in enumerate(expect_raw):
        if not isinstance(exp, Mapping):
            errors.append(f"第 {index} 条用例第 {exp_index} 条期望必须是对象")
            continue
        unknown = set(exp) - _EXPECT_KEYS
        if unknown:
            errors.append(f"第 {index} 条用例第 {exp_index} 条期望含未知字段: {sorted(unknown)}")
            continue
        effect = exp.get("effect")
        if effect not in EFFECTS:
            errors.append(
                f"第 {index} 条用例第 {exp_index} 条期望 effect 非法: {effect!r}（允许 {list(EFFECTS)}）"
            )
            continue
        rule_id = exp.get("rule_id")
        if rule_id is not None and not isinstance(rule_id, str):
            errors.append(f"第 {index} 条用例第 {exp_index} 条期望 rule_id 必须是字符串或 null")
            continue
        risk = exp.get("risk")
        if risk is not None:
            try:
                risk = parse_risk(risk).value
            except ValueError as exc:
                errors.append(f"第 {index} 条用例第 {exp_index} 条期望 risk 非法: {exc}")
                continue
        requires_approval = exp.get("requires_approval")
        if requires_approval is not None and not isinstance(requires_approval, bool):
            errors.append(f"第 {index} 条用例第 {exp_index} 条期望 requires_approval 必须是布尔值")
            continue
        expect.append(
            Expectation(
                effect=effect,
                rule_id=rule_id,
                risk=risk,
                requires_approval=requires_approval,
            )
        )

    if errors:
        raise SuiteError("; ".join(errors))
    return Case(
        name=str(item.get("name") or f"case-{index}"),
        given=tuple(given),
        expect=tuple(expect),
    )


# ----------------------------------------------------------------------
# 运行与报告
# ----------------------------------------------------------------------
@dataclass(frozen=True)
class AssertionResult:
    case_name: str
    request_index: int
    tool: str
    passed: bool
    expected: Expectation
    actual_effect: str = ""
    actual_rule_id: str | None = None
    actual_risk: str = ""
    actual_reason: str = ""

    @property
    def actual(self) -> str:
        return (
            f"effect={self.actual_effect}, rule_id={self.actual_rule_id}, "
            f"risk={self.actual_risk}"
        )


@dataclass
class SuiteResult:
    total_assertions: int = 0
    failures: list[AssertionResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures


def _load_policy(suite: Suite) -> PolicySet | PolicyRegistry:
    target = suite.policy_path
    if target.is_dir():
        return PolicyRegistry.load(target)
    return PolicySet.load(target)


def run_suite(suite: Suite) -> SuiteResult:
    """跑完整套用例。每个用例用全新引擎（配额/票据互不串扰）。"""
    result = SuiteResult()
    for case in suite.cases:
        classifier_kwargs: dict[str, Any] = {}
        if suite.workspace:
            classifier_kwargs["workspace_root"] = suite.workspace
        if suite.allow_hosts:
            classifier_kwargs["allowed_hosts"] = suite.allow_hosts
        engine = DecisionEngine(
            policy=_load_policy(suite),
            classifier=RiskClassifier(**classifier_kwargs),
            audit=None,
            approvals=None,
        )

        for index, (request, expected) in enumerate(zip(case.given, case.expect)):
            decision = engine.decide(request)
            result.total_assertions += 1
            ok = decision.effect == expected.effect
            ok = ok and (expected.rule_id is None or decision.rule_id == expected.rule_id)
            ok = ok and (expected.risk is None or decision.risk == expected.risk)
            ok = ok and (
                expected.requires_approval is None
                or decision.requires_approval == expected.requires_approval
            )
            if not ok:
                result.failures.append(
                    AssertionResult(
                        case_name=case.name,
                        request_index=index,
                        tool=request.tool,
                        passed=False,
                        expected=expected,
                        actual_effect=decision.effect,
                        actual_rule_id=decision.rule_id,
                        actual_risk=decision.risk,
                        actual_reason=decision.reason,
                    )
                )
    return result


def format_report(suite: Suite, result: SuiteResult) -> str:
    """人类可读报告：失败逐条列出（用例 / 第几条请求 / 期望 vs 实际 / 命中规则）。"""
    lines: list[str] = [f"用例集 {suite.name}: {len(suite.cases)} 用例 / {result.total_assertions} 断言"]
    for failure in result.failures:
        lines.append(
            f"FAIL 用例「{failure.case_name}」第 {failure.request_index + 1} 条请求 "
            f"(tool={failure.tool})"
        )
        lines.append(f"    期望: {failure.expected.describe()}")
        lines.append(f"    实际: {failure.actual}")
        lines.append(f"    命中规则: {failure.actual_rule_id}（{failure.actual_reason}）")
    if result.passed:
        lines.append("PASS")
    else:
        lines.append(f"FAIL: {len(result.failures)}/{result.total_assertions} 条断言未通过")
    return "\n".join(lines)


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    import argparse

    parser = argparse.ArgumentParser(
        prog="wardrail-gateway policytest", description="策略测试框架：一条命令跑完策略用例集"
    )
    parser.add_argument("suite", help="用例集 JSON 文件路径")
    args = parser.parse_args(argv)

    try:
        suite = load_suite(args.suite)
        policy = _load_policy(suite)
    except (SuiteError, PolicyError) as exc:
        print(f"用例集或策略加载失败: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR
    del policy  # 策略合法性已在加载期校验；run_suite 内部按用例重建引擎

    result = run_suite(suite)
    print(format_report(suite, result))
    return EXIT_PASS if result.passed else EXIT_FAIL


if __name__ == "__main__":
    raise SystemExit(main())
