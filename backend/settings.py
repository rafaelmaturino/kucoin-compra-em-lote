"""Configuração da aplicação (env vars + config.yaml)."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent

APP_VERSION = "1.3.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "MatuTrade"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # --- Simulação / paper ---
    paper_start_balance: float = Field(default=10_000.0, alias="PAPER_START_BALANCE")
    paper_taker_fee_pct: float = Field(default=0.055, alias="PAPER_TAKER_FEE_PCT")
    paper_slippage_bps: float = Field(default=2.0, alias="PAPER_SLIPPAGE_BPS")

    # --- Motor ---
    tick_interval_sec: float = Field(default=1.0, alias="TICK_INTERVAL_SEC")
    candle_refresh_sec: int = Field(default=90, alias="CANDLE_REFRESH_SEC")
    snapshot_interval_sec: float = Field(default=1.0, alias="SNAPSHOT_INTERVAL_SEC")

    # --- Dados ---
    coingecko_url: str = "https://api.coingecko.com/api/v3"
    market_cache_sec: int = Field(default=300, alias="MARKET_CACHE_SEC")
    market_top_n: int = Field(default=20, alias="MARKET_TOP_N")

    # --- Persistência ---
    db_path: str = Field(default=str(ROOT / "data" / "bot.db"), alias="DB_PATH")

    def base_url(self) -> str:
        raise NotImplementedError("Configuração base não possui corretora")

    @property
    def has_credentials(self) -> bool:
        return False

    @property
    def config_path(self) -> Path:
        """Arquivo YAML de estratégia/risco.

        MT_CONFIG_PATH permite isolar o arquivo por tenant/processo; sem ele,
        cai no histórico core/config.yaml.
        """
        override = os.environ.get("MT_CONFIG_PATH")
        return Path(override) if override else ROOT / "config.yaml"

    def load_yaml_defaults(self) -> dict:
        path = self.config_path
        if not path.exists():
            return {}
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def get_settings() -> Settings:
    s = Settings()
    # permite sobrescrever via config.yaml (strategy/risk já são lidos no engine)
    if extra := os.environ.get("BOT_CONFIG"):
        s.db_path = extra
    return s
