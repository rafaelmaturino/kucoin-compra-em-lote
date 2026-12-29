"""Camada de proteção do worker (cópia endurecida do bot original).

O motor de trading só aceita comandos de quem apresenta o token interno do
tenant, gerado a cada boot pelo control plane. Sem token, o processo responde
401 — inclusive no WebSocket e no /api/health.

Defesa em profundidade:

- bind apenas em 127.0.0.1 (o control plane é o único cliente);
- comparação em tempo constante (hmac.compare_digest);
- boot recusa subir sem ``MATUTRADE_INTERNAL_TOKEN`` quando
  ``MATUTRADE_WORKER_MODE=saas`` (fail-closed);
- CORS explícito, docs/schema desligados, cache desabilitado em /api.
"""

from __future__ import annotations

import hmac
import os
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse


class WorkerGuard:
    """ASGI middleware que exige o token interno em todas as rotas."""

    def __init__(self, app, token: str):  # noqa: ANN001
        self.app = app
        self.token = token.encode()
        self.header = b"x-internal-token"

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        provided = headers.get(self.header, b"")
        if not self._ok(provided):
            response = JSONResponse({"detail": "unauthorized"}, status_code=401)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)

    def _ok(self, provided: bytes) -> bool:
        if not self.token or not provided:
            return False
        return hmac.compare_digest(provided, self.token)


def internal_token() -> str:
    return os.environ.get("MATUTRADE_INTERNAL_TOKEN", "").strip()


def is_saas_mode() -> bool:
    return os.environ.get("MATUTRADE_WORKER_MODE", "").strip().lower() == "saas"


def verify_ws_token(token: str) -> bool:
    expected = internal_token()
    if not expected or not token:
        return False
    return hmac.compare_digest(token.encode(), expected.encode())


def require_boot_token() -> None:
    """Fail-closed: em modo SaaS não existe worker sem token interno."""
    if is_saas_mode() and not internal_token():
        raise RuntimeError(
            "MATUTRADE_WORKER_MODE=saas exige MATUTRADE_INTERNAL_TOKEN; "
            "o worker nunca sobe aberto"
        )


def client_token_from(request: Request) -> str:
    return request.headers.get("x-internal-token", "")


__all__ = [
    "WorkerGuard",
    "client_token_from",
    "internal_token",
    "is_saas_mode",
    "require_boot_token",
    "verify_ws_token",
]
