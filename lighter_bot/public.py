"""Dados públicos da Lighter (REST) no formato esperado pelo motor do robô."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from backend.exchange.public import Instrument

from .settings import MAINNET_URL

log = logging.getLogger("lighter.public")

# O motor usa os mesmos códigos de intervalo da Bybit.
RESOLUTION = {
    "1": "1m", "3": "1m", "5": "5m", "15": "15m", "30": "30m",
    "60": "1h", "120": "4h", "240": "4h", "360": "12h", "720": "12h", "D": "1d", "W": "1d",
}
STEP_MS = {
    "1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "4h": 14_400_000, "12h": 43_200_000, "1d": 86_400_000,
}


def base_symbol(symbol: str) -> str:
    """'BTCUSDT' -> 'BTC' (a Lighter usa o símbolo base)."""
    s = symbol.upper().strip()
    for suffix in ("USDT", "USDC", "USD"):
        if s.endswith(suffix) and len(s) > len(suffix):
            return s[: -len(suffix)]
    return s


class LighterPublic:
    def __init__(self, base_url: str = MAINNET_URL, timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": "RoboMartingaleLighter/1.0"},
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        self._markets: dict[str, dict[str, Any]] = {}
        self._markets_ts = 0.0
        self._klines_cache: dict[str, tuple[float, list[dict]]] = {}
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None, retries: int = 4) -> dict:
        last: Exception | None = None
        for attempt in range(retries):
            try:
                r = await self._client.get(path, params=params)
                r.raise_for_status()
                data = r.json()
                code = int(data.get("code", 0))
                if code not in (0, 200):
                    raise RuntimeError(f"Lighter code={code} {data.get('message')}")
                return data
            except Exception as exc:  # noqa: BLE001
                last = exc
                await asyncio.sleep(0.5 * (2**attempt))
        raise RuntimeError(f"Lighter {path}: {last}")

    # ------------------------------------------------------------ mercados
    async def _load_markets(self, force: bool = False) -> dict[str, dict[str, Any]]:
        async with self._lock:
            if self._markets and not force and (time.time() - self._markets_ts) < 300:
                return self._markets
            data = await self._get("/api/v1/orderBookDetails")
            markets: dict[str, dict[str, Any]] = {}
            for item in data.get("order_book_details") or []:
                if item.get("market_type") != "perp":
                    continue
                sym = str(item.get("symbol") or "").upper()
                if not sym:
                    continue
                markets[f"{sym}USDT"] = item
            if markets:
                self._markets = markets
                self._markets_ts = time.time()
            return self._markets

    def _instrument(self, item: dict[str, Any], key: str) -> Instrument:
        size_dec = int(item.get("size_decimals") or 0)
        price_dec = int(item.get("price_decimals") or 0)
        return Instrument(
            symbol=key,
            qty_step=10.0 ** (-size_dec),
            min_qty=float(item.get("min_base_amount") or 0),
            max_qty=1e12,
            tick_size=10.0 ** (-price_dec),
            min_notional=float(item.get("min_quote_amount") or 10.0),
        )

    async def instruments(self, force: bool = False, ttl: float = 300) -> dict[str, Instrument]:
        markets = await self._load_markets(force=force)
        return {key: self._instrument(item, key) for key, item in markets.items()}

    async def instrument(self, symbol: str) -> Instrument:
        key = f"{base_symbol(symbol)}USDT"
        markets = await self._load_markets()
        if key not in markets:
            markets = await self._load_markets(force=True)
        if key not in markets:
            raise RuntimeError(f"Mercado não encontrado na Lighter: {symbol}")
        return self._instrument(markets[key], key)

    def _price(self, item: dict[str, Any], raw: Any) -> float:
        """A Lighter já devolve preços em unidades humanas (ex.: 63814.6)."""
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0

    # ------------------------------------------------------------- candles
    async def klines(
        self,
        symbol: str,
        interval: str = "60",
        limit: int = 300,
        category: str = "linear",
        end: int | None = None,
    ) -> list[dict]:
        key = f"{base_symbol(symbol)}USDT"
        markets = await self._load_markets()
        item = markets.get(key)
        if not item:
            return []
        market_id = int(item["market_id"])
        resolution = RESOLUTION.get(str(interval), "1h")
        step = STEP_MS[resolution]
        cache_key = f"{market_id}:{resolution}:{limit}:{end}"
        cached = self._klines_cache.get(cache_key)
        if cached and (time.time() - cached[0]) < 60:
            return cached[1]

        end_ms = int(end * 1000) if end else int(time.time() * 1000)
        span = limit * step
        rows: list[dict] = []
        for attempt in range(4):
            start_ms = end_ms - span * (1 + attempt)
            try:
                data = await self._get(
                    "/api/v1/candles",
                    {
                        "market_id": market_id,
                        "resolution": resolution,
                        "start_timestamp": start_ms,
                        "end_timestamp": end_ms,
                        "count_back": min(limit, 500),
                    },
                    retries=2,
                )
            except Exception as exc:  # noqa: BLE001
                log.debug("candles %s tentativa %d: %s", symbol, attempt + 1, exc)
                data = {}
            raw_candles = data.get("candles") or data.get("c") or []
            rows = [
                {
                    "time": int(c["t"]) // 1000,
                    "open": float(c["o"]),
                    "high": float(c["h"]),
                    "low": float(c["l"]),
                    "close": float(c["c"]),
                    "volume": float(c.get("v") or 0),
                }
                for c in raw_candles
                if c.get("t")
            ]
            if rows:
                break
            await asyncio.sleep(1.0 + attempt)
        rows.sort(key=lambda r: r["time"])
        rows = rows[-limit:]
        if rows:
            self._klines_cache[cache_key] = (time.time(), rows)
        return rows

    # ------------------------------------------------------------- tickers
    async def tickers(self, category: str = "linear") -> dict[str, dict]:
        markets = await self._load_markets()
        out: dict[str, dict] = {}
        for key, item in markets.items():
            last = self._price(item, item.get("last_trade_price"))
            if last <= 0:
                continue
            change = item.get("daily_price_change")
            try:
                change_pct = float(change) * 100.0 if change is not None else 0.0
            except (TypeError, ValueError):
                change_pct = 0.0
            out[key] = {
                "last": last,
                "mark": last,
                "bid": last,
                "ask": last,
                "change_24h": change_pct,
                "volume_24h": float(item.get("daily_quote_token_volume") or 0),
                "high_24h": self._price(item, item.get("daily_price_high")),
                "low_24h": self._price(item, item.get("daily_price_low")),
            }
        return out

    async def ticker(self, symbol: str, category: str = "linear") -> dict | None:
        key = f"{base_symbol(symbol)}USDT"
        return (await self.tickers()).get(key)

    async def server_time(self) -> int:
        return int(time.time() * 1000)
