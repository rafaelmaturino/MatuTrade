"""Matemática pura da estratégia Martingale / DCA (testável, sem I/O)."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from typing import Literal, Protocol

from ..models import Deal, SafetyOrderPlan, Side, StrategyConfig

ActionKind = Literal["safety", "take_profit", "stop_loss", "trailing"]


class DealLike(Protocol):
    """Campos mínimos para os cálculos de PnL (compatível com Deal e BtDeal)."""

    @property
    def side(self) -> str: ...

    @property
    def avg_price(self) -> float: ...

    @property
    def qty(self) -> float: ...


@dataclass
class Action:
    kind: ActionKind
    price: float
    reason: str = ""
    qty: float = 0.0
    usd: float = 0.0


def side_sign(side: Side | str) -> int:
    return 1 if side == "long" else -1


def new_deal(
    symbol: str,
    side: Side,
    price: float,
    qty: float,
    fee: float,
    cfg: StrategyConfig,
) -> Deal:
    """Cria um deal recém-aberto pela ordem base."""
    if price <= 0 or qty <= 0:
        raise ValueError("preço/quantidade inválidos para abrir deal")
    deal = Deal(
        id=uuid.uuid4().hex[:12],
        symbol=symbol,
        side=side,
        leverage=cfg.leverage,
        base_price=price,
        base_qty=qty,
        avg_price=price,
        qty=qty,
        cost=price * qty,
        last_fill_price=price,
        take_profit_price=price,
        take_profit_pct=cfg.take_profit_pct,
        entry_fees=fee,
    )
    recompute_targets(deal, cfg)
    return deal


def apply_fill(deal: Deal, price: float, qty: float, fee: float = 0.0) -> None:
    """Adiciona um preenchimento (ordem de segurança) recalculando o preço médio."""
    if qty <= 0 or price <= 0:
        return
    deal.cost += price * qty
    deal.qty += qty
    deal.entry_fees += fee
    deal.avg_price = deal.cost / deal.qty
    deal.last_fill_price = price
    deal.safety_filled += 1


def next_safety_order(deal: Deal, cfg: StrategyConfig) -> SafetyOrderPlan | None:
    """Próxima ordem de segurança (DCA) ainda não preenchida."""
    if deal.safety_filled >= cfg.max_safety_orders:
        return None
    idx = deal.safety_filled + 1  # 1-based
    dev = cfg.price_deviation_pct * (cfg.deviation_scale ** (idx - 1))
    if dev >= 100:
        return None
    sign = side_sign(deal.side)
    trigger = deal.last_fill_price * (1 - sign * dev / 100.0)
    usd = cfg.safety_order_usd * (cfg.safety_order_scale ** (idx - 1))
    if trigger <= 0 or usd <= 0:
        return None
    return SafetyOrderPlan(index=idx, trigger_price=trigger, usd=usd, deviation_pct=dev)


def effective_tp_pct(deal: Deal, cfg: StrategyConfig) -> float:
    """TP efetivo (%) — cresce conforme o multiplicador tp_scale."""
    return cfg.take_profit_pct * (cfg.tp_scale ** deal.safety_filled)


def recompute_targets(deal: Deal, cfg: StrategyConfig) -> None:
    sign = side_sign(deal.side)
    tp_pct = effective_tp_pct(deal, cfg)
    deal.take_profit_pct = tp_pct
    deal.take_profit_price = deal.avg_price * (1 + sign * tp_pct / 100.0)
    if cfg.use_stop_loss:
        deal.stop_loss_price = deal.avg_price * (1 - sign * cfg.stop_loss_pct / 100.0)
    else:
        deal.stop_loss_price = None
    deal.trailing_active = False
    deal.trailing_stop_price = None
    plan = next_safety_order(deal, cfg)
    deal.next_safety_price = plan.trigger_price if plan else None
    deal.next_safety_usd = plan.usd if plan else None


def profit_pct(deal: DealLike, price: float) -> float:
    if deal.avg_price <= 0:
        return 0.0
    return side_sign(deal.side) * (price / deal.avg_price - 1.0) * 100.0


def unrealized_pnl(deal: DealLike, price: float) -> float:
    return side_sign(deal.side) * (price - deal.avg_price) * deal.qty


def gross_pnl(deal: DealLike, price: float) -> float:
    return unrealized_pnl(deal, price)


def gross_pnl_qty(deal: DealLike, price: float, qty: float) -> float:
    """PnL bruto para uma quantidade parcial (usado em fechamentos parciais)."""
    return side_sign(deal.side) * (price - deal.avg_price) * qty


def net_pnl(deal: Deal, price: float, exit_fee: float = 0.0) -> float:
    return gross_pnl(deal, price) - deal.entry_fees - exit_fee


def close_value(deal: Deal, price: float, exit_fee: float = 0.0) -> float:
    """PnL realizado líquido do deal."""
    return net_pnl(deal, price, exit_fee)


def danger_pct(deal: Deal, price: float) -> float:
    """Distância percentual até o stop loss (0% = no SL)."""
    if not deal.stop_loss_price:
        return 100.0
    if deal.side == "long":
        if deal.stop_loss_price <= 0:
            return 100.0
        return max(0.0, (price - deal.stop_loss_price) / price * 100.0)
    denom = max(price, 1e-9)
    return max(0.0, (deal.stop_loss_price - price) / denom * 100.0)


def evaluate_tick(deal: Deal, price: float, cfg: StrategyConfig) -> Action | None:
    """Decide a ação do deal no tick atual.

    Prioridade: stop loss > take profit/trailing > ordem de segurança.
    """
    if price <= 0:
        return None
    sign = side_sign(deal.side)

    # Atualiza o stop móvel antes de checar saídas.
    if cfg.trailing_enabled and profit_pct(deal, price) >= cfg.trailing_activation_pct:
        trail = price * (1 - sign * cfg.trailing_deviation_pct / 100.0)
        if not deal.trailing_active:
            deal.trailing_active = True
            deal.trailing_stop_price = trail
        elif deal.trailing_stop_price is None or (
            (sign > 0 and trail > deal.trailing_stop_price) or (sign < 0 and trail < deal.trailing_stop_price)
        ):
            deal.trailing_stop_price = trail

    # 1) stop loss fixo (proteção máxima)
    if deal.stop_loss_price is not None:
        hit_sl = (sign > 0 and price <= deal.stop_loss_price) or (sign < 0 and price >= deal.stop_loss_price)
        if hit_sl:
            return Action(kind="stop_loss", price=price, reason=f"Stop loss @ {deal.stop_loss_price:.6g}")

    # 2) stop móvel (trailing) — quando ativo, substitui o alvo fixo
    if deal.trailing_active:
        if deal.trailing_stop_price is not None:
            hit_trail = (sign > 0 and price <= deal.trailing_stop_price) or (
                sign < 0 and price >= deal.trailing_stop_price
            )
            if hit_trail:
                return Action(
                    kind="trailing", price=price, reason=f"Trailing stop @ {deal.trailing_stop_price:.6g}"
                )
        return None

    # 3) take profit fixo
    hit_tp = (sign > 0 and price >= deal.take_profit_price) or (sign < 0 and price <= deal.take_profit_price)
    if hit_tp:
        return Action(kind="take_profit", price=price, reason=f"Alvo @ {deal.take_profit_price:.6g}")

    if deal.next_safety_price is not None and deal.safety_filled < cfg.max_safety_orders:
        hit_so = (sign > 0 and price <= deal.next_safety_price) or (sign < 0 and price >= deal.next_safety_price)
        if hit_so:
            return Action(
                kind="safety",
                price=price,
                reason=f"Ordem de segurança #{deal.safety_filled + 1}",
                usd=deal.next_safety_usd or 0.0,
            )
    return None


def plan_summary(cfg: StrategyConfig) -> dict[str, float | int | str]:
    """Resumo teórico do plano de martingale para exibir no dashboard."""
    total = cfg.base_order_usd
    rows = 0
    for i in range(1, cfg.max_safety_orders + 1):
        usd = cfg.safety_order_usd * (cfg.safety_order_scale ** (i - 1))
        total += usd
        rows += 1
    deviation_at_full = None
    if rows:
        deviation_at_full = cfg.price_deviation_pct * (cfg.deviation_scale ** (rows - 1))
    return {
        "max_notional_usd": round(total, 2),
        "safety_orders": rows,
        "last_deviation_pct": round(deviation_at_full or 0.0, 2),
        "base_order_usd": cfg.base_order_usd,
        "base_deviation_pct": cfg.price_deviation_pct,
    }


def round_to_step(value: float, step: float) -> float:
    if step <= 0:
        return float(value)
    decimals = max(0, -int(math.floor(math.log10(step))))
    return round(round(value / step) * step, decimals + 2)
