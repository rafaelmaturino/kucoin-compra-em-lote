#!/usr/bin/env python3
"""Entrypoint do robô KuCoin Spot (porta 8103 por padrão)."""

from __future__ import annotations

import uvicorn  # pyright: ignore[reportMissingImports]  (dependência de runtime, no venv)

from .settings import KucoinSpotSettings


def main() -> None:
    s = KucoinSpotSettings()
    print(
        f"\n  ROBÔ KUCOIN SPOT ({s.kucoin_spot_network.upper()})\n"
        f"  api: {s.base_url()}\n"
        f"  dashboard: http://{s.kucoin_spot_host}:{s.kucoin_spot_port}\n"
        f"  conta: {'configurada' if s.has_credentials else 'sem chaves (compra bloqueada)'}\n"
    )
    uvicorn.run(
        "kucoin_spot_bot.api:app",
        host=s.kucoin_spot_host,
        port=s.kucoin_spot_port,
        reload=False,
        log_level=s.log_level.lower(),
    )


if __name__ == "__main__":
    main()
