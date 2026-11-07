"""审批闸门：把"高风险但业务上必须做"的动作从拒绝变成有据可查的一次放行。

四个设计取舍：
1. 票据绑定**动作指纹**（工具+参数+actor+task+step），不能挪用到别的动作上；
2. 票据**一次性**，消费后立即作废，杜绝"批一次、跑一万次"；
3. 票据**有有效期**，默认 15 分钟，过期按未批准处理；
4. 状态只在内存，进程重启即在途审批全部失效——失效方向是拒绝，不是放行；
5. 审批人身份（M5）：策略配置了 `approvers` 白名单后，approve/deny 必须
   来自登记人且携带正确 HMAC 签名；发起人自审始终被禁止。
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping

from .approvers import ApproverRegistry, signature_digest
from .decide import ActionRequest, canonical_json

PENDING = "pending"
APPROVED = "approved"
DENIED = "denied"
CONSUMED = "consumed"
EXPIRED = "expired"

DEFAULT_TTL_SECONDS = 900


class ApprovalError(ValueError):
    """审批状态机不允许的迁移。"""


class UnknownApproverError(ApprovalError):
    """审批人不在策略白名单里（HTTP 语义：403）。"""


class BadSignatureError(ApprovalError):
    """审批签名缺失或不匹配（HTTP 语义：401）。"""


class SelfApprovalError(ApprovalError):
    """发起人试图批准自己的动作（HTTP 语义：403）。"""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Ticket:
    id: str
    fingerprint: str
    summary: Mapping[str, Any]
    created_at: datetime
    expires_at: datetime
    status: str = PENDING
    approvers_required: int = 1
    approvals: list[str] = field(default_factory=list)
    decided_by: str | None = None
    decided_at: datetime | None = None
    reason: str = ""
    # 最近一次通过身份校验的审批签名的 sha256 摘要（不落原始签名）。
    signature_digest: str = ""

    @property
    def expired(self) -> bool:
        return self.status == EXPIRED

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "fingerprint": self.fingerprint,
            "summary": dict(self.summary),
            "created_at": self.created_at.isoformat(timespec="seconds"),
            "expires_at": self.expires_at.isoformat(timespec="seconds"),
            "status": self.status,
            "approvers_required": self.approvers_required,
            "approvals": list(self.approvals),
            "decided_by": self.decided_by,
            "decided_at": self.decided_at.isoformat(timespec="seconds") if self.decided_at else None,
            "reason": self.reason,
            "signature_digest": self.signature_digest,
        }


class ApprovalStore:
    def __init__(
        self,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        clock: Callable[[], datetime] | None = None,
        approvers: ApproverRegistry | None = None,
    ) -> None:
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds 必须为正")
        self.ttl_seconds = ttl_seconds
        self._clock = clock or _utc_now
        self._tickets: dict[str, Ticket] = {}
        # 白名单为 None 表示策略未配置 approvers，保持旧行为：不校验身份（见 docs/POLICY-SPEC.md）。
        # 引擎会在构造时按策略配置注入；一旦配置了白名单，签名与登记检查立即生效。
        self.approvers = approvers

    # -- 创建 ---------------------------------------------------------
    def create(
        self,
        request: ActionRequest,
        risk: str = "L0",
        rule_id: str | None = None,
        approvers_required: int = 1,
        ttl_seconds: int | None = None,
    ) -> Ticket:
        now = self._clock()
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        ticket = Ticket(
            id="tk_" + secrets.token_hex(8),
            fingerprint=request.fingerprint,
            summary={
                "tool": request.tool,
                "risk": risk,
                "rule_id": rule_id,
                "actor": request.actor,
                "task_id": request.task_id,
                "step": request.step,
                # 只留摘要与截断预览：审批人需要看懂"批什么"，但不必把全量参数长期留档
                "args_digest": request.fingerprint,
                "args_preview": canonical_json(dict(request.args))[:400],
            },
            created_at=now,
            expires_at=now + timedelta(seconds=ttl),
            approvers_required=max(1, approvers_required),
        )
        self._tickets[ticket.id] = ticket
        return ticket

    # -- 查询 ---------------------------------------------------------
    def get(self, ticket_id: str | None) -> Ticket | None:
        if not ticket_id:
            return None
        ticket = self._tickets.get(ticket_id)
        if ticket is not None:
            self._refresh(ticket)
        return ticket

    def list_pending(self) -> list[Ticket]:
        result = []
        for ticket in list(self._tickets.values()):
            self._refresh(ticket)
            if ticket.status == PENDING:
                result.append(ticket)
        return result

    def _refresh(self, ticket: Ticket) -> None:
        if ticket.status in (PENDING, APPROVED) and self._clock() >= ticket.expires_at:
            ticket.status = EXPIRED

    # -- 审批 ---------------------------------------------------------
    def approve(self, ticket_id: str, approver: str, note: str = "", signature: str = "") -> Ticket:
        ticket = self._require(ticket_id)
        if not approver or not approver.strip():
            raise ApprovalError("审批人不能为空")
        self._check_identity(ticket, approver, "approve", note, signature)
        ticket.signature_digest = signature_digest(signature)
        # 自审禁止始终启用：发起人不得批准自己的动作，无论是否配置白名单。
        if approver == str(ticket.summary.get("actor") or ""):
            raise SelfApprovalError(f"发起人 {approver} 不得批准自己的动作（自审禁止）")
        if ticket.status == EXPIRED:
            raise ApprovalError(f"票据已过期: {ticket_id}")
        if ticket.status != PENDING:
            raise ApprovalError(f"票据状态为 {ticket.status}，不可再审批")
        if approver not in ticket.approvals:
            ticket.approvals.append(approver)
        if len(ticket.approvals) >= ticket.approvers_required:
            ticket.status = APPROVED
            ticket.decided_by = approver
            ticket.decided_at = self._clock()
            ticket.reason = note
            ticket.signature_digest = signature_digest(signature)
        return ticket

    def deny(self, ticket_id: str, approver: str, reason: str = "", signature: str = "") -> Ticket:
        ticket = self._require(ticket_id)
        if not approver or not approver.strip():
            raise ApprovalError("审批人不能为空")
        self._check_identity(ticket, approver, "deny", reason, signature)
        ticket.signature_digest = signature_digest(signature)
        if ticket.status != PENDING:
            raise ApprovalError(f"票据状态为 {ticket.status}，不可再否决")
        ticket.status = DENIED
        ticket.decided_by = approver
        ticket.decided_at = self._clock()
        ticket.reason = reason
        ticket.signature_digest = signature_digest(signature)
        return ticket

    def consume(self, ticket_id: str, fingerprint: str) -> tuple[bool, str]:
        """消费票据。成功即作废；任何一项检查不过都返回 False。"""
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            return False, "unknown_ticket"
        self._refresh(ticket)
        if ticket.status == CONSUMED:
            return False, "already_consumed"
        if ticket.status == EXPIRED:
            return False, "expired"
        if ticket.status == DENIED:
            return False, "denied"
        if ticket.status != APPROVED:
            return False, "not_approved"
        if ticket.fingerprint != fingerprint:
            return False, "fingerprint_mismatch"
        ticket.status = CONSUMED
        return True, "consumed"

    def _check_identity(self, ticket: Ticket, approver: str, action: str, note: str, signature: str) -> None:
        """白名单 + 动作签名校验。未配置白名单时不做校验（保持零配置可用）。"""
        registry = self.approvers
        if registry is None:
            return
        if not registry.is_registered(approver):
            raise UnknownApproverError(f"审批人 {approver} 未在策略 approvers 白名单中登记")
        if not registry.verify(approver, ticket.id, action, signature, note or ""):
            raise BadSignatureError(f"审批人 {approver} 对票据 {ticket.id} 的 {action} 签名缺失或不匹配")

    # -- 内部 ---------------------------------------------------------
    def _require(self, ticket_id: str) -> Ticket:
        ticket = self._tickets.get(ticket_id)
        if ticket is None:
            raise ApprovalError(f"票据不存在: {ticket_id}")
        self._refresh(ticket)
        return ticket
