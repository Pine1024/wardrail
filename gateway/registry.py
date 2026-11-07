"""策略包多版本注册表：`name@version` 文件共存 + `routing.json` 灰度路由。

与 ROADMAP M3 对应的三条边界：
1. **回滚只改一份配置**：切版本永远只编辑 `routing.json`，各版本策略文件不动；
2. **灰度是确定性的**：actor → 版本的映射只依赖 (策略名, actor, 路由配置)，
   同一 actor 在同一配置下永远落在同一版本，可回放复核；
3. **旧版本裁决可复核**：每个版本的 PolicySet 内容不变则 hash 不变，
   历史决策里的 `policy_hash` / `policy_version` 永远能对上账。

目录形态（纯 JSON，零第三方依赖）::

    policies/
      default@1.json     # 各版本策略，文件名必须与内容 name/version 一致
      default@2.json
      routing.json       # 唯一的路由配置：default_version + canary 灰度规则

routing.json::

    {
      "name": "default",
      "default_version": 2,
      "canary": [
        {"actors": ["bot-*"], "version": 1},
        {"percent": 20, "version": 1}
      ]
    }

canary 按顺序求值，第一条命中即生效；`actors` 用 fnmatch 通配，
`percent` 按 sha256(name|actor) % 100 < percent 分桶（0=暂停灰度，100=全量）。
"""

from __future__ import annotations

import json
import re
import threading
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Mapping

from .decide import sha256_hex
from .policy import PolicyError, PolicySet

ROUTING_FILENAME = "routing.json"
_FILENAME_RE = re.compile(r"^(?P<name>[A-Za-z0-9_.\-]+)@(?P<version>[0-9]+)\.json$")
_ALLOWED_ROUTING_KEYS = {"name", "default_version", "canary"}
_ALLOWED_CANARY_KEYS = {"actors", "percent", "version"}


class PolicyRegistry:
    """一组命名版本 + 一份灰度路由配置。线程安全：resolve 无共享可变状态。"""

    def __init__(
        self,
        policies: Mapping[int, PolicySet],
        name: str,
        default_version: int,
        canary: tuple[Mapping[str, Any], ...] = (),
        source_path: str | None = None,
    ) -> None:
        self._policies = dict(policies)
        self.name = str(name)
        self.default_version = int(default_version)
        self.canary = tuple(dict(entry) for entry in canary)
        self.source_path = source_path
        self.validate()
        self._default = self._policies[self.default_version]

    # ------------------------------------------------------------------
    # 校验：错误一次性报全
    # ------------------------------------------------------------------
    def validate(self) -> None:
        errors: list[str] = []
        if not self._policies:
            errors.append("注册表为空：目录中没有任何 name@version.json 策略文件")
        for version, policy in sorted(self._policies.items()):
            if policy.name != self.name:
                errors.append(
                    f"版本 {version} 的策略 name={policy.name!r} 与注册表 name={self.name!r} 不一致"
                )
        if self.default_version not in self._policies:
            errors.append(
                f"default_version={self.default_version} 不存在，"
                f"可用版本: {sorted(self._policies)}"
            )
        for index, entry in enumerate(self.canary):
            unknown = set(entry) - _ALLOWED_CANARY_KEYS
            if unknown:
                errors.append(f"canary[{index}] 含未知字段: {sorted(unknown)}")
            version = entry.get("version")
            if not isinstance(version, int) or isinstance(version, bool):
                errors.append(f"canary[{index}] version 必须是整数")
            elif version not in self._policies:
                errors.append(f"canary[{index}] 指向不存在的版本: {version!r}")
            has_actors = "actors" in entry
            has_percent = "percent" in entry
            if has_actors == has_percent:
                errors.append(f"canary[{index}] 必须且只能指定 actors 或 percent 之一")
            if has_actors:
                actors = entry.get("actors")
                if (
                    not isinstance(actors, list)
                    or not actors
                    or not all(isinstance(a, str) and a.strip() for a in actors)
                ):
                    errors.append(f"canary[{index}] actors 必须是非空字符串数组")
            if has_percent:
                percent = entry.get("percent")
                if (
                    not isinstance(percent, int)
                    or isinstance(percent, bool)
                    or not 0 <= percent <= 100
                ):
                    errors.append(f"canary[{index}] percent 必须是 0–100 的整数")
        if errors:
            raise PolicyError("; ".join(errors))

    # ------------------------------------------------------------------
    # 解析：actor → PolicySet（确定性，可回放）
    # ------------------------------------------------------------------
    def resolve(self, actor: str) -> PolicySet:
        for entry in self.canary:
            actors = entry.get("actors")
            if actors is not None:
                if any(fnmatchcase(actor, pattern) for pattern in actors):
                    return self._policies[entry["version"]]
            elif "percent" in entry:
                bucket = int(sha256_hex(f"{self.name}|{actor}")[:8], 16) % 100
                if bucket < entry["percent"]:
                    return self._policies[entry["version"]]
        return self._default

    # ------------------------------------------------------------------
    # 版本访问：旧版本裁决仍可用原 hash 复核
    # ------------------------------------------------------------------
    def policy_for_version(self, version: int) -> PolicySet:
        try:
            return self._policies[int(version)]
        except (KeyError, TypeError, ValueError) as exc:
            raise PolicyError(f"版本 {version!r} 不存在，可用版本: {sorted(self._policies)}") from exc

    def versions(self) -> list[int]:
        return sorted(self._policies)

    @property
    def version(self) -> int:
        """默认版本号（供 server /health 展示）。"""
        return self.default_version

    @property
    def hash(self) -> str:
        """默认版本策略的内容哈希（供 server /health 展示）。"""
        return self._default.hash

    # ------------------------------------------------------------------
    # 路由持久化：回滚 = 重写这一份 routing.json
    # ------------------------------------------------------------------
    def to_routing_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "default_version": self.default_version,
        }
        if self.canary:
            data["canary"] = [dict(entry) for entry in self.canary]
        return data

    def save_routing(self, path: str | Path | None = None) -> Path:
        if path is None:
            if self.source_path is None:
                raise PolicyError("注册表不是从目录加载的，没有 routing.json 可写")
            path = Path(self.source_path) / ROUTING_FILENAME
        target = Path(path)
        target.write_text(
            json.dumps(self.to_routing_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return target

    def rollback(self, version: int, path: str | Path | None = None) -> PolicySet:
        """回滚到指定版本：清空灰度、改默认版本，只落一份 routing.json。"""
        target = self.policy_for_version(version)
        self.default_version = int(version)
        self.canary = ()
        self.validate()
        self._default = target
        self.save_routing(path)
        return target

    # ------------------------------------------------------------------
    # 从目录加载
    # ------------------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path) -> "PolicyRegistry":
        directory = Path(path)
        if not directory.is_dir():
            raise PolicyError(f"策略目录不存在或不是目录: {directory}")
        errors: list[str] = []
        policies: dict[int, PolicySet] = {}
        name: str | None = None

        for file in sorted(directory.glob("*.json")):
            if file.name == ROUTING_FILENAME:
                continue
            match = _FILENAME_RE.match(file.name)
            if match is None:
                errors.append(f"策略文件名不符合 name@version.json 规范: {file.name}")
                continue
            try:
                policy = PolicySet.load(file)
            except PolicyError as exc:
                errors.append(f"加载 {file.name} 失败: {exc}")
                continue
            file_version = int(match.group("version"))
            if policy.version != file_version:
                errors.append(
                    f"{file.name}: 文件名版本 {file_version} 与内容 version={policy.version} 不一致"
                )
            if file_version in policies:
                errors.append(f"版本重复: {file_version}（{file.name}）")
            if name is None:
                name = policy.name
            elif policy.name != name:
                errors.append(
                    f"{file.name}: 策略 name={policy.name!r} 与目录内其他版本 name={name!r} 不一致"
                )
            policies[file_version] = policy

        routing_path = directory / ROUTING_FILENAME
        canary: tuple[Mapping[str, Any], ...] = ()
        default_version: int | None = None
        routing_name: str | None = name
        if routing_path.exists():
            try:
                routing = json.loads(routing_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                errors.append(f"{ROUTING_FILENAME} 不是合法 JSON: {exc}")
                routing = None
            if isinstance(routing, Mapping):
                unknown = set(routing) - _ALLOWED_ROUTING_KEYS
                if unknown:
                    errors.append(f"{ROUTING_FILENAME} 含未知字段: {sorted(unknown)}")
                if "default_version" not in routing:
                    errors.append(f"{ROUTING_FILENAME} 缺少 default_version")
                elif not isinstance(routing["default_version"], int) or isinstance(
                    routing["default_version"], bool
                ):
                    errors.append(f"{ROUTING_FILENAME} default_version 必须是整数")
                else:
                    default_version = int(routing["default_version"])
                if "name" in routing:
                    routing_name = str(routing["name"])
                raw_canary = routing.get("canary") or []
                if not isinstance(raw_canary, list):
                    errors.append(f"{ROUTING_FILENAME} canary 必须是数组")
                else:
                    for index, entry in enumerate(raw_canary):
                        if isinstance(entry, Mapping):
                            canary = (*canary, entry)
                        else:
                            errors.append(f"canary[{index}] 必须是对象")
        else:
            errors.append(f"缺少 {ROUTING_FILENAME}（路由配置是回滚与灰度的唯一入口）")

        if not policies and not any("name@version.json" in e for e in errors):
            errors.append("目录中没有任何 name@version.json 策略文件")

        if default_version is None:
            default_version = -1
        if name is not None and routing_name is not None and routing_name != name:
            errors.append(
                f"{ROUTING_FILENAME} name={routing_name!r} 与策略文件 name={name!r} 不一致"
            )
        if name is None:
            name = routing_name or "default"
        if errors:
            raise PolicyError("; ".join(errors))
        assert default_version is not None
        return cls(
            policies=policies,
            name=name,
            default_version=default_version,
            canary=canary,
            source_path=str(directory),
        )


__all__ = ["PolicyRegistry", "ROUTING_FILENAME"]
