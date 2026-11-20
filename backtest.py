#!/usr/bin/env python3
"""Backtest de carteira (top 20 pares simultâneos) do Robô Martingale Pro.

Uso:
    python backtest.py                          # top 20, 15m, 3000 candles
    python backtest.py --interval 60 --candles 2000
    python backtest.py --symbols BTCUSDT ETHUSDT SOLUSDT
    python backtest.py --json > resultado.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime

from backend.engine.backtest import BacktestEngine
from backend.exchange.public import BybitPublic
from backend.market.coingecko import MarketService
from backend.models import RiskConfig, StrategyConfig
from backend.settings import get_settings


def _date(ts: int) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%M")


def print_report(r: dict) -> None:
    line = "─" * 66
    print()
    print("╔" + "═" * 64 + "╗")
    print("║" + "  BACKTEST DE CARTEIRA — PARES SIMULTÂNEOS".ljust(64) + "║")
    print("╚" + "═" * 64 + "╝")
    print(f"  Ativos        : {r['symbols_count']} (top market cap)")
    syms = ", ".join(r["symbols"])
    while len(syms) > 62:
        cut = syms.rfind(", ", 0, 62)
        print(f"    {syms[:cut]}")
        syms = syms[cut + 2:]
    print(f"    {syms}")
    print(f"  Período       : {_date(r['from'])} → {_date(r['to'])}  ({r['days']} dias)")
    print(f"  Timeframe     : {r['interval']}m · {r['candles']} candles")
    lado = "LONG + SHORT" if r["strategy"].get("both_sides") else r["strategy"]["side"].upper()
    print(f"  Estratégia    : {lado} · TP {r['strategy']['take_profit_pct']}% "
          f"· {r['strategy']['max_safety_orders']}x DCA (scale {r['strategy']['safety_order_scale']}) "
          f"· SL {r['strategy']['stop_loss_pct']}%")
    print(f"  Risco         : máx {r['risk']['max_open_deals']} posições · "
          f"exposição {r['risk']['max_exposure_pct']:.0f}% · DD máx {r['risk']['max_drawdown_pct']}%")
    print(line)
    sign = "+" if r["return_pct"] >= 0 else ""
    print(f"  Capital inicial : $ {r['initial_balance']:>12,.2f}")
    print(f"  Equity final    : $ {r['final_equity']:>12,.2f}")
    print(f"  Retorno         : {sign}{r['return_pct']:.2f}%")
    print(f"  PnL total       : {sign}$ {r['total_pnl']:,.2f}")
    print(f"  Drawdown máximo : {r['max_drawdown_pct']:.2f}%")
    print(line)
    print(f"  Trades          : {r['trades']}  ({r['wins']}W / {r['losses']}L)")
    print(f"  Win rate        : {r['win_rate']:.1f}%")
    print(f"  Profit factor   : {r['profit_factor']:.2f}")
    print(f"  PnL médio/trade : $ {r['avg_trade_pnl']:,.2f}")
    print(f"  Melhor / pior   : $ {r['best_trade']:,.2f} / $ {r['worst_trade']:,.2f}")
    print(f"  Taxas pagas     : $ {r['fees_paid']:,.2f}")
    print(f"  Ordens DCA      : {r['safety_fills']}")
    print(f"  Máx. simultâneo : {r['max_concurrent_deals']} posições")
    print(f"  Risco travado   : {'SIM' if r['halted'] else 'não'}")
    print(line)
    print("  RESULTADO MENSAL:")
    print(f"  {'MÊS':<9}{'INÍCIO':>12}{'FIM':>12}{'RETORNO':>10}{'PnL REAL':>12}{'TRADES':>8}{'WIN%':>7}{'DD':>7}")
    for m in r.get("monthly", []):
        sinal = "+" if m["return_pct"] >= 0 else ""
        print(
            f"  {m['month']:<9}{m['start_equity']:>12,.2f}{m['end_equity']:>12,.2f}"
            f"{sinal + format(m['return_pct'], '.2f') + '%':>10}"
            f"{m['realized_pnl']:>12,.2f}{m['trades']:>8}{m['win_rate']:>6.1f}%"
            f"{m['max_drawdown_pct']:>6.2f}%"
        )
    print(line)
    print("  POR ATIVO (PnL):")
    rows = sorted(r["per_symbol"], key=lambda x: x["pnl"], reverse=True)
    print(f"  {'ATIVO':<12}{'TRADES':>7}{'WIN%':>7}{'DCA':>5}{'PnL':>12}")
    for row in rows:
        wr = (row["wins"] / row["trades"] * 100) if row["trades"] else 0.0
        print(
            f"  {row['symbol']:<12}{row['trades']:>7}{wr:>6.1f}%{row['safety_fills']:>5}"
            f"{row['pnl']:>12,.2f}"
        )
    print(line)
    lado_stats = r.get("per_side") or {}
    if any(v.get("trades") for v in lado_stats.values()):
        print("  POR LADO:")
        for side in ("long", "short"):
            ps = lado_stats.get(side) or {}
            if not ps.get("trades"):
                continue
            wr = ps["wins"] / ps["trades"] * 100
            print(
                f"  {side.upper():<6} trades {ps['trades']:>5}  WR {wr:>5.1f}%  "
                f"PnL {ps['pnl']:>12,.2f}"
            )
        print(line)
    print()


async def main() -> None:
    ap = argparse.ArgumentParser(description="Backtest de carteira do Robô Martingale Pro")
    ap.add_argument("--symbols", nargs="*", help="símbolos (padrão: top 20 market cap)")
    ap.add_argument("--top", type=int, default=20, help="quantidade de pares do top (padrão 20)")
    ap.add_argument("--interval", default="15", help="timeframe em minutos (padrão 15)")
    ap.add_argument("--candles", type=int, default=3000, help="quantidade de candles (padrão 3000)")
    ap.add_argument("--max-deals", type=int, default=None, help="sobrescreve o máx. de posições")
    ap.add_argument("--side", choices=["long", "short"], default=None)
    ap.add_argument("--entry", choices=["immediate", "rsi", "trend"], default=None)
    ap.add_argument(
        "--trend",
        choices=["ema", "macd", "adx", "supertrend", "ichimoku", "donchian"],
        default=None,
        help="indicador do filtro de tendência",
    )
    ap.add_argument("--both-sides", action="store_true", default=None, help="opera comprado e vendido")
    ap.add_argument("--dca", type=int, default=None, help="máx. ordens de segurança")
    ap.add_argument("--tp", type=float, default=None, help="take profit fixo (%%)")
    ap.add_argument("--sl", type=float, default=None, help="stop loss (%%)")
    ap.add_argument("--trailing", action="store_true", default=None, help="ativa trailing take profit")
    ap.add_argument("--trail-activation", type=float, default=None, help="ativação do trailing (%%)")
    ap.add_argument("--trail-deviation", type=float, default=None, help="recuo do trailing (%%)")
    ap.add_argument("--json", action="store_true", help="saída JSON completa")
    args = ap.parse_args()

    settings = get_settings()
    defaults = settings.load_yaml_defaults()
    cfg = StrategyConfig(**(defaults.get("strategy") or {}))
    risk = RiskConfig(**(defaults.get("risk") or {}))
    if args.max_deals:
        risk = risk.model_copy(update={"max_open_deals": args.max_deals})
    updates: dict = {}
    if args.side:
        updates["side"] = args.side
    if args.entry:
        updates["entry_mode"] = args.entry
    if args.trend:
        updates["trend_indicator"] = args.trend
    if args.both_sides:
        updates["both_sides"] = True
    if args.dca is not None:
        updates["max_safety_orders"] = args.dca
    if args.tp is not None:
        updates["take_profit_pct"] = args.tp
    if args.sl is not None:
        updates["stop_loss_pct"] = args.sl
    if args.trailing:
        updates["trailing_enabled"] = True
    if args.trail_activation is not None:
        updates["trailing_activation_pct"] = args.trail_activation
    if args.trail_deviation is not None:
        updates["trailing_deviation_pct"] = args.trail_deviation
    cfg = cfg.model_copy(update=updates)

    public = BybitPublic(settings.base_url())
    markets = MarketService(settings, public)
    try:
        symbols = args.symbols
        if not symbols:
            rows = await markets.top_markets(force=True)
            symbols = [r["bybit_symbol"] for r in rows[: args.top]]
        print(f"\nBaixando candles de {len(symbols)} ativos ({args.interval}m, {args.candles}) …")
        bt = BacktestEngine(public, settings.paper_taker_fee_pct, settings.paper_slippage_bps)
        result = await bt.run_portfolio(
            symbols=symbols,
            interval=args.interval,
            candles=args.candles,
            cfg=cfg,
            risk_cfg=risk,
            initial_balance=settings.paper_start_balance,
        )
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print_report(result)
    finally:
        await markets.close()
        await public.close()


if __name__ == "__main__":
    asyncio.run(main())
