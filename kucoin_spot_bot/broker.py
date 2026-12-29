"""Broker KuCoin Spot com assinatura HMAC-SHA256 (KC-API-SIGN)."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from backend.exchange.base import Broker, ExchangeError, Fill, OrderNotFilled, OrderSide

from .public import KucoinSpotPublic, base_symbol, engine_symbol, kucoin_spot_symbol
from .settings import KucoinSpotSettings

log = logging.getLogger("kucoin.spot.broker")

RETRY_CODES = {"429000", "500000", "503000", "400100"}
# Relógio fora da janela aceita pela KuCoin: re-sincroniza e repete.
TIMESTAMP_ERROR = "400002"


def _new_client_oid() -> str:
    return f"mt{int(time.time() * 1000)}{secrets.randbelow(1000):03d}"


class KucoinSpotBroker(Broker):
    name = "kucoin_spot"
    is_exchange = True
    supports_short = False

    def __init__(self, settings: KucoinSpotSettings, public: KucoinSpotPublic):
        self.settings = settings
        self.public = public
        self.base_url = settings.base_url()
        self.quote = settings.quote_currency.upper()
        self._client = httpx.AsyncClient(
            trust_env=False,  # ignora proxy do ambiente: chamada direta à corretora
            base_url=self.base_url,
            timeout=httpx.Timeout(20.0),
            headers={
                "User-Agent": "MatuTradeKucoinSpot/1.0",
                "Content-Type": "application/json",
            },
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        self._time_offset_ms = 0
        self._synced = False
        self._accounts_cache: tuple[float, list[dict[str, Any]]] | None = None
        self._state_path = Path(settings.db_path).parent / "spot_state.json"
        self._cost_basis: dict[str, dict[str, float]] = self._load_state()

    # ------------------------------------------------------------------ vida
    async def start(self) -> None:
        if not self.settings.has_credentials:
            raise RuntimeError(
                "KUCOIN_API_KEY, KUCOIN_API_SECRET e KUCOIN_API_PASSPHRASE não configuradas"
            )
        await self._sync_time()
        await self.public._load_markets(force=True)
        bal = await self.balance()
        log.info(
            "KuCoin Spot conectada (conta %s) saldo %.2f %s",
            self.settings.kucoin_api_key[:6] + "…",
            bal,
            self.quote,
        )

    async def stop(self) -> None:
        with contextlib.suppress(Exception):
            await self._client.aclose()

    # ---------------------------------------------------------- cost basis
    def _load_state(self) -> dict[str, dict[str, float]]:
        try:
            data = json.loads(Path(self._state_path).read_text(encoding="utf-8"))
            return {
                str(k): {"qty": float(v.get("qty") or 0), "cost": float(v.get("cost") or 0)}
                for k, v in data.items()
                if isinstance(v, dict)
            }
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._cost_basis, indent=2), encoding="utf-8")
            os.replace(tmp, self._state_path)
        except OSError as exc:
            log.debug("não consegui salvar o cost basis: %s", exc)

    def _apply_fill_to_basis(
        self, symbol: str, side: OrderSide, qty: float, price: float, fee_usdt: float
    ) -> None:
        key = engine_symbol(symbol)
        cur = self._cost_basis.setdefault(key, {"qty": 0.0, "cost": 0.0})
        if side == "buy":
            cur["qty"] += qty
            cur["cost"] += qty * price + fee_usdt
        else:
            avg = cur["cost"] / cur["qty"] if cur["qty"] > 0 else price
            sold = min(qty, cur["qty"])
            cur["qty"] = max(0.0, cur["qty"] - sold)
            cur["cost"] = max(0.0, cur["cost"] - avg * sold)
        if cur["qty"] <= 1e-12:
            self._cost_basis.pop(key, None)
        self._save_state()

    # --------------------------------------------------------------- assinatura
    async def _sync_time(self) -> None:
        try:
            server = await self.public.server_time()
            if server > 0:
                self._time_offset_ms = server - int(time.time() * 1000)
                log.info("Offset de tempo KuCoin (Spot): %d ms", self._time_offset_ms)
        except Exception as exc:  # noqa: BLE001
            log.warning("Não foi possível sincronizar o tempo com a KuCoin: %s", exc)
            if not self._synced:
                self._time_offset_ms = 0

    def _now_ms(self) -> int:
        return int(time.time() * 1000) + self._time_offset_ms

    def _headers(self, method: str, path: str, body: str = "") -> dict[str, str]:
        ts = str(self._now_ms())
        target = f"{ts}{method.upper()}{path}{body}"
        signature = base64.b64encode(
            hmac.new(
                self.settings.kucoin_api_secret.encode(), target.encode(), hashlib.sha256
            ).digest()
        ).decode()
        passphrase = base64.b64encode(
            hmac.new(
                self.settings.kucoin_api_secret.encode(),
                self.settings.kucoin_api_passphrase.encode(),
                hashlib.sha256,
            ).digest()
        ).decode()
        return {
            "KC-API-KEY": self.settings.kucoin_api_key,
            "KC-API-SIGN": signature,
            "KC-API-TIMESTAMP": ts,
            "KC-API-PASSPHRASE": passphrase,
            "KC-API-KEY-VERSION": str(self.settings.kucoin_api_key_version),
            "Content-Type": "application/json",
        }

    @staticmethod
    def _query_string(params: dict | None) -> str:
        if not params:
            return ""
        items = sorted((str(k), v) for k, v in params.items() if v is not None)
        return urlencode(items)

    async def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        body: Any = None,
        *,
        retries: int = 3,
        retry: bool = True,
    ) -> Any:
        last: Exception | None = None
        for attempt in range(retries):
            qs = self._query_string(params) if method.upper() in ("GET", "DELETE") else ""
            full_path = f"{path}?{qs}" if qs else path
            raw = ""
            if method.upper() not in ("GET", "DELETE"):
                raw = json.dumps(body if body is not None else {}, separators=(",", ":"))
            headers = self._headers(method, full_path, raw)
            try:
                if method.upper() == "GET":
                    r = await self._client.get(full_path, headers=headers)
                elif method.upper() == "DELETE":
                    r = await self._client.delete(full_path, headers=headers)
                else:
                    r = await self._client.request(
                        method.upper(), full_path, content=raw, headers=headers
                    )
            except Exception as exc:  # noqa: BLE001
                last = exc
                if not retry or attempt >= retries - 1:
                    break
                await asyncio.sleep(0.5 * (2**attempt))
                continue

            try:
                payload = r.json()
            except ValueError:
                payload = None
            code = ""
            message = ""
            if isinstance(payload, dict):
                code = str(payload.get("code") or "")
                message = str(payload.get("msg") or payload.get("message") or "")
                if code == TIMESTAMP_ERROR:
                    await self._sync_time()
                    log.warning(
                        "KuCoin rejeitou o timestamp em %s (%s) — offset re-sincronizado para %d ms",
                        path,
                        message,
                        self._time_offset_ms,
                    )
                    if retry and attempt < retries - 1:
                        await asyncio.sleep(0.5 * (2**attempt))
                        continue
                    raise ExchangeError(
                        int(code) if code.isdigit() else r.status_code,
                        message or "timestamp fora da janela",
                        path,
                    )
                transient = code in RETRY_CODES or r.status_code == 429
                if code and code != "200000":
                    if transient and retry and attempt < retries - 1:
                        await asyncio.sleep(0.5 * (2**attempt))
                        continue
                    raise ExchangeError(
                        int(code) if code.isdigit() else r.status_code,
                        message or "erro da KuCoin",
                        path,
                    )
            if r.status_code >= 400:
                if retry and attempt < retries - 1 and (r.status_code == 429 or r.status_code >= 500):
                    await asyncio.sleep(0.5 * (2**attempt))
                    continue
                raise ExchangeError(r.status_code, message or r.text[:200], path)
            return payload.get("data") if isinstance(payload, dict) else payload
        raise ExchangeError(-1, f"falha de comunicação com a KuCoin: {last}", path)

    # ---------------------------------------------------------------- contas
    async def _accounts(self, *, force: bool = False) -> list[dict[str, Any]]:
        cached = self._accounts_cache
        if cached and not force and (time.time() - cached[0]) < 1.0:
            return cached[1]
        data = await self._request("GET", "/api/v1/accounts", {"type": "trade"})
        rows = [row for row in (data or []) if isinstance(row, dict)]
        self._accounts_cache = (time.time(), rows)
        return rows

    async def _asset(self, currency: str) -> dict[str, Any]:
        rows = await self._accounts()
        for row in rows:
            if str(row.get("currency") or "").upper() == currency.upper():
                return row
        return {}

    async def position(self, symbol: str) -> dict[str, Any] | None:
        base = base_symbol(symbol)
        asset = await self._asset(base)
        try:
            qty = float(asset.get("balance") or 0)
        except (TypeError, ValueError):
            qty = 0.0
        if qty <= 0:
            return None
        basis = self._cost_basis.get(engine_symbol(symbol)) or {}
        avg = float(basis.get("cost") or 0) / qty if qty > 0 else 0.0
        return {
            "symbol": engine_symbol(symbol),
            "position": qty,
            "size": qty,
            "avg_entry_price": avg,
            "avgPrice": avg,
            "unrealized_pnl": 0.0,
            "leverage": 1,
            "positionType": 1,
        }

    async def position_size(self, symbol: str) -> float:
        pos = await self.position(symbol)
        return float(pos["size"]) if pos else 0.0

    async def position_side(self, symbol: str) -> str | None:
        pos = await self.position(symbol)
        return "long" if pos else None

    async def open_positions(self) -> list[dict[str, Any]]:
        rows = await self._accounts(force=True)
        tickers = await self.public.tickers()
        out: list[dict[str, Any]] = []
        for row in rows:
            currency = str(row.get("currency") or "").upper()
            if not currency or currency == self.quote:
                continue
            try:
                qty = float(row.get("balance") or 0)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            sym = f"{currency}USDT"
            tick = tickers.get(sym) or {}
            price = float(tick.get("last") or 0)
            if price <= 0:
                continue
            basis = self._cost_basis.get(sym) or {}
            avg = float(basis.get("cost") or 0) / qty if qty > 0 else 0.0
            out.append(
                {
                    "symbol": sym,
                    "side": "long",
                    "size": qty,
                    "avg_price": avg,
                    "mark_price": price,
                    "unrealized_pnl": (price - avg) * qty if avg > 0 else 0.0,
                    "leverage": 1,
                    "position_idx": 0,
                }
            )
        return out

    async def balance(self) -> float:
        asset = await self._asset(self.quote)
        for key in ("available", "balance"):
            try:
                value = float(asset.get(key) or 0)
            except (TypeError, ValueError):
                continue
            if value:
                return value
        return 0.0

    async def equity(self) -> float:
        rows = await self._accounts()
        tickers = await self.public.tickers()
        total = 0.0
        for row in rows:
            currency = str(row.get("currency") or "").upper()
            try:
                qty = float(row.get("balance") or 0)
            except (TypeError, ValueError):
                continue
            if qty <= 0:
                continue
            if currency == self.quote:
                total += qty
                continue
            tick = tickers.get(f"{currency}USDT")
            if tick:
                total += qty * float(tick.get("last") or 0)
        return total

    async def last_closed_pnl(self, symbol: str) -> dict | None:
        return None

    # -------------------------------------------------------------- execução
    async def set_leverage(self, symbol: str, leverage: int) -> None:
        """Spot não tem alavancagem: o motor opera 1x."""
        return

    async def _market(self, symbol: str) -> dict[str, Any]:
        key = engine_symbol(symbol)
        markets = await self.public._load_markets()
        item = markets.get(key)
        if not item:
            markets = await self.public._load_markets(force=True)
            item = markets.get(key)
        if not item:
            raise ExchangeError(-1, f"par KuCoin Spot não encontrado para {symbol}", "/symbols")
        return item

    def _to_size(self, item: dict[str, Any], qty: float, price: float) -> float:
        step = float(item.get("baseIncrement") or 0) or 1e-8
        size = math.floor(qty / step + 1e-9) * step
        size = round(size, 12)
        min_size = float(item.get("baseMinSize") or 0)
        if size < min_size or size <= 0:
            raise ExchangeError(
                -1, f"quantidade {qty:g} abaixo do mínimo ({min_size:g})", "/orders"
            )
        max_size = float(item.get("baseMaxSize") or 0)
        if max_size and size > max_size:
            raise ExchangeError(
                -1, f"quantidade {qty:g} acima do máximo ({max_size:g})", "/orders"
            )
        min_notional = float(item.get("quoteMinSize") or 0)
        if min_notional and price > 0 and size * price < min_notional:
            raise ExchangeError(
                -1,
                f"valor {size * price:.4f} abaixo do mínimo ({min_notional:g} {self.quote})",
                "/orders",
            )
        return size

    def _price(self, item: dict[str, Any], price: float, side: str | None = None) -> float:
        tick = float(item.get("priceIncrement") or 0)
        value = float(price)
        if tick <= 0:
            return value
        n = value / tick
        if side == "buy":
            n = math.ceil(n - 1e-9)
        elif side == "sell":
            n = math.floor(n + 1e-9)
        else:
            n = round(n)
        decimals = max(0, -int(math.floor(math.log10(tick)))) if tick < 1 else 0
        return round(n * tick, decimals + 2)

    async def _mark_price(self, symbol: str, *, force: bool = True) -> float:
        tick = await self.public.ticker(symbol, force=force)
        if tick:
            for key in ("last", "mark"):
                try:
                    value = float(tick.get(key) or 0)
                except (TypeError, ValueError):
                    value = 0.0
                if value > 0:
                    return value
        raise ExchangeError(-1, f"sem preço para {symbol}", "/ticker")

    async def _submit(
        self,
        *,
        symbol: str,
        side: OrderSide,
        size: float,
        price: float | None,
        order_type: str,
        time_in_force: str | None = None,
        client_oid: str | None = None,
    ) -> str | None:
        await self._market(symbol)
        body: dict[str, Any] = {
            "clientOid": client_oid or _new_client_oid(),
            "side": side,
            "symbol": kucoin_spot_symbol(symbol),
            "type": order_type,
            "size": size,
        }
        if price is not None:
            body["price"] = price
        if time_in_force:
            body["timeInForce"] = time_in_force
        data = await self._request("POST", "/api/v1/orders", body=body, retry=False)
        if isinstance(data, dict):
            return str(data.get("orderId") or "") or None
        return str(data) if data is not None else None

    async def _order(self, order_id: str) -> dict[str, Any]:
        data = await self._request("GET", f"/api/v1/orders/{order_id}")
        return data if isinstance(data, dict) else {}

    async def _fills(self, order_id: str) -> list[dict[str, Any]]:
        try:
            data = await self._request("GET", "/api/v1/fills", {"orderId": order_id})
        except Exception:  # noqa: BLE001
            return []
        rows = data if isinstance(data, list) else (data or {}).get("items") or []
        return [row for row in rows if isinstance(row, dict)]

    @staticmethod
    def _order_done(order: dict[str, Any]) -> bool:
        return bool(order.get("cancelExist")) or not bool(order.get("isActive", True))

    async def _wait_order(
        self,
        order_id: str,
        fallback_price: float,
        *,
        side: OrderSide = "buy",
        tries: int = 20,
        delay: float = 0.5,
    ) -> dict[str, Any]:
        last: dict[str, Any] = {}
        for _ in range(tries):
            await asyncio.sleep(delay)
            try:
                order = await self._order(order_id)
            except Exception as exc:  # noqa: BLE001
                log.debug("consulta da ordem %s falhou: %s", order_id, exc)
                continue
            if order:
                last = order
            if self._order_done(order):
                filled = float(order.get("dealSize") or 0)
                price = float(order.get("price") or 0) or fallback_price
                fee_usdt = 0.0
                fills = await self._fills(order_id) if filled > 0 else []
                if fills:
                    total = sum(float(f.get("size") or 0) for f in fills)
                    if total > 0:
                        price = sum(
                            float(f.get("price") or 0) * float(f.get("size") or 0)
                            for f in fills
                        ) / total
                    for f in fills:
                        fee = float(f.get("fee") or 0)
                        currency = str(f.get("feeCurrency") or self.quote).upper()
                        fee_usdt += fee if currency == self.quote else fee * price
                return {
                    "filled": filled,
                    "price": price,
                    "fee": fee_usdt,
                    "state": "done" if not order.get("cancelExist") else "canceled",
                    "order_id": order_id,
                }
        return {
            "filled": float(last.get("dealSize") or 0),
            "price": float(last.get("price") or 0) or fallback_price,
            "fee": 0.0,
            "state": str(last.get("status") or "unknown"),
            "order_id": order_id,
        }

    async def market_order(
        self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False
    ) -> Fill:
        item = await self._market(symbol)
        mark = await self._mark_price(symbol)
        size = self._to_size(item, qty, mark)
        client_oid = _new_client_oid()
        order_id = await self._submit(
            symbol=symbol,
            side=side,
            size=size,
            price=None,
            order_type="market",
            client_oid=client_oid,
        )
        if not order_id:
            raise ExchangeError(-1, "KuCoin não devolveu o id da ordem", "/orders")
        res = await self._wait_order(order_id, mark, side=side)
        if res["filled"] <= 0:
            raise ExchangeError(-1, f"ordem KuCoin não preencheu em {symbol}", "/orders")
        self._apply_fill_to_basis(
            symbol, side, float(res["filled"]), float(res["price"]), float(res["fee"])
        )
        return Fill(
            symbol=symbol,
            side=side,
            price=float(res["price"]),
            qty=float(res["filled"]),
            fee=float(res["fee"]),
            order_id=str(res["order_id"]),
        )

    async def limit_order(
        self, symbol: str, side: OrderSide, qty: float, price: float, reduce_only: bool = False
    ) -> Fill:
        item = await self._market(symbol)
        limit = self._price(item, price, side)
        size = self._to_size(item, qty, limit)
        if limit <= 0:
            raise ExchangeError(-1, f"limite inválido para {symbol}: {price}", "/orders")
        order_id = await self._submit(
            symbol=symbol,
            side=side,
            size=size,
            price=limit,
            order_type="limit",
            time_in_force="IOC",
        )
        if not order_id:
            raise ExchangeError(-1, "KuCoin não devolveu o id da ordem", "/orders")
        res = await self._wait_order(order_id, limit, side=side, tries=6)
        if res["filled"] <= 0:
            raise OrderNotFilled(f"{symbol}: limite {limit:g} sem preenchimento")
        self._apply_fill_to_basis(
            symbol, side, float(res["filled"]), float(res["price"]), float(res["fee"])
        )
        return Fill(
            symbol=symbol,
            side=side,
            price=float(res["price"]),
            qty=float(res["filled"]),
            fee=float(res["fee"]),
            order_id=str(res["order_id"]),
        )

    async def place_resting_limit(
        self, symbol: str, side: OrderSide, qty: float, price: float
    ) -> dict:
        item = await self._market(symbol)
        limit = self._price(item, price, side)
        size = self._to_size(item, qty, limit)
        if limit <= 0:
            raise ExchangeError(-1, f"limite em repouso inválido: {price}", "/orders")
        order_id = await self._submit(
            symbol=symbol,
            side=side,
            size=size,
            price=limit,
            order_type="limit",
        )
        if not order_id:
            raise ExchangeError(-1, f"ordem em repouso não confirmada em {symbol}", "/orders")
        return {"order_id": order_id, "status": "open"}

    async def resting_order_status(self, symbol: str, order_id: str) -> dict:
        await self._market(symbol)
        order = await self._order(order_id)
        if not order:
            return {"status": "unknown", "filled_qty": 0.0, "avg_price": 0.0, "fee": 0.0}
        filled = float(order.get("dealSize") or 0)
        if order.get("cancelExist"):
            mapped = "canceled" if filled <= 0 else "filled"
        elif self._order_done(order):
            mapped = "filled" if filled > 0 else "canceled"
        elif order.get("isActive"):
            mapped = "open"
        else:
            mapped = "unknown"
        fee = 0.0
        if filled > 0:
            fills = await self._fills(order_id)
            fee = sum(float(f.get("fee") or 0) for f in fills)
        return {
            "status": mapped,
            "filled_qty": filled,
            "avg_price": float(order.get("price") or 0),
            "fee": fee,
        }

    async def cancel_resting_order(self, symbol: str, order_id: str) -> bool:
        await self._request("DELETE", f"/api/v1/orders/{order_id}")
        return True

    async def close_position(self, symbol: str) -> None:
        base = base_symbol(symbol)
        asset = await self._asset(base)
        qty = float(asset.get("balance") or 0)
        if qty > 0:
            await self.market_order(symbol, "sell", qty)
