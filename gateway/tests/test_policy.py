"""策略加载、校验与匹配顺序。

重点是"配置错误必须在加载期炸掉"，而不是运行到一半才发现规则没生效。
"""

from __future__ import annotations

import json

import pytest

from gateway.decide import ActionRequest
from gateway.policy import PolicyError, PolicySet, Rule


def _request(tool: str, args: dict | None = None, step: int = 0) -> ActionRequest:
    return ActionRequest(tool=tool, args=args or {}, task_id="t", step=step)


def test_load_default_policy_from_repo():
    policy = PolicySet.load("gateway/policies/default.json")
    assert policy.name == "default"
    assert policy.default_effect == "deny"
    assert len(policy.rules) >= 6
    assert len(policy.hash) == 16


def test_hash_is_stable_across_loads():
    first = PolicySet.load("gateway/policies/default.json")
    second = PolicySet.load("gateway/policies/default.json")
    assert first.hash == second.hash


def test_to_dict_round_trip_preserves_rules():
    original = PolicySet.load("gateway/policies/default.json")
    rebuilt = PolicySet.from_dict(original.to_dict())
    assert rebuilt.hash == original.hash
    assert [r.id for r in rebuilt.rules] == [r.id for r in original.rules]


def test_missing_rules_is_rejected():
    with pytest.raises(PolicyError, match="非空 rules"):
        PolicySet.from_dict({"name": "x", "rules": []})


def test_duplicate_rule_ids_rejected():
    with pytest.raises(PolicyError, match="id 重复"):
        PolicySet.from_dict(
            {
                "rules": [
                    {"id": "a", "effect": "allow", "tools": ["fs.read"]},
                    {"id": "a", "effect": "deny", "tools": ["fs.read"]},
                ]
            }
        )


def test_unknown_effect_rejected():
    with pytest.raises(PolicyError, match="effect 非法"):
        PolicySet.from_dict({"rules": [{"id": "a", "effect": "maybe", "tools": ["fs.read"]}]})


def test_unknown_field_rejected():
    with pytest.raises(PolicyError, match="未知字段"):
        PolicySet.from_dict({"rules": [{"id": "a", "effect": "allow", "tools": ["fs.read"], "toolz": []}]})


def test_allow_by_default_is_forbidden():
    with pytest.raises(PolicyError, match="默认拒绝"):
        PolicySet.from_dict(
            {"default_effect": "allow", "rules": [{"id": "a", "effect": "allow", "tools": ["fs.read"]}]}
        )


def test_invalid_regex_rejected():
    with pytest.raises(PolicyError, match="正则非法"):
        PolicySet.from_dict(
            {"rules": [{"id": "a", "effect": "deny", "tools": ["fs.*"], "arg_regex": {"path": "([a-z"}}]}
        )


def test_rule_without_tools_rejected():
    with pytest.raises(PolicyError, match="未指定 tools"):
        PolicySet.from_dict({"rules": [{"id": "a", "effect": "allow"}]})


def test_review_floor_above_ceiling_rejected():
    with pytest.raises(PolicyError, match="review_floor 不得高于 risk_ceiling"):
        PolicySet.from_dict(
            {
                "review_floor": "L4",
                "risk_ceiling": "L2",
                "rules": [{"id": "a", "effect": "allow", "tools": ["fs.read"]}],
            }
        )


def test_priority_wins_over_rule_order():
    policy = PolicySet.from_dict(
        {
            "rules": [
                {"id": "low", "priority": 10, "effect": "allow", "tools": ["fs.write"]},
                {"id": "high", "priority": 900, "effect": "deny", "tools": ["fs.*"]},
            ]
        }
    )
    assert policy.match(_request("fs.write"), "L1").id == "high"


def test_equal_priority_is_deterministic_by_id():
    rules = [
        {"id": "bbb", "priority": 100, "effect": "deny", "tools": ["fs.read"]},
        {"id": "aaa", "priority": 100, "effect": "allow", "tools": ["fs.read"]},
    ]
    forward = PolicySet.from_dict({"rules": rules}).match(_request("fs.read"), "L0")
    backward = PolicySet.from_dict({"rules": list(reversed(rules))}).match(_request("fs.read"), "L0")
    assert forward.id == backward.id == "aaa"


def test_tool_glob_matching():
    policy = PolicySet.from_dict(
        {"rules": [{"id": "all-fs", "effect": "deny", "tools": ["fs.*"]}]}
    )
    assert policy.match(_request("fs.write"), "L1") is not None
    assert policy.match(_request("http.get"), "L2") is None


def test_risk_bounds_filter_rules():
    policy = PolicySet.from_dict(
        {"rules": [{"id": "only-read", "effect": "allow", "tools": ["fs.*"], "risk_at_most": "L0"}]}
    )
    assert policy.match(_request("fs.read"), "L0") is not None
    assert policy.match(_request("fs.write"), "L1") is None


def test_arg_equals_and_regex():
    policy = PolicySet.from_dict(
        {
            "rules": [
                {"id": "no-prod", "effect": "deny", "tools": ["db.query"], "arg_equals": {"env": "prod"}},
                {
                    "id": "no-drop",
                    "effect": "deny",
                    "tools": ["db.query"],
                    "arg_regex": {"sql": "(?i)drop\\s+table"},
                },
            ]
        }
    )
    assert policy.match(_request("db.query", {"env": "prod", "sql": "select 1"}), "L1").id == "no-prod"
    assert policy.match(_request("db.query", {"env": "dev", "sql": "select 1"}), "L1") is None
    assert policy.match(_request("db.query", {"env": "dev", "sql": "DROP TABLE x"}), "L1").id == "no-drop"
    # 参数缺失时不得误命中
    assert policy.match(_request("db.query", {}), "L1") is None


def test_missing_policy_file_reports_clear_error(tmp_path):
    with pytest.raises(PolicyError, match="不存在"):
        PolicySet.load(tmp_path / "nope.json")


def test_malformed_json_reports_clear_error(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PolicyError, match="合法 JSON"):
        PolicySet.load(path)


def test_rule_serialization_keeps_optional_fields():
    rule = Rule(id="r", effect="allow", tools=["fs.read"], obligations=["log"], bypass_review=True)
    data = rule.to_dict()
    assert data["obligations"] == ["log"]
    assert data["bypass_review"] is True
    assert json.loads(json.dumps(data))["id"] == "r"
