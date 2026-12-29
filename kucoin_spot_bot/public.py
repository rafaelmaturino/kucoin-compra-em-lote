"""Dados públicos da KuCoin Spot (REST) no formato esperado pelo motor."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import email.utils
import logging
import math
import time
from typing import Any

import httpx
from backend.exchange.public import Instrument

from .settings import SPOT_URL

log = logging.getLogger("kucoin.spot.public")

# Intervalos do motor -> tipo de candle da KuCoin Spot.
INTERVALS = {
    "1": "1min",
    "3": "1min",
    "5": "5min",
    "15": "15min",
    "30": "30min",
    "60": "1hour",
    "120": "2hour",
    "240": "4hour",
    "360": "6hour",
    "720": "12hour",
    "D": "1day",
    "W": "1week",
}
AGGREGATE = {"3": 3}
INTERVAL_MS = {
    "1min": 60_000,
    "5min": 300_000,
    "15min": 900_000,
    "30min": 1_800_000,
    "1hour": 3_600_000,
    "2hour": 7_200_000,
    "4hour": 14_400_000,
    "6hour": 21_600_000,
    "12hour": 43_200_000,
    "1day": 86_400_000,
    "1week": 604_800_000,
}


def base_symbol(symbol: str) -> str:
    """'BTC_USDT' / 'BTCUSDT' / 'btc' -> 'BTC'."""
    s = symbol.upper().strip().replace("_", "").replace("-", "").replace("/", "")
    for suffix in ("USDT", "USDC", "USD"):
        if s.endswith(suffix) and len(s) > len(suffix):
            return s[: -len(suffix)]
    return s


def kucoin_spot_symbol(symbol: str) -> str:
    """Nome usado pela exchange: 'BTCUSDT' -> 'BTC-USDT'."""
    return f"{base_symbol(symbol)}-USDT"


def engine_symbol(symbol: str) -> str:
    """Nome usado pelo motor: 'BTC-USDT' -> 'BTCUSDT'."""
    raw = symbol.upper().strip()
    if "-" in raw:
        base, _, quote = raw.partition("-")
    else:
        base, quote = base_symbol(raw), "USDT"
    return f"{base}{quote}"


class KucoinSpotPublic:
    def __init__(
        self,
        base_url: str = SPOT_URL,
        timeout: float = 20.0,
        min_notional: float = 0.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.min_notional = min_notional
        self._client = httpx.AsyncClient(
            trust_env=False,  # ignora proxy do ambiente: chamada direta à corretora
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": "MatuTradeKucoinSpot/1.0"},
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        self._markets: dict[str, dict[str, Any]] = {}
        self._markets_ts = 0.0
        self._klines_cache: dict[str, tuple[float, list[dict]]] = {}
        self._klines_stale: dict[str, tuple[float, list[dict]]] = {}
        self._tickers_cache: tuple[float, dict[str, dict]] | None = None
        self.last_server_ts_ms: int = 0
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _http_date_ms(response: httpx.Response) -> int:
        """Instante (ms) em que o servidor gerou a resposta, pelo header Date."""
        raw = response.headers.get("date") or ""
        if not raw:
            return 0
        with contextlib.suppress(ValueError, TypeError):
            parsed = email.utils.parsedate_to_datetime(raw)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=datetime.timezone.utc)
            return int(parsed.timestamp() * 1000)
        return 0

    async def _get(
        self,
        path: str,
        params: dict | None = None,
        retries: int = 4,
        headers: dict | None = None,
    ) -> Any:
        last: Exception | None = None
        for attempt in range(retries):
            try:
                r = await self._client.get(path, params=params, headers=headers)
                r.raise_for_status()
                self.last_server_ts_ms = self._http_date_ms(r)
                body = r.json()
                if isinstance(body, dict):
                    code = str(body.get("code") or "")
                    if code and code != "200000":
                        raise RuntimeError(f"KuCoin code={code} {body.get('msg') or body.get('message')}")
                    return body.get("data")
                return body
            except Exception as exc:  # noqa: BLE001
                last = exc
                await asyncio.sleep(0.5 * (2**attempt))
        raise RuntimeError(f"KuCoin Spot {path}: {last}")

    async def _post(self, path: str, body: Any = None, retries: int = 4) -> Any:
        """POST público da KuCoin (ex.: bullet-public só aceita POST)."""
        last: Exception | None = None
        for attempt in range(retries):
            try:
                r = await self._client.post(path, json=body if body is not None else {})
                r.raise_for_status()
                self.last_server_ts_ms = self._http_date_ms(r)
                payload = r.json()
                if isinstance(payload, dict):
                    code = str(payload.get("code") or "")
                    if code and code != "200000":
                        raise RuntimeError(
                            f"KuCoin code={code} {payload.get('msg') or payload.get('message')}"
                        )
                    return payload.get("data")
                return payload
            except Exception as exc:  # noqa: BLE001
                last = exc
                await asyncio.sleep(0.5 * (2**attempt))
        raise RuntimeError(f"KuCoin Spot {path}: {last}")

    # ------------------------------------------------------------ mercados
    async def _load_markets(self, force: bool = False) -> dict[str, dict[str, Any]]:
        async with self._lock:
            if self._markets and not force and (time.time() - self._markets_ts) < 300:
                return self._markets
            data = await self._get("/api/v1/symbols")
            markets: dict[str, dict[str, Any]] = {}
            for item in data or []:
                if str(item.get("quoteCurrency") or "").upper() != "USDT":
                    continue
                if not item.get("enableTrading"):
                    continue
                sym = engine_symbol(str(item.get("symbol") or ""))
                if sym:
                    markets[sym] = item
            if markets:
                self._markets = markets
                self._markets_ts = time.time()
            return self._markets

    def _instrument(self, item: dict[str, Any], key: str) -> Instrument:
        return Instrument(
            symbol=key,
            qty_step=float(item.get("baseIncrement") or 0) or 1e-8,
            min_qty=float(item.get("baseMinSize") or 0),
            max_qty=float(item.get("baseMaxSize") or 1e12),
            tick_size=float(item.get("priceIncrement") or 0),
            min_notional=float(item.get("quoteMinSize") or 0) or self.min_notional,
        )

    async def instruments(self, force: bool = False, ttl: float = 300) -> dict[str, Instrument]:
        markets = await self._load_markets(force=force)
        return {key: self._instrument(item, key) for key, item in markets.items()}

    async def instrument(self, symbol: str) -> Instrument:
        key = engine_symbol(symbol)
        markets = await self._load_markets()
        if key not in markets:
            markets = await self._load_markets(force=True)
        if key not in markets:
            raise RuntimeError(f"Par não encontrado na KuCoin Spot: {symbol}")
        return self._instrument(markets[key], key)

    # ------------------------------------------------------------- candles
    @staticmethod
    def _aggregate(rows: list[dict], factor: int, step_ms: int) -> list[dict]:
        if factor <= 1:
            return rows
        out: dict[int, dict] = {}
        span = step_ms * factor
        for row in rows:
            bucket = int(row["time"] * 1000 // span) * span // 1000
            cur = out.get(bucket)
            if cur is None:
                out[bucket] = {
                    "time": bucket,
                    "open": row["open"],
                    "high": row["high"],
                    "low": row["low"],
                    "close": row["close"],
                    "volume": row["volume"],
                }
            else:
                cur["high"] = max(cur["high"], row["high"])
                cur["low"] = min(cur["low"], row["low"])
                cur["close"] = row["close"]
                cur["volume"] += row["volume"]
        return [out[k] for k in sorted(out)]

    @staticmethod
    def _rows_from(data: Any) -> list[dict]:
        rows: list[dict] = []
        for item in data or []:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            try:
                rows.append(
                    {
                        # [time(s), open, close, high, low, volume, turnover]
                        "time": int(item[0]),
                        "open": float(item[1]),
                        "close": float(item[2]),
                        "high": float(item[3]),
                        "low": float(item[4]),
                        "volume": float(item[5]),
                    }
                )
            except (TypeError, ValueError):
                continue
        rows.sort(key=lambda r: r["time"])
        return rows

    async def klines(
        self,
        symbol: str,
        interval: str = "60",
        limit: int = 300,
        category: str = "linear",
        end: int | None = None,
    ) -> list[dict]:
        key = engine_symbol(symbol)
        markets = await self._load_markets()
        if key not in markets:
            return []
        interval = str(interval)
        base = INTERVALS.get(interval, "1hour")
        factor = AGGREGATE.get(interval, 1)
        limit = max(1, int(limit))
        cache_key = f"{key}:{interval}:{limit}:{end}"
        cached = self._klines_cache.get(cache_key)
        cache_ttl = 300 if end is None else 60
        if cached and (time.time() - cached[0]) < cache_ttl:
            return cached[1]

        step_ms = INTERVAL_MS.get(base, 3_600_000)
        want = limit * factor + factor
        rows: list[dict] = []
        cursor_s = int(end) if end else int(time.time())
        for _page in range(10):
            if len(rows) >= want:
                break
            page_need = min(1500, want - len(rows))
            start_s = cursor_s - (step_ms // 1000) * page_need
            data: Any = None
            for attempt in range(3):
                try:
                    data = await self._get(
                        "/api/v1/market/candles",
                        {
                            "symbol": kucoin_spot_symbol(symbol),
                            "type": base,
                            "startAt": int(start_s),
                            "endAt": int(cursor_s),
                        },
                        retries=2,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.debug("kline %s tentativa %d: %s", symbol, attempt + 1, exc)
                if data:
                    break
                await asyncio.sleep(1.0 + attempt)
            page = self._rows_from(data)
            if not page:
                break
            rows = page + rows
            cursor_s = min(r["time"] for r in page) - 1
            if len(page) < page_need:
                break

        rows = [rows[i] for i in sorted({r["time"]: i for i, r in enumerate(rows)}.values())]
        rows.sort(key=lambda r: r["time"])
        rows = self._aggregate(rows, factor, step_ms)
        rows = rows[-limit:]
        if rows:
            self._klines_cache[cache_key] = (time.time(), rows)
            if end is None:
                self._klines_stale[f"{key}:{interval}:{limit}"] = (time.time(), rows)
            return rows
        if end is None:
            stale = self._klines_stale.get(f"{key}:{interval}:{limit}")
            if stale and (time.time() - stale[0]) < 6 * 3600:
                log.warning(
                    "kline %s: exchange falhou/limitou; mantendo último gráfico válido", symbol
                )
                return stale[1]
        return []

    # ------------------------------------------------------------- tickers
    async def tickers(self, category: str = "spot", *, force: bool = False) -> dict[str, dict]:
        cached = self._tickers_cache
        if cached and not force and (time.time() - cached[0]) < 2.0:
            return cached[1]
        data = await self._get("/api/v1/market/allTickers")
        rows = (data or {}).get("ticker") if isinstance(data, dict) else data
        out: dict[str, dict] = {}
        for item in rows or []:
            if not isinstance(item, dict):
                continue
            sym = engine_symbol(str(item.get("symbol") or ""))
            try:
                last = float(item.get("last") or 0)
                bid = float(item.get("buy") or 0)
                ask = float(item.get("sell") or 0)
                change = float(item.get("changeRate") or 0) * 100.0
                volume = float(item.get("volValue") or 0)
                high = float(item.get("high") or 0)
                low = float(item.get("low") or 0)
            except (TypeError, ValueError):
                continue
            if last <= 0:
                continue
            out[sym] = {
                "last": last,
                "mark": last,
                "bid": bid,
                "ask": ask,
                "change_24h": change,
                "volume_24h": volume,
                "high_24h": high,
                "low_24h": low,
            }
        if out:
            self._tickers_cache = (time.time(), out)
        return out

    async def ticker(
        self, symbol: str, category: str = "spot", *, force: bool = False
    ) -> dict | None:
        key = engine_symbol(symbol)
        return (await self.tickers(category, force=force)).get(key)

    async def server_time(self) -> int:
        """Relógio da KuCoin em ms, com o preciso do payload e o HTTP Date de reserva."""
        self.last_server_ts_ms = 0
        data = await self._get("/api/v1/timestamp")
        try:
            value = int(data or 0)
        except (TypeError, ValueError):
            value = 0
        if value > 0:
            return value
        return int(self.last_server_ts_ms)


def round_down_steps(value: float, step: float) -> float:
    if step <= 0:
        return value
    return math.floor(value / step + 1e-9) * step
