# 🤖 MatuTrade — Robô Lighter

Robô de **Martingale / DCA** rodando na **[Lighter](https://app.lighter.xyz)** (perpétuos, mainnet), com dashboard local em tempo real, gestão de risco, backtest integrado e **autostart no PC**.

![dashboard](docs/dashboard.png)

> **Entrada padrão: Supertrend (1h)** — comprado em tendência de alta, vendido em tendência de baixa. EMA, MACD, ADX, Ichimoku, Donchian, RSI e entrada imediata também estão disponíveis.

---

## ✨ Recursos

| Categoria | Recursos |
|---|---|
| **Estratégia** | Ordem base + ordens de segurança (DCA) com desvio/volume escalonados, TP sobre preço médio, stop loss e **trailing take profit** |
| **Entradas** | **Supertrend (padrão)** · EMA 50/200 · MACD · ADX/DI · Ichimoku · Donchian · RSI · imediata — sobre candles fechados, **comprado e vendido** |
| **Saídas** | Trailing TP (ativação + recuo), TP fixo opcional, stop loss, fechamento manual e por troca de ativo |
| **Risco** | Exposição máxima, perda diária, drawdown máximo, perdas consecutivas, cooldown pós-loss e travamento automático (halt) |
| **Execução** | API da Lighter via `lighter-sdk`: transações assinadas, ordens a mercado com preço de pior caso, `reduceOnly`, preço médio real da posição |
| **Dados** | Candles REST + **WebSocket** da Lighter (`market_stats`), top 20 por market cap (CoinGecko) e fallback REST |
| **Dashboard** | Candles + **linha do Supertrend**, marcadores de trades, linhas de preço médio/TP/SL/DCA, curva de capital, deals, risco, log e KPIs |
| **Persistência** | SQLite próprio (`data/lighter.db`) + `lighter_bot/lighter_config.yaml` editável pelo painel |
| **Conciliação** | Confere a posição real antes/depois das ordens, adota o `avg_entry_price`, detecta posições externas e evita ordens duplicadas |
| **Autostart** | Serviço `systemd --user` que sobe no boot e inicia o trading automaticamente |

---

## 🚀 Início rápido

```bash
git clone https://github.com/rafaelmaturino/MatuTrade.git
cd MatuTrade

python3 -m venv .venv
.venv/bin/pip install -r lighter_bot/requirements.txt

cp .env.example .env      # preencha as chaves da Lighter (veja abaixo)
.venv/bin/python -m lighter_bot.run
# ➜ http://127.0.0.1:8100
```

> **Paper** funciona sem chaves: selecione **Paper** no modal de início. **Live** exige as chaves da Lighter.

---

## 🔑 Configurando na Lighter

1. Acesse **<https://app.lighter.xyz>**, conecte a carteira e **deposite USDC**.
2. Anote o **Account Index** da sua conta (aparece no perfil/URL).
3. Vá em **API Keys** → criar chave e anote:
   - **API Key Index** (0–254; os índices 0–3 são reservados ao app — use **4 ou mais**)
   - **Private Key** da API key (hex, começa com `0x`) — aparece **uma única vez**
4. Preencha o `.env`:

```env
LIGHTER_PRIVATE_KEY=0x...        # private key da API key (não é a chave da carteira L1)
LIGHTER_ACCOUNT_INDEX=12345      # índice da conta
LIGHTER_API_KEY_INDEX=4          # índice da API key
LIGHTER_NETWORK=mainnet          # mainnet | testnet
LIGHTER_HOST=127.0.0.1
LIGHTER_PORT=8100
LIGHTER_AUTO_START=false         # true = inicia o trading no boot
LIGHTER_SYMBOLS=BTCUSDT          # ativos do autostart (separados por vírgula)
LIGHTER_LIVE_SLIPPAGE_BPS=10     # folga do preço de pior caso nas ordens
```

5. Rode `.venv/bin/python -m lighter_bot.run` e acesse **http://127.0.0.1:8100**.
6. Clique em **Iniciar → Live** (ou **Paper** para simular). No modo **Live**, as ordens são reais.

> **Testnet:** `LIGHTER_NETWORK=testnet` (+ `testnet.zklighter.elliot.ai`). A API da testnet pode ficar indisponível (HTTP 502) — valide em paper antes.

### Limites da Lighter

| Item | Valor |
|---|---|
| Taxas | **0,00% maker / 0,00% taker** (conta padrão) |
| Ordem mínima | **$10** de notional |
| Mercados | ~245 perpétuos (cripto e RWA) |
| Rate limit | ~60 req/min (o robô usa WebSocket para preços) |
| Dados | Candles REST `/api/v1/candles` + WS `market_stats` |
| Ordens | Transações assinadas via `lighter-sdk` (não é HMAC) |

---

## 📐 A estratégia

Para cada ativo abre-se **um deal** (long ou short):

```
Ordem base:      notional BO  →  qty0 = BO / preço
Ordem de segurança i (1..N):
    desvio_i = price_deviation_pct × deviation_scale^(i-1)
    gatilho_i = último_fill × (1 ∓ desvio_i/100)      (∓ = long/short)
    volume_i  = safety_order_usd × safety_order_scale^(i-1)

Preço médio = Σ(preço × qty) / Σ(qty)
Take profit  = preço_médio × (1 ± TP%/100)   TP% = TP_base × tp_scale^(ordens preenchidas)
Stop loss    = preço_médio × (1 ∓ SL%/100)
```

**Filtro de tendência (Supertrend):** calculado sobre candles fechados (padrão 1h, ATR 10 × 3).
- `tendência de alta` → abre **long**
- `tendência de baixa` → abre **short**
- sem tendência → aguarda

**Trailing take profit:** ao atingir `trailing_activation_pct`, o alvo fixo é substituído por um stop móvel a `trailing_deviation_pct` do extremo — o lucro é realizado no recuo.

---

## 🛡️ Gestão de risco

- `max_open_deals` — posições simultâneas (padrão 20)
- `max_exposure_pct` — notional total / equity (padrão 300%)
- `max_daily_loss_pct` — perda diária (padrão 10%)
- `max_drawdown_pct` — drawdown máximo (padrão 25%)
- `max_consecutive_losses` — trava após N perdas seguidas
- `cooldown_after_loss_sec` — espera após loss
- `manual_close_cooldown_sec` — evita reentrada após fechar manualmente

---

## 🖥️ Dashboard

- **Top 20 market cap** (CoinGecko) validado na Lighter, com sparkline 7d e preço ao vivo.
- **Gráfico** com candles, **linha do Supertrend** (verde/vermelha), marcadores de BUY/SELL/DCA/fechamento e linhas de preço médio, TP, SL e próxima DCA.
- **Controles**: Iniciar (modal com ambiente e ativos), Parar (mantém posições) e **Panic** (fecha tudo a mercado).
- **Posições abertas**: Fechar (ordem a mercado) e **Trocar ativo**; lista rolável com PnL, TP/SL, DCA e progresso.
- **Ativos do robô**: adicionar/remover ativos com o robô rodando.
- **Configurações** (⚙): estratégia, indicador de tendência, timeframe, DCA, trailing e risco.
- **Backtest**: símbolo atual ou **Top 20** com métricas e curva de capital.

---

## ⚙️ Autostart no PC (systemd --user)

O repositório inclui `deploy/matutrade.service` e `deploy/README.md`:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/matutrade.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now matutrade
loginctl enable-linger "$USER"     # sobe no boot sem login
```

Com `LIGHTER_AUTO_START=true`, o robô começa a operar automaticamente após o boot.

```bash
systemctl --user status matutrade
journalctl --user -u matutrade -f
systemctl --user restart matutrade
```

---

## 🔌 API

```
GET  /api/health | /api/status | /api/state | /api/markets | /api/candles
GET  /api/deals | /api/trades | /api/equity | /api/logs | /api/config
PUT  /api/config
POST /api/bot/start | /api/bot/stop | /api/bot/panic | /api/risk/reset
POST /api/backtest | /api/backtest/portfolio
POST /api/deals/{symbol}/close
POST /api/bot/symbols                    { add:[...], remove:[...], close_removed:bool }
POST /api/bot/limits                     { max_open_deals:int }
GET  /api/positions/external | POST /api/positions/{symbol}/close
WS   /ws                                 (snapshots, logs e eventos)
```

---

## 🧱 Arquitetura

```
lighter_bot/
  api.py            FastAPI + WebSocket + dashboard (porta 8100)
  broker.py         LighterBroker (lighter-sdk: ordens assinadas, reduceOnly, leverage)
  public.py         dados públicos (candles, mercados, tickers)
  feed.py           WebSocket market_stats + fallback REST
  engine.py         LighterEngine (herda o motor, troca só a corretora)
  settings.py       LIGHTER_* / .env
  run.py            entrypoint
backend/            motor compartilhado
  engine/strategy.py   matemática pura do martingale
  engine/risk.py       limites, cooldowns, halt
  engine/bot.py        orquestrador (base)
  engine/backtest.py   simulação sobre candles
  market/trend.py      Supertrend, EMA, MACD, ADX, Ichimoku, Donchian
  market/indicators.py EMA/RSI/ATR/MACD/ADX/Supertrend
  models.py / store.py / settings.py
frontend/           dashboard (HTML/CSS/JS + lightweight-charts)
tests/              53 testes
deploy/             serviço systemd + instruções
```

---

## 📊 Backtest

- **Dashboard:** botão **Backtest** (símbolo atual) ou **Top 20** (carteira) — usa candles da Lighter e aplica taxa/slippage.
- **API:** `POST /api/backtest/portfolio` com `{ "interval": "60", "candles": 300 }`.
- Também há o backtest por símbolo: `POST /api/backtest`.

---

## 🧪 Testes

```bash
.venv/bin/python -m pytest tests -q     # 53 testes
```

---

## 🔒 Segurança

- O `.env` **nunca** é versionado (está no `.gitignore`). Nunca compartilhe a private key da API.
- O dashboard escuta apenas em `127.0.0.1` — não exponha sem autenticação.
- A API key precisa apenas de permissão de **trade** (sem saque).
- Comece em **paper**, valide no backtest e depois use **live** com pouco capital.
- A testnet pode estar indisponível (502); a mainnet está operacional.

---

## ⚠️ Aviso

Trading de criptomoedas envolve risco elevado, incluindo perda total do capital. Martingale/DCA pode acumular posições rapidamente em tendências adversas. Este software é fornecido **como está**, para fins educacionais — use por sua conta e risco.
