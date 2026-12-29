"""Compra em lote do KuCoin Spot: comportamento com saldo insuficiente e valor mínimo."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.exchange.base import ExchangeError, Fill  # noqa: E402
from backend.exchange.public import Instrument  # noqa: E402
from kucoin_spot_bot import api as api_mod  # noqa: E402


class FakePublic:
    def __init__(self, price: float = 100.0, min_notional: float = 1.0, min_qty: float = 0.00001):
        self.price = price
        self.min_notional = min_notional
        self.min_qty = min_qty

    async def ticker(self, symbol: str, force: bool = False) -> dict:  # noqa: ARG002
        return {"last": self.price}

    async def instrument(self, symbol: str) -> Instrument:
        return Instrument(
            symbol=symbol,
            qty_step=0.00001,
            min_qty=self.min_qty,
            max_qty=1_000_000,
            tick_size=0.1,
            min_notional=self.min_notional,
        )


class FakeBroker:
    def __init__(self, *, error: Exception | None = None):
        self.error = error
        self.orders: list[tuple[str, str, float]] = []

    async def market_order(self, symbol: str, side: str, qty: float) -> Fill:
        if self.error is not None:
            raise self.error
        self.orders.append((symbol, side, qty))
        return Fill(
            symbol=symbol, side=side, price=100.0, qty=qty, fee=qty * 100 * 0.001, order_id="1"
        )


@pytest.fixture
def spot_ctx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(api_mod.ctx, "data_dir", tmp_path)
    monkeypatch.setattr(api_mod.ctx, "public", FakePublic(), raising=False)

    def use(broker: FakeBroker):
        async def fake_broker():  # noqa: ANN202
            return broker

        monkeypatch.setattr(api_mod, "_get_broker", fake_broker)
        return broker

    return use


def test_buy_without_balance_records_error_and_creates_no_order(spot_ctx) -> None:
    broker = spot_ctx(FakeBroker(error=ExchangeError(-1, "insufficient balance", "/orders")))

    result = asyncio.run(api_mod._execute_buy(["BTCUSDT"], 10.0, "manual"))

    assert result["ok"] is False
    assert result["orders"] == []
    assert broker.orders == []
    assert result["errors"][0]["symbol"] == "BTCUSDT"
    assert "insufficient balance" in result["errors"][0]["error"]
    # a tentativa fica registrada no histórico
    rows = api_mod._read_history()
    assert rows and rows[0]["errors"]


def test_value_below_exchange_minimum_buys_the_minimum(spot_ctx) -> None:
    broker = spot_ctx(FakeBroker())

    result = asyncio.run(api_mod._execute_buy(["BTCUSDT"], 0.10, "manual"))

    assert result["ok"] is True
    # min_notional = 1 USDT e preço 100 -> 0,01 na base (1 USDT), não 0,001
    assert broker.orders == [("BTCUSDT", "buy", pytest.approx(0.01))]
    assert result["orders"][0]["usd"] == pytest.approx(1.0)


def test_normal_buy_uses_the_requested_value(spot_ctx) -> None:
    broker = spot_ctx(FakeBroker())

    result = asyncio.run(api_mod._execute_buy(["BTCUSDT", "ETHUSDT"], 10.0, "manual"))

    assert result["ok"] is True
    assert [o[0] for o in broker.orders] == ["BTCUSDT", "ETHUSDT"]
    assert all(o[2] == pytest.approx(0.1) for o in broker.orders)
    assert all(o["usd"] == pytest.approx(10.0) for o in result["orders"])
    entry = json.loads((api_mod.ctx.data_dir / "spot_history.jsonl").read_text().splitlines()[-1])
    assert entry["origin"] == "manual"
    assert len(entry["orders"]) == 2


def test_partial_failure_keeps_successful_orders(spot_ctx) -> None:
    class MixedBroker(FakeBroker):
        async def market_order(self, symbol: str, side: str, qty: float) -> Fill:
            if symbol == "ETHUSDT":
                raise ExchangeError(-1, "insufficient balance", "/orders")
            return await super().market_order(symbol, side, qty)

    spot_ctx(MixedBroker())
    result = asyncio.run(api_mod._execute_buy(["BTCUSDT", "ETHUSDT"], 10.0, "manual"))

    assert result["ok"] is False
    assert [o["symbol"] for o in result["orders"]] == ["BTCUSDT"]
    assert [e["symbol"] for e in result["errors"]] == ["ETHUSDT"]


def test_quantity_minimum_dominates_when_it_is_larger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # preço 100, min_qty 0,1 -> mínimo real de 10 USDT (maior que o min_notional)
    monkeypatch.setattr(api_mod.ctx, "data_dir", tmp_path)
    monkeypatch.setattr(
        api_mod.ctx,
        "public",
        FakePublic(price=100.0, min_notional=0.1, min_qty=0.1),
        raising=False,
    )
    broker = FakeBroker()

    async def fake_broker():  # noqa: ANN202
        return broker

    monkeypatch.setattr(api_mod, "_get_broker", fake_broker)
    result = asyncio.run(api_mod._execute_buy(["BTCUSDT"], 1.0, "manual"))
    assert result["ok"] is True
    assert broker.orders == [("BTCUSDT", "buy", pytest.approx(0.1))]
