"""Testes da matemática Martingale/DCA."""

from __future__ import annotations

import pytest

from backend.engine import strategy as st
from backend.models import StrategyConfig


def make_cfg(**kw: object) -> StrategyConfig:
    base: dict[str, object] = {
        "side": "long",
        "base_order_usd": 100.0,
        "safety_order_usd": 100.0,
        "safety_order_scale": 2.0,
        "max_safety_orders": 3,
        "price_deviation_pct": 1.0,
        "deviation_scale": 2.0,
        "take_profit_pct": 2.0,
        "stop_loss_pct": 10.0,
        "use_stop_loss": True,
        "leverage": 5,
    }
    base.update(kw)
    return StrategyConfig.model_validate(base)


def test_new_deal_targets_long():
    cfg = make_cfg()
    deal = st.new_deal("BTCUSDT", "long", 100.0, 1.0, 0.055, cfg)
    assert deal.avg_price == pytest.approx(100.0)
    assert deal.take_profit_price == pytest.approx(102.0)
    assert deal.stop_loss_price == pytest.approx(90.0)
    assert deal.next_safety_price == pytest.approx(99.0)
    assert deal.next_safety_usd == pytest.approx(100.0)


def test_new_deal_targets_short():
    cfg = make_cfg(side="short")
    deal = st.new_deal("BTCUSDT", "short", 100.0, 1.0, 0.0, cfg)
    assert deal.take_profit_price == pytest.approx(98.0)
    assert deal.stop_loss_price == pytest.approx(110.0)
    assert deal.next_safety_price == pytest.approx(101.0)


def test_safety_order_scaling_and_average():
    cfg = make_cfg()
    deal = st.new_deal("BTCUSDT", "long", 100.0, 1.0, 0.0, cfg)
    # 1a SO: -1% => 99, volume 100
    assert deal.next_safety_price == pytest.approx(99.0)
    assert deal.next_safety_usd == pytest.approx(100.0)
    st.apply_fill(deal, 99.0, 100.0 / 99.0)
    st.recompute_targets(deal, cfg)
    assert deal.safety_filled == 1
    assert deal.avg_price == pytest.approx(200.0 / (1 + 100.0 / 99.0))
    # 2a SO: -2% do último fill => 97.02, volume 200
    assert deal.next_safety_price == pytest.approx(99.0 * 0.98)
    assert deal.next_safety_usd == pytest.approx(200.0)
    st.apply_fill(deal, 97.02, 200.0 / 97.02)
    st.recompute_targets(deal, cfg)
    # 3a SO: -4% => 93.1392, volume 400
    assert deal.next_safety_price == pytest.approx(97.02 * 0.96)
    assert deal.next_safety_usd == pytest.approx(400.0)
    st.apply_fill(deal, 97.02 * 0.96, 400.0 / (97.02 * 0.96))
    st.recompute_targets(deal, cfg)
    assert deal.safety_filled == 3
    assert deal.next_safety_price is None  # máximo atingido


def test_tick_triggers_safety_then_take_profit():
    cfg = make_cfg()
    deal = st.new_deal("ETHUSDT", "long", 100.0, 1.0, 0.0, cfg)
    action = st.evaluate_tick(deal, 99.5, cfg)
    assert action is None
    action = st.evaluate_tick(deal, 99.0, cfg)
    assert action is not None and action.kind == "safety"

    # após preencher a SO, o alvo é recalculado sobre o novo preço médio
    st.apply_fill(deal, 99.0, 1.0)
    st.recompute_targets(deal, cfg)
    assert deal.take_profit_price == pytest.approx(deal.avg_price * 1.02)
    action = st.evaluate_tick(deal, deal.take_profit_price + 0.01, cfg)
    assert action is not None and action.kind == "take_profit"


def test_stop_loss_has_priority_over_take_profit():
    cfg = make_cfg(take_profit_pct=1.0)
    deal = st.new_deal("BTCUSDT", "long", 100.0, 1.0, 0.0, cfg)
    action = st.evaluate_tick(deal, 89.0, cfg)
    assert action is not None and action.kind == "stop_loss"


def test_short_side_safety_and_tp():
    cfg = make_cfg(side="short")
    deal = st.new_deal("SOLUSDT", "short", 100.0, 1.0, 0.0, cfg)
    assert deal.next_safety_price == pytest.approx(101.0)
    action = st.evaluate_tick(deal, 101.2, cfg)
    assert action is not None and action.kind == "safety"
    st.apply_fill(deal, 101.2, 1.0)
    st.recompute_targets(deal, cfg)
    action = st.evaluate_tick(deal, deal.take_profit_price - 0.01, cfg)
    assert action is not None and action.kind == "take_profit"


def test_trailing_moves_take_profit():
    cfg = make_cfg(trailing_enabled=True, trailing_activation_pct=1.0, trailing_deviation_pct=0.5)
    deal = st.new_deal("BTCUSDT", "long", 100.0, 1.0, 0.0, cfg)
    price = deal.take_profit_price + 3.0  # sobe acima do alvo -> ativa trailing
    action = st.evaluate_tick(deal, price, cfg)
    assert action is None  # o alvo fixo foi superado; trailing assume o controle
    assert deal.trailing_active is True
    assert deal.trailing_stop_price is not None and deal.trailing_stop_price < price
    action = st.evaluate_tick(deal, deal.trailing_stop_price - 0.01, cfg)
    assert action is not None and action.kind == "trailing"


def test_pnl_math_both_sides():
    cfg = make_cfg()
    deal = st.new_deal("BTCUSDT", "long", 100.0, 2.0, 0.0, cfg)
    assert st.unrealized_pnl(deal, 110.0) == pytest.approx(20.0)
    deal_short = st.new_deal("BTCUSDT", "short", 100.0, 2.0, 0.0, make_cfg(side="short"))
    assert st.unrealized_pnl(deal_short, 90.0) == pytest.approx(20.0)


def test_plan_summary_notional():
    cfg = make_cfg()
    plan = st.plan_summary(cfg)
    # 100 + 100 + 200 + 400 = 800
    assert plan["max_notional_usd"] == pytest.approx(800.0)
    assert plan["safety_orders"] == 3


def test_deviation_scale_limits():
    cfg = make_cfg(price_deviation_pct=50, deviation_scale=3, max_safety_orders=5)
    deal = st.new_deal("BTCUSDT", "long", 100.0, 1.0, 0.0, cfg)
    # desvios 50%, 150% (>100%) => a 2a ordem não é gerada
    assert deal.next_safety_price == pytest.approx(50.0)
    st.apply_fill(deal, 50.0, 1.0)
    st.recompute_targets(deal, cfg)
    assert deal.next_safety_price is None
