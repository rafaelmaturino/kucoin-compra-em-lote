"""Broker KuCoin Spot (HTTP falso, sem rede)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.exchange.base import ExchangeError, OrderNotFilled  # noqa: E402
from kucoin_spot_bot import broker as broker_mod  # noqa: E402
from kucoin_spot_bot.broker import KucoinSpotBroker  # noqa: E402

MARKET = {
    "symbol": "BTC-USDT",
    "baseIncrement": "0.00001",
    "baseMinSize": "0.00001",
    "baseMaxSize": "1000000",
    "priceIncrement": "0.1",
    "quoteMinSize": "1",
}


class FakePublic:
    def __init__(self) -> None:
        self._markets = {"BTCUSDT": MARKET}

    async def _load_markets(self, force: bool = False) -> dict:  # noqa: ARG002
        return self._markets

    async def ticker(self, symbol: str, category: str = "spot", *, force: bool = False) -> dict:  # noqa: ARG002
        return {"last": 100.0, "mark": 100.0}

    async def server_time(self) -> int:
        return 1_700_000_000_000


def _settings(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        kucoin_api_key="key",
        kucoin_api_secret="secret",
        kucoin_api_passphrase="pass",
        kucoin_api_key_version="2",
        quote_currency="USDT",
        live_slippage_bps=30.0,
        db_path=str(tmp_path / "spot.db"),
        base_url=lambda: "https://api.kucoin.com",
    )


def _broker(tmp_path: Path) -> KucoinSpotBroker:
    return KucoinSpotBroker(_settings(tmp_path), FakePublic())  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch: pytest.MonkeyPatch):
    async def no_sleep(*args, **kwargs):  # noqa: ANN002, ANN003, ARG001
        return None

    monkeypatch.setattr(broker_mod.asyncio, "sleep", no_sleep)


def _close(broker: KucoinSpotBroker) -> None:
    asyncio.run(broker.stop())


def test_signature_is_base64_hmac_of_time_method_path(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    headers = broker._headers("GET", "/api/v1/accounts?type=trade")
    ts = headers["KC-API-TIMESTAMP"]
    expected = base64.b64encode(
        hmac.new(
            b"secret", f"{ts}GET/api/v1/accounts?type=trade".encode(), hashlib.sha256
        ).digest()
    ).decode()
    assert headers["KC-API-SIGN"] == expected
    assert headers["KC-API-KEY"] == "key"
    _close(broker)


def test_query_string_sorted_and_encoded() -> None:
    assert KucoinSpotBroker._query_string({"b": "x y", "a": 1, "c": None}) == "a=1&b=x+y"
    assert KucoinSpotBroker._query_string(None) == ""


def test_to_size_floors_and_enforces_minimum(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    assert broker._to_size(MARKET, 0.020035, 100.0) == pytest.approx(0.02003)
    with pytest.raises(ExchangeError):
        broker._to_size(MARKET, 0.000005, 100.0)
    with pytest.raises(ExchangeError):
        broker._to_size(MARKET, 0.00001, 50.0)  # valor abaixo do quoteMinSize
    _close(broker)


def test_price_rounds_to_tick_in_the_safe_direction(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    assert broker._price(MARKET, 100.04, "buy") == pytest.approx(100.1)
    assert broker._price(MARKET, 100.06, "sell") == pytest.approx(100.0)
    _close(broker)


def test_market_buy_returns_fill_and_updates_basis(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    calls: list[dict] = []

    async def fake_request(method, path, params=None, body=None, **kwargs):  # noqa: ANN001, ANN003, ARG001
        calls.append({"method": method, "path": path, "params": params, "body": body})
        if path == "/api/v1/orders":
            return {"orderId": "555"}
        if path.startswith("/api/v1/orders/"):
            return {"dealSize": "0.02", "price": "100", "isActive": False, "cancelExist": False}
        if path == "/api/v1/fills":
            return [{"price": "100", "size": "0.02", "fee": "0.002", "feeCurrency": "USDT"}]
        raise AssertionError(f"path inesperado: {path}")

    broker._request = fake_request  # type: ignore[method-assign]
    fill = asyncio.run(broker.market_order("BTCUSDT", "buy", 0.02))

    assert fill.qty == pytest.approx(0.02)
    assert fill.price == pytest.approx(100.0)
    assert fill.fee == pytest.approx(0.002)
    submit = next(c for c in calls if c["path"] == "/api/v1/orders")
    assert submit["body"]["side"] == "buy"
    assert submit["body"]["type"] == "market"
    assert submit["body"]["size"] == pytest.approx(0.02)
    assert "leverage" not in submit["body"]
    # o cost basis foi persistido
    assert broker._cost_basis["BTCUSDT"]["qty"] == pytest.approx(0.02)
    assert (tmp_path / "spot_state.json").exists()
    _close(broker)


def test_limit_order_without_fill_raises(tmp_path: Path) -> None:
    broker = _broker(tmp_path)

    async def fake_request(method, path, params=None, body=None, **kwargs):  # noqa: ANN001, ANN003, ARG001
        if path == "/api/v1/orders":
            return {"orderId": "557"}
        if path.startswith("/api/v1/orders/"):
            return {"dealSize": "0", "isActive": False, "cancelExist": True}
        raise AssertionError(f"path inesperado: {path}")

    broker._request = fake_request  # type: ignore[method-assign]
    with pytest.raises(OrderNotFilled):
        asyncio.run(broker.limit_order("BTCUSDT", "buy", 0.02, 99.0))
    _close(broker)


def test_position_reads_base_inventory_and_basis(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    broker._cost_basis["BTCUSDT"] = {"qty": 0.01, "cost": 0.5}

    async def fake_request(method, path, params=None, body=None, **kwargs):  # noqa: ANN001, ANN003, ARG001
        assert path == "/api/v1/accounts"
        return [{"currency": "BTC", "balance": "0.01", "available": "0.01", "holds": "0"}]

    broker._request = fake_request  # type: ignore[method-assign]
    pos = asyncio.run(broker.position("BTCUSDT"))
    assert pos is not None
    assert pos["position"] == pytest.approx(0.01)
    assert pos["avg_entry_price"] == pytest.approx(50.0)
    _close(broker)


def test_close_position_sells_the_inventory(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    sold: list[float] = []

    async def fake_asset(currency):  # noqa: ANN001
        return {"currency": currency, "balance": "0.02"}

    async def fake_market(symbol, side, qty, reduce_only=False):  # noqa: ANN001, ARG001
        sold.append(qty)
        from backend.exchange.base import Fill

        return Fill(symbol=symbol, side=side, price=100.0, qty=qty, fee=0.0, order_id="1")

    broker._asset = fake_asset  # type: ignore[method-assign]
    broker.market_order = fake_market  # type: ignore[method-assign]
    asyncio.run(broker.close_position("BTCUSDT"))
    assert sold == [pytest.approx(0.02)]
    _close(broker)


def test_resting_order_status_maps_state(tmp_path: Path) -> None:
    broker = _broker(tmp_path)

    async def fake_request(method, path, params=None, body=None, **kwargs):  # noqa: ANN001, ANN003, ARG001
        if path == "/api/v1/orders/123":
            return {"dealSize": "0.002", "price": "99.0", "isActive": True}
        if path == "/api/v1/fills":
            return [{"fee": "0.002"}]
        raise AssertionError(f"path inesperado: {path}")

    broker._request = fake_request  # type: ignore[method-assign]
    info = asyncio.run(broker.resting_order_status("BTCUSDT", "123"))
    assert info["status"] == "open"
    assert info["filled_qty"] == pytest.approx(0.002)
    assert info["avg_price"] == pytest.approx(99.0)
    assert info["fee"] == pytest.approx(0.002)
    _close(broker)


def test_set_leverage_is_noop_on_spot(tmp_path: Path) -> None:
    broker = _broker(tmp_path)
    assert asyncio.run(broker.set_leverage("BTCUSDT", 10)) is None
    _close(broker)



def test_timestamp_error_resyncs_and_retries(tmp_path: Path) -> None:
    """400002 (KC-API-TIMESTAMP) re-sincroniza o offset e repete a chamada."""

    class ResyncPublic(FakePublic):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        async def server_time(self) -> int:
            self.calls += 1
            # primeiro sync deixa o relógio fora da janela; depois do 400002
            # o segundo sync acerta o relógio do servidor.
            return 1_700_000_000_000 if self.calls == 1 else 1_700_000_060_000

    broker = KucoinSpotBroker(_settings(tmp_path), ResyncPublic())  # type: ignore[arg-type]

    class FakeResponse:
        status_code = 400
        text = '{"code":"400002"}'

        def json(self):  # noqa: ANN201
            return {"code": "400002", "msg": "Invalid KC-API-TIMESTAMP."}

    calls: list[str] = []

    async def fake_get(full_path, headers=None):  # noqa: ANN001, ARG001
        calls.append(full_path)
        if len(calls) == 1:
            return FakeResponse()
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"code": "200000", "data": [{"currency": "USDT"}]},
            text="",
        )

    broker._client.get = fake_get  # type: ignore[method-assign]
    asyncio.run(broker._sync_time())  # offset inicial (relógio antigo)
    result = asyncio.run(broker._request("GET", "/api/v1/accounts"))
    assert result == [{"currency": "USDT"}]
    assert len(calls) == 2
    # o 400002 re-sincronizou para o relógio atual do servidor
    assert broker.public.calls == 2
    _close(broker)
