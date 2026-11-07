"""审批人白名单与动作签名：让"谁批的"可以被验证，而不是谁都能批。

三条语义（对应 ROADMAP M5）：
1. **白名单**：策略里显式登记的审批人才能调 approve / deny；
   未登记的一律 403（`UnknownApproverError`）。
2. **动作签名**：每次审批必须携带
   `HMAC-SHA256(secret, ticket_id + "\n" + action + "\n" + note)`，
   签名缺失或不匹配一律 401（`BadSignatureError`）——拿到票据 id 不等于能批。
3. **自审禁止**：发起人（`request.actor`）不得批准自己的动作，
   违者 403（`SelfApprovalError`）。该检查**始终启用**，与是否配置白名单无关。

边界：不做口令轮换、不做多因子、不做集中式身份系统——
身份来自部署方，wardrail 只验证"这个人对这张票据有没有合法签名"。
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Mapping

SIGNATURE_ACTIONS = ("approve", "deny")


def signature_message(ticket_id: str, action: str, note: str) -> str:
    """签名的被签对象：票据 + 动作 + 备注，三者缺一签名即失效。"""
    return f"{ticket_id}\n{action}\n{note or ''}"


def parse_approvers(config: Any) -> dict[str, str]:
    """校验策略 `approvers` 配置，返回 {审批人: 密钥}。

    合法形态：`{审批人: {"secret": "非空字符串"}}`。错误一次性报出
    （由 PolicySet.validate 聚合），不静默忽略任何一条。
    """
    if config is None:
        return {}
    if not isinstance(config, Mapping):
        raise ValueError("approvers 必须是 {审批人: {secret: ...}} 形式的对象")
    secrets: dict[str, str] = {}
    errors: list[str] = []
    for name, entry in config.items():
        name = str(name)
        if not name.strip():
            errors.append("approvers 含空审批人名")
            continue
        if not isinstance(entry, Mapping):
            errors.append(f"审批人 {name} 的配置必须是对象")
            continue
        unknown = set(entry) - {"secret"}
        if unknown:
            errors.append(f"审批人 {name} 含未知字段: {sorted(unknown)}")
        secret = entry.get("secret")
        if not isinstance(secret, str) or not secret:
            errors.append(f"审批人 {name} 缺少非空 secret")
            continue
        secrets[name] = secret
    if errors:
        raise ValueError("; ".join(errors))
    return secrets


class ApproverRegistry:
    """持有白名单密钥并计算 / 校验审批签名。"""

    def __init__(self, secrets: Mapping[str, str]) -> None:
        self._secrets: dict[str, str] = dict(secrets)

    def is_registered(self, approver: str) -> bool:
        return approver in self._secrets

    def signature(self, approver: str, ticket_id: str, action: str, note: str = "") -> str:
        """计算签名。审批人未登记时抛 KeyError，调用方应先 is_registered。"""
        key = self._secrets[approver]
        return hmac.new(
            key.encode("utf-8"),
            signature_message(ticket_id, action, note).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def verify(self, approver: str, ticket_id: str, action: str, signature: Any, note: str = "") -> bool:
        """常数时间比较；签名缺失、类型不对、不匹配都算失败。"""
        if not isinstance(signature, str) or not signature:
            return False
        if action not in SIGNATURE_ACTIONS:
            return False
        if approver not in self._secrets:
            return False
        expected = self.signature(approver, ticket_id, action, note)
        return hmac.compare_digest(expected, signature)


def signature_digest(signature: str) -> str:
    """签名的 sha256 摘要：进审计用，审计里不落原始签名（它本身是能力凭据）。"""
    return hashlib.sha256((signature or "").encode("utf-8")).hexdigest()
