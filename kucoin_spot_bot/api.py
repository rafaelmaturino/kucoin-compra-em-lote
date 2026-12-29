"""API do KuCoin Spot: compra em lote manual ou automática mensal.

Este módulo não é mais um motor de trading: não há paper, alavancagem, deals
nem short. Ele só compra (a mercado) uma cesta de criptos pelo valor informado
por ativo, de forma manual ou agendada todo mês.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from backend.market.coingecko import MarketService
from backend.settings import APP_VERSION
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .broker import KucoinSpotBroker
from .guard import WorkerGuard, internal_token, require_boot_token
from .public import KucoinSpotPublic
from .sizing import qty_para_notional
from .settings import KucoinSpotSettings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("kucoin.spot.api")
FRONTEND = Path(__file__).resolve().parent / "web"

AUTO_DEFAULT: dict[str, Any] = {
    "enabled": False,
    "amount_usd": 10.0,
    "day": 1,
    "symbols": [],
    "last_run": "",
}


class AppState:
    def __init__(self) -> None:
        self.settings: KucoinSpotSettings
        self.public: KucoinSpotPublic
        self.markets: MarketService
        self.broker: KucoinSpotBroker | None = None
        self.buy_lock = asyncio.Lock()
        self.auto: dict[str, Any] = dict(AUTO_DEFAULT)
        self.auto_task: asyncio.Task | None = None
        self.data_dir: Path = Path(".")


ctx = AppState()


def _auto_path() -> Path:
    return ctx.data_dir / "spot_auto.json"


def _history_path() -> Path:
    return ctx.data_dir / "spot_history.jsonl"


def _load_auto() -> dict[str, Any]:
    try:
        data = json.loads(_auto_path().read_text(encoding="utf-8"))
        return {**AUTO_DEFAULT, **data}
    except (OSError, ValueError):
        return dict(AUTO_DEFAULT)


def _save_auto() -> None:
    path = _auto_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ctx.auto, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _append_history(entry: dict[str, Any]) -> None:
    path = _history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _read_history(limit: int = 50) -> list[dict[str, Any]]:
    try:
        lines = _history_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return list(reversed(rows))


async def _get_broker() -> KucoinSpotBroker:
    if not ctx.settings.has_credentials:
        raise HTTPException(409, "Configure KUCOIN_API_KEY, KUCOIN_API_SECRET e KUCOIN_API_PASSPHRASE")
    if ctx.broker is None:
        broker = KucoinSpotBroker(ctx.settings, ctx.public)
        await broker.start()
        ctx.broker = broker
    return ctx.broker


async def _execute_buy(symbols: list[str], amount: float, origin: str) -> dict[str, Any]:
    """Compra a mercado cada símbolo com ``amount`` USDT. Nunca levanta por 1 ativo."""
    broker = await _get_broker()
    orders: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    async with ctx.buy_lock:
        for sym in symbols:
            try:
                price = await ctx.public.ticker(sym, force=True)
                last = float((price or {}).get("last") or 0)
                if last <= 0:
                    raise ValueError("sem preço para o ativo")
                inst = await ctx.public.instrument(sym)
                # respeita o maior entre o mínimo em cotação e o mínimo em quantidade
                minimum = max(inst.min_notional, inst.min_qty * last)
                qty = qty_para_notional(inst, max(amount, minimum), last)
                if qty <= 0:
                    raise ValueError(f"valor {amount:g} não gera quantidade válida")
                fill = await broker.market_order(sym, "buy", qty)
                orders.append(
                    {
                        "symbol": sym,
                        "qty": fill.qty,
                        "price": fill.price,
                        "usd": fill.usd,
                        "fee": fill.fee,
                        "order_id": fill.order_id,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                errors.append({"symbol": sym, "error": str(exc)})
    entry = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "origin": origin,
        "amount_usd": amount,
        "symbols": symbols,
        "orders": orders,
        "errors": errors,
    }
    if orders or errors:
        _append_history(entry)
    return {"ok": not errors, "orders": orders, "errors": errors, "origin": origin}


@asynccontextmanager
async def lifespan(app: FastAPI):
    require_boot_token()
    ctx.settings = KucoinSpotSettings()
    ctx.data_dir = Path(ctx.settings.db_path).parent
    ctx.data_dir.mkdir(parents=True, exist_ok=True)
    ctx.public = KucoinSpotPublic(ctx.settings.base_url())
    ctx.markets = MarketService(ctx.settings, cast(Any, ctx.public))
    ctx.auto = _load_auto()
    ctx.auto_task = asyncio.create_task(_auto_loop(), name="spot-auto-buy")
    log.info("Dashboard KuCoin Spot em http://%s:%d", ctx.settings.kucoin_spot_host, ctx.settings.kucoin_spot_port)
    try:
        yield
    finally:
        if ctx.auto_task:
            ctx.auto_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await ctx.auto_task
        if ctx.broker is not None:
            with contextlib.suppress(Exception):
                await ctx.broker.stop()
        await ctx.markets.close()
        await ctx.public.close()


async def _auto_loop() -> None:
    while True:
        try:
            await _maybe_auto_buy()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("auto-buy: %s", exc)
        await asyncio.sleep(60)


async def _maybe_auto_buy() -> None:
    state = ctx.auto
    if not state.get("enabled") or not state.get("symbols"):
        return
    now = datetime.now()
    month = now.strftime("%Y-%m")
    if state.get("last_run") == month:
        return
    if now.day < int(state.get("day") or 1):
        return
    result = await _execute_buy(
        list(state["symbols"]), float(state.get("amount_usd") or 0), "auto"
    )
    state["last_run"] = month
    _save_auto()
    log.info(
        "compra automática %s: %d ordem(ns), %d falha(s)",
        month,
        len(result["orders"]),
        len(result["errors"]),
    )


app = FastAPI(
    title="MatuTrade — KuCoin Spot",
    version=APP_VERSION,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
_ALLOWED_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "MATUTRADE_ALLOWED_ORIGINS", "http://127.0.0.1:8103,http://localhost:8103"
    ).split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "X-Internal-Token"],
)
if internal_token():
    app.add_middleware(WorkerGuard, token=internal_token())


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


@app.get("/api/health")
async def health() -> dict:
    return {
        "ok": True,
        "version": APP_VERSION,
        "name": "MatuTrade",
        "exchange": "kucoin_spot",
        "network": ctx.settings.kucoin_spot_network,
        "has_credentials": ctx.settings.has_credentials,
        "quote": ctx.settings.quote_currency,
    }


@app.get("/api/markets")
async def markets(force: bool = False, limit: int = Query(default=20, ge=1, le=50)) -> dict:
    top = await ctx.markets.top_markets(force=force)
    instruments = await ctx.public.instruments()
    rows = []
    for item in top[:limit]:
        row = dict(item)
        inst = instruments.get(row.get("pair"))
        price = float(row.get("price") or 0)
        min_notional = float(getattr(inst, "min_notional", 0) or 0)
        min_qty = float(getattr(inst, "min_qty", 0) or 0)
        # mínimo realmente aceito: valor mínimo em cotação OU quantidade mínima
        row["min_usd"] = max(min_notional, min_qty * price)
        row["min_notional"] = min_notional
        row["min_qty"] = min_qty
        row["qty_step"] = float(getattr(inst, "qty_step", 0) or 0)
        rows.append(row)
    return {"markets": rows, "count": len(rows)}


@app.get("/api/balances")
async def balances() -> dict:
    if not ctx.settings.has_credentials:
        return {"connected": False, "equity": 0.0, "usdt": 0.0, "positions": []}
    broker = await _get_broker()
    positions = await broker.open_positions()
    return {
        "connected": True,
        "equity": await broker.equity(),
        "usdt": await broker.balance(),
        "positions": positions,
    }


@app.post("/api/buy")
async def buy(payload: dict) -> dict:
    raw = payload.get("symbols") or []
    symbols = sorted({str(s).strip().upper() for s in raw if str(s).strip()})
    if not symbols:
        raise HTTPException(422, "Selecione pelo menos um ativo")
    try:
        amount = float(str(payload.get("amount_usd")).replace(",", "."))
    except (TypeError, ValueError):
        raise HTTPException(422, "Informe o valor em USDT (ex.: 10)") from None
    if amount <= 0:
        raise HTTPException(422, "O valor por ativo deve ser maior que zero")
    try:
        return await _execute_buy(symbols, amount, "manual")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Falha ao comprar: {exc}") from exc


def _next_run(state: dict[str, Any]) -> str:
    now = datetime.now()
    day = min(28, max(1, int(state.get("day") or 1)))
    first = now.replace(day=1)
    if state.get("last_run") != now.strftime("%Y-%m") and now.day < day:
        target = first
    else:
        target = (first + timedelta(days=32)).replace(day=1)
    return target.replace(day=day).strftime("%Y-%m-%d")


@app.get("/api/auto")
async def get_auto() -> dict:
    state = dict(ctx.auto)
    state["next_run"] = _next_run(state)
    return state


@app.put("/api/auto")
async def put_auto(payload: dict) -> dict:
    try:
        amount = float(str(payload.get("amount_usd")).replace(",", "."))
    except (TypeError, ValueError):
        raise HTTPException(422, "Informe o valor mensal em USDT") from None
    if amount <= 0:
        raise HTTPException(422, "O valor mensal deve ser maior que zero")
    try:
        day = int(payload.get("day") or 1)
    except (TypeError, ValueError):
        day = 1
    if not 1 <= day <= 28:
        raise HTTPException(422, "O dia do mês deve ficar entre 1 e 28")
    symbols = sorted({str(s).strip().upper() for s in (payload.get("symbols") or []) if str(s).strip()})
    ctx.auto.update(
        {
            "enabled": bool(payload.get("enabled")),
            "amount_usd": amount,
            "day": day,
            "symbols": symbols,
        }
    )
    _save_auto()
    return await get_auto()


@app.get("/api/history")
async def history(limit: int = Query(default=50, ge=1, le=200)) -> dict:
    return {"history": _read_history(limit)}


@app.exception_handler(Exception)
async def unhandled(request, exc: Exception) -> JSONResponse:  # noqa: ANN001
    log.exception("Erro não tratado em %s", request.url.path)
    return JSONResponse({"detail": str(exc)}, status_code=500)


if FRONTEND.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND), name="spot-assets")
