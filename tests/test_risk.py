"""Testes do gerenciador de risco."""

from __future__ import annotations

from backend.engine.risk import RiskManager
from backend.models import RiskConfig


def make_rm(**kw: object) -> RiskManager:
    base: dict[str, object] = {
        "max_open_deals": 3,
        "max_exposure_pct": 200.0,
        "max_daily_loss_pct": 10.0,
        "max_drawdown_pct": 20.0,
        "max_consecutive_losses": 3,
        "cooldown_after_loss_sec": 60,
        "allow_new_deals": True,
    }
    base.update(kw)
    return RiskManager(RiskConfig.model_validate(base))


def test_exposure_limit_blocks_open():
    rm = make_rm(max_exposure_pct=100.0)
    rm.update_equity(1000, exposure=500)
    ok, reason = rm.can_open(1000, 500, 0, "BTCUSDT", 600)
    assert not ok and "Exposição" in (reason or "")
    ok, _ = rm.can_open(1000, 500, 0, "BTCUSDT", 400)
    assert ok


def test_max_open_deals():
    rm = make_rm(max_open_deals=1)
    ok, reason = rm.can_open(1000, 0, 1, "ETHUSDT", 100)
    assert not ok and "Máximo" in (reason or "")


def test_daily_loss_halts():
    rm = make_rm(max_daily_loss_pct=5.0)
    rm.update_equity(1000)
    rm.realized_today = -60
    rm.update_equity(940)
    assert rm.halted
    assert "diário" in (rm.halt_reason or "")
    ok, _ = rm.can_open(940, 0, 0, "BTCUSDT", 100)
    assert not ok


def test_drawdown_halts():
    rm = make_rm(max_drawdown_pct=10.0)
    rm.update_equity(1000)
    rm.update_equity(850)
    assert rm.halted
    assert "Drawdown" in (rm.halt_reason or "")


def test_consecutive_losses_halt():
    rm = make_rm(max_consecutive_losses=2)
    rm.update_equity(1000)
    rm.on_deal_closed(-10, "BTCUSDT", 0)
    rm.on_deal_closed(-10, "ETHUSDT", 0)
    assert rm.consecutive_losses == 2
    rm.update_equity(980)
    assert rm.halted


def test_loss_sets_cooldown_and_win_resets():
    rm = make_rm(max_consecutive_losses=10)
    rm.update_equity(1000)
    rm.on_deal_closed(-5, "BTCUSDT", 120)
    assert rm.cooldown_until > 0
    ok, reason = rm.can_open(995, 0, 0, "ETHUSDT", 100)
    assert not ok and "Cooldown" in (reason or "")
    rm.resume()
    rm.on_deal_closed(5, "BTCUSDT", 0)
    assert rm.consecutive_losses == 0


def test_resume_clears_halt():
    rm = make_rm()
    rm.update_equity(1000)
    rm.update_equity(700)
    assert rm.halted
    rm.resume()
    ok, _ = rm.can_open(700, 0, 0, "BTCUSDT", 100)
    assert ok


def test_risk_status_warnings():
    rm = make_rm(max_exposure_pct=100.0)
    rm.update_equity(1000, exposure=900, open_deals=0)
    status = rm.status()
    assert status.status == "warning"
    assert status.warnings


def test_manual_close_skips_cooldown_but_counts_loss():
    rm = make_rm(max_consecutive_losses=10)
    rm.update_equity(1000)
    rm.on_deal_closed(-5, "BTCUSDT", 120, apply_cooldown=False)
    assert rm.consecutive_losses == 1
    ok, _ = rm.can_open(995, 0, 0, "ETHUSDT", 100)
    assert ok  # fechamento manual não trava novas entradas
