"""决策引擎：把 (策略, 风险分级, 审批) 合成唯一一个可执行结论。

求值顺序是刻意固定的，每一步都能在审计里对上账：
    分级 → 配额熔断 → 上限熔断 → 规则匹配 → 复核升级 → 审批票据 → 落审计
"""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any, Callable

from .approvals import ApprovalStore
from .approvers import ApproverRegistry, parse_approvers, signature_digest
from .audit import AuditLog
from .decide import (
    EFFECT_ALLOW,
    EFFECT_DENY,
    EFFECT_REQUIRE_APPROVAL,
    ActionRequest,
    Decision,
)
from .policy import PolicySet
from .quota import QUOTA_EVENT, QUOTA_EXCEEDED_EVENT, QuotaStore, parse_quotas
from .registry import PolicyRegistry
from .risk import RiskClassifier, rank


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class DecisionEngine:
    def __init__(
        self,
        policy: PolicySet | PolicyRegistry,
        classifier: RiskClassifier | None = None,
        audit: AuditLog | None = None,
        approvals: ApprovalStore | None = None,
        clock: Callable[[], datetime] | None = None,
        quotas: QuotaStore | None = None,
    ) -> None:
        self.policy = policy
        self._registry = policy if isinstance(policy, PolicyRegistry) else None
        self.classifier = classifier or RiskClassifier()
        self._clock = clock or _utc_now
        self.audit = audit or AuditLog()
        self.approvals = approvals or ApprovalStore(clock=self._clock)
        # 未显式注入时，从策略的 quotas 配置自动构建；策略未配置则所有 actor 不限。
        # 多版本时配额记账与版本无关：始终取默认版本的 quotas，避免靠换版本绕开配额。
        if quotas is not None:
            self.quotas = quotas
        else:
            self.quotas = QuotaStore(parse_quotas(self._quota_source.quotas), clock=self._clock)
        # 审批人白名单：与配额同理，始终取默认版本的 approvers 配置，
        # 不能靠灰度换版本绕开白名单。策略未配置时保持旧行为（不校验身份）。
        if self.approvals.approvers is None:
            approver_config = self._quota_source.approvers
            if approver_config:
                self.approvals.approvers = ApproverRegistry(parse_approvers(approver_config))

    # ------------------------------------------------------------------
    @property
    def _quota_source(self) -> PolicySet:
        if self._registry is not None:
            return self._registry.policy_for_version(self._registry.default_version)
        assert isinstance(self.policy, PolicySet)
        return self.policy

    def resolve_policy(self, actor: str) -> PolicySet:
        """actor → 生效策略：多版本时按 routing.json 灰度解析，否则唯一版本。"""
        if self._registry is not None:
            return self._registry.resolve(actor)
        assert isinstance(self.policy, PolicySet)
        return self.policy

    # ------------------------------------------------------------------
    def decide(self, request: ActionRequest, approval_ticket: str | None = None) -> Decision:
        # 0) 版本解析：按 actor 灰度落版本，本次裁决全程只用这一份策略
        policy = self.resolve_policy(request.actor)
        declared = request.declared_risk or "L0"
        assessment = self.classifier.classify(request.tool, dict(request.args), declared)
        risk = assessment.risk
        obligations: list[str] = []
        ticket_id: str | None = None
        requires_approval = False

        # 1) 配额熔断：日配额（步数/金额）超限直接拒绝，不产生审批票据
        quota_decision = self._apply_quota(request, assessment, policy)
        if quota_decision is not None:
            return quota_decision

        # 2) 风险上限：超过上限的动作**不可审批**，只能拒绝
        if rank(risk) > rank(policy.risk_ceiling):
            decision = self._build(
                policy,
                request,
                risk=risk,
                effect=EFFECT_DENY,
                reason=f"风险 {risk} 超过策略上限 {policy.risk_ceiling}，不允许审批放行",
                rule_id=None,
                obligations=(),
                signals=assessment.signals,
                fingerprint=request.fingerprint,
            )
            self._record(request, decision, assessment.signals)
            return decision

        # 3) 规则匹配（失败默认拒绝）
        rule = policy.match(request, risk)
        if rule is None:
            decision = self._build(
                policy,
                request,
                risk=risk,
                effect=policy.default_effect,
                reason="无规则命中，按默认策略拒绝",
                rule_id=None,
                obligations=(),
                signals=assessment.signals,
                fingerprint=request.fingerprint,
            )
            self._record(request, decision, assessment.signals)
            return decision

        effect = rule.effect
        reason = rule.reason or f"命中规则 {rule.id}"
        obligations.extend(rule.obligations)

        # 4) 复核升级：即使规则写 allow，只要风险达到复核线也必须人工确认
        if (
            effect == EFFECT_ALLOW
            and rank(risk) >= rank(policy.review_floor)
            and not rule.bypass_review
        ):
            effect = EFFECT_REQUIRE_APPROVAL
            obligations.append("escalated_review")
            reason = f"{reason}；风险 {risk} 达到复核线 {policy.review_floor}，强制人工复核"

        # 5) 审批票据
        if effect == EFFECT_REQUIRE_APPROVAL:
            requires_approval = True
            consumed = False
            if approval_ticket:
                consumed, why = self.approvals.consume(approval_ticket, request.fingerprint)
                if consumed:
                    effect = EFFECT_ALLOW
                    requires_approval = False
                    obligations.append("approval_consumed")
                    reason = f"{reason}；票据 {approval_ticket} 已消费，放行"
                    self.audit.append(
                        "approval_consumed",
                        {
                            "ticket": approval_ticket,
                            "tool": request.tool,
                            "task_id": request.task_id,
                            "step": request.step,
                            "fingerprint": request.fingerprint,
                        },
                        now=self._clock(),
                    )
                else:
                    obligations.append(f"approval_failed:{why}")
                    reason = f"{reason}；票据 {approval_ticket} 不可用（{why}），需重新审批"
            if not consumed:
                ticket = self.approvals.create(
                    request,
                    risk=risk,
                    rule_id=rule.id,
                    approvers_required=rule.approvers_required,
                )
                ticket_id = ticket.id
                self.audit.append(
                    "approval_requested",
                    {
                        "ticket": ticket.id,
                        "tool": request.tool,
                        "risk": risk,
                        "rule_id": rule.id,
                        "actor": request.actor,
                        "task_id": request.task_id,
                        "step": request.step,
                        "fingerprint": request.fingerprint,
                    },
                    now=self._clock(),
                )

        decision = self._build(
            policy,
            request,
            risk=risk,
            effect=effect,
            reason=reason,
            rule_id=rule.id,
            obligations=obligations,
            signals=assessment.signals,
            fingerprint=request.fingerprint,
            requires_approval=requires_approval,
            approval_ticket=ticket_id,
        )
        self._record(request, decision, assessment.signals)
        return decision

    # ------------------------------------------------------------------
    def _apply_quota(self, request: ActionRequest, assessment: Any, policy: PolicySet) -> Decision | None:
        """检查并消耗配额。超限返回一个 deny 决策，否则返回 None。

        消耗与检查在同一把锁内原子完成；消耗事件写进与裁决同一条审计链，
        可按 actor + 时间窗聚合复核。未配置配额的 actor 不记账、不留事件。
        """
        if self.quotas.limits(request.actor) is None:
            return None
        cost = request.context.get("declared_cost", 0) if request.context else 0
        try:
            cost = float(cost or 0)
        except (TypeError, ValueError):
            cost = 0.0
        allowed, why = self.quotas.try_consume(request.actor, cost=cost)
        if not allowed:
            reason = f"日配额已耗尽（quota_exceeded）：{why}"
            self.audit.append(
                QUOTA_EXCEEDED_EVENT,
                {
                    "actor": request.actor,
                    "tool": request.tool,
                    "task_id": request.task_id,
                    "step": request.step,
                    "cost": cost,
                },
                now=self._clock(),
            )
            return self._build(
                policy,
                request,
                risk=assessment.risk,
                effect=EFFECT_DENY,
                reason=reason,
                rule_id=None,
                obligations=(),
                signals=assessment.signals,
                fingerprint=request.fingerprint,
            )
        self.audit.append(
            QUOTA_EVENT,
            {
                "actor": request.actor,
                "tool": request.tool,
                "task_id": request.task_id,
                "step": request.step,
                "cost": cost,
                "steps": 1,
            },
            now=self._clock(),
        )
        return None

    # ------------------------------------------------------------------
    def _build(
        self,
        policy: PolicySet,
        request: ActionRequest,
        *,
        risk: str,
        effect: str,
        reason: str,
        rule_id: str | None,
        obligations: list[str] | tuple[str, ...],
        signals: tuple[str, ...],
        fingerprint: str,
        requires_approval: bool = False,
        approval_ticket: str | None = None,
    ) -> Decision:
        return Decision(
            decision_id="dec_" + secrets.token_hex(6),
            effect=effect,
            risk=risk,
            reason=reason,
            rule_id=rule_id,
            obligations=tuple(obligations),
            requires_approval=requires_approval,
            approval_ticket=approval_ticket,
            signals=tuple(signals),
            created_at=self._clock().isoformat(timespec="milliseconds"),
            policy_hash=policy.hash,
            policy_version=policy.version,
            fingerprint=fingerprint,
        )

    def _record(self, request: ActionRequest, decision: Decision, signals: tuple[str, ...]) -> None:
        self.audit.append(
            "decision",
            {
                "decision_id": decision.decision_id,
                "effect": decision.effect,
                "risk": decision.risk,
                "rule_id": decision.rule_id,
                "tool": request.tool,
                "actor": request.actor,
                "task_id": request.task_id,
                "step": request.step,
                "signals": list(signals),
                "obligations": list(decision.obligations),
                "policy_hash": decision.policy_hash,
                "fingerprint": decision.fingerprint,
            },
            now=self._clock(),
        )

    # ------------------------------------------------------------------
    def approve(self, ticket_id: str, approver: str, note: str = "", signature: str = "") -> dict[str, Any]:
        ticket = self.approvals.approve(ticket_id, approver, note, signature)
        self.audit.append(
            "approval_granted" if ticket.status == "approved" else "approval_signed",
            {
                "ticket": ticket_id,
                "approver": approver,
                "status": ticket.status,
                "note": note,
                # 审计只落签名摘要，不落原始签名（它本身是能力凭据）。
                "signature_sha256": signature_digest(signature) if signature else None,
            },
            now=self._clock(),
        )
        return ticket.to_dict()

    def deny(self, ticket_id: str, approver: str, reason: str = "", signature: str = "") -> dict[str, Any]:
        ticket = self.approvals.deny(ticket_id, approver, reason, signature)
        self.audit.append(
            "approval_denied",
            {
                "ticket": ticket_id,
                "approver": approver,
                "reason": reason,
                "signature_sha256": signature_digest(signature) if signature else None,
            },
            now=self._clock(),
        )
        return ticket.to_dict()

    def ticket_view(self, ticket_id: str) -> dict[str, Any] | None:
        ticket = self.approvals.get(ticket_id)
        return ticket.to_dict() if ticket else None
