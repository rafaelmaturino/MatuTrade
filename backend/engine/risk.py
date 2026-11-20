"""Gerenciador de risco do portfólio: exposição, perdas diárias, drawdown e cooldowns."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from ..models import RiskConfig, RiskStatus, utc_now_iso


@dataclass
class RiskManager:
    cfg: RiskConfig
    peak_equity: float = 0.0
    day_key: str = field(default_factory=lambda: datetime.now(UTC).date().isoformat())
    day_start_equity: float = 0.0
    realized_today: float = 0.0
    consecutive_losses: int = 0
    halted: bool = False
    halt_reason: str | None = None
    cooldown_until: float = 0.0
    symbol_cooldown_until: dict[str, float] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    # --------------------------------------------------------------- ciclos
    def sync_day(self, equity: float) -> None:
        today = datetime.now(UTC).date().isoformat()
        if today != self.day_key:
            self.day_key = today
            self.day_start_equity = equity
            self.realized_today = 0.0
            # limites diários expiram com o novo dia; drawdown continua valendo
            if self.halted and (self.halt_reason or "").startswith("Limite diário"):
                self.halted = False
                self.halt_reason = None
            self.warnings.clear()

    def update_equity(self, equity: float, exposure: float = 0.0, open_deals: int = 0) -> None:
        self.sync_day(equity)
        if equity > self.peak_equity:
            self.peak_equity = equity
        if self.day_start_equity <= 0:
            self.day_start_equity = equity

        self.warnings.clear()
        if self.cfg.max_exposure_pct > 0 and equity > 0:
            exposure_pct = exposure / equity * 100
            if exposure_pct > self.cfg.max_exposure_pct * 0.85:
                self.warnings.append(
                    f"Exposição em {exposure_pct:.0f}% da equity (limite {self.cfg.max_exposure_pct:.0f}%)"
                )
        if self.cfg.max_open_deals and open_deals >= self.cfg.max_open_deals:
            self.warnings.append(f"Limite de deals abertos atingido ({open_deals}/{self.cfg.max_open_deals})")

        # Drawdown máximo (do topo histórico)
        if self.peak_equity > 0 and self.cfg.max_drawdown_pct > 0:
            dd = (self.peak_equity - equity) / self.peak_equity * 100
            if dd >= self.cfg.max_drawdown_pct:
                self.halt(f"Drawdown máximo atingido ({dd:.2f}% >= {self.cfg.max_drawdown_pct:.2f}%)")

        # Perda diária
        if self.day_start_equity > 0 and self.cfg.max_daily_loss_pct > 0:
            day_pnl_pct = self.realized_today / self.day_start_equity * 100
            if day_pnl_pct <= -self.cfg.max_daily_loss_pct:
                self.halt(f"Limite diário de perda atingido ({day_pnl_pct:.2f}%)")

        if self.cfg.max_consecutive_losses and self.consecutive_losses >= self.cfg.max_consecutive_losses:
            self.halt(f"{self.consecutive_losses} perdas consecutivas")

    def halt(self, reason: str) -> None:
        if not self.halted:
            self.halted = True
            self.halt_reason = reason

    def resume(self) -> None:
        self.halted = False
        self.halt_reason = None
        self.consecutive_losses = 0

    # ------------------------------------------------------------- permissões
    def can_open(
        self,
        equity: float,
        exposure: float,
        open_deals: int,
        symbol: str,
        notional_needed: float,
    ) -> tuple[bool, str | None]:
        if self.halted:
            return False, self.halt_reason or "Robô pausado pelo risco"
        if time.time() < self.cooldown_until:
            left = int(self.cooldown_until - time.time())
            return False, f"Cooldown global ({left}s)"
        sym_cd = self.symbol_cooldown_until.get(symbol, 0.0)
        if time.time() < sym_cd:
            return False, f"Cooldown de {symbol} ({int(sym_cd - time.time())}s)"
        if open_deals >= self.cfg.max_open_deals:
            return False, f"Máximo de deals abertos ({self.cfg.max_open_deals})"
        if equity > 0 and self.cfg.max_exposure_pct > 0:
            future = (exposure + notional_needed) / equity * 100
            if future > self.cfg.max_exposure_pct:
                return False, (
                    f"Exposição excederia o limite ({future:.0f}% > {self.cfg.max_exposure_pct:.0f}%)"
                )
        if not self.cfg.allow_new_deals:
            return False, "Novas entradas desabilitadas"
        return True, None

    def can_add_safety(self, equity: float, exposure: float, notional_needed: float) -> tuple[bool, str | None]:
        if self.halted:
            return False, self.halt_reason or "Robô pausado pelo risco"
        if equity > 0 and self.cfg.max_exposure_pct > 0:
            future = (exposure + notional_needed) / equity * 100
            if future > self.cfg.max_exposure_pct:
                return False, f"Exposição excederia o limite ({future:.0f}%)"
        return True, None

    # ---------------------------------------------------------------- eventos
    def on_deal_closed(
        self,
        pnl: float,
        symbol: str,
        cfg_strategy_cooldown: int,
        apply_cooldown: bool = True,
    ) -> None:
        self.realized_today += pnl
        if pnl < 0:
            self.consecutive_losses += 1
            if apply_cooldown:
                wait = max(self.cfg.cooldown_after_loss_sec, cfg_strategy_cooldown)
                if wait > 0:
                    self.cooldown_until = time.time() + wait
                    self.symbol_cooldown_until[symbol] = self.cooldown_until
        else:
            self.consecutive_losses = 0

    def status(self) -> RiskStatus:
        state: Literal["ok", "warning", "halted"] = "ok"
        if self.halted:
            state = "halted"
        elif self.warnings:
            state = "warning"
        cooldown = None
        if time.time() < self.cooldown_until:
            cooldown = datetime.fromtimestamp(self.cooldown_until, UTC).isoformat(timespec="seconds")
        return RiskStatus(
            status=state,
            reason=self.halt_reason,
            warnings=list(self.warnings),
            cooldown_until=cooldown,
        )

    def to_dict(self) -> dict:
        return {
            "peak_equity": self.peak_equity,
            "day_start_equity": self.day_start_equity,
            "realized_today": self.realized_today,
            "consecutive_losses": self.consecutive_losses,
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "ts": utc_now_iso(),
        }

    def load(self, data: dict) -> None:
        self.peak_equity = float(data.get("peak_equity") or 0)
        self.day_start_equity = float(data.get("day_start_equity") or 0)
        self.realized_today = float(data.get("realized_today") or 0)
        self.consecutive_losses = int(data.get("consecutive_losses") or 0)
        self.halted = bool(data.get("halted"))
        self.halt_reason = data.get("halt_reason")
        if data.get("day_key"):
            self.day_key = str(data["day_key"])
