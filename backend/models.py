"""Schemas e modelos de domínio do Robo Martingale Pro."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Side = Literal["long", "short"]
EntryMode = Literal["immediate", "rsi", "trend"]
TrendIndicator = Literal["ema", "macd", "adx", "supertrend", "ichimoku", "donchian"]
Mode = Literal["paper", "demo", "testnet", "live"]


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class StrategyConfig(BaseModel):
    """Parâmetros da estratégia Martingale / DCA."""

    model_config = ConfigDict(extra="forbid")

    # --- Direção e entrada ---
    side: Side = "long"
    both_sides: bool = Field(
        default=False,
        description="Opera comprado e vendido: direção decidida pela tendência (ou RSI) por ativo",
    )
    entry_mode: EntryMode = "immediate"
    trend_indicator: TrendIndicator = "ema"
    adx_threshold: float = Field(default=25.0, ge=5, le=60)

    # --- Ordem base ---
    base_order_usd: float = Field(default=100.0, gt=0, description="Notional da ordem base (USD)")
    leverage: int = Field(default=5, ge=1, le=50)

    # --- Ordens de segurança (DCA / Martingale) ---
    safety_order_usd: float = Field(default=100.0, ge=0)
    safety_order_scale: float = Field(default=1.6, ge=1, le=10, description="Multiplicador de volume")
    max_safety_orders: int = Field(default=5, ge=0, le=20)
    price_deviation_pct: float = Field(default=1.5, gt=0, le=50, description="Desvio da 1a ordem de segurança")
    deviation_scale: float = Field(default=1.2, ge=1, le=5, description="Crescimento do desvio por ordem")

    # --- Saídas ---
    take_profit_pct: float = Field(default=1.2, gt=0, le=100)
    tp_scale: float = Field(default=1.0, gt=0, le=5, description="Multiplicador do TP por ordem preenchida")
    use_stop_loss: bool = True
    stop_loss_pct: float = Field(default=10.0, gt=0, le=100)
    trailing_enabled: bool = False
    trailing_activation_pct: float = Field(default=1.0, gt=0, le=100)
    trailing_deviation_pct: float = Field(default=0.5, gt=0, le=50)

    # --- Ciclo ---
    cooldown_sec: int = Field(default=60, ge=0, le=86400)
    manual_close_cooldown_sec: int = Field(
        default=60, ge=0, le=86400, description="Espera após fechar manualmente para não reentrar"
    )

    # --- Filtros de entrada por indicador ---
    rsi_period: int = Field(default=14, ge=2, le=200)
    rsi_oversold: float = Field(default=30.0, ge=0, le=100)
    rsi_overbought: float = Field(default=70.0, ge=0, le=100)
    candle_interval: str = Field(default="15", pattern=r"^(1|3|5|15|30|60|120|240|360|720|D|W)$")

    @field_validator("candle_interval")
    @classmethod
    def _validate_interval(cls, v: str) -> str:
        return v

    def max_position_usd(self) -> float:
        """Notional máximo teórico se todas as ordens de segurança encherem."""
        total = self.base_order_usd
        for i in range(self.max_safety_orders):
            total += self.safety_order_usd * (self.safety_order_scale**i)
        return total


class RiskConfig(BaseModel):
    """Limites de risco globais do portfólio."""

    model_config = ConfigDict(extra="forbid")

    max_open_deals: int = Field(default=5, ge=1, le=50)
    max_exposure_pct: float = Field(default=300.0, gt=0, le=5000, description="% da equity em notional")
    max_daily_loss_pct: float = Field(default=10.0, gt=0, le=100)
    max_drawdown_pct: float = Field(default=25.0, gt=0, le=100)
    max_consecutive_losses: int = Field(default=4, ge=1, le=100)
    cooldown_after_loss_sec: int = Field(default=300, ge=0, le=86400)
    allow_new_deals: bool = True


class SafetyOrderPlan(BaseModel):
    index: int
    trigger_price: float
    usd: float
    deviation_pct: float


class Deal(BaseModel):
    """Uma operação (deal) com estado mutável."""

    model_config = ConfigDict(extra="ignore")

    id: str
    symbol: str
    side: Side
    status: Literal["open", "closed"] = "open"
    mode: str = "paper"
    leverage: int = 1

    base_price: float
    base_qty: float
    avg_price: float
    qty: float
    cost: float

    safety_filled: int = 0
    last_fill_price: float
    next_safety_price: float | None = None
    next_safety_usd: float | None = None

    take_profit_price: float
    take_profit_pct: float
    stop_loss_price: float | None = None
    trailing_active: bool = False
    trailing_stop_price: float | None = None

    entry_fees: float = 0.0
    exit_fees: float = 0.0
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0

    opened_at: str = Field(default_factory=utc_now_iso)
    closed_at: str | None = None
    close_reason: str | None = None


class TradeRecord(BaseModel):
    id: str
    deal_id: str
    symbol: str
    side: Side
    mode: str = "paper"
    kind: Literal["base", "safety", "close"]
    price: float
    qty: float
    usd: float
    fee: float
    pnl: float = 0.0
    ts: str = Field(default_factory=utc_now_iso)


class BotState(BaseModel):
    running: bool = False
    mode: Mode = "paper"
    symbols: list[str] = Field(default_factory=list)
    started_at: str | None = None
    stopped_at: str | None = None
    last_error: str | None = None


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbols: list[str] = Field(min_length=1, max_length=20)
    mode: Mode | None = None
    strategy: StrategyConfig | None = None
    risk: RiskConfig | None = None


class SymbolsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    add: list[str] = Field(default_factory=list, max_length=20)
    remove: list[str] = Field(default_factory=list, max_length=20)
    close_removed: bool = False


class LimitsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_open_deals: int = Field(ge=1, le=50)


class PortfolioBacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbols: list[str] | None = None
    interval: str = Field(default="15", pattern=r"^(1|3|5|15|30|60|120|240|360|720|D|W)$")
    candles: int = Field(default=3000, ge=200, le=10000)
    strategy: StrategyConfig | None = None
    risk: RiskConfig | None = None


class BacktestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str = "BTCUSDT"
    interval: str = "15"
    limit: int = Field(default=1000, ge=100, le=1000)
    strategy: StrategyConfig | None = None


class PortfolioSnapshot(BaseModel):
    balance: float
    equity: float
    unrealized: float
    realized_total: float
    realized_today: float
    peak_equity: float
    drawdown_pct: float
    exposure: float
    exposure_pct: float


class StatsSnapshot(BaseModel):
    total_deals: int = 0
    closed_deals: int = 0
    wins: int = 0
    losses: int = 0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    total_pnl: float = 0.0
    best_deal: float = 0.0
    worst_deal: float = 0.0
    avg_duration_sec: float = 0.0


class RiskStatus(BaseModel):
    status: Literal["ok", "warning", "halted"] = "ok"
    reason: str | None = None
    warnings: list[str] = Field(default_factory=list)
    cooldown_until: str | None = None


class Snapshot(BaseModel):
    ts: str = Field(default_factory=utc_now_iso)
    state: BotState
    portfolio: PortfolioSnapshot
    stats: StatsSnapshot
    risk: RiskStatus
    strategy: StrategyConfig
    risk_config: RiskConfig
    deals: list[Deal] = Field(default_factory=list)
    prices: dict[str, float] = Field(default_factory=dict)
    feed: str = "rest"
