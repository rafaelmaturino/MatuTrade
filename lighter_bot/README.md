# MatuTrade — Robô Lighter

Implementação do **MatuTrade** na **Lighter** (zk DEX de perpétuos). O motor de
estratégia/risco é compartilhado com o `backend/`; a corretora, o feed, o banco e a
configuração são próprios deste pacote.

| Item | Arquivo |
|---|---|
| Corretora | `lighter_bot/broker.py` (lighter-sdk, tx assinadas) |
| Dados | `lighter_bot/public.py` (REST) |
| Preços | `lighter_bot/feed.py` (WS `market_stats` + fallback) |
| Motor | `lighter_bot/engine.py` (herda `BotEngine`, troca só o broker) |
| API/dashboard | `lighter_bot/api.py` (porta 8100) |
| Banco | `data/lighter.db` |
| Config | `lighter_bot/lighter_config.yaml` |

## Instalar e rodar

```bash
python3 -m venv .venv
.venv/bin/pip install -r lighter_bot/requirements.txt
cp .env.example .env     # preencha LIGHTER_*
.venv/bin/python -m lighter_bot.run
# ➜ http://127.0.0.1:8100
```

Configuração, chaves, paper/live, taxas e limites: veja o
[README principal](../README.md).

## Auto-start

```bash
cp deploy/matutrade.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now matutrade
loginctl enable-linger "$USER"
```
