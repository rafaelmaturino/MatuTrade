"""Motor do robô: ciclo de vida, execução, gestão de deals e snapshot."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from typing import Any

import yaml

from ..exchange.base import Broker, Fill
from ..exchange.bybit import BybitBroker, BybitError, PositionZeroError
from ..exchange.paper import PaperBroker
from ..exchange.public import BybitPublic
from ..market import trend
from ..market.coingecko import MarketService
from ..market.feed import PriceFeed
from ..market.indicators import last, rsi
from ..models import (
    BacktestRequest,
    BotState,
    Deal,
    Mode,
    PortfolioBacktestRequest,
    PortfolioSnapshot,
    RiskConfig,
    Side,
    Snapshot,
    StartRequest,
    StatsSnapshot,
    StrategyConfig,
    TradeRecord,
    utc_now_iso,
)
from ..settings import ROOT, Settings
from ..store import Store
from . import strategy as st
from .backtest import BacktestEngine
from .risk import RiskManager

log = logging.getLogger("robodca.engine")


class Broadcaster:
    """Fan-out de eventos (logs + snapshots) para clientes WebSocket."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue] = set()

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self._queues.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._queues.discard(q)

    def publish(self, event: dict[str, Any]) -> None:
        for q in list(self._queues):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(event)

    @property
    def clients(self) -> int:
        return len(self._queues)


class BotEngine:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        markets: MarketService,
        public: BybitPublic,
        feed: PriceFeed,
    ):
        self.settings = settings
        self.store = store
        self.markets = markets
        self.public = public
        self.feed = feed
        self.bus = Broadcaster()

        yaml_defaults = settings.load_yaml_defaults()
        self.strategy = StrategyConfig(**(yaml_defaults.get("strategy") or {}))
        self.risk_cfg = RiskConfig(**(yaml_defaults.get("risk") or {}))
        self.risk = RiskManager(self.risk_cfg)
        self.mode: Mode = settings.bybit_mode

        self.state = BotState(running=False, mode=self.mode)
        self.deals: dict[str, Deal] = {}
        self.broker: Broker | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

        self.logs: deque[dict] = deque(maxlen=800)
        self._candles: dict[str, dict[str, Any]] = {}
        self._entry_attempt: dict[str, float] = {}
        self._close_failures: dict[str, int] = {}
        self._close_retry_at: dict[str, float] = {}
        self._last_reconcile: float = 0.0
        self._warn_ts: dict[str, float] = {}

        # contabilidade
        self._start_balance = settings.paper_start_balance
        self._api_equity: float = 0.0
        self._api_balance: float = 0.0
        self._api_equity_ts: float = 0.0
        self._realized_total: float = 0.0
        self._realized_today: float = 0.0
        self._day_key = datetime.now(UTC).date().isoformat()
        self._stats = StatsSnapshot()
        self._stats_ts = 0.0
        self._last_equity_save = 0.0
        self._last_tick_at = 0.0
        self._ticks = 0
        self._unrealized = 0.0

        self._bt = BacktestEngine(public, taker_fee_pct=settings.paper_taker_fee_pct, slippage_bps=settings.paper_slippage_bps)

    # ------------------------------------------------------------------ setup
    async def init(self) -> None:
        self._stats = self.store.stats(mode=self.mode)
        equity = 0.0
        if self.mode == "paper":
            paper = PaperBroker(
                self.public,
                start_balance=self.settings.paper_start_balance,
                taker_fee_pct=self.settings.paper_taker_fee_pct,
                slippage_bps=self.settings.paper_slippage_bps,
            )
            # Reconcilia o saldo simulado com o histórico PAPER (ignora demo/live).
            paper.reset(self.settings.paper_start_balance + self._stats.total_pnl)
            self.broker = paper
            equity = paper.get_balance()
            self._api_balance = equity
            self._api_equity = equity
        elif self.settings.has_credentials:
            # Conecta já no boot para exibir saldo/posições reais e detectar órfãs.
            try:
                broker = await self._make_broker()
                self.broker = broker
                equity = await broker.equity()
                self._api_equity = equity
                self._api_balance = await broker.balance()
                self._api_equity_ts = time.time()
                self.log("info", f"Bybit conectada ({self.mode.upper()}) — equity {equity:.2f} USDT")
            except Exception as exc:  # noqa: BLE001
                self.broker = None
                equity = 0.0
                self.log("warning", f"Não foi possível conectar à Bybit no boot: {exc}")

        for deal in self.store.load_open_deals(mode=self.mode):
            self.deals[deal.symbol] = deal
        self._realized_total = self._stats.total_pnl
        self._load_risk_for_mode(equity)

        self.log("info", f"Robô inicializado em modo {self.mode.upper()}")
        if self.deals:
            self.log("warning", f"{len(self.deals)} deal(s) de {self.mode.upper()} restaurado(s)")

    def _load_risk_for_mode(self, equity: float) -> None:
        """Carrega o estado de risco do modo atual, descartando estados inconsistentes."""
        self.risk = RiskManager(self.risk_cfg)
        data = self.store.get_kv(f"risk:{self.mode}")
        if not data:
            # migração do formato antigo (estado único, sem separação por modo)
            legacy = self.store.get_kv("risk")
            if legacy and equity > 0:
                peak = float(legacy.get("peak_equity") or 0)
                if peak <= equity * 3:
                    data = legacy
        if data:
            try:
                self.risk.load(data)
            except Exception as exc:  # noqa: BLE001
                log.warning("Falha ao carregar risco de %s: %s", self.mode, exc)

        if equity > 0 and self.risk.peak_equity > 0 and (
            self.risk.peak_equity > equity * 3 or self.risk.peak_equity < equity * 0.5
        ):
            self.log(
                "warning",
                f"Estado de risco de {self.mode.upper()} inconsistente "
                f"(pico {self.risk.peak_equity:.2f} vs equity {equity:.2f}) — resetando",
            )
            self.risk.peak_equity = equity
            self.risk.day_start_equity = equity
            self.risk.realized_today = 0.0
            self.risk.halted = False
            self.risk.halt_reason = None
            self.risk.consecutive_losses = 0

        if self.risk.peak_equity <= 0:
            self.risk.peak_equity = equity
        if self.risk.day_start_equity <= 0:
            self.risk.day_start_equity = equity
        self.risk.cfg = self.risk_cfg
        self.risk.sync_day(equity)
        self._realized_today = self.risk.realized_today

    async def _make_broker(self) -> Broker:
        if self.broker is not None:
            with contextlib.suppress(Exception):
                await self.broker.stop()
            self.broker = None
        if self.mode == "paper":
            b = PaperBroker(
                self.public,
                start_balance=self.settings.paper_start_balance,
                taker_fee_pct=self.settings.paper_taker_fee_pct,
                slippage_bps=self.settings.paper_slippage_bps,
            )
            await b.start()
            return b
        if not self.settings.has_credentials:
            raise ValueError(
                f"Modo {self.mode} exige BYBIT_API_KEY/BYBIT_API_SECRET no .env "
                "(chaves de DEMO TRADING para o modo demo)"
            )
        b = BybitBroker(self.settings, self.public)
        await b.start()
        return b

    # ------------------------------------------------------------------ logs
    def log(self, level: str, message: str) -> None:
        entry = {"ts": utc_now_iso(), "level": level, "message": message}
        self.logs.append(entry)
        self.bus.publish({"type": "log", **entry})
        getattr(log, level if level in ("info", "warning", "error") else "info")(message)

    def _log_throttled(self, key: str, level: str, message: str, every: float = 60.0) -> None:
        now = time.time()
        if now - self._warn_ts.get(key, 0.0) >= every:
            self._warn_ts[key] = now
            self.log(level, message)

    # ----------------------------------------------------------------- start
    async def start(self, req: StartRequest) -> dict:
        async with self._lock:
            if self.state.running:
                raise ValueError("O robô já está rodando")
            mode: Mode = req.mode or self.mode
            if mode != "paper" and not self.settings.has_credentials:
                raise ValueError(
                    f"Modo {mode} requer chaves de API. Configure BYBIT_API_KEY e BYBIT_API_SECRET no .env"
                )
            if self.deals and mode != self.mode:
                raise ValueError(
                    f"Existem posições abertas em {self.mode.upper()}. Feche-as antes de trocar para "
                    f"{mode.upper()}."
                )
            if mode == "live":
                self.log("warning", "MODO LIVE: ordens reais serão enviadas à Bybit!")

            strategy = req.strategy or self.strategy
            risk_cfg = req.risk or self.risk_cfg
            symbols = self._validate_symbols(req.symbols)

            self.mode = mode
            self.strategy = strategy
            self.risk_cfg = risk_cfg

            if self.mode == "paper" and isinstance(self.broker, PaperBroker):
                broker = self.broker
            else:
                broker = await self._make_broker()
            self.broker = broker

            if isinstance(broker, PaperBroker):
                equity = broker.get_balance()
            else:
                try:
                    equity = await broker.equity()
                except Exception as exc:  # noqa: BLE001
                    self.log("warning", f"Não foi possível ler a equity: {exc}")
                    equity = 0.0
            self._stats = self.store.stats(mode=self.mode)
            self._realized_total = self._stats.total_pnl
            self._load_risk_for_mode(equity)
            for deal in self.store.load_open_deals(mode=self.mode):
                self.deals.setdefault(deal.symbol, deal)
            for sym in symbols:
                try:
                    await self.broker.set_leverage(sym, strategy.leverage)
                except Exception as exc:  # noqa: BLE001
                    self.log("warning", f"Falha ao definir alavancagem em {sym}: {exc}")

            self.state = BotState(
                running=True,
                mode=mode,
                symbols=symbols,
                started_at=utc_now_iso(),
            )
            self._refresh_feed_symbols()
            self._entry_attempt.clear()
            self._candles.clear()
            self._ticks = 0
            self._task = asyncio.create_task(self._run(), name="bot-loop")
            plan = st.plan_summary(strategy)
            self.log(
                "info",
                f"START {mode.upper()} | {len(symbols)} símbolo(s) | "
                f"BO ${strategy.base_order_usd:.0f} | SO {strategy.max_safety_orders}x "
                f"| notional máx ${plan['max_notional_usd']:.0f} | alav. {strategy.leverage}x",
            )
            self.bus.publish({"type": "state", "running": True, "mode": mode})
            if mode != "paper":
                asyncio.create_task(self._warn_orphans(), name="orphan-check")
            return {"ok": True, "mode": mode, "symbols": symbols}

    @staticmethod
    def _normalize(symbol: str) -> str:
        s = symbol.strip().upper()
        return s if s.endswith("USDT") else f"{s}USDT"

    def _validate_symbols(self, symbols: list[str]) -> list[str]:
        clean: list[str] = []
        for raw in symbols:
            s = self._normalize(raw)
            if s not in clean:
                clean.append(s)
        if not clean:
            raise ValueError("Nenhum símbolo válido informado")
        return clean

    async def stop(self, reason: str = "manual") -> dict:
        async with self._lock:
            if not self.state.running:
                return {"ok": True, "already_stopped": True}
            self.state.running = False
            self.bus.publish({"type": "state", "running": False})
            if self._task:
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._task
                self._task = None
            self.state.stopped_at = utc_now_iso()
            self.log("info", f"Robô parado ({reason})")
            if self.broker and self.mode != "paper" and not self.deals:
                await self.broker.stop()
                self.broker = None
            self._save_risk()
            return {"ok": True}

    async def panic(self) -> dict:
        """Fecha todas as posições a mercado e para o robô."""
        self.state.running = False
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        await self._ensure_broker()
        closed = 0
        for deal in list(self.deals.values()):
            try:
                price = self.feed.get(deal.symbol) or deal.avg_price
                await self._close_deal(deal, price, "panic")
                closed += 1
            except Exception as exc:  # noqa: BLE001
                self.log("error", f"Panic: falha ao fechar {deal.symbol}: {exc}")
        self.state.stopped_at = utc_now_iso()
        self.log("warning", f"PANIC acionado — {closed} posição(ões) fechada(s)")
        return {"ok": True, "closed": closed}

    def reset_risk(self) -> dict:
        self.risk.resume()
        self.risk.peak_equity = self._current_equity()
        self.risk.consecutive_losses = 0
        self.risk.cooldown_until = 0.0
        self.risk.symbol_cooldown_until.clear()
        self._save_risk()
        self.log("info", "Risk manager reiniciado manualmente")
        return {"ok": True}


    # ------------------------------------------------- posições / ativos (live)
    async def _ensure_broker(self) -> Broker:
        """Garante um broker utilizável mesmo com o robô parado (ações manuais)."""
        if self.broker is None:
            self.broker = await self._make_broker()
        return self.broker

    async def close_deal(self, symbol: str, reason: str = "manual") -> dict:
        """Fecha uma posição específica a mercado (botão Fechar/Trocar)."""
        sym = self._normalize(symbol)
        deal = self.deals.get(sym)
        if deal is None:
            raise ValueError(f"Nenhuma posição aberta em {sym}")
        await self._ensure_broker()
        price = self.feed.get(sym) or deal.avg_price
        await self._close_deal(deal, price, reason, manual=True)
        if sym in self.deals:
            raise RuntimeError(f"Falha ao fechar {sym}; verifique os logs")
        # evita reentrada imediata do robô no mesmo ativo
        wait = int(self.strategy.manual_close_cooldown_sec or 0)
        if wait > 0:
            self.risk.symbol_cooldown_until[sym] = time.time() + wait
        self.bus.publish({"type": "state", "running": self.state.running, "mode": self.mode})
        return {"ok": True, "symbol": sym, "cooldown_sec": wait}

    async def update_symbols(
        self,
        add: list[str] | None = None,
        remove: list[str] | None = None,
        close_removed: bool = False,
    ) -> dict:
        """Adiciona/remove ativos do robô em execução (permite trocar posições)."""
        if not self.state.running:
            raise ValueError("O robô precisa estar rodando para alterar ativos")
        await self._ensure_broker()

        removed: list[str] = []
        closed: list[str] = []
        skipped: list[str] = []

        for raw in remove or []:
            sym = self._normalize(raw)
            if sym not in self.state.symbols:
                skipped.append(sym)
                continue
            if sym in self.deals:
                if not close_removed:
                    raise ValueError(
                        f"{sym} possui posição aberta: feche a posição ou marque 'fechar ao remover'."
                    )
                await self.close_deal(sym, "swap")
                closed.append(sym)
            self.state.symbols.remove(sym)
            removed.append(sym)

        added: list[str] = []
        for raw in add or []:
            sym = self._normalize(raw)
            if sym in self.state.symbols:
                skipped.append(sym)
                continue
            try:
                await self.public.instrument(sym)
            except Exception as exc:  # noqa: BLE001
                self.log("warning", f"{sym}: ativo indisponível na Bybit — {exc}")
                skipped.append(sym)
                continue
            try:
                if self.broker is not None:
                    await self.broker.set_leverage(sym, self.strategy.leverage)
            except Exception as exc:  # noqa: BLE001
                self.log("warning", f"{sym}: falha ao definir alavancagem — {exc}")
            self.state.symbols.append(sym)
            added.append(sym)

        if removed or added:
            self._refresh_feed_symbols()
            self.log(
                "info",
                f"Ativos atualizados | +{', '.join(added) if added else '—'} "
                f"| -{', '.join(removed) if removed else '—'} | total {len(self.state.symbols)}",
            )
            self.bus.publish({"type": "state", "running": True, "mode": self.mode})
        return {
            "ok": True,
            "added": added,
            "removed": removed,
            "closed": closed,
            "skipped": skipped,
            "symbols": list(self.state.symbols),
        }

    def set_max_open_deals(self, value: int) -> dict:
        """Ajusta o limite de posições simultâneas com o robô em execução."""
        n = max(1, min(50, int(value)))
        self.risk_cfg.max_open_deals = n
        self.risk.cfg.max_open_deals = n
        self._persist_config()
        self.log("info", f"Limite de posições simultâneas ajustado para {n}")
        return {"ok": True, "max_open_deals": n}

    def _persist_config(self) -> None:
        path = ROOT / "config.yaml"
        try:
            payload = {
                "strategy": self.strategy.model_dump(),
                "risk": self.risk_cfg.model_dump(),
            }
            path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            log.warning("Não foi possível salvar config.yaml: %s", exc)

    # ------------------------------------------------------------- estratégia
    async def _get_candles(self, symbol: str) -> list[dict]:
        key = f"{symbol}:{self.strategy.candle_interval}"
        cached = self._candles.get(key)
        now = time.time()
        if cached and (now - cached["ts"]) < self.settings.candle_refresh_sec:
            return cached["rows"]
        try:
            rows = await self.public.klines(symbol, interval=self.strategy.candle_interval, limit=300)
            self._candles[key] = {"ts": now, "rows": rows}
            return rows
        except Exception as exc:  # noqa: BLE001
            self.log("warning", f"Falha ao obter candles de {symbol}: {exc}")
            return cached["rows"] if cached else []

    async def _entry_signal(self, symbol: str) -> tuple[bool, str, Side | None]:
        cfg = self.strategy
        mode = cfg.entry_mode
        if mode == "immediate" and not cfg.both_sides:
            return True, "entrada imediata", None

        rows = await self._get_candles(symbol)
        closes = [r["close"] for r in rows]
        if len(closes) < 60:
            return False, "sem candles suficientes", None
        closed = closes[:-1]  # ignora o candle em formação

        if mode == "rsi":
            value = last(rsi(closed, cfg.rsi_period), 50.0)
            if cfg.both_sides:
                if value <= cfg.rsi_oversold:
                    return True, f"RSI {value:.1f} (sobrevenda)", "long"
                if value >= cfg.rsi_overbought:
                    return True, f"RSI {value:.1f} (sobrecompra)", "short"
                return False, f"RSI {value:.1f}", None
            if cfg.side == "long":
                return value <= cfg.rsi_oversold, f"RSI {value:.1f}", None
            return value >= cfg.rsi_overbought, f"RSI {value:.1f}", None

        # tendência: indicador configurável
        highs = [r["high"] for r in rows][:-1]
        lows = [r["low"] for r in rows][:-1]
        td = trend.prepare(highs, lows, closed)
        tdir = trend.signal(td, len(closed) - 1, cfg.trend_indicator, cfg.adx_threshold)
        label = {
            "ema": "EMA",
            "macd": "MACD",
            "adx": "ADX",
            "supertrend": "Supertrend",
            "ichimoku": "Ichimoku",
            "donchian": "Donchian",
        }.get(cfg.trend_indicator, cfg.trend_indicator)
        if cfg.both_sides:
            if tdir > 0:
                return True, f"{label}: tendência de ALTA", "long"
            if tdir < 0:
                return True, f"{label}: tendência de BAIXA", "short"
            return False, f"{label}: sem tendência definida", None
        if cfg.side == "long":
            return tdir > 0, f"{label}: {'alta' if tdir > 0 else 'sem alta'}", None
        return tdir < 0, f"{label}: {'baixa' if tdir < 0 else 'sem baixa'}", None

    async def _maybe_open(self, symbol: str) -> None:
        if not self.state.running or symbol in self.deals:
            return
        price = self.feed.get(symbol)
        if not price:
            return
        now = time.time()
        if now - self._entry_attempt.get(symbol, 0.0) < max(2.0, self.settings.tick_interval_sec):
            return
        equity = self._current_equity()
        exposure = self._exposure()
        ok, reason = self.risk.can_open(
            equity, exposure, len(self.deals), symbol, self.strategy.base_order_usd
        )
        if not ok:
            self._log_throttled(f"open:{symbol}", "warning", f"{symbol}: entrada bloqueada — {reason}")
            return

        allowed, signal_reason, side = await self._entry_signal(symbol)
        if not allowed:
            self._log_throttled(f"signal:{symbol}", "info", f"{symbol}: aguardando sinal ({signal_reason})", 120)
            return
        self._entry_attempt[symbol] = now
        await self._open_deal(symbol, price, signal_reason, side)

    async def _open_deal(
        self, symbol: str, price: float, reason: str, side: Side | None = None
    ) -> None:
        assert self.broker is not None
        cfg = self.strategy
        direction: Side = side or cfg.side
        inst = await self.public.instrument(symbol)
        notional = max(cfg.base_order_usd, inst.min_notional)
        qty = inst.round_qty(notional / price)
        if qty <= 0 or price * qty <= 0:
            self.log("error", f"{symbol}: quantidade calculada inválida (notional=${notional:.2f})")
            return
        if inst.min_notional and price * qty < inst.min_notional:
            self.log(
                "warning",
                f"{symbol}: notional ${price * qty:.2f} abaixo do mínimo ${inst.min_notional:.2f}",
            )
        # Proteção: não somar a uma posição que já existe fora do robô.
        if isinstance(self.broker, BybitBroker):
            try:
                existing = await self.broker.position_size(symbol)
            except Exception as exc:  # noqa: BLE001
                log.debug("Checagem de posição existente em %s falhou: %s", symbol, exc)
                existing = None
            if existing is not None and existing > 0:
                self._log_throttled(
                    f"posopen:{symbol}",
                    "warning",
                    f"{symbol}: já existe posição na Bybit fora do robô ({existing:g}) — "
                    "entrada bloqueada. Feche a posição externa no painel para operar este ativo.",
                    120,
                )
                self.risk.symbol_cooldown_until[symbol] = time.time() + 120
                return

        order_side = "buy" if direction == "long" else "sell"
        try:
            fill: Fill = await self.broker.market_order(symbol, order_side, qty)
        except Exception as exc:  # noqa: BLE001
            self.log("error", f"{symbol}: falha ao abrir ordem base — {exc}")
            return

        if isinstance(self.broker, BybitBroker):
            try:
                size = await self.broker.position_size(symbol)
            except Exception as exc:  # noqa: BLE001
                self.log("warning", f"{symbol}: não foi possível confirmar a posição — {exc}")
                size = None
            if size is not None and size <= 0:
                self.log(
                    "error",
                    f"{symbol}: ordem aceita mas a posição está ZERADA na Bybit — deal NÃO registrado "
                    "(verifique modo de posição/alavancagem na conta)",
                )
                return

        if cfg.base_order_usd > 0 and fill.usd < cfg.base_order_usd * 0.75:
            self.log(
                "info",
                f"{symbol}: notional ajustado ao lote ${fill.usd:.2f} "
                f"(pedido ${cfg.base_order_usd:.2f}, step {inst.qty_step:g})",
            )
        deal = st.new_deal(symbol, direction, fill.price, fill.qty, fill.fee, cfg)
        deal.mode = self.mode
        st.recompute_targets(deal, cfg)
        self.deals[symbol] = deal
        self.store.save_deal(deal)
        self.store.add_trade(
            TradeRecord(
                id=uuid.uuid4().hex[:12],
                deal_id=deal.id,
                symbol=symbol,
                side=direction,
                mode=self.mode,
                kind="base",
                price=fill.price,
                qty=fill.qty,
                usd=fill.usd,
                fee=fill.fee,
            )
        )
        self.log(
            "info",
            f"ABRIU {deal.side.upper()} {symbol} @ {fill.price:.6g} | qty {fill.qty:.6g} "
            f"(${fill.usd:.2f}) | TP {deal.take_profit_price:.6g} | SL "
            f"{deal.stop_loss_price if deal.stop_loss_price else '-'} | {reason}",
        )

    async def _add_safety(self, deal: Deal, price: float) -> None:
        assert self.broker is not None
        cfg = self.strategy
        plan = st.next_safety_order(deal, cfg)
        if plan is None:
            return
        ok, reason = self.risk.can_add_safety(self._current_equity(), self._exposure(), plan.usd)
        if not ok:
            self._log_throttled(f"so:{deal.symbol}", "warning", f"{deal.symbol}: SO bloqueada — {reason}")
            return
        if isinstance(self.broker, BybitBroker):
            try:
                size = await self.broker.position_size(deal.symbol)
            except Exception:  # noqa: BLE001
                size = None
            if size is not None and size <= 0:
                await self._reconcile_closed(deal, reason="position_zero", verified=True)
                return
        inst = await self.public.instrument(deal.symbol)
        qty = inst.round_qty(plan.usd / price)
        if qty <= 0:
            self.log("warning", f"{deal.symbol}: SO #{plan.index} ignorada (qty=0)")
            return
        if inst.min_notional and price * qty < inst.min_notional:
            self.log(
                "warning",
                f"{deal.symbol}: SO #{plan.index} abaixo do notional mínimo "
                f"(${price * qty:.2f} < ${inst.min_notional:.2f})",
            )
            return
        side = "buy" if deal.side == "long" else "sell"
        try:
            fill = await self.broker.market_order(deal.symbol, side, qty)
        except Exception as exc:  # noqa: BLE001
            self._log_throttled(
                f"sofail:{deal.symbol}", "error", f"{deal.symbol}: falha na SO #{plan.index} — {exc}", 30
            )
            return
        st.apply_fill(deal, fill.price, fill.qty, fill.fee)
        st.recompute_targets(deal, cfg)
        self.store.save_deal(deal)
        self.store.add_trade(
            TradeRecord(
                id=uuid.uuid4().hex[:12],
                deal_id=deal.id,
                symbol=deal.symbol,
                side=deal.side,
                mode=self.mode,
                kind="safety",
                price=fill.price,
                qty=fill.qty,
                usd=fill.usd,
                fee=fill.fee,
            )
        )
        self.log(
            "info",
            f"DCA {deal.symbol} SO #{plan.index}/{cfg.max_safety_orders} @ {fill.price:.6g} "
            f"(${fill.usd:.2f}) | novo avg {deal.avg_price:.6g} | TP {deal.take_profit_price:.6g}",
        )

    async def _close_deal(self, deal: Deal, price: float, reason: str, manual: bool = False) -> None:
        assert self.broker is not None

        # backoff entre tentativas (evita rajada de erros a cada tick)
        if time.time() < self._close_retry_at.get(deal.id, 0.0):
            return

        close_side = "sell" if deal.side == "long" else "buy"
        broker = self.broker
        bybit = broker if isinstance(broker, BybitBroker) else None

        # 1) Qual o tamanho REAL da posição? (pode ser maior que o deal)
        target = deal.qty
        if bybit is not None:
            try:
                size = await bybit.position_size(deal.symbol)
            except Exception as exc:  # noqa: BLE001
                log.debug("Pré-checagem de posição %s falhou: %s", deal.symbol, exc)
                size = None
            if size is not None and size <= 0:
                await self._reconcile_closed(deal, reason="position_zero", manual=manual, verified=True)
                return
            if size is not None and size > 0:
                target = size
                if abs(size - deal.qty) > 1e-9:
                    self.log(
                        "warning",
                        f"{deal.symbol}: posição na corretora ({size:g}) difere do deal ({deal.qty:g}) "
                        "— fechando o tamanho real da posição",
                    )

        # 2) Fecha em passadas até zerar (lida com residual/parcial)
        closed_qty = 0.0
        booked_qty = 0.0
        gross = 0.0
        fees = 0.0
        last_price = price

        for attempt in range(3):
            remaining = target - closed_qty
            if remaining <= 0:
                break
            try:
                fill = await broker.market_order(deal.symbol, close_side, remaining, reduce_only=True)
            except PositionZeroError:
                if closed_qty <= 0:
                    await self._reconcile_closed(deal, reason="position_zero", manual=manual, verified=True)
                    return
                break
            except BybitError as exc:
                failures = self._close_failures.get(deal.id, 0) + 1
                self._close_failures[deal.id] = failures
                self._close_retry_at[deal.id] = time.time() + 5.0
                self.log("error", f"{deal.symbol}: falha ao fechar ({reason}) [{failures}/3] — {exc}")
                if failures >= 3 and closed_qty <= 0:
                    await self._reconcile_closed(deal, reason="close_failed", manual=manual)
                return
            except Exception as exc:  # noqa: BLE001
                self._close_failures[deal.id] = self._close_failures.get(deal.id, 0) + 1
                self._close_retry_at[deal.id] = time.time() + 5.0
                self.log("error", f"{deal.symbol}: falha ao fechar ({reason}) — {exc}")
                return

            closed_qty += fill.qty
            last_price = fill.price
            fees += fill.fee
            # contabiliza apenas a quantidade que pertence ao deal
            book = min(fill.qty, max(0.0, deal.qty - booked_qty))
            if book > 0:
                gross += st.gross_pnl_qty(deal, fill.price, book)
                booked_qty += book

            if bybit is None:
                break

            # confirma se a posição realmente zerou (demo pode ter latência)
            await asyncio.sleep(0.25)
            try:
                residual = await bybit.position_size(deal.symbol)
            except Exception:  # noqa: BLE001
                residual = None
            if residual is None or residual <= 0:
                break
            if attempt == 0 and residual >= target - 1e-12:
                self.log(
                    "error",
                    f"{deal.symbol}: a ordem de fechamento não reduziu a posição "
                    f"({residual:g} continua aberta) — nova tentativa em 5s",
                )
                self._close_retry_at[deal.id] = time.time() + 5.0
                return
            target = residual

        # 3) Confirmação final: NUNCA encerrar o deal com posição aberta
        if bybit is not None:
            try:
                residual = await bybit.position_size(deal.symbol)
            except Exception:  # noqa: BLE001
                residual = None
            if residual is not None and residual > 0:
                self.log(
                    "error",
                    f"{deal.symbol}: ainda há {residual:g} aberto na Bybit após fechar {closed_qty:g} "
                    f"— deal MANTIDO (nova tentativa em 10s)",
                )
                self._close_retry_at[deal.id] = time.time() + 10.0
                return

        if closed_qty <= 0:
            self.log("warning", f"{deal.symbol}: nenhuma quantidade fechada ({reason})")
            return

        realized = gross - deal.entry_fees - fees
        self._finalize_deal(
            deal,
            exit_price=last_price,
            realized=realized,
            reason=reason,
            fee=fees,
            credit_gross=gross,
            manual=manual,
            qty=closed_qty,
        )

    def _finalize_deal(
        self,
        deal: Deal,
        exit_price: float,
        realized: float,
        reason: str,
        fee: float = 0.0,
        credit_gross: float | None = None,
        manual: bool = False,
        qty: float | None = None,
    ) -> None:
        """Grava o encerramento do deal (usado no fechamento normal e na reconciliação)."""
        if credit_gross is not None and isinstance(self.broker, PaperBroker):
            self.broker.apply_realized(credit_gross)

        self._close_failures.pop(deal.id, None)
        self._close_retry_at.pop(deal.id, None)
        deal.status = "closed"
        deal.closed_at = utc_now_iso()
        deal.close_reason = reason
        deal.exit_fees = fee
        deal.realized_pnl = round(realized, 6)
        deal.unrealized_pnl = 0.0

        self._realized_total += realized
        self._realized_today += realized
        self.risk.realized_today = self._realized_today
        self.risk.on_deal_closed(
            realized, deal.symbol, self.strategy.cooldown_sec, apply_cooldown=not manual
        )

        self.store.save_deal(deal)
        self.store.add_trade(
            TradeRecord(
                id=uuid.uuid4().hex[:12],
                deal_id=deal.id,
                symbol=deal.symbol,
                side=deal.side,
                mode=self.mode,
                kind="close",
                price=exit_price,
                qty=qty or deal.qty,
                usd=exit_price * (qty or deal.qty),
                fee=fee,
                pnl=round(realized, 6),
            )
        )
        self.deals.pop(deal.symbol, None)
        self._unrealized = sum(d.unrealized_pnl for d in self.deals.values())
        self._stats = self.store.stats(mode=self.mode)
        self._save_risk()

        sign = "+" if realized >= 0 else ""
        level = "info" if realized >= 0 else "warning"
        if reason in ("position_zero", "close_failed"):
            level = "warning"
        self.log(
            level,
            f"FECHOU {deal.symbol} ({reason}) @ {exit_price:.6g} | "
            f"PnL {sign}{realized:.2f} USDT | SO {deal.safety_filled}/{self.strategy.max_safety_orders}",
        )
        self.bus.publish(
            {"type": "deal_closed", "symbol": deal.symbol, "pnl": round(realized, 4), "reason": reason}
        )

    async def _reconcile_closed(
        self,
        deal: Deal,
        reason: str = "position_zero",
        manual: bool = False,
        verified: bool = False,
    ) -> None:
        """Encerra o deal localmente quando a posição já não existe na corretora.

        Nunca encerra às cegas: confirma o tamanho da posição e, quando possível,
        usa o PnL realizado real da Bybit (`/v5/position/closed-pnl`).
        """
        if isinstance(self.broker, BybitBroker) and not verified:
            try:
                size = await self.broker.position_size(deal.symbol)
            except Exception as exc:  # noqa: BLE001
                self.log("warning", f"{deal.symbol}: não foi possível confirmar a posição ({exc}); deal mantido")
                return
            if size > 0:
                self.log("warning", f"{deal.symbol}: posição ainda existe ({size:g}); deal mantido")
                return

        price = self.feed.get(deal.symbol) or deal.avg_price
        realized = st.net_pnl(deal, price)
        exit_price = price
        source = "estimado"

        if isinstance(self.broker, BybitBroker):
            try:
                rec = await self.broker.last_closed_pnl(deal.symbol)
            except Exception as exc:  # noqa: BLE001
                rec = None
                log.debug("closed-pnl de %s falhou: %s", deal.symbol, exc)
            if rec:
                try:
                    realized = float(rec.get("closedPnl") or realized)
                    exit_price = float(rec.get("avgExitPrice") or price) or price
                    source = "Bybit closed-pnl"
                except (TypeError, ValueError):
                    pass

        self.log(
            "warning",
            f"{deal.symbol}: posição já estava zerada na corretora — encerrando deal localmente "
            f"({reason}, PnL {source})",
        )
        self._finalize_deal(deal, exit_price, realized, reason, fee=0.0, credit_gross=None, manual=manual)

    async def external_positions(self) -> list[dict]:
        """Posições abertas na corretora que não estão sob gestão do robô."""
        if not isinstance(self.broker, BybitBroker):
            return []
        try:
            positions = await self.broker.open_positions()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Falha ao consultar posições: {exc}") from exc
        tracked = set(self.deals.keys())
        return [p for p in positions if p.get("symbol") not in tracked]

    async def close_external_position(self, symbol: str) -> dict:
        """Fecha a mercado uma posição que existe na corretora mas fora do robô."""
        if not isinstance(self.broker, BybitBroker):
            raise ValueError("Modo paper não possui posições na corretora")
        sym = self._normalize(symbol)
        positions = await self.broker.open_positions()
        pos = next((p for p in positions if p.get("symbol") == sym), None)
        if not pos:
            raise ValueError(f"Nenhuma posição externa em {sym}")
        await self.broker.close_position(sym)
        self.log("warning", f"{sym}: posição externa fechada manualmente ({pos['size']:g} {pos['side']})")
        return {"ok": True, "symbol": sym, "size": pos["size"], "side": pos["side"]}

    async def _warn_orphans(self) -> None:
        try:
            positions = await self.external_positions()
        except Exception:  # noqa: BLE001
            return
        if positions:
            names = ", ".join(f"{p['symbol']} {p['side']} {p['size']:g}" for p in positions)
            self.log(
                "warning",
                f"{len(positions)} posição(ões) na Bybit fora do robô: {names} — "
                "feche pelo painel (Posições externas)",
            )

    async def _reconcile_positions(self) -> None:
        """Varre os deals e detecta posições fechadas fora do robô (manual/TP externo)."""
        if not isinstance(self.broker, BybitBroker):
            return
        for deal in list(self.deals.values()):
            try:
                size = await self.broker.position_size(deal.symbol)
            except Exception as exc:  # noqa: BLE001
                log.debug("Reconciliação de %s falhou: %s", deal.symbol, exc)
                continue
            if size <= 0:
                await self._reconcile_closed(deal, reason="position_zero", verified=True)

    # ------------------------------------------------------------------ loop
    async def _run(self) -> None:
        interval = max(0.2, self.settings.tick_interval_sec)
        while self.state.running:
            t0 = time.monotonic()
            try:
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.state.last_error = str(exc)
                self.log("error", f"Erro no tick: {exc}")
                log.exception("Erro no tick do robô")
            elapsed = time.monotonic() - t0
            await asyncio.sleep(max(0.05, interval - elapsed))

    async def _tick(self) -> None:
        self._last_tick_at = time.time()
        self._ticks += 1
        self._sync_day()

        if isinstance(self.broker, PaperBroker):
            for sym, price in self.feed.prices.items():
                self.broker.update_price(sym, price)
        elif self.broker is not None and time.time() - self._api_equity_ts > 5:
            try:
                self._api_equity = await self.broker.equity()
                self._api_balance = await self.broker.balance()
                self._api_equity_ts = time.time()
            except Exception as exc:  # noqa: BLE001
                self.log("warning", f"Falha ao atualizar saldo: {exc}")

        self._unrealized = 0.0
        for deal in list(self.deals.values()):
            price = self.feed.get(deal.symbol)
            if not price:
                continue
            deal.unrealized_pnl = st.unrealized_pnl(deal, price)
            self._unrealized += deal.unrealized_pnl
            action = st.evaluate_tick(deal, price, self.strategy)
            if action is None:
                continue
            if action.kind == "safety":
                await self._add_safety(deal, price)
            else:
                await self._close_deal(deal, price, action.kind)

        if isinstance(self.broker, BybitBroker) and time.time() - self._last_reconcile > 20:
            self._last_reconcile = time.time()
            await self._reconcile_positions()

        if self.state.running:
            for symbol in self.state.symbols:
                if symbol in self.deals:
                    continue
                try:
                    await self._maybe_open(symbol)
                except Exception as exc:  # noqa: BLE001
                    self.log("error", f"{symbol}: erro na abertura — {exc}")

        equity = self._current_equity()
        self.risk.update_equity(equity, self._exposure(), len(self.deals))

        now = time.time()
        if now - self._last_equity_save >= 10:
            self._last_equity_save = now
            port = self._portfolio()
            self.store.add_equity(
                port.equity,
                port.balance,
                port.unrealized,
                self._realized_total,
                port.exposure,
                mode=self.mode,
            )

    # ------------------------------------------------------------ contabilidade
    def _sync_day(self) -> None:
        today = datetime.now(UTC).date().isoformat()
        if today != self._day_key:
            self._day_key = today
            self._realized_today = 0.0
            self.risk.realized_today = 0.0

    def _exposure(self) -> float:
        return sum(d.cost for d in self.deals.values())

    def _current_equity(self) -> float:
        if isinstance(self.broker, PaperBroker):
            return self.broker.get_balance() + self._unrealized
        if self._api_equity > 0:
            return self._api_equity
        return self.settings.paper_start_balance + self._realized_total

    def _portfolio(self) -> PortfolioSnapshot:
        equity = self._current_equity()
        if isinstance(self.broker, PaperBroker):
            balance = self.broker.get_balance()
        else:
            balance = self._api_balance or equity
        peak = max(self.risk.peak_equity, equity)
        dd = ((peak - equity) / peak * 100.0) if peak > 0 else 0.0
        exposure = self._exposure()
        return PortfolioSnapshot(
            balance=round(balance, 4),
            equity=round(equity, 4),
            unrealized=round(self._unrealized, 4),
            realized_total=round(self._realized_total, 4),
            realized_today=round(self._realized_today, 4),
            peak_equity=round(peak, 4),
            drawdown_pct=round(dd, 3),
            exposure=round(exposure, 4),
            exposure_pct=round((exposure / equity * 100.0) if equity > 0 else 0.0, 2),
        )

    def _save_risk(self) -> None:
        try:
            self.store.set_kv(f"risk:{self.mode}", self.risk.to_dict())
        except Exception as exc:  # noqa: BLE001
            log.warning("Falha ao salvar estado de risco: %s", exc)

    def _watch_symbols(self) -> list[str]:
        symbols = set(self.state.symbols) | set(self.deals.keys())
        for row in self.markets._cache if self.markets else []:
            with contextlib.suppress(TypeError, KeyError):
                symbols.add(row["bybit_symbol"])
        return sorted(symbols)

    def _refresh_feed_symbols(self) -> None:
        symbols = self._watch_symbols()
        if symbols:
            self.feed.set_symbols(symbols)

    async def refresh_watchlist(self) -> None:
        self._refresh_feed_symbols()
        self.bus.publish({"type": "watchlist", "symbols": self._watch_symbols()})

    # --------------------------------------------------------------- snapshot
    def snapshot(self) -> Snapshot:
        if time.time() - self._stats_ts > 10:
            self._stats = self.store.stats(mode=self.mode)
            self._stats_ts = time.time()
        prices = self.feed.snapshot(self._watch_symbols())
        return Snapshot(
            ts=utc_now_iso(),
            state=self.state,
            portfolio=self._portfolio(),
            stats=self._stats,
            risk=self.risk.status(),
            strategy=self.strategy,
            risk_config=self.risk_cfg,
            deals=list(self.deals.values()),
            prices=prices,
            feed=self.feed.source,
        )

    def status_dict(self) -> dict:
        return {
            "running": self.state.running,
            "mode": self.mode,
            "symbols": self.state.symbols,
            "ticks": self._ticks,
            "clients": self.bus.clients,
            "feed": self.feed.source,
            "last_tick_at": self._last_tick_at,
            "has_credentials": self.settings.has_credentials,
            "demo_url": self.settings.base_url(),
        }

    # ------------------------------------------------------------- backtest
    async def backtest_portfolio(self, req: PortfolioBacktestRequest) -> dict:
        cfg = req.strategy or self.strategy
        risk_cfg = req.risk or self.risk_cfg
        symbols = req.symbols
        if not symbols:
            markets = await self.markets.top_markets()
            symbols = [m["bybit_symbol"] for m in markets[:20]]
        clean: list[str] = []
        for raw in symbols:
            sym = self._normalize(raw)
            if sym not in clean:
                clean.append(sym)
        return await self._bt.run_portfolio(
            symbols=clean,
            interval=req.interval,
            candles=req.candles,
            cfg=cfg,
            risk_cfg=risk_cfg,
            initial_balance=self.settings.paper_start_balance,
        )

    async def backtest(self, req: BacktestRequest) -> dict:
        cfg = req.strategy or self.strategy
        result = await self._bt.run(
            symbol=req.symbol.upper(),
            interval=req.interval,
            limit=req.limit,
            cfg=cfg,
            initial_balance=self.settings.paper_start_balance,
        )
        return result
