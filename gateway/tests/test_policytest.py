"""M7 策略测试框架：加载校验 / 断言语义 / 失败报告 / 退出码。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gateway import policytest
from gateway.__main__ import main as gateway_main
from gateway.policytest import (
    EXIT_FAIL,
    EXIT_INPUT_ERROR,
    EXIT_PASS,
    SuiteError,
    format_report,
    load_suite,
    run_suite,
)

POLICY = {
    "name": "test",
    "version": 1,
    "default_effect": "deny",
    "review_floor": "L3",
    "risk_ceiling": "L4",
    "quotas": {"ratelimited": {"max_steps_per_day": 1}},
    "rules": [
        {"id": "read", "priority": 100, "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L0"},
        {"id": "delete", "priority": 200, "effect": "require_approval", "tools": ["fs.delete"], "risk_at_most": "L3"},
    ],
}


def _write(tmp_path: Path, policy: dict | None = None) -> Path:
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(json.dumps(policy or POLICY, ensure_ascii=False), encoding="utf-8")
    return policy_path


def _write_suite(tmp_path: Path, suite: dict, name: str = "suite.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(suite, ensure_ascii=False), encoding="utf-8")
    return path


def _suite(policy_path: Path, **case_overrides) -> dict:
    case = {
        "name": "只读放行",
        "given": [{"tool": "fs.read", "args": {"path": "a.txt"}, "actor": "bot"}],
        "expect": [{"effect": "allow", "rule_id": "read"}],
    }
    case.update(case_overrides)
    return {"policy": str(policy_path), "cases": [case]}


# ----------------------------------------------------------------------
# 加载期校验
# ----------------------------------------------------------------------
def test_given_expect_length_mismatch_is_input_error(tmp_path):
    policy_path = _write(tmp_path)
    suite = _suite(
        policy_path,
        expect=[{"effect": "allow"}, {"effect": "allow"}],
    )
    with pytest.raises(SuiteError, match="条数不一致"):
        load_suite(_write_suite(tmp_path, suite))


def test_unknown_expect_field_rejected(tmp_path):
    policy_path = _write(tmp_path)
    suite = _suite(policy_path, expect=[{"effect": "allow", "note": "额外字段"}])
    with pytest.raises(SuiteError, match="未知字段"):
        load_suite(_write_suite(tmp_path, suite))


def test_missing_effect_rejected(tmp_path):
    policy_path = _write(tmp_path)
    suite = _suite(policy_path, expect=[{"rule_id": "read"}])
    with pytest.raises(SuiteError, match="effect 非法"):
        load_suite(_write_suite(tmp_path, suite))


def test_invalid_request_dict_rejected(tmp_path):
    policy_path = _write(tmp_path)
    suite = _suite(policy_path, given=[{"tool": ""}])
    with pytest.raises(SuiteError, match="请求非法"):
        load_suite(_write_suite(tmp_path, suite))


def test_structural_errors_reported_all_at_once(tmp_path):
    """两条用例各有一处错：一次报全，不允许修一个再暴露下一个。"""
    policy_path = _write(tmp_path)
    suite = {
        "policy": str(policy_path),
        "cases": [
            {"name": "c1", "given": [], "expect": []},
            {"name": "c2", "given": [{"tool": "fs.read"}], "expect": [{"effect": "nope"}]},
        ],
    }
    with pytest.raises(SuiteError) as excinfo:
        load_suite(_write_suite(tmp_path, suite))
    message = str(excinfo.value)
    assert "c1" in message and "effect 非法" in message


def test_missing_suite_file_is_input_error(tmp_path):
    with pytest.raises(SuiteError, match="不存在"):
        load_suite(tmp_path / "nope.json")


# ----------------------------------------------------------------------
# 运行语义
# ----------------------------------------------------------------------
def test_passing_suite_reports_pass(tmp_path):
    policy_path = _write(tmp_path)
    suite = load_suite(_write_suite(tmp_path, _suite(policy_path)))
    result = run_suite(suite)
    assert result.passed
    assert result.total_assertions == 1
    assert "PASS" in format_report(suite, result)


def test_policy_change_breaks_suite_and_report_shows_expected_vs_actual(tmp_path):
    """验收标准：策略文件变更导致用例不通过时，报告能定位到第几条请求、期望 vs 实际、命中规则。"""
    policy_path = _write(tmp_path)
    suite_dict = _suite(policy_path)  # 期望 read 规则放行
    changed = dict(POLICY)
    changed["rules"] = [POLICY["rules"][1]]  # 删掉 read 规则 → 默认拒绝
    _write(tmp_path, changed)
    suite = load_suite(_write_suite(tmp_path, suite_dict))
    result = run_suite(suite)
    assert not result.passed
    report = format_report(suite, result)
    assert "第 1 条请求" in report
    assert "期望: effect=allow, rule_id=read" in report
    assert "实际: effect=deny" in report
    assert "命中规则: None" in report


def test_rule_hit_change_is_detectable(tmp_path):
    """同 effect 不同命中规则（比如规则重排导致被更高优先级吃掉）也要能测出来。"""
    policy_path = _write(tmp_path)
    suite_dict = _suite(policy_path, expect=[{"effect": "allow", "rule_id": "delete"}])
    suite = load_suite(_write_suite(tmp_path, suite_dict))
    result = run_suite(suite)
    failure = result.failures[0]
    assert failure.actual_effect == "allow"
    assert failure.actual_rule_id == "read"


def test_requires_approval_and_risk_assertions(tmp_path):
    policy_path = _write(tmp_path)
    suite_dict = _suite(
        policy_path,
        name="删除需审批",
        given=[{"tool": "fs.delete", "args": {"path": "a.txt"}, "actor": "bot"}],
        expect=[{"effect": "require_approval", "risk": "L0", "requires_approval": True}],
    )
    suite = load_suite(_write_suite(tmp_path, suite_dict))
    assert run_suite(suite).passed


def test_each_case_gets_fresh_engine(tmp_path):
    """配额计不跨用例串扰：每个用例都是全新引擎，用例结果与顺序无关。"""
    policy_path = _write(tmp_path)  # ratelimited: max_steps_per_day = 1
    cases = [
        {
            "name": "配额内第一步",
            "given": [{"tool": "fs.read", "args": {"path": "a.txt"}, "actor": "ratelimited"}],
            "expect": [{"effect": "allow"}],
        },
        {
            "name": "另一个用例同 actor 也放行",
            "given": [{"tool": "fs.read", "args": {"path": "b.txt"}, "actor": "ratelimited"}],
            "expect": [{"effect": "allow"}],
        },
        {
            "name": "同一用例内第二步被配额熔断",
            "given": [
                {"tool": "fs.read", "args": {"path": "c.txt"}, "actor": "ratelimited"},
                {"tool": "fs.read", "args": {"path": "d.txt"}, "actor": "ratelimited"},
            ],
            "expect": [{"effect": "allow"}, {"effect": "deny"}],
        },
    ]
    suite = load_suite(_write_suite(tmp_path, {"policy": str(policy_path), "cases": cases}))
    assert run_suite(suite).passed


def test_workspace_option_reaches_classifier(tmp_path):
    policy_path = tmp_path / "policy.json"
    policy = dict(POLICY)
    policy["rules"] = [
        {"id": "read", "priority": 100, "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L1"},
    ]
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    suite_dict = {
        "policy": str(policy_path),
        "workspace": str(ws),
        "cases": [
            {
                "name": "工作区内绝对路径按 L1 放行",
                "given": [{"tool": "fs.read", "args": {"path": str(ws / "a.txt")}, "actor": "bot"}],
                "expect": [{"effect": "allow", "risk": "L1"}],
            }
        ],
    }
    suite = load_suite(_write_suite(tmp_path, suite_dict))
    assert run_suite(suite).passed


def test_registry_directory_policy_supported(tmp_path):
    """M3 策略目录（name@version.json + routing.json）同样可作用例集的被测策略。"""
    policy_dir = tmp_path / "policies"
    policy_dir.mkdir()
    version1 = dict(POLICY)
    version1["name"] = "test"
    (policy_dir / "test@1.json").write_text(json.dumps(version1), encoding="utf-8")
    (policy_dir / "routing.json").write_text(
        json.dumps({"name": "test", "default_version": 1}), encoding="utf-8"
    )
    suite_dict = _suite(policy_dir)
    suite = load_suite(_write_suite(tmp_path, suite_dict))
    assert run_suite(suite).passed


def test_default_policy_example_suite_passes():
    """仓库自带示例：对 default 策略的用例集必须通过（防止改策略忘了改用例）。"""
    repo = Path(__file__).resolve().parents[2]
    suite = load_suite(repo / "examples" / "policy-tests" / "default-suite.json")
    assert run_suite(suite).passed


# ----------------------------------------------------------------------
# CLI 与退出码
# ----------------------------------------------------------------------
def test_cli_exit_codes(tmp_path):
    policy_path = _write(tmp_path)
    passing = _write_suite(tmp_path, _suite(policy_path), "pass.json")
    assert policytest.main([str(passing)]) == EXIT_PASS

    changed = dict(POLICY)
    changed["rules"] = [POLICY["rules"][1]]
    _write(tmp_path, changed)
    failing = _write_suite(tmp_path, _suite(policy_path), "fail.json")
    assert policytest.main([str(failing)]) == EXIT_FAIL

    broken = _write_suite(tmp_path, _suite(policy_path, given=[{"tool": ""}]), "broken.json")
    assert policytest.main([str(broken)]) == EXIT_INPUT_ERROR


def test_gateway_entry_dispatches_policytest_subcommand(tmp_path):
    policy_path = _write(tmp_path)
    suite_path = _write_suite(tmp_path, _suite(policy_path))
    assert gateway_main(["policytest", str(suite_path)]) == EXIT_PASS


def test_cli_missing_policy_file_is_input_error_not_crash(tmp_path, capsys):
    suite_path = _write_suite(tmp_path, _suite(tmp_path / "ghost.json"))
    assert policytest.main([str(suite_path)]) == EXIT_INPUT_ERROR
    assert "加载失败" in capsys.readouterr().err
