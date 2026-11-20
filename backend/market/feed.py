"""Feed de preços em tempo real: WebSocket público da Bybit + fallback REST."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

import websockets

from ..exchange.public import BybitPublic
from ..settings import WS_PUBLIC_URL

log = logging.getLogger("robodca.feed")


class PriceFeed:
    """Mantém um dicionário {symbol: last_price} sempre atualizado.

    Estratégia de robustez:
      1. WebSocket público (tickers) com reconexão exponencial.
      2. Se o WS ficar silencioso por mais de `stale_after` segundos,
         um poller REST assume e mantém os preços (source="rest").
    """

    def __init__(
        self,
        public: BybitPublic,
        stale_after: float = 12.0,
        rest_poll_sec: float = 2.0,
        ws_url: str = WS_PUBLIC_URL,
    ):
        self.public = public
        self.ws_url = ws_url
        self.stale_after = stale_after
        self.rest_poll_sec = rest_poll_sec

        self.prices: dict[str, float] = {}
        self.source: str = "starting"
        self.last_msg: float = 0.0
        self.connected: bool = False

        self._symbols: set[str] = set()
        self._ws: Any | None = None
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()

    # ---------------------------------------------------------------- gestão
    def set_symbols(self, symbols: list[str]) -> None:
        new = {s for s in symbols if s}
        added = new - self._symbols
        removed = self._symbols - new
        self._symbols = new
        if not self._ws:
            return
        try:
            if added:
                asyncio.create_task(self._send({"op": "subscribe", "args": [f"tickers.{s}" for s in sorted(added)]}))
            if removed:
                asyncio.create_task(self._send({"op": "unsubscribe", "args": [f"tickers.{s}" for s in sorted(removed)]}))
        except Exception as exc:  # noqa: BLE001
            log.debug("Falha ao ajustar inscrições: %s", exc)

    async def start(self, symbols: list[str] | None = None) -> None:
        if symbols:
            self._symbols = set(symbols)
        self._stop.clear()
        self._tasks = [
            asyncio.create_task(self._ws_loop(), name="feed-ws"),
            asyncio.create_task(self._rest_loop(), name="feed-rest"),
        ]
        log.info("PriceFeed iniciado para %d símbolos", len(self._symbols))

    async def stop(self) -> None:
        self._stop.set()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self.connected = False
        self.source = "stopped"

    async def _send(self, payload: dict) -> None:
        if self._ws is not None:
            await self._ws.send(json.dumps(payload))

    # ------------------------------------------------------------- websocket
    async def _ws_loop(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                async with websockets.connect(
                    self.ws_url,
                    ping_interval=None,
                    open_timeout=15,
                    close_timeout=5,
                    max_queue=512,
                ) as ws:
                    self._ws = ws
                    self.connected = True
                    self.source = "ws"
                    backoff = 1.0
                    if self._symbols:
                        await ws.send(
                            json.dumps(
                                {
                                    "op": "subscribe",
                                    "args": [f"tickers.{s}" for s in sorted(self._symbols)],
                                }
                            )
                        )
                    log.info("WebSocket de preços conectado")
                    while not self._stop.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=25)
                        except TimeoutError:
                            await ws.send(json.dumps({"op": "ping"}))
                            continue
                        self.last_msg = time.time()
                        self._handle(json.loads(raw))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("WebSocket desconectado: %s (reconectando em %.0fs)", exc, backoff)
            finally:
                self._ws = None
                self.connected = False
            if self._stop.is_set():
                break
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=backoff)
            backoff = min(backoff * 2, 30.0)

    def _handle(self, msg: dict) -> None:
        if msg.get("op") == "ping":
            asyncio.create_task(self._send({"op": "pong"}))
            return
        if msg.get("op") == "subscribe" or msg.get("success") is False:
            log.debug("Resposta WS: %s", msg)
            return
        data = msg.get("data")
        if not isinstance(data, dict):
            return
        symbol = data.get("symbol") or msg.get("topic", "").split(".")[-1]
        if not symbol:
            return
        raw = data.get("lastPrice") or data.get("markPrice") or 0
        try:
            price = float(raw)
        except (TypeError, ValueError):
            price = 0.0
        if price > 0:
            self.prices[symbol] = price
            self.source = "ws"
            self.connected = True

    # ------------------------------------------------------------------ REST
    async def _rest_loop(self) -> None:
        while not self._stop.is_set():
            try:
                silent = (time.time() - self.last_msg) > self.stale_after
                if ((not self.connected) or silent) and self._symbols:
                    tickers = await self.public.tickers()
                    for sym in self._symbols:
                        t = tickers.get(sym)
                        if t and t.get("last", 0) > 0:
                            self.prices[sym] = t["last"]
                    self.source = "rest"
                    self.last_msg = time.time()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.debug("Fallback REST falhou: %s", exc)
            await asyncio.sleep(self.rest_poll_sec)

    # ------------------------------------------------------------------ util
    def get(self, symbol: str) -> float | None:
        return self.prices.get(symbol)

    def snapshot(self, symbols: list[str] | None = None) -> dict[str, float]:
        if symbols is None:
            return dict(self.prices)
        return {s: self.prices[s] for s in symbols if s in self.prices}
