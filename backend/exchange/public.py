"""Dados públicos de mercado da Bybit V5 (sem autenticação)."""

from __future__ import annotations

import asyncio
import logging
import time

import httpx

from ..settings import LIVE_BASE_URL

log = logging.getLogger("robodca.bybit.public")

INTERVAL_MAP = {
    "1": "1",
    "3": "3",
    "5": "5",
    "15": "15",
    "30": "30",
    "60": "60",
    "120": "120",
    "240": "240",
    "360": "360",
    "720": "720",
    "D": "D",
    "W": "W",
}


class Instrument:
    __slots__ = ("symbol", "qty_step", "min_qty", "max_qty", "tick_size", "min_notional")

    def __init__(self, symbol: str, qty_step: float, min_qty: float, max_qty: float, tick_size: float, min_notional: float):
        self.symbol = symbol
        self.qty_step = qty_step
        self.min_qty = min_qty
        self.max_qty = max_qty
        self.tick_size = tick_size
        self.min_notional = min_notional

    def round_qty(self, qty: float) -> float:
        if self.qty_step <= 0:
            return round(qty, 8)
        steps = int(qty / self.qty_step)
        return round(steps * self.qty_step, 10)

    def round_price(self, price: float) -> float:
        if self.tick_size <= 0:
            return price
        return round(round(price / self.tick_size) * self.tick_size, 10)


class BybitPublic:
    """Cliente REST público com cache de instrumentos."""

    def __init__(self, base_url: str = LIVE_BASE_URL, timeout: float = 15.0):
        self.base_url = base_url
        self._client = httpx.AsyncClient(
            base_url=base_url,
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": "RoboMartingalePro/1.0"},
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
        self._instruments: dict[str, Instrument] = {}
        self._instruments_ts: float = 0.0
        self._lock = asyncio.Lock()

    async def close(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict | None = None, retries: int = 3) -> dict:
        last_err: Exception | None = None
        for attempt in range(retries):
            try:
                r = await self._client.get(path, params=params)
                r.raise_for_status()
                data = r.json()
                if data.get("retCode") != 0:
                    raise RuntimeError(f"Bybit retCode={data.get('retCode')} {data.get('retMsg')}")
                return data.get("result", {})
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                await asyncio.sleep(0.4 * (2**attempt))
        raise RuntimeError(f"Falha ao consultar {path}: {last_err}")

    async def server_time(self) -> int:
        result = await self._get("/v5/market/time")
        return int(result.get("timeNano", 0)) // 1_000_000

    async def tickers(self, category: str = "linear") -> dict[str, dict]:
        """Todos os tickers de uma categoria: {symbol: {...}}."""
        result = await self._get("/v5/market/tickers", {"category": category})
        out: dict[str, dict] = {}
        for item in result.get("list", []):
            try:
                out[item["symbol"]] = {
                    "last": float(item["lastPrice"]),
                    "mark": float(item.get("markPrice") or item["lastPrice"]),
                    "bid": float(item.get("bid1Price") or item["lastPrice"]),
                    "ask": float(item.get("ask1Price") or item["lastPrice"]),
                    "change_24h": float(item.get("price24hPcnt") or 0) * 100,
                    "volume_24h": float(item.get("turnover24h") or 0),
                    "high_24h": float(item.get("highPrice24h") or 0),
                    "low_24h": float(item.get("lowPrice24h") or 0),
                }
            except (KeyError, TypeError, ValueError):
                continue
        return out

    async def ticker(self, symbol: str, category: str = "linear") -> dict | None:
        result = await self._get("/v5/market/tickers", {"category": category, "symbol": symbol})
        items = result.get("list", [])
        return items[0] if items else None

    async def klines(
        self,
        symbol: str,
        interval: str = "15",
        limit: int = 500,
        category: str = "linear",
        end: int | None = None,
    ) -> list[dict]:
        interval = INTERVAL_MAP.get(interval, "15")
        params: dict[str, object] = {
            "category": category,
            "symbol": symbol,
            "interval": interval,
            "limit": min(int(limit), 1000),
        }
        if end:
            params["end"] = int(end)
        result = await self._get("/v5/market/kline", params)
        rows = []
        for item in result.get("list", []):
            try:
                ts, o, h, lo, c, v, turnover = item[:7]
                rows.append(
                    {
                        "time": int(ts) // 1000,
                        "open": float(o),
                        "high": float(h),
                        "low": float(lo),
                        "close": float(c),
                        "volume": float(v),
                        "turnover": float(turnover),
                    }
                )
            except (IndexError, TypeError, ValueError):
                continue
        rows.sort(key=lambda r: r["time"])  # mais antigo -> mais novo
        return rows

    async def instruments(self, force: bool = False, ttl: float = 3600) -> dict[str, Instrument]:
        async with self._lock:
            fresh = (time.time() - self._instruments_ts) < ttl
            if self._instruments and fresh and not force:
                return self._instruments
            result = await self._get("/v5/market/instruments-info", {"category": "linear", "limit": 1000})
            items = result.get("list", [])
            data: dict[str, Instrument] = {}
            for it in items:
                try:
                    lot = it.get("lotSizeFilter") or {}
                    price = it.get("priceFilter") or {}
                    data[it["symbol"]] = Instrument(
                        symbol=it["symbol"],
                        qty_step=float(lot.get("qtyStep") or 0),
                        min_qty=float(lot.get("minOrderQty") or 0),
                        max_qty=float(lot.get("maxOrderQty") or 0),
                        tick_size=float(price.get("tickSize") or 0),
                        min_notional=float(lot.get("minNotionalValue") or 0),
                    )
                except (KeyError, TypeError, ValueError):
                    continue
            if data:
                self._instruments = data
                self._instruments_ts = time.time()
            return self._instruments

    async def instrument(self, symbol: str) -> Instrument:
        insts = await self.instruments()
        if symbol not in insts:
            insts = await self.instruments(force=True)
        if symbol not in insts:
            raise RuntimeError(f"Instrumento desconhecido na Bybit: {symbol}")
        return insts[symbol]
