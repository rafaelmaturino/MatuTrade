"""Feed de preços da Lighter via WebSocket (market_stats) com fallback REST."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

import websockets

from .public import LighterPublic

log = logging.getLogger("lighter.feed")


class LighterFeed:
    def __init__(
        self,
        public: LighterPublic,
        ws_url: str,
        stale_after: float = 12.0,
        rest_poll_sec: float = 2.0,
    ):
        self.public = public
        self.ws_url = ws_url
        self.stale_after = stale_after
        self.rest_poll_sec = rest_poll_sec

        self.prices: dict[str, float] = {}
        self.source = "starting"
        self.connected = False
        self.last_msg = 0.0

        self._symbols: set[str] = set()
        self._ids: dict[str, int] = {}
        self._ws: Any | None = None
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()

    def set_symbols(self, symbols: list[str]) -> None:
        """Síncrono (o motor chama assim); agenda a inscrição no WS."""
        new = {s for s in symbols if s}
        added = new - self._symbols
        removed = self._symbols - new
        self._symbols = new
        asyncio.create_task(self._apply_subscriptions(added, removed))

    async def _apply_subscriptions(self, added: set[str], removed: set[str]) -> None:
        await self._refresh_ids()
        if self._ws is None:
            return
        with contextlib.suppress(Exception):
            for s in added:
                if s in self._ids:
                    await self._send({"type": "subscribe", "channel": f"market_stats/{self._ids[s]}"})
            for s in removed:
                if s in self._ids:
                    await self._send({"type": "unsubscribe", "channel": f"market_stats/{self._ids[s]}"})

    async def _refresh_ids(self) -> None:
        markets = await self.public._load_markets()
        self._ids = {
            key: int(item["market_id"]) for key, item in markets.items() if item.get("market_id") is not None
        }

    async def start(self, symbols: list[str] | None = None) -> None:
        if symbols:
            self._symbols = set(symbols)
        await self._refresh_ids()
        self._stop.clear()
        self._tasks = [
            asyncio.create_task(self._ws_loop(), name="lighter-feed-ws"),
            asyncio.create_task(self._rest_loop(), name="lighter-feed-rest"),
        ]
        log.info("LighterFeed iniciado para %d símbolos", len(self._symbols))

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self.connected = False
        self.source = "stopped"

    async def _ws_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                async with websockets.connect(self.ws_url, ping_interval=None, open_timeout=15, close_timeout=5) as ws:
                    self._ws = ws
                    self.connected = True
                    self.source = "ws"
                    backoff = 1.0
                    ids = [self._ids[s] for s in sorted(self._symbols) if s in self._ids]
                    for i in ids:
                        await ws.send(json.dumps({"type": "subscribe", "channel": f"market_stats/{i}"}))
                    log.info("WS Lighter conectado (%d mercados)", len(ids))
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=30)
                        except TimeoutError:
                            await ws.send(json.dumps({"type": "ping"}))
                            continue
                        self.last_msg = time.time()
                        self._handle(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("WS Lighter desconectado: %s (retry %.0fs)", exc, backoff)
            finally:
                self._ws = None
                self.connected = False
            if self._stop.is_set():
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
            backoff = min(backoff * 2, 30.0)

    def _handle(self, msg: dict) -> None:
        if msg.get("type") == "ping":
            asyncio.create_task(self._send({"type": "pong"}))
            return
        stats = msg.get("market_stats")
        if not isinstance(stats, dict):
            return
        market_id = stats.get("market_id")
        symbol = stats.get("symbol")
        price = 0.0
        for key in ("mark_price", "mid_price", "last_trade_price"):
            try:
                price = float(stats.get(key) or 0)
            except (TypeError, ValueError):
                price = 0.0
            if price > 0:
                break
        if price <= 0:
            return
        if symbol:
            self.prices[f"{str(symbol).upper()}USDT"] = price
        elif market_id is not None:
            for key, mid in self._ids.items():
                if mid == int(market_id):
                    self.prices[key] = price
                    break
        self.source = "ws"

    async def _send(self, payload: dict) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.send(json.dumps(payload))

    async def _rest_loop(self) -> None:
        while not self._stop.is_set():
            try:
                silent = (time.time() - self.last_msg) > self.stale_after
                if ((not self.connected) or silent) and self._symbols:
                    tickers = await self.public.tickers()
                    for sym in self._symbols:
                        t = tickers.get(sym)
                        if t and t.get("last", 0) > 0:
                            self.prices[sym] = float(t["last"])
                    self.source = "rest"
                    self.last_msg = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.debug("fallback REST Lighter falhou: %s", exc)
            await asyncio.sleep(self.rest_poll_sec)

    def get(self, symbol: str) -> float | None:
        return self.prices.get(symbol)

    def snapshot(self, symbols: list[str] | None = None) -> dict[str, float]:
        if symbols is None:
            return dict(self.prices)
        return {s: self.prices[s] for s in symbols if s in self.prices}
