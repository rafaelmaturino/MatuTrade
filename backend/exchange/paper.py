"""Broker de simulação (paper trading) com taxas e slippage realistas."""

from __future__ import annotations

import asyncio
import logging
import uuid

from .base import Broker, Fill, OrderSide
from .public import BybitPublic

log = logging.getLogger("robodca.paper")


class PaperBroker(Broker):
    name = "paper"

    def __init__(
        self,
        public: BybitPublic,
        start_balance: float = 10_000.0,
        taker_fee_pct: float = 0.055,
        slippage_bps: float = 2.0,
    ):
        self.public = public
        self._start_balance = float(start_balance)
        self._balance = float(start_balance)
        self._fee_rate = taker_fee_pct / 100.0
        self._slippage = slippage_bps / 10_000.0
        self._leverage: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self.last_price: dict[str, float] = {}

    def update_price(self, symbol: str, price: float) -> None:
        self.last_price[symbol] = price

    async def start(self) -> None:
        log.info("Paper broker iniciado com saldo de %.2f USDT", self._balance)

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        self._leverage[symbol] = max(1, int(leverage))

    def _price(self, symbol: str) -> float:
        price = self.last_price.get(symbol)
        if not price or price <= 0:
            raise RuntimeError(f"Sem preço para {symbol} no paper broker")
        return price

    async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill:
        async with self._lock:
            inst = await self.public.instrument(symbol)
            qty = inst.round_qty(qty)
            ref = self._price(symbol)
            slip = self._slippage if side == "buy" else -self._slippage
            price = ref * (1 + slip)
            usd = price * qty
            fee = usd * self._fee_rate
            self._balance -= fee
            log.info(
                "PAPER %s %s qty=%s @ %.6f (fee %.4f)%s",
                side.upper(),
                symbol,
                qty,
                price,
                fee,
                " reduceOnly" if reduce_only else "",
            )
            return Fill(
                symbol=symbol,
                side=side,
                price=price,
                qty=qty,
                fee=fee,
                order_id=f"paper-{uuid.uuid4().hex[:12]}",
            )

    async def close_position(self, symbol: str) -> None:
        # O fechamento é gerenciado pelo motor (que conhece o deal).
        return None

    async def equity(self) -> float:
        return self._balance

    async def balance(self) -> float:
        return self._balance

    def apply_realized(self, pnl: float) -> None:
        self._balance += pnl

    def reset(self, balance: float | None = None) -> None:
        self._balance = float(balance if balance is not None else self._start_balance)
        self._leverage.clear()

    def get_balance(self) -> float:
        return self._balance

    def available_margin(self, symbol: str) -> float:
        lev = self._leverage.get(symbol, 1)
        return self._balance * lev
