"""Configuração própria do robô Lighter (não altera a config da Bybit)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field
from pydantic_settings import SettingsConfigDict

from backend.settings import ROOT, Settings

MAINNET_URL = "https://mainnet.zklighter.elliot.ai"
TESTNET_URL = "https://testnet.zklighter.elliot.ai"
LIGHTER_ROOT = Path(__file__).resolve().parent


class LighterSettings(Settings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    lighter_host: str = Field(default="127.0.0.1", alias="LIGHTER_HOST")
    lighter_port: int = Field(default=8100, alias="LIGHTER_PORT")
    lighter_private_key: str = Field(default="", alias="LIGHTER_PRIVATE_KEY")
    lighter_account_index: int = Field(default=0, alias="LIGHTER_ACCOUNT_INDEX")
    lighter_api_key_index: int = Field(default=0, alias="LIGHTER_API_KEY_INDEX")
    lighter_network: Literal["mainnet", "testnet"] = Field(default="mainnet", alias="LIGHTER_NETWORK")
    auto_start: bool = Field(default=False, alias="LIGHTER_AUTO_START")
    symbols: str = Field(default="", alias="LIGHTER_SYMBOLS")
    db_path: str = Field(default=str(ROOT / "data" / "lighter.db"), alias="LIGHTER_DB_PATH")
    # Lighter: 0% maker/taker (conta padrão)
    paper_taker_fee_pct: float = Field(default=0.0, alias="LIGHTER_TAKER_FEE_PCT")
    paper_slippage_bps: float = Field(default=1.0, alias="LIGHTER_SLIPPAGE_BPS")
    # folga do preço de pior caso nas ordens a mercado (IOC) da Lighter
    live_slippage_bps: float = Field(default=10.0, alias="LIGHTER_LIVE_SLIPPAGE_BPS")

    @property
    def has_credentials(self) -> bool:  # type: ignore[override]
        return bool(self.lighter_private_key)

    def base_url(self) -> str:  # type: ignore[override]
        return MAINNET_URL if self.lighter_network == "mainnet" else TESTNET_URL

    def load_yaml_defaults(self) -> dict:
        """Usa a config própria se existir; senão lê a config compartilhada (sem escrever nela)."""
        local = LIGHTER_ROOT / "lighter_config.yaml"
        path = local if local.exists() else ROOT / "config.yaml"
        if not path.exists():
            return {}
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            return {}
