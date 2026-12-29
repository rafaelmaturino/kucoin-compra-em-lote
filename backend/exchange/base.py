"""Interface de corretora (broker) usada pelo motor."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

OrderSide = Literal["buy", "sell"]


class ExchangeError(RuntimeError):
    """Erro genérico da corretora (código, mensagem e endpoint)."""

    def __init__(self, code: int | str, message: str, path: str = ""):
        self.code = code
        self.message = message
        self.path = path
        super().__init__(f"Exchange[{code}] {message} ({path})")


class PositionZeroError(ExchangeError):
    """Posição já zerada na corretora — nada a fechar."""


class OrderNotFilled(RuntimeError):
    """Ordem limite IOC não encontrou liquidez no nível e foi cancelada."""


@dataclass
class Fill:
    symbol: str
    side: OrderSide
    price: float
    qty: float
    fee: float
    order_id: str
    status: str = "filled"

    @property
    def usd(self) -> float:
        return self.price * self.qty


class Broker(ABC):
    name: str = "base"
    # True para corretoras reais que expõem posição/reconciliação na exchange.
    # Paper/shadow ficam False e o motor não tenta sincronizar com a venue.
    is_exchange: bool = False
    # Conta spot (somente compra) não abre short nem inverte posição.
    supports_short: bool = True

    @abstractmethod
    async def set_leverage(self, symbol: str, leverage: int) -> None: ...

    @abstractmethod
    async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill: ...

    async def limit_order(
        self, symbol: str, side: OrderSide, qty: float, price: float, reduce_only: bool = False
    ) -> Fill:
        """Ordem limite IOC; brokers reais sobrescrevem este método."""
        return await self.market_order(symbol, side, qty, reduce_only=reduce_only)

    async def place_resting_limit(
        self, symbol: str, side: OrderSide, qty: float, price: float
    ) -> dict:
        """Coloca uma ordem limite em repouso (GTT) e devolve ``{order_id, status}``."""
        raise NotImplementedError

    async def resting_order_status(self, symbol: str, order_id: str) -> dict:
        """Estado da ordem em repouso.

        Devolve ``{status: open|filled|canceled|expired|unknown, filled_qty, avg_price, fee}``.
        """
        raise NotImplementedError

    async def cancel_resting_order(self, symbol: str, order_id: str) -> bool:
        """Cancela a ordem em repouso; devolve True se ela existia."""
        return False

    # --- posição/reconciliação (corretoras reais sobrescrevem) ---
    async def position_size(self, symbol: str) -> float:
        raise NotImplementedError("broker não expõe posição")

    async def position(self, symbol: str) -> dict | None:
        raise NotImplementedError("broker não expõe posição")

    async def open_positions(self) -> list[dict]:
        raise NotImplementedError("broker não expõe posições")

    async def last_closed_pnl(self, symbol: str) -> dict | None:
        return None

    @abstractmethod
    async def close_position(self, symbol: str) -> None: ...

    @abstractmethod
    async def equity(self) -> float: ...

    @abstractmethod
    async def balance(self) -> float: ...

    async def start(self) -> None:  # pragma: no cover - opcional
        return None

    async def stop(self) -> None:  # pragma: no cover - opcional
        return None
