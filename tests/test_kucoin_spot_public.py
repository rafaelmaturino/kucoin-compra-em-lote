"""Dados públicos da KuCoin Spot (REST falso, sem rede) e conversão de símbolos."""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from kucoin_spot_bot.public import (  # noqa: E402
    KucoinSpotPublic,
    base_symbol,
    engine_symbol,
    kucoin_spot_symbol,
)


def test_symbol_conversions() -> None:
    assert base_symbol("BTC_USDT") == "BTC"
    assert base_symbol("btcusdt") == "BTC"
    assert kucoin_spot_symbol("BTCUSDT") == "BTC-USDT"
    assert kucoin_spot_symbol("btc") == "BTC-USDT"
    assert engine_symbol("BTC-USDT") == "BTCUSDT"
    assert engine_symbol("ETH-USDT") == "ETHUSDT"


def test_instruments_come_from_spot_symbols() -> None:
    symbols = [
        {
            "symbol": "BTC-USDT",
            "quoteCurrency": "USDT",
            "enableTrading": True,
            "baseIncrement": "0.00001",
            "baseMinSize": "0.00001",
            "baseMaxSize": "1000000",
            "priceIncrement": "0.1",
            "quoteMinSize": "1",
        },
        {
            "symbol": "ETH-USDT",
            "quoteCurrency": "USDT",
            "enableTrading": True,
            "baseIncrement": "0.0001",
            "baseMinSize": "0.0001",
            "baseMaxSize": "100000",
            "priceIncrement": "0.01",
            "quoteMinSize": "0.5",
        },
        # par desabilitado: não deve entrar
        {"symbol": "OLD-USDT", "quoteCurrency": "USDT", "enableTrading": False},
        # par fora de USDT: não deve entrar
        {"symbol": "BTC-USDC", "quoteCurrency": "USDC", "enableTrading": True},
    ]

    async def fake_get(path, params=None, retries=4, headers=None):  # noqa: ANN001, ARG001
        assert path == "/api/v1/symbols"
        return symbols

    async def run():
        public = KucoinSpotPublic()
        public._get = fake_get  # type: ignore[method-assign]
        try:
            return await public.instruments(force=True)
        finally:
            await public.close()

    insts = asyncio.run(run())
    assert set(insts) == {"BTCUSDT", "ETHUSDT"}
    btc = insts["BTCUSDT"]
    assert btc.qty_step == pytest.approx(0.00001)
    assert btc.min_qty == pytest.approx(0.00001)
    assert btc.tick_size == pytest.approx(0.1)
    assert btc.min_notional == pytest.approx(1.0)


def test_klines_aggregate_unsupported_interval() -> None:
    # a KuCoin devolve [time(s), open, close, high, low, volume, turnover], mais novo primeiro
    rows = [
        [
            1800 + (5 - i) * 60,
            10.0 + (5 - i),
            10.5 + (5 - i),
            11.0 + (5 - i),
            9.0 + (5 - i),
            1.0,
            10.0,
        ]
        for i in range(6)
    ]
    requested: list[dict] = []

    async def fake_get(path, params=None, retries=4, headers=None):  # noqa: ANN001, ARG001
        requested.append(dict(params or {}))
        return rows

    async def run():
        public = KucoinSpotPublic()
        public._get = fake_get  # type: ignore[method-assign]
        public._markets = {"BTCUSDT": {"symbol": "BTC-USDT"}}
        public._markets_ts = time.time()
        try:
            return await public.klines("BTCUSDT", interval="3", limit=2)
        finally:
            await public.close()

    out = asyncio.run(run())
    assert len(out) == 2
    assert out[0]["time"] == 1800
    assert out[0]["open"] == 10.0
    assert out[0]["close"] == 12.5
    assert out[0]["high"] == 13.0
    assert out[0]["low"] == 9.0
    assert out[0]["volume"] == pytest.approx(3.0)
    assert out[1]["time"] == 1980
    assert requested and requested[0]["type"] == "1min"


def test_tickers_parse_spot_payload() -> None:
    payload = {
        "time": 1,
        "ticker": [
            {
                "symbol": "BTC-USDT",
                "last": "100",
                "buy": "99.5",
                "sell": "100.5",
                "changeRate": "-0.05",
                "volValue": "1234",
                "high": "110",
                "low": "90",
            }
        ],
    }

    async def run():
        public = KucoinSpotPublic()

        async def fake_get(path, params=None, retries=4, headers=None):  # noqa: ANN001, ARG001
            assert path == "/api/v1/market/allTickers"
            return payload

        public._get = fake_get  # type: ignore[method-assign]
        try:
            return await public.tickers(force=True)
        finally:
            await public.close()

    out = asyncio.run(run())
    assert out["BTCUSDT"]["last"] == 100.0
    assert out["BTCUSDT"]["bid"] == 99.5
    assert out["BTCUSDT"]["ask"] == 100.5
    assert out["BTCUSDT"]["change_24h"] == pytest.approx(-5.0)


def test_server_time_falls_back_to_http_date_when_payload_missing() -> None:
    from types import SimpleNamespace

    pub = KucoinSpotPublic()

    async def fake_get(path, params=None, retries=4, headers=None):  # noqa: ANN001, ARG001
        pub.last_server_ts_ms = 1_700_000_000_000
        return None

    pub._get = fake_get  # type: ignore[assign]
    assert asyncio.run(pub.server_time()) == 1_700_000_000_000


def test_post_supports_bullet_public() -> None:
    from types import SimpleNamespace

    pub = KucoinSpotPublic()
    seen: list[tuple[str, object]] = []

    async def fake_post(path, json=None):  # noqa: ANN001, ARG205
        seen.append((path, json))
        return SimpleNamespace(
            headers={"date": "Sat, 26 Dec 2026 10:54:05 GMT"},
            raise_for_status=lambda: None,
            json=lambda: {"code": "200000", "data": {"token": "tok", "instanceServers": [{"endpoint": "wss://ws-api-spot.kucoin.com/"}]}},
        )

    pub._client.post = fake_post  # type: ignore[assign]
    data = asyncio.run(pub._post("/api/v1/bullet-public", {}))
    assert seen == [("/api/v1/bullet-public", {})]
    assert data["token"] == "tok"
    assert pub.last_server_ts_ms > 1_700_000_000_000

