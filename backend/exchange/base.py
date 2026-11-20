"""Interface de corretora (broker) usada pelo motor."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

OrderSide = Literal["buy", "sell"]


@dataclass
class Fill:
    symbol: str
    side: OrderSide
    price: float
    qty: float
    fee: float
    order_id: str
    status: str = "filled"

    @property
    def usd(self) -> float:
        return self.price * self.qty


class Broker(ABC):
    name: str = "base"

    @abstractmethod
    async def set_leverage(self, symbol: str, leverage: int) -> None: ...

    @abstractmethod
    async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill: ...

    @abstractmethod
    async def close_position(self, symbol: str) -> None: ...

    @abstractmethod
    async def equity(self) -> float: ...

    @abstractmethod
    async def balance(self) -> float: ...

    async def start(self) -> None:  # pragma: no cover - opcional
        return None

    async def stop(self) -> None:  # pragma: no cover - opcional
        return None
