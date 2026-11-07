"""M3 策略包版本化与灰度的语义测试。

断言的是语义（落哪个版本 / 回滚只改一份配置 / 旧 hash 可复核），
不是"函数返回了"。
"""

from __future__ import annotations

import json

import pytest

from gateway.decide import ActionRequest
from gateway.engine import DecisionEngine
from gateway.policy import PolicyError, PolicySet
from gateway.registry import PolicyRegistry

# 两个版本的差异要能从裁决结果上区分出来：
# v1 放行 fs.read；v2 收紧为拒绝 fs.read（改成要求审批也行，拒绝最直接）。
V1_RULES = [
    {"id": "read", "priority": 100, "effect": "allow", "tools": ["fs.read"], "risk_at_most": "L0"},
    {"id": "fallback", "priority": 0, "effect": "deny", "tools": ["*"]},
]
V2_RULES = [
    {"id": "read-strict", "priority": 100, "effect": "deny", "tools": ["fs.read"],
     "reason": "v2 收紧读取"},
    {"id": "fallback", "priority": 0, "effect": "deny", "tools": ["*"]},
]


def _policy_dict(name: str, version: int, rules: list[dict]) -> dict:
    return {
        "name": name,
        "version": version,
        "default_effect": "deny",
        "review_floor": "L3",
        "risk_ceiling": "L4",
        "rules": rules,
    }


def _routing_dict(name: str, default_version: int, canary: list[dict] | None = None) -> dict:
    data = {"name": name, "default_version": default_version}
    if canary:
        data["canary"] = canary
    return data


def _write_registry(tmp_path, name="default", v1=None, v2=None, routing=None) -> str:
    v1 = v1 or _policy_dict(name, 1, V1_RULES)
    v2 = v2 or _policy_dict(name, 2, V2_RULES)
    routing = routing if routing is not None else _routing_dict(name, 2)
    (tmp_path / f"{name}@1.json").write_text(json.dumps(v1), encoding="utf-8")
    (tmp_path / f"{name}@2.json").write_text(json.dumps(v2), encoding="utf-8")
    (tmp_path / "routing.json").write_text(json.dumps(routing), encoding="utf-8")
    return str(tmp_path)


def _request(actor: str = "bot-a", tool: str = "fs.read") -> ActionRequest:
    return ActionRequest(tool=tool, args={"path": "notes.txt"}, actor=actor)


# ----------------------------------------------------------------------
# 加载与默认解析
# ----------------------------------------------------------------------
def test_load_directory_and_default_version(tmp_path):
    reg = PolicyRegistry.load(_write_registry(tmp_path))
    assert reg.versions() == [1, 2]
    # 默认版本是 2：fs.read 被 v2 收紧为拒绝
    assert reg.resolve("someone").version == 2
    assert reg.resolve("someone").match(_request(), "L0").id == "read-strict"


def test_actor_pattern_canary_pins_actor_to_version(tmp_path):
    routing = _routing_dict("default", 2, canary=[{"actors": ["bot-*"], "version": 1}])
    reg = PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    assert reg.resolve("bot-alpha").version == 1
    assert reg.resolve("human-alice").version == 2
    # 同 actor 稳定：多次解析结果一致
    assert all(reg.resolve("bot-alpha").version == 1 for _ in range(20))


def test_percent_canary_is_deterministic(tmp_path):
    routing = _routing_dict("default", 2, canary=[{"percent": 100, "version": 1}])
    reg = PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    # percent=100 → 任何 actor 都落 v1，且逐次稳定
    assert reg.resolve("actor-x").version == 1
    assert all(reg.resolve("actor-x").version == 1 for _ in range(20))


def test_percent_canary_bucket_is_stable_across_instances(tmp_path):
    routing = _routing_dict("default", 2, canary=[{"percent": 50, "version": 1}])
    reg_a = PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    reg_b = PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    for actor in ("a", "b", "c", "agent-007", "worker-1"):
        assert reg_a.resolve(actor).version == reg_b.resolve(actor).version


# ----------------------------------------------------------------------
# 引擎集成：decide 返回 policy_version，版本决定裁决语义
# ----------------------------------------------------------------------
def test_engine_with_registry_decides_by_resolved_version(tmp_path, clock):
    routing = _routing_dict("default", 2, canary=[{"actors": ["legacy-*"], "version": 1}])
    reg = PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    engine = DecisionEngine(policy=reg, clock=clock)

    # legacy actor 落 v1 → allow
    d_old = engine.decide(_request(actor="legacy-bot"))
    assert d_old.effect == "allow"
    assert d_old.policy_version == 1
    assert d_old.policy_hash == reg.policy_for_version(1).hash

    # 其他 actor 落 v2 → deny，版本与 hash 对得上
    d_new = engine.decide(_request(actor="fresh-bot"))
    assert d_new.effect == "deny"
    assert d_new.policy_version == 2
    assert d_new.policy_hash == reg.policy_for_version(2).hash


def test_engine_with_single_policy_still_reports_version(clock, policy_dict):
    engine = DecisionEngine(
        policy=PolicySet.from_dict(policy_dict),
        clock=clock,
    )
    decision = engine.decide(ActionRequest(tool="fs.read", args={"path": "/tmp/a"}, actor="u"))
    assert decision.policy_version == policy_dict["version"]
    assert decision.policy_hash  # 语义：决策永远能追到 version + hash


def test_engine_decision_survives_json_roundtrip_with_version(clock, tmp_path):
    reg = PolicyRegistry.load(_write_registry(tmp_path))
    engine = DecisionEngine(policy=reg, clock=clock)
    decision = engine.decide(_request())
    restored = type(decision).from_dict(decision.to_dict())
    assert restored.policy_version == decision.policy_version
    assert restored.policy_hash == decision.policy_hash


# ----------------------------------------------------------------------
# 回滚：只改一份配置
# ----------------------------------------------------------------------
def test_rollback_rewrites_only_routing_file(tmp_path):
    reg = PolicyRegistry.load(_write_registry(tmp_path))
    before = {
        p.name: p.read_text(encoding="utf-8")
        for p in tmp_path.glob("*.json")
        if p.name != "routing.json"
    }
    reg.rollback(1)
    after = {
        p.name: p.read_text(encoding="utf-8")
        for p in tmp_path.glob("*.json")
        if p.name != "routing.json"
    }
    assert before == after  # 各版本策略文件一个字节都没动
    # 重新加载：默认版本已是 1，任何 actor 都落 v1
    reloaded = PolicyRegistry.load(str(tmp_path))
    assert reloaded.resolve("bot-a").version == 1
    assert reloaded.resolve("anyone").version == 1


def test_engine_follows_rollback_without_restart(tmp_path, clock):
    reg = PolicyRegistry.load(_write_registry(tmp_path))
    engine = DecisionEngine(policy=reg, clock=clock)
    assert engine.decide(_request()).effect == "deny"  # v2 收紧
    reg.rollback(1)
    assert engine.decide(_request()).effect == "allow"  # 回滚后同一动作放行


# ----------------------------------------------------------------------
# 旧版本裁决可用原 hash 复核
# ----------------------------------------------------------------------
def test_old_version_hash_still_verifiable_after_rollback(tmp_path, clock):
    routing = _routing_dict("default", 2, canary=[{"actors": ["legacy-*"], "version": 1}])
    reg = PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    engine = DecisionEngine(policy=reg, clock=clock)
    assert reg.resolve("legacy-bot").version == 1
    historical = engine.decide(_request(actor="legacy-bot"))
    assert historical.policy_version == 1

    # 场景：随后整体回滚/切换到 v2（灰度清空，所有人落默认版本）
    reg.rollback(2)
    assert reg.resolve("legacy-bot").version == 2

    # 旧版本策略对象仍可取回，内容 hash 与历史决策一致 → 复核通过
    v1 = reg.policy_for_version(historical.policy_version)
    assert v1.hash == historical.policy_hash
    # 且旧版本求值语义不变（确定性回放）
    assert v1.match(_request(actor="legacy-bot"), "L0").effect == "allow"


def test_policy_for_version_rejects_unknown_version(tmp_path):
    reg = PolicyRegistry.load(_write_registry(tmp_path))
    with pytest.raises(PolicyError, match="不存在"):
        reg.policy_for_version(99)


# ----------------------------------------------------------------------
# 配置校验：错误一次性报全
# ----------------------------------------------------------------------
def test_missing_routing_file_rejected(tmp_path):
    v1 = _policy_dict("default", 1, V1_RULES)
    (tmp_path / "default@1.json").write_text(json.dumps(v1), encoding="utf-8")
    with pytest.raises(PolicyError, match="routing.json"):
        PolicyRegistry.load(str(tmp_path))


def test_routing_referencing_missing_version_rejected(tmp_path):
    routing = _routing_dict("default", 3)
    with pytest.raises(PolicyError, match="default_version=3"):
        PolicyRegistry.load(_write_registry(tmp_path, routing=routing))


def test_filename_content_mismatch_rejected(tmp_path):
    bad = _policy_dict("default", 2, V2_RULES)  # 内容 version=2，文件名却是 @1
    (tmp_path / "default@1.json").write_text(json.dumps(bad), encoding="utf-8")
    (tmp_path / "routing.json").write_text(json.dumps(_routing_dict("default", 1)), encoding="utf-8")
    with pytest.raises(PolicyError, match="不一致"):
        PolicyRegistry.load(str(tmp_path))


def test_validation_errors_reported_all_at_once(tmp_path):
    # default_version 指向缺失版本 + canary 指向缺失版本 + canary 字段非法
    routing = {
        "name": "default",
        "default_version": 9,
        "canary": [{"actors": ["bot-*"]}, {"percent": 200, "version": 7}],
    }
    with pytest.raises(PolicyError) as exc_info:
        PolicyRegistry.load(_write_registry(tmp_path, routing=routing))
    message = str(exc_info.value)
    assert "default_version=9" in message
    assert "canary[0]" in message
    assert "canary[1]" in message


def test_canary_unknown_field_rejected(tmp_path):
    routing = _routing_dict("default", 2, canary=[{"actors": ["x"], "version": 1, "weight": 5}])
    with pytest.raises(PolicyError, match="weight"):
        PolicyRegistry.load(_write_registry(tmp_path, routing=routing))


# ----------------------------------------------------------------------
# 配额：记账与版本无关，取默认版本的 quotas
# ----------------------------------------------------------------------
def test_quota_limits_come_from_default_version(tmp_path, clock):
    v2 = _policy_dict("default", 2, V2_RULES)
    v2["quotas"] = {"capped-bot": {"max_steps_per_day": 1}}
    routing = _routing_dict("default", 2, canary=[{"actors": ["capped-bot"], "version": 1}])
    reg = PolicyRegistry.load(_write_registry(tmp_path, v2=v2, routing=routing))
    engine = DecisionEngine(policy=reg, clock=clock)
    # capped-bot 灰度落 v1，但配额记账取默认版本 v2 的配置，不能靠换版本绕配额
    assert reg.resolve("capped-bot").version == 1
    assert engine.decide(_request(actor="capped-bot")).effect == "allow"
    second = engine.decide(_request(actor="capped-bot"))
    assert second.effect == "deny"
    assert "quota_exceeded" in second.reason
