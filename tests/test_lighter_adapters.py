"""Testes dos adaptadores Lighter (sem rede): instrumentos, candles e assinatura de ordens."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from lighter_bot.broker import LighterBroker
from lighter_bot.public import LighterPublic, base_symbol
from lighter_bot.settings import LighterSettings

DETAILS = {
    "order_book_details": [
        {
            "symbol": "BTC",
            "market_id": 1,
            "market_type": "perp",
            "size_decimals": 5,
            "price_decimals": 1,
            "min_base_amount": "0.00007",
            "min_quote_amount": "10.000000",
            "last_trade_price": 640000,
            "daily_price_change": 0.01,
        },
        {
            "symbol": "ETH",
            "market_id": 0,
            "market_type": "perp",
            "size_decimals": 4,
            "price_decimals": 2,
            "min_base_amount": "0.0020",
            "min_quote_amount": "10.000000",
            "last_trade_price": 180000,
            "daily_price_change": -0.02,
        },
    ]
}


def test_base_symbol():
    assert base_symbol("BTCUSDT") == "BTC"
    assert base_symbol("eth") == "ETH"


def test_instruments_mapping():
    pub = LighterPublic("https://mainnet.zklighter.elliot.ai")

    async def fake_get(path, params=None, retries=1):
        assert path == "/api/v1/orderBookDetails"
        return DETAILS

    pub._get = fake_get  # type: ignore[method-assign]
    insts = asyncio.run(pub.instruments(force=True))
    btc = insts["BTCUSDT"]
    assert btc.qty_step == pytest.approx(1e-5)
    assert btc.min_qty == pytest.approx(0.00007)
    assert btc.tick_size == pytest.approx(0.1)
    assert btc.min_notional == pytest.approx(10.0)
    assert btc.round_qty(0.0001234) == pytest.approx(0.00012)


def test_klines_conversion():
    pub = LighterPublic("https://mainnet.zklighter.elliot.ai")
    pub._markets = {"BTCUSDT": DETAILS["order_book_details"][0]}
    pub._markets_ts = 9e18

    async def fake_get(path, params=None, retries=1):
        assert path == "/api/v1/candles"
        return {"code": 200, "c": [{"t": 1795096800000, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10}]}

    pub._get = fake_get  # type: ignore[method-assign]
    rows = asyncio.run(pub.klines("BTCUSDT", interval="60", limit=10))
    assert rows == [
        {"time": 1795096800, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10.0}
    ]


class FakeSigner:
    ORDER_TYPE_MARKET = 1
    ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL = 0

    def __init__(self):
        self.calls: list[tuple] = []
        self.on_send = self._noop

    async def _noop(self) -> None:
        return None

    async def create_order(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        await self.on_send()
        return (None, SimpleNamespace(code=200, message="", tx_hash="tx"), None)

    async def update_leverage(self, *args):
        self.calls.append(args)
        return ("txinfo", SimpleNamespace(code=200, message=""), None)


class FakePublic:
    def __init__(self):
        self.pos = 0.0

    async def _load_markets(self, force=False):
        return {"BTCUSDT": DETAILS["order_book_details"][0]}

    async def ticker(self, symbol):
        return {"last": 64000.0}

    async def _get(self, path, params=None):
        positions = (
            [
                {
                    "market_id": 1,
                    "position": str(self.pos),
                    "avg_entry_price": "64000",
                    "unrealized_pnl": "0",
                    "symbol": "BTC",
                }
            ]
            if self.pos
            else []
        )
        return {
            "accounts": [
                {"collateral": "1000", "total_asset_value": "1000", "positions": positions}
            ]
        }


def make_broker(public: FakePublic) -> LighterBroker:
    settings = LighterSettings()
    settings.lighter_private_key = "0x" + "1" * 64
    settings.lighter_account_index = 1
    settings.lighter_api_key_index = 4
    broker = LighterBroker(settings, public)  # type: ignore[arg-type]
    broker._markets = {"BTCUSDT": DETAILS["order_book_details"][0]}
    broker.signer = FakeSigner()
    return broker


def test_market_order_buy_payload():
    public = FakePublic()
    broker = make_broker(public)

    async def on_send():
        public.pos += 0.001

    broker.signer.on_send = on_send  # type: ignore[union-attr]
    fill = asyncio.run(broker.market_order("BTCUSDT", "buy", 0.001))
    call, kwargs = broker.signer.calls[0]  # type: ignore[union-attr]
    assert call[0] == 1  # market_id
    assert call[2] == 100  # base_amount = 0.001 * 10^5
    assert call[4] == 0  # is_ask = 0 (compra)
    assert call[7] is False  # reduce_only
    assert kwargs.get("order_expiry") == 0  # IOC exige 0
    assert fill.qty == pytest.approx(0.001)
    assert fill.price == pytest.approx(64000.0)


def test_market_order_reduce_only_sell():
    public = FakePublic()
    public.pos = 0.002
    broker = make_broker(public)

    async def on_send():
        public.pos -= 0.002

    broker.signer.on_send = on_send  # type: ignore[union-attr]
    fill = asyncio.run(broker.market_order("BTCUSDT", "sell", 0.002, reduce_only=True))
    call, kwargs = broker.signer.calls[0]  # type: ignore[union-attr]
    assert call[4] == 1  # is_ask = 1 (venda)
    assert call[7] is True  # reduce_only
    assert kwargs.get("order_expiry") == 0
    assert fill.qty == pytest.approx(0.002)


def test_set_leverage_fraction():
    public = FakePublic()
    broker = make_broker(public)
    asyncio.run(broker.set_leverage("BTCUSDT", 5))
    call = broker.signer.calls[0]  # type: ignore[union-attr]
    assert call[0] == 1  # market_id
    assert call[1] == 0  # cross
    assert call[2] == 5  # alavancagem
