"""Top criptomoedas por market cap (CoinGecko) validadas na Lighter."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from ..exchange.public import PublicMarket
from ..settings import Settings

log = logging.getLogger("robodca.markets")

# Fallback usado se a CoinGecko estiver indisponível/rate-limited.
FALLBACK = [
    ("bitcoin", "BTC", "Bitcoin"),
    ("ethereum", "ETH", "Ethereum"),
    ("tether", "USDT", "Tether"),
    ("binancecoin", "BNB", "BNB"),
    ("solana", "SOL", "Solana"),
    ("usd-coin", "USDC", "USDC"),
    ("ripple", "XRP", "XRP"),
    ("dogecoin", "DOGE", "Dogecoin"),
    ("tron", "TRX", "TRON"),
    ("cardano", "ADA", "Cardano"),
    ("avalanche-2", "AVAX", "Avalanche"),
    ("chainlink", "LINK", "Chainlink"),
    ("the-open-network", "TON", "Toncoin"),
    ("shiba-inu", "SHIB", "Shiba Inu"),
    ("sui", "SUI", "Sui"),
    ("stellar", "XLM", "Stellar"),
    ("polkadot", "DOT", "Polkadot"),
    ("bitcoin-cash", "BCH", "Bitcoin Cash"),
    ("hedera-hashgraph", "HBAR", "Hedera"),
    ("litecoin", "LTC", "Litecoin"),
    ("uniswap", "UNI", "Uniswap"),
    ("near", "NEAR", "NEAR Protocol"),
    ("aptos", "APT", "Aptos"),
    ("internet-computer", "ICP", "Internet Computer"),
    ("ethereum-classic", "ETC", "Ethereum Classic"),
    ("arbitrum", "ARB", "Arbitrum"),
    ("optimism", "OP", "Optimism"),
    ("filecoin", "FIL", "Filecoin"),
    ("cosmos", "ATOM", "Cosmos"),
    ("render-token", "RENDER", "Render"),
    ("injective-protocol", "INJ", "Injective"),
    ("sei-network", "SEI", "Sei"),
]

STABLES = {
    "USDT", "USDC", "USDE", "DAI", "FDUSD", "TUSD", "USDS", "PYUSD", "BUSD", "USTC",
    "EURC", "USDD", "USDG", "USDP", "GUSD", "FRAX", "LUSD", "USDB", "RLUSD", "USD1",
    "XUSD", "DOLA", "CRVUSD", "USDF", "SUSDE", "SUSDS", "USR", "EURS", "GYEN", "UST",
    "MIM", "ALUSD", "USDX", "USDY",
}

# Ativos lastreados em commodities (ouro etc.) que não são stablecoins, mas o
# operador pode não querer no robô de DCA. Não entram na lista de mercados.
EXCLUDED_ASSETS = {"XAUT", "PAXG", "KAU", "XAU"}


class MarketService:
    """Lista as top N criptomoedas por market cap com par USDT perpétuo na Lighter."""

    def __init__(self, settings: Settings, public: PublicMarket):
        self.settings = settings
        self.public = public
        self._cache: list[dict[str, Any]] = []
        self._cache_ts: float = 0.0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            trust_env=False,
            base_url=settings.coingecko_url,
            timeout=httpx.Timeout(20.0),
            headers={"User-Agent": "RoboMartingalePro/1.0", "Accept": "application/json"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def _fetch_coingecko(self, per_page: int) -> list[dict[str, Any]]:
        r = await self._client.get(
            "/coins/markets",
            params={
                "vs_currency": "usd",
                "order": "market_cap_desc",
                "per_page": per_page,
                "page": 1,
                "sparkline": "true",
                "price_change_percentage": "24h,7d",
            },
        )
        r.raise_for_status()
        data = r.json()
        return data if isinstance(data, list) else []

    async def top_markets(self, force: bool = False) -> list[dict[str, Any]]:
        async with self._lock:
            fresh = (time.time() - self._cache_ts) < self.settings.market_cache_sec
            if self._cache and fresh and not force:
                return self._cache

            instruments = await self.public.instruments()
            wanted = max(self.settings.market_top_n * 3, 40)
            rows: list[dict[str, Any]] = []
            try:
                rows = await self._fetch_coingecko(wanted)
            except Exception as exc:  # noqa: BLE001
                log.warning("CoinGecko indisponível (%s); usando fallback local", exc)

            out: list[dict[str, Any]] = []
            seen: set[str] = set()

            for row in rows:
                sym = str(row.get("symbol", "")).upper()
                if not sym or sym in STABLES or sym in EXCLUDED_ASSETS:
                    continue
                pair = f"{sym}USDT"
                if pair not in instruments:
                    continue
                if pair in seen:
                    continue
                seen.add(pair)
                spark = ((row.get("sparkline_in_7d") or {}).get("price")) or []
                out.append(
                    {
                        "rank": len(out) + 1,
                        "id": row.get("id"),
                        "symbol": sym,
                        "name": row.get("name") or sym,
                        "image": row.get("image"),
                        "price": float(row.get("current_price") or 0),
                        "market_cap": float(row.get("market_cap") or 0),
                        "volume_24h": float(row.get("total_volume") or 0),
                        "change_24h": float(row.get("price_change_percentage_24h") or 0),
                        "change_7d": float(row.get("price_change_percentage_7d_in_currency") or 0),
                        "sparkline": [float(x) for x in spark[-168:]],
                        "pair": pair,
                        "source": "coingecko",
                    }
                )
                if len(out) >= self.settings.market_top_n:
                    break

            if not out:
                # fallback determinístico
                for cid, sym, name in FALLBACK:
                    pair = f"{sym}USDT"
                    if pair not in instruments or pair in seen:
                        continue
                    seen.add(pair)
                    out.append(
                        {
                            "rank": len(out) + 1,
                            "id": cid,
                            "symbol": sym,
                            "name": name,
                            "image": None,
                            "price": 0.0,
                            "market_cap": 0.0,
                            "volume_24h": 0.0,
                            "change_24h": 0.0,
                            "change_7d": 0.0,
                            "sparkline": [],
                            "pair": pair,
                            "source": "fallback",
                        }
                    )
                    if len(out) >= self.settings.market_top_n:
                        break

            if out:
                self._cache = out
                self._cache_ts = time.time()
            return self._cache
