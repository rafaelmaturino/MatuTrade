"""Motor Lighter: herda o motor do robô (sem alterá-lo) e troca apenas a corretora."""

from __future__ import annotations

import contextlib
import logging

from backend.engine.bot import BotEngine
from backend.models import StartRequest

from .broker import LighterBroker

log = logging.getLogger("lighter.engine")


class LighterEngine(BotEngine):
    def __init__(self, settings, store, markets, public, feed):
        super().__init__(settings, store, markets, public, feed)
        network = getattr(settings, "lighter_network", "mainnet")
        self.mode = "live" if network == "mainnet" else "testnet"

    def log(self, level: str, message: str) -> None:
        """Corrige mensagens herdadas do motor Bybit para o contexto da Lighter."""
        message = message.replace("Bybit", "Lighter").replace("bybit", "lighter")
        super().log(level, message)

    async def start(self, req: StartRequest) -> dict:
        requested = req.mode or self.mode
        mode = "paper" if requested in ("paper", "demo") else "live"
        if mode == "live" and not self.settings.has_credentials:
            raise ValueError(
                "Modo live exige a chave da Lighter. Configure LIGHTER_PRIVATE_KEY, "
                "LIGHTER_ACCOUNT_INDEX e LIGHTER_API_KEY_INDEX no .env"
            )
        req = req.model_copy(update={"mode": mode})
        return await super().start(req)

    async def _make_broker(self):  # type: ignore[override]
        if self.mode == "paper":
            return await super()._make_broker()
        if self.broker is not None:
            with contextlib.suppress(Exception):
                await self.broker.stop()
            self.broker = None
        broker = LighterBroker(self.settings, self.public)  # type: ignore[arg-type]
        await broker.start()
        return broker
