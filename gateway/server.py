"""HTTP 接入层：只做传输与鉴权，不做任何策略判断。

接口刻意保持很小（5 个），便于被任何语言的 agent 宿主接入：
    GET  /v1/health
    POST /v1/decide
    GET  /v1/approvals/{id}
    POST /v1/approvals/{id}/approve
    POST /v1/approvals/{id}/deny
    GET  /v1/audit/verify
    GET  /v1/audit/tail?n=20

注意：返回 200 不代表动作被允许，**只有 decision.effect == "allow" 才代表允许**。
把"裁决完成"和"裁决通过"混成一个状态码，是接入方最容易踩的坑。
"""

from __future__ import annotations

import hmac
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .approvals import ApprovalError, BadSignatureError, SelfApprovalError, UnknownApproverError
from .decide import ContractError, ActionRequest
from .engine import DecisionEngine

MAX_BODY_BYTES = 1 * 1024 * 1024
_TICKET_RE = re.compile(r"^/v1/approvals/([A-Za-z0-9_\-]+)(?:/(approve|deny))?/?$")


class WardrailHandler(BaseHTTPRequestHandler):
    server_version = "wardrail/0.1"
    protocol_version = "HTTP/1.1"

    # 由 make_server 注入
    engine: DecisionEngine
    token: str | None = None

    # -- 基础设施 -----------------------------------------------------
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        if getattr(self.server, "verbose", False):
            super().log_message(fmt, *args)

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._send(status, {"error": message, "status": status})

    def _authorized(self) -> bool:
        if not self.token:
            return True
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            return False
        return hmac.compare_digest(header[len(prefix):], self.token)

    def _read_json(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if not raw_length:
            raise ContractError("缺少 Content-Length")
        length = int(raw_length)
        if length > MAX_BODY_BYTES:
            raise OverflowError(f"请求体超过上限 {MAX_BODY_BYTES} 字节")
        if length <= 0:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ContractError(f"请求体不是合法 JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ContractError("请求体必须是 JSON 对象")
        return data

    # -- 路由 ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._error(401, "unauthorized")
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/v1/health":
            return self._send(
                200,
                {
                    "status": "ok",
                    "policy": {
                        "name": self.engine.policy.name,
                        "version": self.engine.policy.version,
                        "hash": self.engine.policy.hash,
                    },
                    "audit": {"count": len(self.engine.audit), "head": self.engine.audit.head},
                },
            )
        if path == "/v1/audit/verify":
            valid, message = self.engine.audit.verify()
            return self._send(200, {"valid": valid, "message": message, "count": len(self.engine.audit)})
        if path == "/v1/audit/tail":
            query = parse_qs(parts.query)
            try:
                count = int(query.get("n", ["20"])[0])
            except ValueError:
                return self._error(400, "n 必须是整数")
            count = max(0, min(count, 500))
            return self._send(200, {"records": [r.to_dict() for r in self.engine.audit.tail(count)]})
        match = _TICKET_RE.match(path)
        if match and match.group(2) is None:
            view = self.engine.ticket_view(match.group(1))
            if view is None:
                return self._error(404, "ticket not found")
            return self._send(200, view)
        return self._error(404, f"unknown path: {path}")

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return self._error(401, "unauthorized")
        path = urlsplit(self.path).path
        try:
            if path == "/v1/decide":
                return self._handle_decide()
            match = _TICKET_RE.match(path)
            if match and match.group(2):
                return self._handle_approval(match.group(1), match.group(2))
            return self._error(404, f"unknown path: {path}")
        except OverflowError as exc:
            return self._error(413, str(exc))
        except BadSignatureError as exc:
            # 签名错在"证明你是谁"，先于"你能不能做"，故 401 早于 403/409。
            return self._error(401, str(exc))
        except (UnknownApproverError, SelfApprovalError) as exc:
            return self._error(403, str(exc))
        except ApprovalError as exc:
            return self._error(409, str(exc))
        except (ContractError, ValueError) as exc:
            return self._error(400, str(exc))

    # -- 业务 ---------------------------------------------------------
    def _handle_decide(self) -> None:
        data = self._read_json()
        raw = data.get("request", data)
        request = ActionRequest.from_dict(raw)
        decision = self.engine.decide(request, approval_ticket=data.get("approval_ticket"))
        return self._send(200, decision.to_dict())

    def _handle_approval(self, ticket_id: str, action: str) -> None:
        data = self._read_json()
        approver = str(data.get("approver") or "")
        signature = str(data.get("signature") or "")
        if action == "approve":
            view = self.engine.approve(ticket_id, approver, str(data.get("note", "")), signature)
        else:
            view = self.engine.deny(ticket_id, approver, str(data.get("reason", "")), signature)
        return self._send(200, view)


class WardrailServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    verbose = False


def build_server(
    engine: DecisionEngine,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str | None = None,
) -> WardrailServer:
    """只构造服务，不启动。port=0 时由系统分配可用端口。"""
    handler = type(
        "BoundWardrailHandler",
        (WardrailHandler,),
        {"engine": engine, "token": token},
    )
    return WardrailServer((host, port), handler)


def make_server(
    engine: DecisionEngine,
    host: str = "127.0.0.1",
    port: int = 0,
    token: str | None = None,
) -> tuple[WardrailServer, threading.Thread]:
    """创建服务并在后台线程启动；返回 (server, thread)。"""
    server = build_server(engine, host=host, port=port, token=token)
    thread = threading.Thread(target=server.serve_forever, name="wardrail-gateway", daemon=True)
    thread.start()
    return server, thread


def stop_server(server: WardrailServer, thread: threading.Thread | None = None) -> None:
    server.shutdown()
    server.server_close()
    if thread is not None:
        thread.join(timeout=5)
