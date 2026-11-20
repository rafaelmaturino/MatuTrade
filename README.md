# 🤖 MatuTrade — Robô Lighter

Robô de **Martingale / DCA** profissional rodando na **Lighter** (perpétuos, mainnet), com dashboard local, gestão de risco, backtest integrado e **autostart no PC**.

> ⚠️ O robô da Bybit foi **removido**. O bot ativo é o **MatuTrade/Lighter** — veja [`lighter_bot/README.md`](lighter_bot/README.md) para instalação, chaves e operação.

![dashboard](docs/dashboard.png)

---

## ✨ Recursos

| Categoria | Recursos |
|---|---|
| **Estratégia** | Ordem base + ordens de segurança (DCA) com desvio e volume escalonados, TP sobre preço médio, TP scale, stop loss, **trailing take profit**, cooldown |
| **Entradas** | Imediata, **RSI** (reversão) ou **EMA** (tendência), sobre candles fechados |
| **Risco** | Exposição máxima, perda diária, drawdown máximo, perdas consecutivas, cooldown pós-loss, trava automática (halt) |
| **Execução** | Ordens a mercado, arredondamento por *qty step* / *tick size*, validação de notional mínimo, retries com backoff, sincronização de relógio |
| **Gestão ao vivo** | **Fechar posição individual**, **trocar ativo** (fecha + remove + abre seletor), adicionar/remover ativos com o robô rodando, ajuste do limite de posições em tempo real |
| **Dados** | WebSocket público da Bybit (tickers) com **fallback REST**, candles REST, top 20 por market cap via CoinGecko |
| **Dashboard** | Candlestick + EMA50/200, marcadores de trades, linhas de TP/SL/DCA, curva de capital, tabela de deals, log ao vivo, KPIs, controles Start/Stop/**Panic** |
| **Persistência** | SQLite (deals, trades, equity, risco) **separado por modo** (paper/demo/live) + `config.yaml` editável pelo dashboard |
| **Conciliação** | Valida posição real antes/depois de ordens, trata `110017` (posição zerada), usa `closed-pnl` da Bybit, ajusta qty ao tamanho real, detecta modo *hedge* e lista **posições externas** |
| **Qualidade** | 18 testes unitários, backtest determinístico, tipagem Pyright, logs estruturados |

---

## 🚀 Início rápido

```bash
# 1) dependências
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2) configuração
cp .env.example .env
# edite .env (veja abaixo)

# 3) rodar
python run.py
# ➜ http://127.0.0.1:8000
```

> **Paper mode é o padrão** (`BYBIT_MODE=paper`) e funciona **sem chaves de API** — usa dados reais da Bybit e simula execução com taxa taker e slippage.

---

## 🔑 Testando na DEMO da Bybit

1. Acesse <https://www.bybit.com> → **Demo Trading** (canto superior direito).
2. No ambiente demo, vá em **API Management** e crie uma chave com permissões **Read + Trade** (não precisa de Withdraw).
3. Preencha o `.env`:

```env
BYBIT_MODE=demo
BYBIT_API_KEY=sua_chave_demo
BYBIT_API_SECRET=seu_secret_demo
```

4. Reinicie e, no dashboard, clique em **Iniciar → Demo Bybit**.

| Modo | Endpoint | Chaves |
|---|---|---|
| `paper` | dados de mercado reais, execução simulada | não |
| `demo` | `https://api-demo.bybit.com` | chaves **da demo** |
| `testnet` | `https://api-testnet.bybit.com` | chaves do testnet |
| `live` | `https://api.bybit.com` | chaves reais ⚠️ |

---

## 📐 A matemática da estratégia

Para cada símbolo abre-se **um deal** (long ou short):

```
Ordem base:      notional BO  →  qty0 = BO / preço
Ordem de segurança i (1..N):
    desvio_i = price_deviation_pct × deviation_scale^(i-1)
    gatilho_i = último_fill × (1 ∓ desvio_i/100)      (∓ = long/short)
    volume_i  = safety_order_usd × safety_order_scale^(i-1)

Preço médio = Σ(preço × qty) / Σ(qty)
Take profit  = preço_médio × (1 ± TP%/100)    TP% = TP_base × tp_scale^(ordens preenchidas)
Stop loss    = preço_médio × (1 ∓ SL%/100)
```

Exemplo (`BO=$100`, `SO=$100`, `scale=1.6`, `desvio=1.5%`, `desvio_scale=1.2`):

| Ordem | Gatilho | Volume | Notional acumulado |
|---|---|---|---|
| Base | — | $100 | $100 |
| SO 1 | −1.50% | $100 | $200 |
| SO 2 | −1.80% | $160 | $360 |
| SO 3 | −2.16% | $256 | $616 |
| SO 4 | −2.59% | $410 | $1.026 |
| SO 5 | −3.11% | $655 | $1.681 |

**Trailing TP**: ao atingir `trailing_activation_pct`, o alvo fixo é substituído por um stop móvel a `trailing_deviation_pct` do extremo — o lucro é realizado no recuo.

---

## 🖥️ Dashboard

- **Top 20 market cap** (CoinGecko) validado contra os perpétuos USDT da Bybit, com sparkline 7d e preço ao vivo.
- **Gráfico** com candles, EMA50/200, marcadores de BUY/SELL/DCA/fechamento e linhas de preço médio, TP, SL e próxima DCA.
- **Controles**: `Iniciar` (modal com ambiente, ativos e limite de posições), `Parar` (mantém posições) e `Panic` (fecha tudo a mercado).
- **Posições abertas**: cada card tem **Fechar** (ordem a mercado) e **Trocar ativo** (fecha, remove do robô e abre o seletor de substituto).
- **Ativos do robô**: chips com os ativos em execução — `×` remove (fechando a posição se existir) e `+` adiciona novos ativos do top 20 sem reiniciar o robô.
- **Lista rolável**: as posições abertas têm barra de rolagem própria (altura limitada) e mantêm a posição do scroll durante as atualizações em tempo real.
- **Configurações** (drawer): todos os parâmetros da estratégia e do risco, com prévia do notional máximo.
- **Backtest** com métricas (retorno, PF, win rate, drawdown) e curva de capital.

### Atalhos de API

```
GET  /api/health | /api/status | /api/state | /api/markets | /api/candles
GET  /api/deals | /api/trades | /api/equity | /api/logs | /api/config
PUT  /api/config
POST /api/bot/start | /api/bot/stop | /api/bot/panic | /api/risk/reset | /api/backtest
POST /api/deals/{symbol}/close          fecha UMA posição a mercado
GET  /api/positions/external            posições na Bybit fora do robô
POST /api/positions/{symbol}/close      fecha UMA posição externa
POST /api/bot/symbols                   { add:[...], remove:[...], close_removed:bool }
POST /api/bot/limits                    { max_open_deals: int }
WS   /ws                                (snapshots, logs, eventos em tempo real)
```

### Fechar e trocar posições

1. **Fechar uma posição**: no card da posição, clique em **Fechar** → ordem a mercado + cooldown de 60s (`manual_close_cooldown_sec`) para não reentrar na hora.
2. **Trocar por outro ativo**: clique em **Trocar ativo** → fecha a posição, remove o ativo e abre o seletor; escolha o substituto e confirme.
3. **Adicionar sem fechar**: no card **Ativos do robô**, clique em **+** e selecione novos ativos (ou use **Gerenciar**).

> **Por que nem todos os ativos abrem posição ao mesmo tempo?**
> Existe o limite `max_open_deals` (padrão **5**). Com 20 ativos selecionados, os 5 primeiros que derem sinal abrem; os demais entram conforme as posições fecharem. Ajuste o limite no modal de início/adicionar (ou `POST /api/bot/limits`) — respeitando também `max_exposure_pct`.

---

## 🧱 Arquitetura

```
backend/
  api.py                 FastAPI + WebSocket + estáticos
  models.py              schemas (StrategyConfig, Deal, Snapshot…)
  settings.py            env/.env + config.yaml
  store.py               SQLite (deals, trades, equity, kv)
  exchange/
    public.py            Bybit V5 público (tickers, klines, instruments)
    bybit.py             Bybit V5 autenticado (demo/testnet/live)
    paper.py             broker simulado (fees + slippage)
    base.py              interface Broker
  market/
    feed.py              WS de preços + fallback REST
    coingecko.py         top 20 market cap → símbolos Bybit
    indicators.py        EMA / RSI / ATR
  engine/
    strategy.py          matemática pura do martingale (testável)
    risk.py              limites, cooldowns, halt
    bot.py               orquestrador (tick loop)
    backtest.py          simulação sobre candles
frontend/
  index.html · styles.css · app.js
tests/                   18 testes (estratégia, risco)
```

**Loop de execução (1 s):** atualiza preços → avalia stops/alvos/DCA → abre novos deals → atualiza risco → publica snapshot via WebSocket.

### Robustez de execução (demo/live)

O motor foi blindado contra os cenários mais comuns de divergência entre o robô e a corretora:

| Cenário | Comportamento |
|---|---|
| `110017 position is zero` ao fechar | **Reconcilia na hora**: confirma que a posição não existe, lê o PnL real em `/v5/position/closed-pnl` e encerra o deal localmente (sem 5 tentativas nem travar o ativo) |
| Posição fechada manualmente / TP externo | Varredura a cada 20s detecta e reconcilia (`position_zero`) |
| Ordem de abertura aceita mas sem posição | Confirma `size > 0` na corretora; se não houver, **não registra deal fantasma** |
| Quantidade divergente | Fechamento usa o **tamanho real** da posição (clamp), nunca `reduceOnly` maior que a posição |
| Conta em **hedge mode** | Detecta automaticamente e envia `positionIdx` correto (1 = long, 2 = short) |
| Posição órfã (aberta fora do robô) | Aparece na UI em **Posições abertas → posições na Bybit fora do robô**, com botão **Fechar**; a abertura de novo deal no mesmo ativo é bloqueada para não misturar posições |
| Estado de risco corrompido | Risco/equity/stats são **separados por modo** e o pico inconsistente é resetado com aviso |

> Se uma posição antiga (de antes da correção) continuar aberta na Bybit, ela será listada como **externa** ao iniciar o modo demo — basta fechar pelo painel.

---

## 🛡️ Segurança e boas práticas

- Bind padrão em `127.0.0.1` — não exponha o dashboard na internet sem autenticação.
- Comece com **paper**, valide o plano no **backtest** e só depois use **demo**; `live` exige consciência do risco.
- Martingale **aumenta posição em queda** — o stop loss e o `max_exposure_pct` são sua proteção. Nunca desligue ambos.
- Chaves da demo **não funcionam** na live (e vice-versa).
- O estado empaper é persistido: deals abertos são restaurados após reiniciar o servidor.

---

## 🔧 Se os botões não responderem

1. **Reinicie o servidor** (`python run.py`) — alterações no backend só valem após reiniciar.
2. **Recarregue o navegador** com `Ctrl+Shift+R` (o app já envia `Cache-Control: no-cache` e usa `?v=` nos assets).
3. Confira a versão no topo (`v1.2.0`) — se estiver diferente, o navegador está com código antigo.
4. Os logs de erro aparecem no painel **Log de execução** e como *toast* no canto.

---

## 📊 Backtest de carteira (top 20 simultâneos)

O backtest de carteira usa **capital e risco compartilhados** entre os 20 pares (posições simultâneas, exposição, DD e limite diário), igual ao motor ao vivo.

```bash
# 20 pares, 15m, 3000 candles (~31 dias) — usa o config.yaml atual
python backtest.py

# variações
python backtest.py --interval 60 --candles 2000
python backtest.py --symbols BTCUSDT ETHUSDT SOLUSDT
python backtest.py --max-deals 5          # simula outro limite de posições
python backtest.py --interval 60 --candles 9000 --entry trend --trailing --dca 3 --tp 50 \
                   --trail-activation 0.8 --trail-deviation 0.4   # 1 ano, tendência + trailing
python backtest.py --json > resultado.json
```

No dashboard: **⚙ → Top 20** executa a carteira e mostra métricas, PnL por ativo e curva de capital.
API: `POST /api/backtest/portfolio` com `{ "interval": "15", "candles": 3000, "symbols": [...] }`.

> Preencha com taxa taker (0,055%) e slippage (2 bps). Quando SL e TP são atingidos no mesmo candle, o SL tem prioridade (cenário conservador).

## 🧪 Testes

```bash
pytest -q          # 18 testes
```

---

## ⚠️ Aviso

Trading de criptomoedas envolve risco elevado, incluindo perda total do capital. Martingale/DCA pode acumular posições rapidamente em tendências adversas. Este software é fornecido **como está**, para fins educacionais — use por sua conta e risco, sempre começando em paper/demo.

---

Feito com FastAPI, lightweight-charts e Bybit V5 API.
