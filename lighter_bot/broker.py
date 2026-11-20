"""Broker Lighter (mainnet/testnet) usando o SDK oficial para assinar transações.

Herda de BybitBroker apenas para satisfazer os `isinstance` do motor (reconciliação
de posições), mas NENHUM método da Bybit é usado: tudo é sobrescrito.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

try:  # SDK opcional: o robô Bybit não depende dele
    from lighter.signer_client import SignerClient as SignerClient
except Exception:  # noqa: BLE001
    SignerClient = None  # type: ignore[assignment,misc]

from backend.exchange.base import Fill, OrderSide
from backend.exchange.bybit import BybitBroker, BybitError

from .public import LighterPublic, base_symbol
from .settings import LighterSettings

log = logging.getLogger("lighter.broker")


class LighterBroker(BybitBroker):
    name = "lighter"

    def __init__(self, settings: LighterSettings, public: LighterPublic):
        # NÃO chama BybitBroker.__init__ (evita cliente HTTP da Bybit)
        self.settings = settings
        self.public = public
        self.base_url = settings.base_url()
        self.account_index = int(settings.lighter_account_index)
        self.api_key_index = int(settings.lighter_api_key_index)
        self.signer: Any | None = None
        self._markets: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ vida
    async def start(self) -> None:
        if SignerClient is None:
            raise RuntimeError(
                "SDK da Lighter não instalado. Rode: pip install lighter-sdk (veja lighter_bot/requirements.txt)"
            )
        if not self.settings.lighter_private_key:
            raise RuntimeError("LIGHTER_PRIVATE_KEY não configurada no .env")
        key = self.settings.lighter_private_key.strip()
        if key.startswith("0x"):
            key = key[2:]
        self.signer = SignerClient(
            url=self.base_url,
            account_index=self.account_index,
            api_private_keys={self.api_key_index: key},
        )
        await self._refresh_markets()
        acct = await self._account()
        log.info(
            "Lighter conectada (%s) conta %s | collateral %.2f USDC",
            self.settings.lighter_network,
            self.account_index,
            float(acct.get("collateral") or 0),
        )

    async def stop(self) -> None:
        if self.signer is not None:
            with contextlib.suppress(Exception):
                await self.signer.api_client.close()
            self.signer = None

    # ---------------------------------------------------------------- dados
    async def _refresh_markets(self) -> None:
        self._markets = await self.public._load_markets()

    def _market(self, symbol: str) -> dict[str, Any]:
        key = f"{base_symbol(symbol)}USDT"
        item = self._markets.get(key)
        if not item:
            raise BybitError(-1, f"mercado Lighter não encontrado para {symbol}", "/order")
        return item

    async def _account(self) -> dict[str, Any]:
        data = await self.public._get(
            "/api/v1/account", {"by": "index", "value": str(self.account_index)}
        )
        accounts = data.get("accounts") or []
        return accounts[0] if accounts else {}

    async def _position(self, symbol: str) -> dict[str, Any] | None:
        item = self._market(symbol)
        market_id = int(item["market_id"])
        acct = await self._account()
        for pos in acct.get("positions") or []:
            if int(pos.get("market_id") or -1) == market_id:
                try:
                    if abs(float(pos.get("position") or 0)) > 0:
                        return pos
                except (TypeError, ValueError):
                    continue
        return None

    async def position_size(self, symbol: str) -> float:
        pos = await self._position(symbol)
        if not pos:
            return 0.0
        try:
            return abs(float(pos.get("position") or 0))
        except (TypeError, ValueError):
            return 0.0

    async def position(self, symbol: str) -> dict[str, Any] | None:
        return await self._position(symbol)

    async def position_side(self, symbol: str) -> str | None:
        pos = await self._position(symbol)
        if not pos:
            return None
        try:
            return "long" if float(pos.get("position") or 0) > 0 else "short"
        except (TypeError, ValueError):
            return None

    async def open_positions(self) -> list[dict[str, Any]]:
        acct = await self._account()
        out: list[dict[str, Any]] = []
        id_to_symbol = {int(v["market_id"]): k for k, v in self._markets.items()}
        for pos in acct.get("positions") or []:
            try:
                size = abs(float(pos.get("position") or 0))
            except (TypeError, ValueError):
                continue
            if size <= 0:
                continue
            mid = int(pos.get("market_id") or -1)
            out.append(
                {
                    "symbol": id_to_symbol.get(mid, str(pos.get("symbol") or mid)),
                    "side": "long" if float(pos.get("position") or 0) > 0 else "short",
                    "size": size,
                    "avg_price": float(pos.get("avg_entry_price") or 0),
                    "mark_price": 0.0,
                    "unrealized_pnl": float(pos.get("unrealized_pnl") or 0),
                    "leverage": 0,
                    "position_idx": 0,
                }
            )
        return out

    async def balance(self) -> float:
        acct = await self._account()
        for key in ("total_asset_value", "collateral", "available_balance"):
            try:
                val = float(acct.get(key) or 0)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                continue
        return 0.0

    async def equity(self) -> float:
        return await self.balance()

    async def last_closed_pnl(self, symbol: str) -> dict | None:
        return None  # a Lighter não expõe closed-pnl por trade; o motor usa o preço do feed

    # -------------------------------------------------------------- execução
    async def set_leverage(self, symbol: str, leverage: int) -> None:
        if self.signer is None:
            return
        item = self._market(symbol)
        # update_leverage assina E envia, com nonce/índice de API key corretos
        _, response, error = await self.signer.update_leverage(
            int(item["market_id"]), 0, max(1, int(leverage))
        )
        if error:
            raise BybitError(-1, f"Lighter leverage: {error}", "/leverage")
        code = getattr(response, "code", 0)
        if code not in (0, 200):
            raise BybitError(int(code), f"Lighter leverage: {getattr(response, 'message', '')}", "/leverage")

    async def _mark_price(self, symbol: str) -> float:
        self._market(symbol)  # valida o mercado
        tick = await self.public.ticker(symbol)
        if tick and tick.get("last", 0) > 0:
            return float(tick["last"])
        raise BybitError(-1, f"sem preço para {symbol}", "/ticker")

    async def market_order(
        self, symbol: str, side: OrderSide, qty: float, reduce_only: bool = False
    ) -> Fill:
        if self.signer is None:
            raise RuntimeError("Broker Lighter não inicializado (chame start)")
        item = self._market(symbol)
        size_dec = int(item.get("size_decimals") or 0)
        price_dec = int(item.get("price_decimals") or 0)
        mark = await self._mark_price(symbol)
        slip = self.settings.live_slippage_bps / 10_000.0
        worst = mark * (1 + slip) if side == "buy" else mark * (1 - slip)

        base_amount = int(round(qty * (10**size_dec)))
        price_int = int(round(worst * (10**price_dec)))
        if base_amount <= 0:
            raise BybitError(-1, f"qty inválida para {symbol}: {qty}", "/order")
        before = await self.position_size(symbol)
        client_order_index = int(time.time() * 1000) % 2_000_000_000

        # create_order assina E envia, com nonce/índice de API key corretos
        _, response, error = await self.signer.create_order(
            int(item["market_id"]),
            client_order_index,
            base_amount,
            price_int,
            1 if side == "sell" else 0,
            self.signer.ORDER_TYPE_MARKET,
            self.signer.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
            reduce_only,
            order_expiry=0,  # IOC exige expiração 0 na Lighter
        )
        if error:
            raise BybitError(-1, f"Lighter ordem: {error}", "/order")
        code = getattr(response, "code", 0)
        if code not in (0, 200):
            raise BybitError(int(code), f"Lighter ordem: {getattr(response, 'message', '')}", "/order")
        tx_hash = getattr(response, "tx_hash", None) or client_order_index

        filled = 0.0
        fill_price = mark
        for _ in range(25):
            await asyncio.sleep(0.6)
            after = await self.position_size(symbol)
            delta = abs(after - before) if not reduce_only else max(0.0, before - after)
            if delta > 0:
                filled = delta
                # usa o preço médio REAL da posição na exchange
                if not reduce_only:
                    pos = await self._position(symbol)
                    if pos:
                        try:
                            avg = float(pos.get("avg_entry_price") or 0)
                            if avg > 0:
                                fill_price = avg
                        except (TypeError, ValueError):
                            pass
                break
        if filled <= 0:
            raise BybitError(-1, f"ordem Lighter não preencheu em {symbol}", "/order")

        return Fill(
            symbol=symbol,
            side=side,
            price=fill_price,
            qty=filled,
            fee=0.0,  # Lighter: 0% taker
            order_id=str(tx_hash or client_order_index),
        )

    async def close_position(self, symbol: str) -> None:
        size = await self.position_size(symbol)
        if size <= 0:
            return
        side = await self.position_side(symbol)
        await self.market_order(symbol, "sell" if side == "long" else "buy", size, reduce_only=True)
