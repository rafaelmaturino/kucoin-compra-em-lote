"""Contrato de dados públicos de mercado usado pelo motor.

A implementação real é a ``LighterPublic`` (core/lighter_bot/public.py).
Este módulo mantém apenas o contrato e o tipo ``Instrument`` compartilhado.
"""

from __future__ import annotations

from typing import Protocol


class Instrument:
    __slots__ = ("symbol", "qty_step", "min_qty", "max_qty", "tick_size", "min_notional")

    def __init__(
        self,
        symbol: str,
        qty_step: float,
        min_qty: float,
        max_qty: float,
        tick_size: float,
        min_notional: float,
    ):
        self.symbol = symbol
        self.qty_step = qty_step
        self.min_qty = min_qty
        self.max_qty = max_qty
        self.tick_size = tick_size
        self.min_notional = min_notional

    def round_qty(self, qty: float) -> float:
        if self.qty_step <= 0:
            return round(qty, 8)
        steps = int(qty / self.qty_step)
        return round(steps * self.qty_step, 10)

    def round_price(self, price: float) -> float:
        if self.tick_size <= 0:
            return price
        return round(round(price / self.tick_size) * self.tick_size, 10)


class PublicMarket(Protocol):
    """Dados públicos necessários ao motor, ao backtest e ao feed."""

    async def instrument(self, symbol: str) -> Instrument: ...

    async def instruments(
        self, force: bool = False, ttl: float = 300
    ) -> dict[str, Instrument]: ...

    async def klines(
        self,
        symbol: str,
        interval: str = "60",
        limit: int = 300,
        category: str = "linear",
        end: int | None = None,
    ) -> list[dict]: ...

    async def tickers(
        self, category: str = "linear", *, force: bool = False
    ) -> dict[str, dict]: ...

    async def ticker(
        self, symbol: str, category: str = "linear", *, force: bool = False
    ) -> dict | None: ...

    async def close(self) -> None: ...
