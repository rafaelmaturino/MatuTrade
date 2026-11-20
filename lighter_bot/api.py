"""API/dashboard do robô Lighter (mesmos endpoints do robô Bybit, sem alterá-lo)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from typing import Any, cast

import yaml
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.engine.strategy import plan_summary
from backend.market.coingecko import MarketService
from backend.market.indicators import rsi, supertrend_line
from backend.models import (
    BacktestRequest,
    LimitsUpdateRequest,
    PortfolioBacktestRequest,
    RiskConfig,
    StartRequest,
    StrategyConfig,
    SymbolsUpdateRequest,
)
from backend.settings import APP_VERSION, ROOT
from backend.store import Store

from .engine import LighterEngine
from .feed import LighterFeed
from .public import LighterPublic
from .settings import LIGHTER_ROOT, TESTNET_URL, LighterSettings

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("lighter.api")
FRONTEND = ROOT / "frontend"


class AppState:
    def __init__(self) -> None:
        self.settings: LighterSettings
        self.store: Store
        self.public: LighterPublic
        self.markets: MarketService
        self.feed: LighterFeed
        self.engine: LighterEngine
        self.tasks: list[asyncio.Task] = []


ctx = AppState()


@asynccontextmanager
async def lifespan(app: FastAPI):
    ctx.settings = LighterSettings()
    ctx.store = Store(ctx.settings.db_path)
    ctx.public = LighterPublic(ctx.settings.base_url())
    ctx.markets = MarketService(ctx.settings, cast(Any, ctx.public))
    ws_url = (
        "wss://mainnet.zklighter.elliot.ai/stream"
        if ctx.settings.lighter_network == "mainnet"
        else TESTNET_URL.replace("https://", "wss://") + "/stream"
    )
    ctx.feed = LighterFeed(ctx.public, ws_url)
    ctx.engine = LighterEngine(
        ctx.settings, ctx.store, ctx.markets, cast(Any, ctx.public), cast(Any, ctx.feed)
    )
    await ctx.engine.init()

    with contextlib.suppress(Exception):
        await ctx.markets.top_markets()
    watch = ctx.engine._watch_symbols() or ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    await ctx.feed.start(watch)
    ctx.engine._refresh_feed_symbols()

    ctx.tasks = [
        asyncio.create_task(_snapshot_loop(), name="lighter-snapshot"),
        asyncio.create_task(_market_refresh_loop(), name="lighter-markets"),
    ]
    if ctx.settings.auto_start and ctx.settings.symbols:
        ctx.tasks.append(asyncio.create_task(_auto_start(), name="matutrade-auto-start"))
    log.info("Dashboard MatuTrade em http://%s:%d", ctx.settings.lighter_host, ctx.settings.lighter_port)
    try:
        yield
    finally:
        for t in ctx.tasks:
            t.cancel()
        await asyncio.gather(*ctx.tasks, return_exceptions=True)
        with contextlib.suppress(Exception):
            if ctx.engine.state.running:
                await ctx.engine.stop("shutdown")
        await ctx.feed.stop()
        await ctx.markets.close()
        await ctx.public.close()
        ctx.store.close()


async def _auto_start() -> None:
    """Inicia o robô automaticamente no boot (LIGHTER_AUTO_START=true)."""
    await asyncio.sleep(6)
    try:
        symbols = [s.strip().upper() for s in ctx.settings.symbols.split(",") if s.strip()]
        if not symbols:
            return
        mode = "live" if ctx.settings.has_credentials else "paper"
        await ctx.engine.start(StartRequest(symbols=symbols, mode=mode))
        ctx.engine.log("info", f"AUTO-START {mode.upper()} | {', '.join(symbols)}")
    except Exception as exc:  # noqa: BLE001
        ctx.engine.log("error", f"Auto-start falhou: {exc}")


async def _snapshot_loop() -> None:
    while True:
        try:
            snap = ctx.engine.snapshot()
            ctx.engine.bus.publish({"type": "snapshot", "data": snap.model_dump(mode="json")})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("snapshot: %s", exc)
        await asyncio.sleep(ctx.settings.snapshot_interval_sec)


async def _market_refresh_loop() -> None:
    while True:
        await asyncio.sleep(max(60, ctx.settings.market_cache_sec))
        with contextlib.suppress(Exception):
            rows = await ctx.markets.top_markets(force=True)
            ctx.engine._refresh_feed_symbols()
            ctx.engine.bus.publish({"type": "markets", "data": rows})


app = FastAPI(title="MatuTrade — Lighter", version=APP_VERSION, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:8100", "http://localhost:8100"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def no_cache_frontend(request, call_next):  # noqa: ANN001, ANN201
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/assets/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


def _engine() -> LighterEngine:
    if not hasattr(ctx, "engine"):
        raise HTTPException(503, "Motor ainda não inicializado")
    return ctx.engine


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(FRONTEND / "index.html")


@app.get("/api/health")
async def health() -> dict:
    engine = _engine()
    return {
        "ok": True,
        "version": APP_VERSION,
        "name": "MatuTrade",
        "exchange": "lighter",
        "network": ctx.settings.lighter_network,
        "running": engine.state.running,
        "mode": engine.mode,
        "feed": ctx.feed.source,
        "ws_clients": engine.bus.clients,
        "demo": ctx.settings.base_url(),
        "has_credentials": ctx.settings.has_credentials,
    }


@app.get("/api/status")
async def status() -> dict:
    data = _engine().status_dict()
    data.update({"exchange": "lighter", "network": ctx.settings.lighter_network})
    return data


@app.get("/api/markets")
async def markets(force: bool = False, limit: int = Query(default=20, ge=1, le=50)) -> dict:
    rows = await ctx.markets.top_markets(force=force)
    out = []
    for row in rows[:limit]:
        item = dict(row)
        live = ctx.feed.prices.get(item["bybit_symbol"])
        if live:
            item["live_price"] = live
        out.append(item)
    return {"markets": out, "count": len(out), "source": out[0]["source"] if out else "none"}


@app.get("/api/candles")
async def candles(
    symbol: str = "BTCUSDT",
    interval: str = Query(default="60", pattern=r"^(1|3|5|15|30|60|120|240|360|720|D|W)$"),
    limit: int = Query(default=300, ge=30, le=1000),
    indicators: bool = True,
) -> dict:
    try:
        rows = await ctx.public.klines(symbol.upper(), interval=interval, limit=limit)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"Falha ao buscar candles: {exc}") from exc
    payload: dict[str, Any] = {"symbol": symbol.upper(), "interval": interval, "candles": rows}
    if indicators and rows:
        closes = [r["close"] for r in rows]
        highs = [r["high"] for r in rows]
        lows = [r["low"] for r in rows]
        st_dir, st_line = supertrend_line(highs, lows, closes)
        payload["supertrend"] = [
            {"time": r["time"], "value": round(v, 8), "direction": d}
            for r, v, d in zip(rows, st_line, st_dir, strict=False)
        ]
        payload["rsi"] = [
            {"time": r["time"], "value": round(v, 2)} for r, v in zip(rows, rsi(closes, 14), strict=False)
        ]
    return payload


@app.get("/api/state")
async def state() -> dict:
    return _engine().snapshot().model_dump(mode="json")


@app.get("/api/deals")
async def deals(limit: int = Query(default=50, ge=1, le=500), status_filter: str | None = None) -> dict:
    engine = _engine()
    open_deals = list(engine.deals.values()) if status_filter != "closed" else []
    closed = (
        ctx.store.list_deals(limit=limit, status="closed", mode=engine.mode)
        if status_filter != "open"
        else []
    )
    return {
        "open": [d.model_dump(mode="json") for d in open_deals],
        "closed": [d.model_dump(mode="json") for d in closed],
    }


@app.get("/api/trades")
async def trades(limit: int = Query(default=100, ge=1, le=1000), symbol: str | None = None) -> dict:
    engine = _engine()
    return {
        "trades": ctx.store.list_trades(
            limit=limit, symbol=symbol.upper() if symbol else None, mode=engine.mode
        )
    }


@app.get("/api/equity")
async def equity(limit: int = Query(default=2000, ge=10, le=10000)) -> dict:
    return {"history": ctx.store.equity_history(limit=limit, mode=_engine().mode)}


@app.get("/api/logs")
async def logs(limit: int = Query(default=200, ge=1, le=800)) -> dict:
    return {"logs": list(_engine().logs)[-limit:]}


@app.get("/api/config")
async def get_config() -> dict:
    engine = _engine()
    return {
        "strategy": engine.strategy.model_dump(),
        "risk": engine.risk_cfg.model_dump(),
        "plan": plan_summary(engine.strategy),
        "mode": engine.mode,
        "has_credentials": ctx.settings.has_credentials,
        "exchange": "lighter",
    }


@app.put("/api/config")
async def put_config(payload: dict) -> dict:
    engine = _engine()
    try:
        strategy_data = engine.strategy.model_dump()
        strategy_data.update(payload.get("strategy") or {})
        risk_data = engine.risk_cfg.model_dump()
        risk_data.update(payload.get("risk") or {})
        strategy = StrategyConfig(**strategy_data)
        risk = RiskConfig(**risk_data)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(422, f"Configuração inválida: {exc}") from exc
    if engine.state.running:
        raise HTTPException(409, "Pare o robô antes de alterar a configuração")
    engine.strategy = strategy
    engine.risk_cfg = risk
    engine.risk.cfg = risk
    _persist_yaml(strategy, risk)
    engine.log("info", "Configuração atualizada pelo dashboard (Lighter)")
    return {"ok": True, "strategy": strategy.model_dump(), "risk": risk.model_dump(), "plan": plan_summary(strategy)}


def _persist_yaml(strategy: StrategyConfig, risk: RiskConfig) -> None:
    """Grava a config da Lighter em arquivo próprio (NÃO altera a config da Bybit)."""
    path = LIGHTER_ROOT / "lighter_config.yaml"
    with contextlib.suppress(Exception):
        path.write_text(
            yaml.safe_dump(
                {"strategy": strategy.model_dump(), "risk": risk.model_dump()},
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )


@app.post("/api/bot/start")
async def bot_start(req: StartRequest) -> dict:
    try:
        return await _engine().start(req)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("Falha ao iniciar (Lighter)")
        raise HTTPException(500, f"Falha ao iniciar: {exc}") from exc


@app.post("/api/bot/stop")
async def bot_stop() -> dict:
    return await _engine().stop("dashboard")


@app.post("/api/bot/panic")
async def bot_panic() -> dict:
    return await _engine().panic()


@app.post("/api/bot/limits")
async def bot_limits(req: LimitsUpdateRequest) -> dict:
    return _engine().set_max_open_deals(req.max_open_deals)


@app.post("/api/bot/symbols")
async def bot_symbols(req: SymbolsUpdateRequest) -> dict:
    try:
        return await _engine().update_symbols(req.add, req.remove, req.close_removed)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/deals/{symbol}/close")
async def close_deal(symbol: str) -> dict:
    try:
        return await _engine().close_deal(symbol)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Falha ao fechar {symbol}: {exc}") from exc


@app.get("/api/positions/external")
async def external_positions() -> dict:
    try:
        return {"positions": await _engine().external_positions()}
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/positions/{symbol}/close")
async def close_external(symbol: str) -> dict:
    try:
        return await _engine().close_external_position(symbol)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/risk/reset")
async def risk_reset() -> dict:
    return _engine().reset_risk()


@app.post("/api/backtest")
async def backtest(req: BacktestRequest) -> dict:
    try:
        return await _engine().backtest(req)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Falha no backtest: {exc}") from exc


@app.post("/api/backtest/portfolio")
async def backtest_portfolio(req: PortfolioBacktestRequest) -> dict:
    try:
        return await _engine().backtest_portfolio(req)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"Falha no backtest de carteira: {exc}") from exc


@app.websocket("/ws")
async def websocket(ws: WebSocket) -> None:
    await ws.accept()
    engine = _engine()
    queue = engine.bus.subscribe()
    try:
        await ws.send_json({"type": "snapshot", "data": engine.snapshot().model_dump(mode="json")})
        await ws.send_json({"type": "logs", "data": list(engine.logs)[-200:]})
        while True:
            event = await queue.get()
            await ws.send_json(event)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.debug("WS encerrado: %s", exc)
    finally:
        engine.bus.unsubscribe(queue)


@app.exception_handler(Exception)
async def unhandled(request, exc: Exception) -> JSONResponse:  # noqa: ANN001
    log.exception("Erro não tratado em %s", request.url.path)
    return JSONResponse({"detail": str(exc)}, status_code=500)


if FRONTEND.exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND), name="lighter-assets")
