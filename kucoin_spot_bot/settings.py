"""Configuração própria do robô KuCoin Spot."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from backend.settings import ROOT, Settings
from pydantic import Field
from pydantic_settings import SettingsConfigDict

SPOT_URL = "https://api.kucoin.com"
WS_PUBLIC_URL = "wss://ws-api-spot.kucoin.com"
KUCOIN_SPOT_ROOT = Path(__file__).resolve().parent


def tenant_root() -> Path:
    """Diretório de dados do tenant (SaaS) ou o próprio pacote (uso local)."""
    raw = os.environ.get("MATUTRADE_TENANT_DIR", "").strip()
    return Path(raw).resolve() if raw else KUCOIN_SPOT_ROOT


def config_path() -> Path:
    """Config editável do painel — sempre dentro do diretório do tenant."""
    return tenant_root() / "kucoin_spot_config.yaml"


class KucoinSpotSettings(Settings):
    model_config = SettingsConfigDict(
        # .env na raiz deste repositório (nunca versionado)
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    kucoin_spot_host: str = Field(default="127.0.0.1", alias="KUCOIN_SPOT_HOST")
    kucoin_spot_port: int = Field(default=8103, alias="KUCOIN_SPOT_PORT")
    # credenciais da conta KuCoin (somente Spot, sem saque)
    kucoin_api_key: str = Field(default="", alias="KUCOIN_API_KEY")
    kucoin_api_secret: str = Field(default="", alias="KUCOIN_API_SECRET")
    kucoin_api_passphrase: str = Field(default="", alias="KUCOIN_API_PASSPHRASE")
    kucoin_api_key_version: str = Field(default="2", alias="KUCOIN_API_KEY_VERSION")
    kucoin_spot_network: Literal["mainnet", "sandbox"] = Field(
        default="mainnet", alias="KUCOIN_SPOT_NETWORK"
    )
    auto_start: bool = Field(default=False, alias="KUCOIN_SPOT_AUTO_START")
    symbols: str = Field(default="", alias="KUCOIN_SPOT_SYMBOLS")
    db_path: str = Field(
        default=str(ROOT / "data" / "kucoin_spot.db"), alias="KUCOIN_SPOT_DB_PATH"
    )
    config_file: str = Field(default="", alias="KUCOIN_SPOT_CONFIG_FILE")
    # taxa taker padrão da KuCoin Spot: 0,1%
    paper_taker_fee_pct: float = Field(default=0.1, alias="KUCOIN_SPOT_TAKER_FEE_PCT")
    paper_slippage_bps: float = Field(default=2.0, alias="KUCOIN_SPOT_SLIPPAGE_BPS")
    live_slippage_bps: float = Field(default=30.0, alias="KUCOIN_SPOT_LIVE_SLIPPAGE_BPS")
    # moeda de cotação usada para pares e saldo
    quote_currency: str = Field(default="USDT", alias="KUCOIN_SPOT_QUOTE")

    @property
    def has_credentials(self) -> bool:  # type: ignore[override]
        return bool(
            self.kucoin_api_key and self.kucoin_api_secret and self.kucoin_api_passphrase
        )

    def base_url(self) -> str:  # type: ignore[override]
        if self.kucoin_spot_network == "sandbox":
            return "https://openapi-sandbox.kucoin.com"
        return SPOT_URL

    @property
    def config_path(self) -> Path:
        return Path(self.config_file) if self.config_file else config_path()

    def load_yaml_defaults(self) -> dict:
        path = self.config_path
        if not path.exists():
            path = ROOT / "config.yaml"
        if not path.exists():
            return {}
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}
