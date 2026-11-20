#!/usr/bin/env python3
"""Entrypoint do robô Lighter (porta 8100 por padrão)."""

from __future__ import annotations

import uvicorn

from .settings import LighterSettings


def main() -> None:
    s = LighterSettings()
    print(
        f"\n  ROBÔ LIGHTER ({s.lighter_network.upper()})\n"
        f"  api: {s.base_url()}\n"
        f"  dashboard: http://{s.lighter_host}:{s.lighter_port}\n"
        f"  conta: {s.lighter_account_index} | api key: {s.lighter_api_key_index}\n"
    )
    uvicorn.run(
        "lighter_bot.api:app",
        host=s.lighter_host,
        port=s.lighter_port,
        reload=False,
        log_level=s.log_level.lower(),
    )


if __name__ == "__main__":
    main()
