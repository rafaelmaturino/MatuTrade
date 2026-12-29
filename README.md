# MatuTrade — Robô de trading na Lighter (Supertrend + DCA/Martingale)

Robô de trading automatizado para contratos perpétuos na **[Lighter](https://app.lighter.xyz)**, com dashboard web local em tempo real, gestão de risco, backtest integrado e modo paper. A entrada padrão segue o **Supertrend** (comprado em tendência de alta, vendido em tendência de baixa) e a posição é gerenciada com ordens de segurança em escala (DCA/Martingale), take profit sobre o preço médio, trailing take profit e stop loss.

![Dashboard do MatuTrade](docs/dashboard.png)

> **Estado do projeto:** esta é a geração de **novembro de 2026** do MatuTrade, focada em um único robô na Lighter. O projeto evoluiu depois para uma plataforma multi-tenant privada; este repositório fica como registro/portfólio da geração original e não recebe mais funcionalidades.

---

## Como funciona

Para cada ativo o robô abre no máximo **um deal** (long ou short):

1. **Sinal de entrada** — calculado sobre candles fechados (padrão: 1h). O indicador padrão é o **Supertrend (ATR 10 × 3)**: tendência de alta abre long, tendência de baixa abre short, sem tendência o robô aguarda. Também estão disponíveis EMA 50/200, MACD, ADX/DI, Ichimoku, Donchian, RSI e entrada imediata.
2. **Ordem base** — notional configurável (padrão US$ 10) com alavancagem configurável (padrão 10x).
3. **Ordens de segurança (DCA)** — se o preço andar contra a posição, novas ordens entram com desvio e volume escalonados:

   ```
   desvio_i  = price_deviation_pct × deviation_scale^(i-1)
   gatilho_i = último_fill × (1 ∓ desvio_i/100)     (∓ = long/short)
   volume_i  = safety_order_usd × safety_order_scale^(i-1)
   ```

4. **Saída** — take profit sobre o preço médio da posição, com **trailing take profit** (ao atingir a ativação, o alvo vira um stop móvel que realiza o lucro no recuo), stop loss opcional, fechamento manual pelo painel e botão **Panic** (fecha tudo a mercado).
5. **Conciliação** — antes e depois de cada ordem o robô confere a posição real na corretora, adota o preço médio real (`avg_entry_price`), detecta posições abertas fora do robô e evita ordens duplicadas.

### Gestão de risco

Limites configuráveis em `lighter_bot/lighter_config.yaml` (editável também pelo painel):

- `max_open_deals` — posições simultâneas
- `max_exposure_pct` — notional total em relação ao equity
- `max_daily_loss_pct` — perda diária máxima
- `max_drawdown_pct` — drawdown máximo
- `max_consecutive_losses` — travamento (halt) após N perdas seguidas
- `cooldown_after_loss_sec` / `manual_close_cooldown_sec` — pausas após loss e após fechamento manual

Ao atingir um limite, o robô para de abrir novos deals até ser liberado pelo painel (`POST /api/risk/reset`).

### Dados e execução

- Candles via REST e preços via **WebSocket** (`market_stats`) da Lighter, com fallback REST.
- Lista de ativos a partir do **top 20 por market cap** (CoinGecko), validada contra os mercados da Lighter.
- Ordens como transações assinadas via `lighter-sdk` (não é HMAC), a mercado com preço de pior caso (slippage configurável em bps) e `reduceOnly` nos fechamentos.
- Persistência em SQLite próprio e configuração em YAML.

---

## Dashboard

Painel local (HTML/CSS/JS + lightweight-charts) servido pelo próprio robô:

- Gráfico de candles com a **linha do Supertrend**, marcadores de entrada/DCA/fechamento e linhas de preço médio, TP, SL e próxima ordem de segurança.
- Curva de capital, KPIs (equity, PnL, win rate, drawdown), deals abertos e histórico, painel de risco e log de execução em tempo real (WebSocket).
- Controles: iniciar (paper ou live, escolhendo os ativos), parar mantendo posições, **Panic**, fechar/trocar ativo, adicionar/remover ativos com o robô rodando e editar a configuração.
- **Backtest** do ativo atual ou da carteira top 20, com métricas e curva de capital, aplicando taxa e slippage sobre candles da Lighter.

> ⚠️ O dashboard e a API **não têm autenticação** — foram feitos para rodar só em `127.0.0.1`. Não exponha a porta na rede/internet sem colocar autenticação na frente.

---

## Instalação

Requer Python 3.11+ (recomendado) e acesso à Lighter.

```bash
git clone https://github.com/rafaelmaturino/MatuTrade.git
cd MatuTrade

python3 -m venv .venv
.venv/bin/pip install -r lighter_bot/requirements.txt

cp .env.example .env   # preencha as chaves (veja abaixo)
.venv/bin/python -m lighter_bot.run
# painel em http://127.0.0.1:8100
```

Sem chaves, o robô roda em modo **paper** (simulação com saldo fictício): basta selecionar **Paper** ao iniciar pelo painel. Ordens reais (**live**) exigem as chaves da Lighter.

### Configurando as chaves da Lighter

1. Acesse <https://app.lighter.xyz>, conecte a carteira e deposite USDC.
2. Anote o **Account Index** da conta.
3. Em **API Keys**, crie uma chave e anote o **API Key Index** (use 4 ou mais; 0–3 são reservados ao app) e a **private key** da API key (hex, começa com `0x`, exibida uma única vez). Não é a chave da sua carteira.
4. Preencha o `.env` (nunca versione esse arquivo — ele já está no `.gitignore`):

```env
LIGHTER_PRIVATE_KEY=          # private key da API key
LIGHTER_ACCOUNT_INDEX=        # índice da conta
LIGHTER_API_KEY_INDEX=4       # índice da API key
LIGHTER_NETWORK=mainnet       # mainnet | testnet
LIGHTER_HOST=127.0.0.1
LIGHTER_PORT=8100
LIGHTER_AUTO_START=false      # true = começa a operar ao subir o processo
LIGHTER_SYMBOLS=BTCUSDT       # ativos do autostart, separados por vírgula
LIGHTER_LIVE_SLIPPAGE_BPS=10  # folga do preço de pior caso nas ordens
```

A estratégia (ordem base, DCA, TP/SL, trailing, indicador, timeframe) e os limites de risco ficam em `lighter_bot/lighter_config.yaml` e podem ser ajustados pelo painel.

### Rodando como serviço (systemd --user)

O repositório inclui um exemplo em `deploy/`:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/matutrade.service ~/.config/systemd/user/
# ajuste WorkingDirectory/ExecStart para o caminho onde você clonou o projeto
systemctl --user daemon-reload
systemctl --user enable --now matutrade
loginctl enable-linger "$USER"   # opcional: sobe no boot sem login
```

Com `LIGHTER_AUTO_START=true`, o robô já começa a operar ao subir — use com cautela.

### Testes

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest tests -q
```

A suíte cobre a matemática da estratégia, indicadores (incl. Supertrend), gestão de risco, execução e os adaptadores da Lighter.

---

## Arquitetura

```
lighter_bot/            robô Lighter (ponto de entrada)
  run.py                entrypoint
  api.py                FastAPI + WebSocket + dashboard (porta 8100)
  broker.py             ordens assinadas via lighter-sdk (reduceOnly, alavancagem)
  public.py             dados públicos (candles, mercados, tickers)
  feed.py               WebSocket de preços + fallback REST
  engine.py             motor do robô ligado à Lighter
  settings.py           configuração via .env (LIGHTER_*)
  lighter_config.yaml   estratégia e risco
backend/                motor compartilhado
  engine/strategy.py    matemática do DCA/Martingale
  engine/risk.py        limites, cooldowns e halt
  engine/bot.py         orquestrador de deals
  engine/backtest.py    simulação sobre candles
  market/               indicadores (Supertrend, EMA, MACD, ADX, Ichimoku,
                        Donchian, RSI, ATR), feed e top 20 (CoinGecko)
  exchange/             adaptadores (paper, público e legado Bybit)
  models.py, store.py   modelos e persistência SQLite
frontend/               dashboard (HTML/CSS/JS)
tests/                  testes automatizados (pytest)
deploy/                 exemplo de serviço systemd
docs/                   imagem do dashboard
```

Principais endpoints da API local: `GET /api/status`, `/api/state`, `/api/markets`, `/api/candles`, `/api/deals`, `/api/trades`, `/api/equity`, `/api/logs`, `/api/config`; `PUT /api/config`; `POST /api/bot/start|stop|panic`, `/api/backtest`, `/api/backtest/portfolio`, `/api/deals/{symbol}/close`, `/api/risk/reset`; WebSocket em `/ws`.

---

## Riscos — leia antes de usar

- **Trading automatizado pode perder todo o capital.** Perpétuos com alavancagem amplificam perdas e podem liquidar a posição.
- **Martingale/DCA acumula posição contra a tendência.** Em um movimento adverso prolongado, as ordens de segurança aumentam a exposição rapidamente; os limites de risco reduzem, mas não eliminam esse risco.
- Backtest e paper **não garantem** resultado futuro: slippage, liquidez, taxas, falhas de rede/API e diferenças de execução mudam o resultado real.
- Comece em **paper**, valide a configuração e, se for para live, use capital pequeno que você pode perder. Nunca compartilhe a private key da API e prefira uma chave só com permissão de trade.
- Este software é fornecido **como está**, para fins educacionais e de portfólio, sem qualquer promessa de lucro. Use por sua conta e risco.

## Licença

Este repositório ainda **não tem arquivo de licença** — ou seja, por padrão todos os direitos ficam reservados ao autor. Se quiser reutilizar o código, abra uma issue para combinar.
