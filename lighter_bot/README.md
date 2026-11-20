# MatuTrade — Robô Lighter

Implementação **independente** do robô na **Lighter** (zk DEX de perpétuos), sem alterar
nenhum arquivo do robô da Bybit. O motor de estratégia/risco é o mesmo (importado do
`backend/`), mas a corretora, o feed, o banco e a configuração são próprios:

| Item | Bybit (original) | Lighter (este pacote) |
|---|---|---|
| Código da corretora | `backend/exchange/bybit.py` | `lighter_bot/broker.py` |
| Dados | `backend/exchange/public.py` | `lighter_bot/public.py` |
| Preços | `backend/market/feed.py` (Bybit WS) | `lighter_bot/feed.py` (Lighter WS) |
| Motor | `backend/engine/bot.py` | `lighter_bot/engine.py` (subclasse) |
| Banco | `data/bot.db` | `data/lighter.db` |
| Config | `config.yaml` | `lighter_bot/lighter_config.yaml` |
| Porta | 8000 | **8100** |

## 1) Instalar

```bash
cd /caminho/Robo_DCA
source .venv/bin/activate
pip install -r lighter_bot/requirements.txt
```

## 2) Criar a API key na Lighter

1. Acesse <https://app.lighter.xyz> (ou testnet: <https://testnet.app.lighter.xyz>), conecte a carteira e deposite **USDC**.
2. Anote o **Account Index** (aparece no perfil/URL da conta).
3. Vá em **API Keys** → criar chave → anote o **API Key Index** e a **Private Key** (hex).
4. No `.env` da raiz (ou variáveis de ambiente):

```env
LIGHTER_PRIVATE_KEY=0x...        # private key da API key (não é a da carteira L1)
LIGHTER_ACCOUNT_INDEX=12345
LIGHTER_API_KEY_INDEX=4
LIGHTER_NETWORK=mainnet          # mainnet | testnet
LIGHTER_DB_PATH=/caminho/Robo_DCA/data/lighter.db
HOST=127.0.0.1
PORT=8100
```

> **Atenção:** essas chaves permitem operar a conta. Nunca compartilhe o `.env`.

## 3) Rodar

```bash
python -m lighter_bot.run
# ➜ http://127.0.0.1:8100
```

O dashboard é o **mesmo frontend** do robô Bybit (arquivos compartilhados, somente leitura).

## 4) Paper x Mainnet

- **Paper** (padrão): simula com preços reais da Lighter, sem enviar ordens.
- **Live**: envia ordens reais. Selecione **Live** no modal de início.
- **Demo** é tratado como **paper** por segurança (não envia ordens).

## 5) Limites e características da Lighter

| Item | Valor |
|---|---|
| Taxas | **0,00% maker / 0,00% taker** (conta padrão) |
| Ordem mínima | **$10** de notional |
| Mercados | ~245 perpétuos (cripto, ações/RWA) |
| Rate limit | 60 req/min (conta padrão) → o robô usa WebSocket para preços |
| Testnet | `testnet.zklighter.elliot.ai` (API pode ficar indisponível) |
| Dados | Candles REST `/api/v1/candles` + WS `market_stats` |
| Ordens | Transações assinadas via `lighter-sdk` (não é HMAC) |

## 6) Segurança e riscos

- DEX: liquidez, latência, funding e risco de contrato — valide em paper/demo antes de capital real.
- O robô envia **ordens a mercado** (taker) com preço de pior caso (slippage) e `reduceOnly` no fechamento.
- A reconciliação de posições consulta `/api/v1/account`; se divergir, o painel mostra **posições externas**.
- O banco e a config são separados: nada aqui altera o robô da Bybit.
