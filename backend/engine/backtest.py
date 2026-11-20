"""Backtest determinístico da estratégia Martingale/DCA sobre candles da Bybit."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from ..exchange.public import BybitPublic
from ..market import trend
from ..market.indicators import rsi
from ..models import RiskConfig, StrategyConfig
from . import strategy as st

log = logging.getLogger("robodca.backtest")


@dataclass
class BtDeal:
    side: str
    entry_index: int
    base_price: float
    avg_price: float
    qty: float
    cost: float
    safety_filled: int
    last_fill_price: float
    next_safety_price: float | None
    next_safety_usd: float | None
    tp_price: float
    sl_price: float | None
    fees: float = 0.0
    trailing_active: bool = False
    trail_stop: float | None = None


@dataclass
class BtResult:
    trades: list[dict[str, Any]] = field(default_factory=list)
    equity_curve: list[float] = field(default_factory=list)
    timestamps: list[int] = field(default_factory=list)
    max_drawdown_pct: float = 0.0
    total_pnl: float = 0.0
    fees_paid: float = 0.0
    safety_fills: int = 0
    candles: int = 0


class BacktestEngine:
    def __init__(self, public: BybitPublic, taker_fee_pct: float = 0.055, slippage_bps: float = 2.0):
        self.public = public
        self.fee_rate = taker_fee_pct / 100.0
        self.slippage = slippage_bps / 10_000.0

    def _exec_price(self, price: float, opening_side: str) -> float:
        """Slippage na direção da execução (compra paga mais, venda recebe menos)."""
        return price * (1 + self.slippage) if opening_side == "buy" else price * (1 - self.slippage)

    @staticmethod
    def _next_safety(deal: BtDeal, cfg: StrategyConfig, sign: int) -> None:
        idx = deal.safety_filled + 1
        if idx > cfg.max_safety_orders:
            deal.next_safety_price = None
            deal.next_safety_usd = None
            return
        dev = cfg.price_deviation_pct * (cfg.deviation_scale ** (idx - 1))
        deal.next_safety_price = deal.last_fill_price * (1 - sign * dev / 100.0)
        deal.next_safety_usd = cfg.safety_order_usd * (cfg.safety_order_scale ** (idx - 1))

    async def run(
        self,
        symbol: str,
        interval: str,
        limit: int,
        cfg: StrategyConfig,
        initial_balance: float = 10_000.0,
    ) -> dict[str, Any]:
        rows = await self.public.klines(symbol, interval=interval, limit=min(limit, 1000))
        if len(rows) < 30:
            raise ValueError(f"Candles insuficientes para backtest ({len(rows)})")

        res = BtResult(candles=len(rows))
        balance = initial_balance
        peak = initial_balance
        max_dd = 0.0
        deal: BtDeal | None = None
        closes = [r["close"] for r in rows]
        highs = [r["high"] for r in rows]
        lows = [r["low"] for r in rows]
        rsi_values = rsi(closes, cfg.rsi_period)
        td = trend.prepare(highs, lows, closes)

        for i, candle in enumerate(rows):
            high, low, close = candle["high"], candle["low"], candle["close"]
            ts = candle["time"]

            if deal is not None:
                sg = st.side_sign(deal.side)
                if cfg.trailing_enabled and deal.avg_price > 0:
                    extreme = high if sg > 0 else low
                    pct = sg * (extreme - deal.avg_price) / deal.avg_price * 100
                    if pct >= cfg.trailing_activation_pct:
                        trail = extreme * (1 - sg * cfg.trailing_deviation_pct / 100)
                        if not deal.trailing_active:
                            deal.trailing_active = True
                            deal.trail_stop = trail
                        elif deal.trail_stop is None or (
                            (sg > 0 and trail > deal.trail_stop) or (sg < 0 and trail < deal.trail_stop)
                        ):
                            deal.trail_stop = trail

                if deal.sl_price is not None and (
                    (sg > 0 and low <= deal.sl_price) or (sg < 0 and high >= deal.sl_price)
                ):
                    exit_price = self._exec_price(deal.sl_price, "sell" if sg > 0 else "buy")
                    balance = self._finish(deal, exit_price, i, ts, balance, res, "stop_loss")
                    deal = None
                    peak = max(peak, balance)
                    continue

                if (
                    deal.trailing_active
                    and deal.trail_stop is not None
                    and ((sg > 0 and low <= deal.trail_stop) or (sg < 0 and high >= deal.trail_stop))
                ):
                    exit_price = self._exec_price(deal.trail_stop, "sell" if sg > 0 else "buy")
                    balance = self._finish(deal, exit_price, i, ts, balance, res, "trailing")
                    deal = None
                    peak = max(peak, balance)
                    continue

                if not deal.trailing_active and (
                    (sg > 0 and high >= deal.tp_price) or (sg < 0 and low <= deal.tp_price)
                ):
                    exit_price = self._exec_price(deal.tp_price, "sell" if sg > 0 else "buy")
                    balance = self._finish(deal, exit_price, i, ts, balance, res, "take_profit")
                    deal = None
                    peak = max(peak, balance)
                    continue

                so_price = deal.next_safety_price
                so_usd = deal.next_safety_usd
                if (
                    so_price is not None
                    and so_usd
                    and deal.safety_filled < cfg.max_safety_orders
                    and ((sg > 0 and low <= so_price) or (sg < 0 and high >= so_price))
                ):
                    price = self._exec_price(so_price, "buy" if sg > 0 else "sell")
                    qty = so_usd / price
                    fee = price * qty * self.fee_rate
                    deal.cost += price * qty
                    deal.qty += qty
                    deal.fees += fee
                    deal.avg_price = deal.cost / deal.qty
                    deal.last_fill_price = price
                    deal.safety_filled += 1
                    deal.tp_price = deal.avg_price * (1 + sg * cfg.take_profit_pct / 100.0)
                    if cfg.use_stop_loss:
                        deal.sl_price = deal.avg_price * (1 - sg * cfg.stop_loss_pct / 100.0)
                    self._next_safety(deal, cfg, sg)
                    balance -= fee
                    res.safety_fills += 1
                    res.fees_paid += fee

            if deal is None and i >= 2:
                side = cfg.side
                allowed = True
                if cfg.entry_mode == "rsi":
                    value = rsi_values[i - 1]
                    if cfg.both_sides:
                        if value <= cfg.rsi_oversold:
                            side = "long"
                        elif value >= cfg.rsi_overbought:
                            side = "short"
                        else:
                            allowed = False
                    else:
                        allowed = (
                            value <= cfg.rsi_oversold
                            if cfg.side == "long"
                            else value >= cfg.rsi_overbought
                        )
                elif cfg.entry_mode == "trend" or cfg.both_sides:
                    tdir = trend.signal(td, i - 1, cfg.trend_indicator, cfg.adx_threshold)
                    if cfg.both_sides:
                        if tdir != 0:
                            side = "long" if tdir > 0 else "short"
                        else:
                            allowed = False
                    else:
                        allowed = tdir == st.side_sign(cfg.side)
                if allowed:
                    sg = st.side_sign(side)
                    price = self._exec_price(close, "buy" if sg > 0 else "sell")
                    qty = cfg.base_order_usd / price
                    fee = price * qty * self.fee_rate
                    deal = BtDeal(
                        side=side,
                        entry_index=i,
                        base_price=price,
                        avg_price=price,
                        qty=qty,
                        cost=price * qty,
                        safety_filled=0,
                        last_fill_price=price,
                        next_safety_price=None,
                        next_safety_usd=None,
                        tp_price=price * (1 + sg * cfg.take_profit_pct / 100.0),
                        sl_price=(price * (1 - sg * cfg.stop_loss_pct / 100.0) if cfg.use_stop_loss else None),
                        fees=fee,
                    )
                    balance -= fee
                    res.fees_paid += fee
                    self._next_safety(deal, cfg, sg)

            equity = balance + (st.unrealized_pnl(deal, close) if deal else 0.0)
            peak = max(peak, equity)
            if peak > 0:
                max_dd = max(max_dd, (peak - equity) / peak * 100.0)
            res.equity_curve.append(round(equity, 4))
            res.timestamps.append(ts)

        if deal is not None:
            sg = st.side_sign(deal.side)
            last_close = rows[-1]["close"]
            exit_price = self._exec_price(last_close, "sell" if sg > 0 else "buy")
            balance = self._finish(deal, exit_price, len(rows) - 1, rows[-1]["time"], balance, res, "end_of_test")
            if res.equity_curve:
                res.equity_curve[-1] = round(balance, 4)

        closed = [t for t in res.trades if t.get("pnl") is not None and not t.get("open")]
        wins = [t for t in closed if t["pnl"] > 0]
        losses = [t for t in closed if t["pnl"] <= 0]
        gross_win = sum(t["pnl"] for t in wins)
        gross_loss = abs(sum(t["pnl"] for t in losses))
        res.total_pnl = round(sum(t["pnl"] for t in closed), 4)
        res.max_drawdown_pct = round(max_dd, 3)

        return {
            "symbol": symbol,
            "interval": interval,
            "candles": res.candles,
            "initial_balance": initial_balance,
            "final_equity": round(balance, 4),
            "total_pnl": res.total_pnl,
            "return_pct": round((balance / initial_balance - 1) * 100, 3),
            "max_drawdown_pct": res.max_drawdown_pct,
            "trades": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(closed) * 100, 2) if closed else 0.0,
            "profit_factor": (
                round(gross_win / gross_loss, 3)
                if gross_loss > 0
                else (round(gross_win, 3) if gross_win else 0.0)
            ),
            "safety_fills": res.safety_fills,
            "fees_paid": round(res.fees_paid, 4),
            "avg_pnl": round(res.total_pnl / len(closed), 4) if closed else 0.0,
            "equity_curve": res.equity_curve,
            "timestamps": res.timestamps,
            "trade_list": closed[-50:],
            "strategy": cfg.model_dump(),
        }

    # ------------------------------------------------- carteira (multi-ativo)
    async def _fetch(self, symbol: str, interval: str, candles: int) -> list[dict]:
        rows: list[dict] = []
        end: int | None = None
        while len(rows) < candles:
            want = min(1000, candles - len(rows))
            batch: list[dict] = []
            for attempt in range(2):
                try:
                    batch = await self.public.klines(symbol, interval=interval, limit=want, end=end)
                    break
                except Exception as exc:  # noqa: BLE001
                    if attempt == 0:
                        await asyncio.sleep(0.6)
                        continue
                    log.warning("Falha ao baixar candles de %s: %s", symbol, exc)
            if not batch:
                break
            if not batch:
                break
            rows = batch + rows
            if len(batch) < 2:
                break
            end = batch[0]["time"] * 1000 - 1
            if len(rows) >= candles:
                break
            await asyncio.sleep(0.12)
        seen: set[int] = set()
        out: list[dict] = []
        for r in rows:
            if r["time"] in seen:
                continue
            seen.add(r["time"])
            out.append(r)
        out.sort(key=lambda r: r["time"])
        return out[-candles:]

    async def run_portfolio(
        self,
        symbols: list[str],
        interval: str,
        candles: int,
        cfg: StrategyConfig,
        risk_cfg: RiskConfig,
        initial_balance: float = 10_000.0,
        preloaded: dict[str, list[dict]] | None = None,
    ) -> dict[str, Any]:
        """Backtest simultâneo de vários ativos com capital e risco compartilhados."""
        if preloaded is not None:
            data = {s: preloaded[s] for s in symbols if s in preloaded and len(preloaded[s]) >= 30}
        else:
            # limita a concorrência: o endpoint de klines da Bybit limita requisições
            sem = asyncio.Semaphore(4)

            async def fetch_one(sym: str) -> list[dict]:
                async with sem:
                    result = await self._fetch(sym, interval, candles)
                    await asyncio.sleep(0.05)
                    return result

            fetched = await asyncio.gather(*[fetch_one(s) for s in symbols])
            data = {s: rows for s, rows in zip(symbols, fetched, strict=False) if len(rows) >= 30}
        if not data:
            raise ValueError("Sem dados suficientes para o backtest")
        symbols = list(data)
        by_time = {s: {r["time"]: i for i, r in enumerate(rows)} for s, rows in data.items()}
        ind: dict[str, dict[str, list[float]]] = {}
        trends: dict[str, trend.TrendData] = {}
        for s, rows in data.items():
            closes = [r["close"] for r in rows]
            highs = [r["high"] for r in rows]
            lows = [r["low"] for r in rows]
            ind[s] = {"rsi": rsi(closes, cfg.rsi_period)}
            trends[s] = trend.prepare(highs, lows, closes)
        times = sorted({r["time"] for rows in data.values() for r in rows})

        balance = initial_balance
        peak = initial_balance
        max_dd = 0.0
        max_concurrent = 0
        fees_total = 0.0
        safety_total = 0
        halted = False
        halt_drawdown = False
        halt_daily = False
        day_key: int | None = None
        day_start = initial_balance
        realized_today = 0.0

        deals: dict[str, BtDeal] = {}
        trades: list[dict] = []
        per_symbol = {
            s: {"symbol": s, "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0, "safety_fills": 0}
            for s in symbols
        }
        per_side = {
            "long": {"trades": 0, "wins": 0, "losses": 0, "pnl": 0.0},
            "short": {"trades": 0, "wins": 0, "losses": 0, "pnl": 0.0},
        }
        last_close = {s: rows[-1]["close"] for s, rows in data.items()}
        equity_curve: list[float] = []
        curve_ts: list[int] = []

        def current_equity() -> float:
            return balance + sum(st.unrealized_pnl(d, last_close[s]) for s, d in deals.items())

        for t in times:
            for s in symbols:
                i = by_time[s].get(t)
                if i is not None:
                    last_close[s] = data[s][i]["close"]
            if day_key != t // 86400:
                day_key = t // 86400
                day_start = max(balance, 1e-9)
                realized_today = 0.0
                halt_daily = False  # limite diário expira no novo dia

            # ---------------- gerencia deals abertos ----------------
            for s in list(deals):
                i = by_time[s].get(t)
                if i is None:
                    continue
                candle = data[s][i]
                high, low = candle["high"], candle["low"]
                deal = deals[s]
                sg = st.side_sign(deal.side)
                exit_price: float | None = None
                exit_reason: str | None = None

                # --- trailing take profit
                if cfg.trailing_enabled and deal.avg_price > 0:
                    extreme = high if sg > 0 else low
                    pct = sg * (extreme - deal.avg_price) / deal.avg_price * 100
                    if pct >= cfg.trailing_activation_pct:
                        trail = extreme * (1 - sg * cfg.trailing_deviation_pct / 100)
                        if not deal.trailing_active:
                            deal.trailing_active = True
                            deal.trail_stop = trail
                        elif deal.trail_stop is None or (
                            (sg > 0 and trail > deal.trail_stop) or (sg < 0 and trail < deal.trail_stop)
                        ):
                            deal.trail_stop = trail

                if deal.sl_price is not None and (
                    (sg > 0 and low <= deal.sl_price) or (sg < 0 and high >= deal.sl_price)
                ):
                    exit_price = self._exec_price(deal.sl_price, "sell" if sg > 0 else "buy")
                    exit_reason = "stop_loss"

                if (
                    exit_reason is None
                    and deal.trailing_active
                    and deal.trail_stop is not None
                    and ((sg > 0 and low <= deal.trail_stop) or (sg < 0 and high >= deal.trail_stop))
                ):
                    exit_price = self._exec_price(deal.trail_stop, "sell" if sg > 0 else "buy")
                    exit_reason = "trailing"

                if exit_reason is None and not deal.trailing_active and (
                    (sg > 0 and high >= deal.tp_price) or (sg < 0 and low <= deal.tp_price)
                ):
                    exit_price = self._exec_price(deal.tp_price, "sell" if sg > 0 else "buy")
                    exit_reason = "take_profit"

                so_price = deal.next_safety_price
                so_usd = deal.next_safety_usd
                if (
                    exit_reason is None
                    and so_price is not None
                    and so_usd
                    and deal.safety_filled < cfg.max_safety_orders
                    and ((sg > 0 and low <= so_price) or (sg < 0 and high >= so_price))
                ):
                    price = self._exec_price(so_price, "buy" if sg > 0 else "sell")
                    qty = so_usd / price
                    fee = price * qty * self.fee_rate
                    deal.cost += price * qty
                    deal.qty += qty
                    deal.fees += fee
                    deal.avg_price = deal.cost / deal.qty
                    deal.last_fill_price = price
                    deal.safety_filled += 1
                    deal.tp_price = deal.avg_price * (1 + sg * cfg.take_profit_pct / 100.0)
                    if cfg.use_stop_loss:
                        deal.sl_price = deal.avg_price * (1 - sg * cfg.stop_loss_pct / 100.0)
                    self._next_safety(deal, cfg, sg)
                    balance -= fee
                    fees_total += fee
                    safety_total += 1
                    per_symbol[s]["safety_fills"] += 1

                if exit_reason and exit_price is not None:
                    fee = exit_price * deal.qty * self.fee_rate
                    pnl = st.gross_pnl(deal, exit_price) - fee
                    balance += pnl
                    fees_total += fee
                    realized_today += pnl
                    ps = per_symbol[s]
                    ps["trades"] += 1
                    ps["pnl"] += pnl
                    if pnl > 0:
                        ps["wins"] += 1
                    elif pnl < 0:
                        ps["losses"] += 1
                    sd = per_side[deal.side]
                    sd["trades"] += 1
                    sd["pnl"] += pnl
                    if pnl > 0:
                        sd["wins"] += 1
                    elif pnl < 0:
                        sd["losses"] += 1
                    trades.append(
                        {
                            "symbol": s,
                            "side": deal.side,
                            "entry_index": deal.entry_index,
                            "exit_index": i,
                            "entry_price": round(deal.base_price, 8),
                            "avg_price": round(deal.avg_price, 8),
                            "exit_price": round(exit_price, 8),
                            "qty": round(deal.qty, 8),
                            "pnl": round(pnl, 6),
                            "fees": round(deal.fees + fee, 6),
                            "safety_filled": deal.safety_filled,
                            "reason": exit_reason,
                            "ts": t,
                        }
                    )
                    del deals[s]

            equity = current_equity()
            peak = max(peak, equity)
            if peak > 0:
                max_dd = max(max_dd, (peak - equity) / peak * 100.0)
            if peak > 0 and (peak - equity) / peak * 100.0 >= risk_cfg.max_drawdown_pct:
                halt_drawdown = True
            if day_start > 0 and realized_today / day_start * 100.0 <= -risk_cfg.max_daily_loss_pct:
                halt_daily = True
            halted = halt_drawdown or halt_daily

            # ---------------- novas entradas ----------------
            if not halted:
                for s in symbols:
                    if s in deals or len(deals) >= risk_cfg.max_open_deals:
                        continue
                    i = by_time[s].get(t)
                    if i is None or i < 2:
                        continue
                    side = cfg.side
                    allowed = True
                    tdir = 0
                    if cfg.entry_mode == "trend" or cfg.both_sides:
                        tdir = trend.signal(trends[s], i - 1, cfg.trend_indicator, cfg.adx_threshold)
                    if cfg.both_sides:
                        if cfg.entry_mode == "rsi":
                            value = ind[s]["rsi"][i - 1]
                            if value <= cfg.rsi_oversold:
                                side = "long"
                            elif value >= cfg.rsi_overbought:
                                side = "short"
                            else:
                                allowed = False
                        elif tdir != 0:
                            side = "long" if tdir > 0 else "short"
                        else:
                            allowed = False
                    elif cfg.entry_mode == "rsi":
                        value = ind[s]["rsi"][i - 1]
                        allowed = value <= cfg.rsi_oversold if cfg.side == "long" else value >= cfg.rsi_overbought
                    elif cfg.entry_mode == "trend":
                        allowed = tdir == st.side_sign(cfg.side)
                    if not allowed:
                        continue
                    notional = cfg.base_order_usd
                    exposure = sum(d.cost for d in deals.values()) + notional
                    if equity > 0 and exposure / equity * 100.0 > risk_cfg.max_exposure_pct:
                        continue
                    sg = st.side_sign(side)
                    price = self._exec_price(data[s][i]["close"], "buy" if sg > 0 else "sell")
                    qty = notional / price
                    fee = price * qty * self.fee_rate
                    deal = BtDeal(
                        side=side,
                        entry_index=i,
                        base_price=price,
                        avg_price=price,
                        qty=qty,
                        cost=price * qty,
                        safety_filled=0,
                        last_fill_price=price,
                        next_safety_price=None,
                        next_safety_usd=None,
                        tp_price=price * (1 + sg * cfg.take_profit_pct / 100.0),
                        sl_price=(price * (1 - sg * cfg.stop_loss_pct / 100.0) if cfg.use_stop_loss else None),
                        fees=fee,
                    )
                    self._next_safety(deal, cfg, sg)
                    balance -= fee
                    fees_total += fee
                    deals[s] = deal

            max_concurrent = max(max_concurrent, len(deals))
            equity_curve.append(round(current_equity(), 4))
            curve_ts.append(t)

        # encerra o que sobrou no último preço
        for s, deal in list(deals.items()):
            sg = st.side_sign(deal.side)
            price = self._exec_price(last_close[s], "sell" if sg > 0 else "buy")
            fee = price * deal.qty * self.fee_rate
            pnl = st.gross_pnl(deal, price) - fee
            balance += pnl
            fees_total += fee
            ps = per_symbol[s]
            ps["trades"] += 1
            ps["pnl"] += pnl
            if pnl > 0:
                ps["wins"] += 1
            elif pnl < 0:
                ps["losses"] += 1
            sd = per_side[deal.side]
            sd["trades"] += 1
            sd["pnl"] += pnl
            if pnl > 0:
                sd["wins"] += 1
            elif pnl < 0:
                sd["losses"] += 1
            trades.append(
                {
                    "symbol": s,
                    "side": deal.side,
                    "entry_index": deal.entry_index,
                    "exit_index": len(data[s]) - 1,
                    "entry_price": round(deal.base_price, 8),
                    "avg_price": round(deal.avg_price, 8),
                    "exit_price": round(price, 8),
                    "qty": round(deal.qty, 8),
                    "pnl": round(pnl, 6),
                    "fees": round(deal.fees + fee, 6),
                    "safety_filled": deal.safety_filled,
                    "reason": "end_of_test",
                    "ts": last_ts if (last_ts := times[-1]) else 0,
                }
            )
            del deals[s]
        if equity_curve:
            equity_curve[-1] = round(balance, 4)

        wins = [x for x in trades if x["pnl"] > 0]
        losses = [x for x in trades if x["pnl"] <= 0]
        gross_win = sum(x["pnl"] for x in wins)
        gross_loss = abs(sum(x["pnl"] for x in losses))
        total_pnl = round(sum(x["pnl"] for x in trades), 4)

        # ---------------- resultado mensal (mark-to-market no fechamento do mês)
        monthly: dict[str, dict] = {}
        prev_equity = initial_balance
        for ts, eq in zip(curve_ts, equity_curve, strict=False):
            key = datetime.fromtimestamp(ts, UTC).strftime("%Y-%m")
            m = monthly.get(key)
            if m is None:
                m = {
                    "month": key,
                    "start_equity": prev_equity,
                    "end_equity": eq,
                    "max_equity": eq,
                    "min_equity": eq,
                    "realized": 0.0,
                    "trades": 0,
                    "wins": 0,
                    "losses": 0,
                }
                monthly[key] = m
            m["end_equity"] = eq
            m["max_equity"] = max(m["max_equity"], eq)
            m["min_equity"] = min(m["min_equity"], eq)
            prev_equity = eq

        for tr in trades:
            key = datetime.fromtimestamp(tr["ts"], UTC).strftime("%Y-%m")
            m = monthly.get(key)
            if m is None:
                continue
            m["realized"] += tr["pnl"]
            m["trades"] += 1
            if tr["pnl"] > 0:
                m["wins"] += 1
            elif tr["pnl"] < 0:
                m["losses"] += 1

        monthly_list: list[dict] = []
        for key in sorted(monthly):
            m = monthly[key]
            start = m["start_equity"] or 1e-9
            peak = max(m["max_equity"], start)
            monthly_list.append(
                {
                    "month": key,
                    "start_equity": round(m["start_equity"], 2),
                    "end_equity": round(m["end_equity"], 2),
                    "return_pct": round((m["end_equity"] / start - 1) * 100, 2),
                    "realized_pnl": round(m["realized"], 2),
                    "trades": m["trades"],
                    "wins": m["wins"],
                    "losses": m["losses"],
                    "win_rate": round(m["wins"] / m["trades"] * 100, 1) if m["trades"] else 0.0,
                    "max_drawdown_pct": round((peak - m["min_equity"]) / peak * 100, 2) if peak > 0 else 0.0,
                }
            )

        step = max(1, len(equity_curve) // 400)
        curve = equity_curve[::step]
        stamps = curve_ts[::step]
        if equity_curve and curve[-1] != equity_curve[-1]:
            curve.append(equity_curve[-1])
            stamps.append(curve_ts[-1])

        days = (times[-1] - times[0]) / 86400 if len(times) > 1 else 0.0
        return {
            "symbols": symbols,
            "symbols_count": len(symbols),
            "interval": interval,
            "candles": len(times),
            "days": round(days, 1),
            "from": times[0] if times else 0,
            "to": times[-1] if times else 0,
            "initial_balance": initial_balance,
            "final_equity": round(balance, 4),
            "total_pnl": total_pnl,
            "return_pct": round((balance / initial_balance - 1) * 100, 3),
            "max_drawdown_pct": round(max_dd, 3),
            "trades": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
            "profit_factor": (
                round(gross_win / gross_loss, 3)
                if gross_loss > 0
                else (round(gross_win, 3) if gross_win else 0.0)
            ),
            "fees_paid": round(fees_total, 4),
            "safety_fills": safety_total,
            "max_concurrent_deals": max_concurrent,
            "avg_trade_pnl": round(total_pnl / len(trades), 4) if trades else 0.0,
            "best_trade": round(max(x["pnl"] for x in trades), 4) if trades else 0.0,
            "worst_trade": round(min(x["pnl"] for x in trades), 4) if trades else 0.0,
            "halted": halted,
            "equity_curve": curve,
            "timestamps": stamps,
            "monthly": monthly_list,
            "per_symbol": sorted(per_symbol.values(), key=lambda x: x["pnl"], reverse=True),
            "per_side": per_side,
            "trade_list": trades[-100:],
            "strategy": cfg.model_dump(),
            "risk": risk_cfg.model_dump(),
        }

    def _finish(
        self,
        deal: BtDeal,
        exit_price: float,
        index: int,
        ts: int,
        balance: float,
        res: BtResult,
        reason: str,
    ) -> float:
        fee = exit_price * deal.qty * self.fee_rate
        res.fees_paid += fee
        # as taxas de entrada/DCA já foram debitadas na abertura do deal
        pnl = st.gross_pnl(deal, exit_price) - fee
        res.trades.append(
            {
                "open": False,
                "side": deal.side,
                "entry_index": deal.entry_index,
                "exit_index": index,
                "entry_price": round(deal.base_price, 8),
                "avg_price": round(deal.avg_price, 8),
                "exit_price": round(exit_price, 8),
                "qty": round(deal.qty, 8),
                "pnl": round(pnl, 6),
                "fees": round(deal.fees + fee, 6),
                "safety_filled": deal.safety_filled,
                "reason": reason,
                "ts": ts,
            }
        )
        return balance + pnl
