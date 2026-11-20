"""Cliente autenticado Bybit V5 (demo trading / testnet / live)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from typing import Any
from urllib.parse import urlencode

import httpx

from ..settings import Settings
from .base import Broker, Fill, OrderSide
from .public import BybitPublic

log = logging.getLogger("robodca.bybit.trade")

RETRY_CODES = {10002, 10006, 10016, 13001}


class BybitError(RuntimeError):
    def __init__(self, code: int, message: str, path: str = ""):
        self.code = code
        self.message = message
        self.path = path
        super().__init__(f"Bybit[{code}] {message} ({path})")


class PositionZeroError(BybitError):
    """Posição já zerada na corretora (retCode 110017) — nada a fechar."""


class BybitBroker(Broker):
    """Implementação real de ordens a mercado na Bybit (USDT Perpetual)."""

    name = "bybit"

    def __init__(self, settings: Settings, public: BybitPublic):
        self.settings = settings
        self.public = public
        self.base_url = settings.base_url()
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(20.0),
            headers={"User-Agent": "RoboMartingalePro/1.0", "Content-Type": "application/json"},
            limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
        )
        self._time_offset_ms: int = 0
        self._synced = False
        self._hedge_mode: bool | None = None

    async def start(self) -> None:
        await self._sync_time()
        await self._detect_hedge_mode()
        bal = await self.balance()
        log.info("Bybit conectado (%s) saldo=%.2f USDT", self.base_url, bal)

    async def stop(self) -> None:
        await self._client.aclose()

    def _sign(self, payload: str) -> str:
        return hmac.new(
            self.settings.bybit_api_secret.encode(), payload.encode(), hashlib.sha256
        ).hexdigest()

    async def _sync_time(self) -> None:
        try:
            server = await self.public.server_time()
            self._time_offset_ms = server - int(time.time() * 1000)
            self._synced = True
            log.info("Offset de tempo Bybit: %d ms", self._time_offset_ms)
        except Exception as exc:  # noqa: BLE001
            log.warning("Não foi possível sincronizar o tempo: %s", exc)
            self._time_offset_ms = 0

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        signed: bool = True,
    ) -> dict:
        params = params or {}
        last_err: Exception | None = None
        for attempt in range(self.settings.bybit_retries):
            ts = str(int(time.time() * 1000) + self._time_offset_ms)
            recv = str(self.settings.bybit_recv_window)
            headers: dict[str, str] = {}
            if method.upper() == "GET":
                query = urlencode(sorted(params.items())) if params else ""
                body = ""
                url = path + (f"?{query}" if query else "")
            else:
                query = ""
                body = json.dumps(params, separators=(",", ":"))
                url = path
            if signed:
                headers.update(
                    {
                        "X-BAPI-API-KEY": self.settings.bybit_api_key,
                        "X-BAPI-TIMESTAMP": ts,
                        "X-BAPI-RECV-WINDOW": recv,
                        "X-BAPI-SIGN": self._sign(ts + self.settings.bybit_api_key + recv + (query or body)),
                    }
                )
            try:
                if method.upper() == "GET":
                    r = await self._client.get(url, headers=headers)
                else:
                    r = await self._client.post(url, content=body, headers=headers)
                if r.status_code == 429:
                    await asyncio.sleep(1.0 * (attempt + 1))
                    continue
                data = r.json()
                code = int(data.get("retCode", -1))
                if code == 0:
                    return data.get("result", {})
                if code in RETRY_CODES and attempt < self.settings.bybit_retries - 1:
                    await asyncio.sleep(0.5 * (attempt + 1))
                    if code == 10002:
                        await self._sync_time()
                    continue
                raise BybitError(code, data.get("retMsg", "erro desconhecido"), path)
            except BybitError:
                raise
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                await asyncio.sleep(0.5 * (attempt + 1))
        raise BybitError(-1, f"falha de rede: {last_err}", path)

    # ------------------------------------------------------------------ conta
    async def wallet(self) -> dict:
        result = await self._request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
        accounts = result.get("list") or []
        return accounts[0] if accounts else {}

    async def balance(self) -> float:
        acct = await self.wallet()
        for key in ("totalAvailableBalance", "totalWalletBalance", "totalEquity"):
            val = acct.get(key)
            if val not in (None, ""):
                try:
                    return float(val)
                except (TypeError, ValueError):
                    continue
        coins = acct.get("coin") or []
        for c in coins:
            if c.get("coin") == "USDT":
                return float(c.get("walletBalance") or 0)
        return 0.0

    async def equity(self) -> float:
        acct = await self.wallet()
        try:
            return float(acct.get("totalEquity") or acct.get("totalWalletBalance") or 0)
        except (TypeError, ValueError):
            return 0.0

    # -------------------------------------------------------------- execução
    async def set_leverage(self, symbol: str, leverage: int) -> None:
        try:
            await self._request(
                "POST",
                "/v5/position/set-leverage",
                {"category": "linear", "symbol": symbol, "buyLeverage": str(leverage), "sellLeverage": str(leverage)},
            )
        except BybitError as exc:
            # 110043 = leverage not modified (já está no valor pedido)
            if exc.code in (110043,):
                log.debug("Alavancagem %s já em %dx", symbol, leverage)
                return
            if exc.code in (10001, 110003):
                log.warning("Alavancagem não alterada para %s: %s", symbol, exc.message)
                return
            raise

    async def _detect_hedge_mode(self) -> None:
        """Detecta o modo de posição da conta (one-way x hedge)."""
        try:
            result = await self._request(
                "GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT", "limit": 200}
            )
            for pos in result.get("list") or []:
                if str(pos.get("positionIdx", "0")) in ("1", "2"):
                    self._hedge_mode = True
                    log.info("Modo de posição detectado: HEDGE (positionIdx)")
                    return
            self._hedge_mode = False
            log.info("Modo de posição detectado: ONE-WAY")
        except Exception as exc:  # noqa: BLE001
            log.debug("Detecção de modo de posição falhou: %s", exc)
            self._hedge_mode = None

    @staticmethod
    def _is_hedge_error(exc: BybitError) -> bool:
        msg = (exc.message or "").lower()
        return exc.code == 10001 and ("position idx" in msg or "positionidx" in msg or "hedge" in msg)

    @staticmethod
    def _position_idx(side: OrderSide, reduce_only: bool) -> int:
        # 1 = lado comprado (long) | 2 = lado vendido (short)
        return 1 if (side == "buy") != reduce_only else 2

    async def position(self, symbol: str) -> dict | None:
        result = await self._request("GET", "/v5/position/list", {"category": "linear", "symbol": symbol})
        for pos in result.get("list") or []:
            try:
                size = float(pos.get("size") or 0)
            except (TypeError, ValueError):
                continue
            if size > 0:
                return pos
        return None

    async def position_size(self, symbol: str) -> float:
        pos = await self.position(symbol)
        if not pos:
            return 0.0
        try:
            return float(pos.get("size") or 0)
        except (TypeError, ValueError):
            return 0.0

    async def position_side(self, symbol: str) -> str | None:
        pos = await self.position(symbol)
        if not pos:
            return None
        return "long" if pos.get("side") == "Buy" else "short"

    async def last_closed_pnl(self, symbol: str) -> dict | None:
        """Último registro de PnL realizado da corretora (para reconciliação)."""
        result = await self._request(
            "GET", "/v5/position/closed-pnl", {"category": "linear", "symbol": symbol, "limit": 5}
        )
        items = result.get("list") or []
        return items[0] if items else None

    async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill:
        inst = await self.public.instrument(symbol)
        qty = inst.round_qty(qty)

        # Fechamento: a quantidade precisa existir na corretora.
        if reduce_only:
            size = await self.position_size(symbol)
            if size <= 0:
                raise PositionZeroError(
                    110017, "current position is zero, cannot fix reduce-only order qty", "/v5/order/create"
                )
            if qty <= 0 or qty > size:
                log.warning("%s: qty de fechamento %s ajustada para a posição %s", symbol, qty, size)
                qty = inst.round_qty(size)

        if qty <= 0:
            raise BybitError(-1, f"quantidade inválida para {symbol}", "/v5/order/create")
        if inst.min_qty and qty < inst.min_qty:
            raise BybitError(-1, f"qty {qty} < mínimo {inst.min_qty} para {symbol}", "/v5/order/create")

        payload: dict[str, Any] = {
            "category": "linear",
            "symbol": symbol,
            "side": "Buy" if side == "buy" else "Sell",
            "orderType": "Market",
            "qty": str(qty),
            "timeInForce": "IOC",
            "reduceOnly": bool(reduce_only),
        }

        result: dict = {}
        for attempt in range(2):
            if self._hedge_mode:
                payload["positionIdx"] = self._position_idx(side, reduce_only)
            try:
                result = await self._request("POST", "/v5/order/create", payload)
                break
            except BybitError as exc:
                if attempt == 0 and not self._hedge_mode and self._is_hedge_error(exc):
                    self._hedge_mode = True
                    log.warning("Conta em modo HEDGE detectada; reenviando com positionIdx")
                    continue
                raise
        else:
            raise BybitError(-1, f"falha ao enviar ordem para {symbol}", "/v5/order/create")

        order_id = str(result.get("orderId", ""))
        fill = await self._get_fill(symbol, order_id)
        if fill is None:
            # Confirma pela posição real em vez de inventar um preenchimento.
            size = await self.position_size(symbol)
            filled = (size <= 0) if reduce_only else (size > 0)
            if not filled:
                raise BybitError(
                    -1, f"ordem {order_id} não preencheu em {symbol} (posição não confirma)", "/v5/order/create"
                )
            price = await self._mark_price(symbol)
            log.warning("Fill não confirmado para %s (%s); usando mark %s", symbol, order_id, price)
            fee = price * qty * (self.settings.paper_taker_fee_pct / 100.0)
            fill = Fill(symbol=symbol, side=side, price=price, qty=qty, fee=fee, order_id=order_id)
        return fill

    async def _mark_price(self, symbol: str) -> float:
        tick = await self.public.ticker(symbol)
        if not isinstance(tick, dict):
            raise BybitError(-1, f"sem ticker para {symbol}", "/v5/market/tickers")
        raw = tick.get("markPrice") or tick.get("lastPrice") or 0
        try:
            price = float(raw)
        except (TypeError, ValueError):
            price = 0.0
        if price <= 0:
            raise BybitError(-1, f"ticker inválido para {symbol}", "/v5/market/tickers")
        return price

    async def _get_fill(self, symbol: str, order_id: str, tries: int = 8) -> Fill | None:
        for i in range(tries):
            try:
                result = await self._request(
                    "GET", "/v5/order/history", {"category": "linear", "symbol": symbol, "orderId": order_id}
                )
                items = result.get("list") or []
                if items:
                    item = items[0]
                    avg = float(item.get("avgPrice") or 0)
                    qty = float(item.get("cumExecQty") or 0)
                    if qty > 0 and avg > 0:
                        side = "buy" if item.get("side") == "Buy" else "sell"
                        fee = self._parse_fee(item)
                        return Fill(
                            symbol=symbol,
                            side=side,
                            price=avg,
                            qty=qty,
                            fee=fee,
                            order_id=order_id,
                            status=str(item.get("orderStatus", "filled")).lower(),
                        )
            except BybitError as exc:
                log.debug("Consulta de fill %s: %s", order_id, exc)
            await asyncio.sleep(0.35 * (i + 1))
        return None

    @staticmethod
    def _parse_fee(item: dict) -> float:
        cum = item.get("cumFeeDetail") or {}
        if isinstance(cum, dict):
            total = 0.0
            for v in cum.values():
                try:
                    total += abs(float(v))
                except (TypeError, ValueError):
                    continue
            if total:
                return total
        try:
            return abs(float(item.get("cumExecFee") or 0))
        except (TypeError, ValueError):
            return 0.0

    async def positions(self, symbol: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"category": "linear", "settleCoin": "USDT"}
        if symbol:
            params = {"category": "linear", "symbol": symbol}
        result = await self._request("GET", "/v5/position/list", params)
        return result.get("list") or []

    async def open_positions(self) -> list[dict[str, Any]]:
        """Todas as posições abertas da conta linear (para conciliação)."""
        result = await self._request(
            "GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT", "limit": 200}
        )
        out: list[dict[str, Any]] = []
        for pos in result.get("list") or []:
            try:
                size = float(pos.get("size") or 0)
            except (TypeError, ValueError):
                continue
            if size <= 0:
                continue
            try:
                avg = float(pos.get("avgPrice") or 0)
                mark = float(pos.get("markPrice") or 0)
                upnl = float(pos.get("unrealisedPnl") or 0)
            except (TypeError, ValueError):
                avg = mark = upnl = 0.0
            out.append(
                {
                    "symbol": pos.get("symbol"),
                    "side": "long" if pos.get("side") == "Buy" else "short",
                    "size": size,
                    "avg_price": avg,
                    "mark_price": mark,
                    "unrealized_pnl": upnl,
                    "leverage": pos.get("leverage"),
                    "position_idx": pos.get("positionIdx"),
                }
            )
        return out

    async def close_position(self, symbol: str) -> None:
        positions = await self.positions(symbol)
        for pos in positions:
            size = float(pos.get("size") or 0)
            if size <= 0:
                continue
            side: OrderSide = "sell" if pos.get("side") == "Buy" else "buy"
            await self.market_order(symbol, side, size, reduce_only=True)
