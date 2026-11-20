"""策略变更对照 CLI（M12）：把"这次策略改版到底改了什么"一条命令说清楚。

对比两份策略（纯 JSON 文件），输出确定性 JSON 差异报告::

    python3 -m gateway policy diff old.json new.json
    python3 -m gateway policy diff old.json new.json --out diff.json

报告内容：
- old/new 各自的 path、name、version、hash（hash 与裁决留痕里的 policy_hash 同源）；
- 全局配置变化（name / version / default_effect / review_floor / risk_ceiling）；
- 日配额 `quotas` 按 key 逐项变化；
- 审批人白名单变化只报**名单**（新增/移除的审批人名），不输出密钥明文；
- 规则差异：新增 / 删除 / 修改，修改按字段列出 old→new（按规则 id 与字段名排序，
  同一策略改写规则在 JSON 数组里的顺序不影响结果）。

设计约束（与策略加载、audit CLI 同一原则）：
- **纯 JSON、stdlib 实现**：不引入任何第三方依赖；
- **输入错误一次报全**：两份文件各自的问题（缺失 / JSON 非法 / 策略校验失败）
  在一次输出里全部列出，不修一个报一个；
- **输出确定性**：同输入同参数两次运行逐字节一致，可入审计归档；
- 规则按**语义**比较（经 PolicySet 归一化后的字段），不比较 JSON 原文排版。

退出码：0 两份策略语义一致 / 1 存在差异 / 2 输入错误（文件缺失、JSON 非法、
策略校验失败、子命令非法）。1 与 diff(1) 同义，可直接作 CI 门禁：改策略必须
带上一份评审过的 diff。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

from .policy import PolicyError, PolicySet

EXIT_IDENTICAL = 0
EXIT_DIFF = 1
EXIT_INPUT_ERROR = 2

# 全局配置里参与对照的字段（quotas / approvers 单独处理）
_META_FIELDS = ("name", "version", "default_effect", "review_floor", "risk_ceiling")


def diff_policy_sets(old: PolicySet, new: PolicySet) -> dict[str, Any]:
    """对照两份已通过校验的策略，返回确定性差异字典。"""
    meta_changes = [
        {"field": field, "old": getattr(old, field), "new": getattr(new, field)}
        for field in _META_FIELDS
        if getattr(old, field) != getattr(new, field)
    ]

    quota_changes = _diff_flat_mappings(old.quotas, new.quotas)

    # 审批人白名单：只对照名单，密钥明文不进报告
    approvers_added = sorted(set(new.approvers) - set(old.approvers))
    approvers_removed = sorted(set(old.approvers) - set(new.approvers))

    old_rules = {rule.id: rule.to_dict() for rule in old.rules}
    new_rules = {rule.id: rule.to_dict() for rule in new.rules}

    rules_added = [new_rules[rule_id] for rule_id in sorted(set(new_rules) - set(old_rules))]
    rules_removed = [old_rules[rule_id] for rule_id in sorted(set(old_rules) - set(new_rules))]
    rules_changed = []
    for rule_id in sorted(set(old_rules) & set(new_rules)):
        changes = _diff_flat_mappings(old_rules[rule_id], new_rules[rule_id])
        if changes:
            rules_changed.append({"id": rule_id, "changes": changes})

    identical = not (
        meta_changes or quota_changes or approvers_added or approvers_removed
        or rules_added or rules_removed or rules_changed
    )
    return {
        "old": _policy_identity(old),
        "new": _policy_identity(new),
        "identical": identical,
        "meta_changes": meta_changes,
        "quota_changes": quota_changes,
        "approvers_added": approvers_added,
        "approvers_removed": approvers_removed,
        "rules_added": rules_added,
        "rules_removed": rules_removed,
        "rules_changed": rules_changed,
    }


def _policy_identity(policy: PolicySet) -> dict[str, Any]:
    return {
        "path": policy.source_path,
        "name": policy.name,
        "version": policy.version,
        "hash": policy.hash,
    }


def _diff_flat_mappings(old: Mapping[str, Any], new: Mapping[str, Any]) -> list[dict[str, Any]]:
    """两个扁平 dict 的逐 key 对照：新增 / 删除 / 值变化，按 key 排序。

    值统一转 JSON 可比较形态（列表 vs 元组视为同值），保证结果可序列化且确定。
    """
    changes: list[dict[str, Any]] = []
    for key in sorted(set(old) | set(new)):
        old_value = old.get(key)
        new_value = new.get(key)
        if json.dumps(old_value, sort_keys=True, default=_json_default) == json.dumps(
            new_value, sort_keys=True, default=_json_default
        ):
            continue
        changes.append({
            "key": key,
            "old": None if key not in old else old_value,
            "new": None if key not in new else new_value,
        })
    return changes


def _json_default(value: Any) -> str:
    if isinstance(value, (set, frozenset, tuple)):
        return json.dumps(sorted(str(item) for item in value))
    return str(value)


def load_policies(old_path: str | Path, new_path: str | Path) -> tuple[PolicySet, PolicySet]:
    """加载两份策略；两份文件各自的加载错误一次性报全（PolicyError）。"""
    errors: list[str] = []
    old: PolicySet | None = None
    new: PolicySet | None = None
    for label, path in (("旧策略", old_path), ("新策略", new_path)):
        try:
            policy = PolicySet.load(path)
        except PolicyError as exc:
            errors.append(f"{label} {path}: {exc}")
            continue
        if label == "旧策略":
            old = policy
        else:
            new = policy
    if errors:
        raise PolicyError("; ".join(errors))
    assert old is not None and new is not None  # 上面的 errors 已兜住
    return old, new


def _report_to_string(diff: dict[str, Any]) -> str:
    return json.dumps(diff, ensure_ascii=False, indent=2, sort_keys=True)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] != "diff":
        print("用法: python3 -m gateway policy diff OLD.json NEW.json [--out FILE]", file=sys.stderr)
        return EXIT_INPUT_ERROR

    parser = argparse.ArgumentParser(
        prog="wardrail-gateway policy diff", description="对照两份策略，输出确定性差异报告"
    )
    parser.add_argument("old", help="旧策略 JSON 文件")
    parser.add_argument("new", help="新策略 JSON 文件")
    parser.add_argument("--out", default=None, help="差异报告写入该文件（stdout 不重复输出）")
    args = parser.parse_args(argv[1:])

    try:
        old, new = load_policies(args.old, args.new)
    except PolicyError as exc:
        print(f"策略加载失败: {exc}", file=sys.stderr)
        return EXIT_INPUT_ERROR

    diff = diff_policy_sets(old, new)
    report = _report_to_string(diff)
    if args.out:
        Path(args.out).write_text(report + "\n", encoding="utf-8")
    else:
        print(report)
    return EXIT_IDENTICAL if diff["identical"] else EXIT_DIFF


if __name__ == "__main__":
    raise SystemExit(main())
