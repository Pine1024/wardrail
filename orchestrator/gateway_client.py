"""gateway 客户端：同一个编排器可以"进程内直连"也可以"走 HTTP"。

两种实现对执行器完全等价（都返回 gateway.decide.Decision），
这样单测用进程内实现跑得快，仿真/生产用 HTTP 跑得真。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Mapping, Protocol

from gateway.decide import ActionRequest, Decision, Decision as _Decision  # noqa: F401
from gateway.engine import DecisionEngine


class GatewayError(RuntimeError):
    """gateway 不可达或返回了非法响应。"""


class GatewayClient(Protocol):
    def decide(self, request: ActionRequest, approval_ticket: str | None = None) -> Decision: ...

    def ticket(self, ticket_id: str) -> dict[str, Any] | None: ...


class InProcessGateway:
    """直接调用 DecisionEngine，零网络开销。"""

    def __init__(self, engine: DecisionEngine) -> None:
        self.engine = engine

    def decide(self, request: ActionRequest, approval_ticket: str | None = None) -> Decision:
        return self.engine.decide(request, approval_ticket=approval_ticket)

    def ticket(self, ticket_id: str) -> dict[str, Any] | None:
        return self.engine.ticket_view(ticket_id)

    def approve(self, ticket_id: str, approver: str, note: str = "", signature: str = "") -> dict[str, Any]:
        return self.engine.approve(ticket_id, approver, note, signature)

    def deny(self, ticket_id: str, approver: str, reason: str = "", signature: str = "") -> dict[str, Any]:
        return self.engine.deny(ticket_id, approver, reason, signature)


class HttpGateway:
    """HTTP 客户端。所有失败都抛 GatewayError——执行器据此**拒绝执行**。"""

    def __init__(self, base_url: str, token: str | None = None, timeout: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    # -- 传输 ---------------------------------------------------------
    def _request(self, method: str, path: str, payload: Mapping[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise GatewayError(f"gateway HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise GatewayError(f"gateway 不可达: {exc}") from exc
        try:
            result = json.loads(body)
        except json.JSONDecodeError as exc:
            raise GatewayError(f"gateway 返回非 JSON: {body[:200]}") from exc
        if not isinstance(result, dict):
            raise GatewayError("gateway 返回的不是对象")
        if "error" in result and "effect" not in result:
            raise GatewayError(str(result["error"]))
        return result

    # -- 接口 ---------------------------------------------------------
    def decide(self, request: ActionRequest, approval_ticket: str | None = None) -> Decision:
        payload: dict[str, Any] = {"request": request.to_dict()}
        if approval_ticket:
            payload["approval_ticket"] = approval_ticket
        return Decision.from_dict(self._request("POST", "/v1/decide", payload))

    def ticket(self, ticket_id: str) -> dict[str, Any] | None:
        try:
            return self._request("GET", f"/v1/approvals/{ticket_id}")
        except GatewayError:
            return None

    def approve(self, ticket_id: str, approver: str, note: str = "", signature: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {"approver": approver, "note": note}
        if signature:
            payload["signature"] = signature
        return self._request("POST", f"/v1/approvals/{ticket_id}/approve", payload)

    def deny(self, ticket_id: str, approver: str, reason: str = "", signature: str = "") -> dict[str, Any]:
        payload: dict[str, Any] = {"approver": approver, "reason": reason}
        if signature:
            payload["signature"] = signature
        return self._request("POST", f"/v1/approvals/{ticket_id}/deny", payload)

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health")

    def audit_verify(self) -> dict[str, Any]:
        return self._request("GET", "/v1/audit/verify")
