"""M12 策略变更对照：差异语义 / 名单不泄密钥 / 确定性 / 退出码。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gateway import policy_diff
from gateway.__main__ import main as gateway_main
from gateway.policy import PolicyError, PolicySet
from gateway.policy_diff import (
    EXIT_DIFF,
    EXIT_IDENTICAL,
    EXIT_INPUT_ERROR,
    diff_policy_sets,
    load_policies,
)

BASE_POLICY = {
    "name": "prod",
    "version": 1,
    "default_effect": "deny",
    "review_floor": "L3",
    "risk_ceiling": "L4",
    "quotas": {"ratelimited": {"max_steps_per_day": 100}},
    "approvers": {"alice": {"secret": "alice-secret"}, "bob": {"secret": "bob-secret"}},
    "rules": [
        {"id": "read", "priority": 100, "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L0"},
        {"id": "delete", "priority": 200, "effect": "require_approval", "tools": ["fs.delete"], "risk_at_most": "L3"},
    ],
}


def _write(tmp_path: Path, policy: dict, name: str) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
    return path


def _write_pair(tmp_path: Path, old: dict | None = None, new: dict | None = None) -> tuple[Path, Path]:
    return (
        _write(tmp_path, old or BASE_POLICY, "old.json"),
        _write(tmp_path, new if new is not None else BASE_POLICY, "new.json"),
    )


# ----------------------------------------------------------------------
# 差异语义
# ----------------------------------------------------------------------
def test_identical_policies_yield_empty_diff(tmp_path):
    old_path, new_path = _write_pair(tmp_path)
    old, new = load_policies(old_path, new_path)
    diff = diff_policy_sets(old, new)
    assert diff["identical"] is True
    assert diff["meta_changes"] == []
    assert diff["rules_added"] == [] and diff["rules_removed"] == [] and diff["rules_changed"] == []
    assert diff["quota_changes"] == []
    assert diff["approvers_added"] == [] and diff["approvers_removed"] == []


def test_rule_add_and_remove_detected_with_ids(tmp_path):
    new_policy = {
        **BASE_POLICY,
        "rules": [
            {"id": "read", "priority": 100, "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L0"},
            {"id": "delete", "priority": 200, "effect": "require_approval", "tools": ["fs.delete"], "risk_at_most": "L3"},
            {"id": "net.call", "priority": 50, "effect": "allow", "tools": ["net.get"]},
        ],
    }
    old_policy = {
        **BASE_POLICY,
        "rules": [
            BASE_POLICY["rules"][0],
            {"id": "legacy", "priority": 10, "effect": "deny", "tools": ["fs.write"]},
        ],
    }
    old, new = load_policies(_write(tmp_path, old_policy, "old.json"), _write(tmp_path, new_policy, "new.json"))
    diff = diff_policy_sets(old, new)
    # 旧策略没有 delete 与 net.call，两条都算新增；按 id 排序输出
    assert [rule["id"] for rule in diff["rules_added"]] == ["delete", "net.call"]
    assert [rule["id"] for rule in diff["rules_removed"]] == ["legacy"]
    assert diff["rules_changed"] == []
    assert diff["identical"] is False


def test_rule_change_reports_field_level_old_new(tmp_path):
    new_policy = {
        **BASE_POLICY,
        "rules": [
            {"id": "read", "priority": 100, "effect": "deny", "tools": ["fs.read"], "reason": "收紧"},
            {"id": "delete", "priority": 200, "effect": "require_approval", "tools": ["fs.delete"], "risk_at_most": "L3"},
        ],
    }
    old, new = load_policies(*_write_pair(tmp_path, new=new_policy))
    diff = diff_policy_sets(old, new)
    assert diff["rules_added"] == [] and diff["rules_removed"] == []
    changed = diff["rules_changed"]
    assert len(changed) == 1 and changed[0]["id"] == "read"
    by_field = {c["key"]: c for c in changed[0]["changes"]}
    assert by_field["effect"]["old"] == "allow" and by_field["effect"]["new"] == "deny"
    # 旧规则未写 reason（归一化后缺省），字段新引入算变化
    assert by_field["reason"]["old"] is None and by_field["reason"]["new"] == "收紧"


def test_rule_reordering_in_json_is_not_a_change(tmp_path):
    reordered = {**BASE_POLICY, "rules": list(reversed(BASE_POLICY["rules"]))}
    old, new = load_policies(_write(tmp_path, BASE_POLICY, "old.json"), _write(tmp_path, reordered, "new.json"))
    diff = diff_policy_sets(old, new)
    assert diff["identical"] is True


def test_meta_and_quota_changes_reported(tmp_path):
    new_policy = {
        **BASE_POLICY,
        "version": 2,
        "review_floor": "L2",
        "quotas": {
            "ratelimited": {"max_steps_per_day": 50},
            "spendy": {"max_cost_per_day": 9.0},
        },
    }
    old, new = load_policies(*_write_pair(tmp_path, new=new_policy))
    diff = diff_policy_sets(old, new)
    meta = {c["field"]: c for c in diff["meta_changes"]}
    assert set(meta) == {"version", "review_floor"}
    assert meta["review_floor"]["old"] == "L3" and meta["review_floor"]["new"] == "L2"
    quota_keys = {c["key"] for c in diff["quota_changes"]}
    assert quota_keys == {"ratelimited", "spendy"}
    ratelimited = next(c for c in diff["quota_changes"] if c["key"] == "ratelimited")
    assert ratelimited["old"] == {"max_steps_per_day": 100}
    assert ratelimited["new"] == {"max_steps_per_day": 50}


def test_approvers_change_reports_names_not_secrets(tmp_path):
    new_policy = {
        **BASE_POLICY,
        "approvers": {"alice": {"secret": "alice-secret"}, "carol": {"secret": "carol-secret-value"}},
    }
    old, new = load_policies(*_write_pair(tmp_path, new=new_policy))
    diff = diff_policy_sets(old, new)
    assert diff["approvers_added"] == ["carol"]
    assert diff["approvers_removed"] == ["bob"]
    report = policy_diff._report_to_string(diff)
    assert "alice-secret" not in report and "carol-secret-value" not in report


def test_diff_report_carries_both_policy_hashes(tmp_path):
    new_policy = {**BASE_POLICY, "version": 2}
    old, new = load_policies(*_write_pair(tmp_path, new=new_policy))
    old_direct = PolicySet.load(_write(tmp_path, BASE_POLICY, "again.json"))
    diff = diff_policy_sets(old, new)
    assert diff["old"]["hash"] == old_direct.hash
    assert diff["new"]["hash"] != diff["old"]["hash"]
    assert diff["old"]["name"] == "prod" and diff["new"]["version"] == 2


# ----------------------------------------------------------------------
# 加载期校验：错误一次报全
# ----------------------------------------------------------------------
def test_both_files_missing_reports_both_errors_at_once(tmp_path):
    with pytest.raises(PolicyError) as excinfo:
        load_policies(tmp_path / "nope.json", tmp_path / "also-nope.json")
    message = str(excinfo.value)
    assert "nope.json" in message and "also-nope.json" in message


def test_invalid_json_and_invalid_policy_both_reported(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({**BASE_POLICY, "default_effect": "allow"}), encoding="utf-8")
    with pytest.raises(PolicyError) as excinfo:
        load_policies(broken, invalid)
    message = str(excinfo.value)
    assert "不是合法 JSON" in message and "失败必须默认拒绝" in message


# ----------------------------------------------------------------------
# CLI：退出码、确定性、--out、统一入口
# ----------------------------------------------------------------------
def test_cli_exit_codes_identical_vs_diff(tmp_path, capsys):
    old_path, new_path = _write_pair(tmp_path)
    assert policy_diff.main(["diff", str(old_path), str(new_path)]) == EXIT_IDENTICAL
    changed = {**BASE_POLICY, "version": 2}
    new_path2 = _write(tmp_path, changed, "v2.json")
    assert policy_diff.main(["diff", str(old_path), str(new_path2)]) == EXIT_DIFF
    assert capsys.readouterr().out  # 有输出


def test_cli_missing_file_is_input_error(tmp_path, capsys):
    code = policy_diff.main(["diff", str(tmp_path / "gone.json"), str(tmp_path / "also-gone.json")])
    assert code == EXIT_INPUT_ERROR
    assert "gone.json" in capsys.readouterr().err


def test_cli_bad_subcommand_is_input_error():
    assert policy_diff.main(["compare"]) == EXIT_INPUT_ERROR
    assert policy_diff.main([]) == EXIT_INPUT_ERROR


def test_cli_report_is_deterministic_bytes(tmp_path, capsys):
    changed = {**BASE_POLICY, "version": 2, "review_floor": "L2"}
    old_path, new_path = _write_pair(tmp_path, new=changed)
    policy_diff.main(["diff", str(old_path), str(new_path)])
    out1 = capsys.readouterr().out
    policy_diff.main(["diff", str(old_path), str(new_path)])
    out2 = capsys.readouterr().out
    assert out1 == out2 and out1.strip()


def test_cli_out_file_writes_report_without_stdout_duplication(tmp_path, capsys):
    changed = {**BASE_POLICY, "version": 2}
    old_path, new_path = _write_pair(tmp_path, new=changed)
    out_file = tmp_path / "diff.json"
    assert policy_diff.main(["diff", str(old_path), str(new_path), "--out", str(out_file)]) == EXIT_DIFF
    assert capsys.readouterr().out == ""
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert written["identical"] is False and written["new"]["version"] == 2


def test_gateway_entry_dispatches_policy_diff(tmp_path):
    old_path, new_path = _write_pair(tmp_path)
    assert gateway_main(["policy", "diff", str(old_path), str(new_path)]) == EXIT_IDENTICAL
    changed = _write(tmp_path, {**BASE_POLICY, "version": 2}, "v2.json")
    assert gateway_main(["policy", "diff", str(old_path), str(changed)]) == EXIT_DIFF
