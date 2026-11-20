"""Testes de execução: posição zerada na corretora e reconciliação do deal."""

from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from typing import Any

import pytest

from backend.engine import bot as bot_mod
from backend.engine import strategy as st
from backend.engine.bot import BotEngine
from backend.exchange.base import Fill, OrderSide
from backend.exchange.bybit import BybitBroker, PositionZeroError
from backend.exchange.public import Instrument
from backend.models import StrategyConfig
from backend.settings import Settings
from backend.store import Store


# --------------------------------------------------------------------- helpers
class FakePublic:
    def __init__(self, qty_step: float = 0.001, min_notional: float = 5.0):
        self.qty_step = qty_step
        self.min_notional = min_notional

    async def instrument(self, symbol: str) -> Instrument:
        return Instrument(symbol, self.qty_step, 0.001, 10_000.0, 0.01, self.min_notional)

    async def klines(self, *_a: Any, **_k: Any) -> list[dict]:
        return []


class FakeFeed:
    def __init__(self, prices: dict[str, float] | None = None):
        self.prices = prices or {}
        self.source = "test"

    def get(self, symbol: str) -> float | None:
        return self.prices.get(symbol)

    def snapshot(self, symbols: list[str] | None = None) -> dict[str, float]:
        return dict(self.prices)


def make_broker(public: FakePublic) -> BybitBroker:
    settings = Settings()
    settings.bybit_api_key = "k"
    settings.bybit_api_secret = secrets.token_hex(16)
    return BybitBroker(settings, public)  # type: ignore[arg-type]


def make_engine(tmp_path: Path, feed: FakeFeed) -> BotEngine:
    store = Store(str(tmp_path / "test.db"))
    engine = BotEngine(Settings(), store, None, FakePublic(), feed)  # type: ignore[arg-type]
    engine.mode = "demo"
    return engine


def make_deal(side: str = "long", avg: float = 100.0, qty: float = 1.0) -> Any:
    cfg = StrategyConfig(side=side, take_profit_pct=2.0, stop_loss_pct=10.0)  # type: ignore[arg-type]
    deal = st.new_deal("ETHUSDT", side, avg, qty, 0.0, cfg)  # type: ignore[arg-type]
    deal.safety_filled = 0
    return deal


# ------------------------------------------------------- broker: posição real
def test_position_size_reads_exchange_position():
    public = FakePublic()
    broker = make_broker(public)

    async def fake_request(method: str, path: str, params: dict | None = None, signed: bool = True) -> dict:
        assert path == "/v5/position/list"
        return {"list": [{"symbol": "ETHUSDT", "size": "0.25", "side": "Buy", "positionIdx": 0}]}

    broker._request = fake_request  # type: ignore[method-assign]
    assert asyncio.run(broker.position_size("ETHUSDT")) == pytest.approx(0.25)


def test_position_size_zero_when_flat():
    broker = make_broker(FakePublic())

    async def fake_request(method: str, path: str, params: dict | None = None, signed: bool = True) -> dict:
        return {"list": [{"symbol": "ETHUSDT", "size": "0"}]}

    broker._request = fake_request  # type: ignore[method-assign]
    assert asyncio.run(broker.position_size("ETHUSDT")) == 0.0


def test_reduce_only_without_position_raises_position_zero():
    broker = make_broker(FakePublic(qty_step=0.001))

    async def no_position(symbol: str) -> float:
        return 0.0

    broker.position_size = no_position  # type: ignore[method-assign]
    with pytest.raises(PositionZeroError) as exc:
        asyncio.run(broker.market_order("ETHUSDT", "sell", 0.1, reduce_only=True))
    assert exc.value.code == 110017


def test_reduce_only_clamps_qty_to_exchange_position():
    broker = make_broker(FakePublic(qty_step=0.001))
    sent: list[dict] = []

    async def position_size(symbol: str) -> float:
        return 0.3

    async def fake_request(method: str, path: str, params: dict | None = None, signed: bool = True) -> dict:
        sent.append(params or {})
        return {"orderId": "abc"}

    async def fake_fill(symbol: str, order_id: str, tries: int = 8) -> Fill:
        return Fill(symbol=symbol, side="sell", price=100.0, qty=0.3, fee=0.01, order_id=order_id)

    broker.position_size = position_size  # type: ignore[method-assign]
    broker._request = fake_request  # type: ignore[method-assign]
    broker._get_fill = fake_fill  # type: ignore[method-assign]

    fill = asyncio.run(broker.market_order("ETHUSDT", "sell", 1.0, reduce_only=True))
    assert fill.qty == pytest.approx(0.3)
    assert sent and float(sent[0]["qty"]) == pytest.approx(0.3)
    assert sent[0]["reduceOnly"] is True


def test_open_order_not_filled_is_not_faked():
    broker = make_broker(FakePublic())

    async def position_size(symbol: str) -> float:
        return 0.0

    async def fake_request(method: str, path: str, params: dict | None = None, signed: bool = True) -> dict:
        return {"orderId": "abc"}

    async def no_fill(symbol: str, order_id: str, tries: int = 8) -> None:
        return None

    broker.position_size = position_size  # type: ignore[method-assign]
    broker._request = fake_request  # type: ignore[method-assign]
    broker._get_fill = no_fill  # type: ignore[method-assign]

    with pytest.raises(Exception) as exc:
        asyncio.run(broker.market_order("ETHUSDT", "buy", 0.1))
    assert "não preencheu" in str(exc.value)


# ------------------------------------------------- engine: reconciliação de deal
def test_reconcile_keeps_deal_when_position_still_exists(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 105.0}))
    deal = make_deal(avg=100.0, qty=1.0)
    engine.deals[deal.symbol] = deal

    class FakeBybit:
        async def position_size(self, symbol: str) -> float:
            return 1.0

        async def last_closed_pnl(self, symbol: str) -> dict | None:
            return None

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._reconcile_closed(deal))
    assert deal.symbol in engine.deals
    assert deal.status == "open"
    engine.store.close()


def test_reconcile_closes_deal_with_exchange_pnl(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 101.0}))
    deal = make_deal(avg=100.0, qty=1.0)
    engine.deals[deal.symbol] = deal

    class FakeBybit:
        async def position_size(self, symbol: str) -> float:
            return 0.0

        async def last_closed_pnl(self, symbol: str) -> dict:
            return {"closedPnl": "1.85", "avgExitPrice": "101.85"}

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._reconcile_closed(deal))
    assert deal.symbol not in engine.deals
    assert deal.status == "closed"
    assert deal.close_reason == "position_zero"
    assert deal.realized_pnl == pytest.approx(1.85)
    assert engine._realized_total == pytest.approx(1.85)

    saved = engine.store.list_deals(status="closed")
    assert saved and saved[0].close_reason == "position_zero"
    trades = engine.store.list_trades()
    assert any(t["kind"] == "close" and t["pnl"] == pytest.approx(1.85) for t in trades)
    engine.store.close()


def test_reconcile_estimates_pnl_without_exchange_record(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 90.0}))
    deal = make_deal(side="short", avg=100.0, qty=2.0)
    engine.deals[deal.symbol] = deal

    class FakeBybit:
        async def position_size(self, symbol: str) -> float:
            return 0.0

        async def last_closed_pnl(self, symbol: str) -> None:
            return None

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._reconcile_closed(deal))
    # short 2 @100 fechando em 90 => +20
    assert deal.realized_pnl == pytest.approx(20.0)
    assert deal.symbol not in engine.deals
    engine.store.close()


def test_reconcile_positions_sweeps_external_close(tmp_path, monkeypatch):
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 100.0}))
    deal = make_deal()
    engine.deals[deal.symbol] = deal

    class FakeBybit:
        async def position_size(self, symbol: str) -> float:
            return 0.0

        async def last_closed_pnl(self, symbol: str) -> dict:
            return {"closedPnl": "0.5", "avgExitPrice": "100.5"}

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._reconcile_positions())
    assert not engine.deals
    assert deal.close_reason == "position_zero"
    engine.store.close()


def test_finalize_deal_updates_risk_and_stats(tmp_path):
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 100.0}))
    deal = make_deal(avg=100.0, qty=1.0)
    engine.deals[deal.symbol] = deal
    engine._unrealized = 0.0
    engine._realized_total = 0.0

    engine._finalize_deal(deal, exit_price=102.0, realized=2.0, reason="take_profit", fee=0.01)

    assert deal.realized_pnl == pytest.approx(2.0)
    assert engine._realized_total == pytest.approx(2.0)
    assert engine._realized_today == pytest.approx(2.0)
    assert deal.symbol not in engine.deals
    assert engine.store.stats().closed_deals == 1
    engine.store.close()


# ------------------------------------------------- fechamento usa posição real
def test_close_uses_full_exchange_position(tmp_path, monkeypatch):
    """Se a corretora tem MAIS que o deal, fecha o tamanho real da posição."""
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 100.0}))
    deal = make_deal(avg=100.0, qty=0.2)
    engine.deals[deal.symbol] = deal
    orders: list[tuple[str, float, bool]] = []

    class FakeBybit:
        def __init__(self) -> None:
            self.sizes = [0.4, 0.0, 0.0]

        async def position_size(self, symbol: str) -> float:
            return self.sizes.pop(0) if self.sizes else 0.0

        async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill:
            orders.append((side, qty, reduce_only))
            return Fill(symbol=symbol, side=side, price=101.0, qty=qty, fee=0.01, order_id="x")

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._close_deal(deal, 100.0, "manual", manual=True))

    assert orders and orders[0][1] == pytest.approx(0.4)  # fechou a posição inteira
    assert deal.symbol not in engine.deals
    assert deal.status == "closed"
    assert deal.close_reason == "manual"
    trades = engine.store.list_trades()
    assert trades and trades[0]["qty"] == pytest.approx(0.4)
    engine.store.close()


def test_close_keeps_deal_when_residual_remains(tmp_path, monkeypatch):
    """Se a posição não zerar, o deal NÃO pode ser marcado como fechado."""
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 100.0}))
    deal = make_deal(avg=100.0, qty=0.2)
    engine.deals[deal.symbol] = deal

    class FakeBybit:
        async def position_size(self, symbol: str) -> float:
            return 0.2  # nunca zera

        async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill:
            return Fill(symbol=symbol, side=side, price=101.0, qty=qty, fee=0.01, order_id="x")

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._close_deal(deal, 100.0, "manual", manual=True))

    assert deal.symbol in engine.deals
    assert deal.status == "open"
    assert deal.id in engine._close_retry_at  # reagendado, sem loop infinito
    engine.store.close()


def test_close_reconciles_when_exchange_is_flat(tmp_path, monkeypatch):
    """Posição já zerada: não envia ordem, apenas reconcilia com closed-pnl."""
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 100.0}))
    deal = make_deal(avg=100.0, qty=0.2)
    engine.deals[deal.symbol] = deal
    orders: list[tuple[str, float, bool]] = []

    class FakeBybit:
        async def position_size(self, symbol: str) -> float:
            return 0.0

        async def market_order(self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False) -> Fill:
            orders.append((side, qty, reduce_only))
            raise AssertionError("não deveria enviar ordem")

        async def last_closed_pnl(self, symbol: str) -> dict:
            return {"closedPnl": "0.42", "avgExitPrice": "102.1"}

    monkeypatch.setattr(bot_mod, "BybitBroker", FakeBybit)
    engine.broker = FakeBybit()  # type: ignore[assignment]

    asyncio.run(engine._close_deal(deal, 100.0, "manual", manual=True))

    assert not orders
    assert deal.status == "closed"
    assert deal.realized_pnl == pytest.approx(0.42)
    engine.store.close()


def test_partial_close_books_only_deal_qty(tmp_path):
    """Fechamento maior que o deal contabiliza PnL só sobre a quantidade do deal."""
    engine = make_engine(tmp_path, FakeFeed({"ETHUSDT": 100.0}))
    deal = make_deal(avg=100.0, qty=1.0)
    engine.deals[deal.symbol] = deal
    engine._realized_total = 0.0

    # preço 102, fecha 1.0 do deal (mas a ordem poderia ser maior)
    engine._finalize_deal(deal, 102.0, realized=1.9, reason="manual", fee=0.1, qty=1.0)
    assert deal.realized_pnl == pytest.approx(1.9)
    trades = engine.store.list_trades()
    assert trades[0]["qty"] == pytest.approx(1.0)
    engine.store.close()
