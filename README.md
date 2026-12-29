# KuCoin Spot — Compra em Lote

Painel web **self-hosted** para comprar uma cesta de criptomoedas no **spot
USDT da KuCoin**, de forma manual (selecionando os ativos) ou automática
**uma vez por mês**. Projeto de portfólio de
[Rafael Maturino](https://github.com/rafaelmaturino), analista de
telecomunicações em transição para desenvolvimento, com foco em automação,
APIs e segurança operacional.

> **Aviso importante:** por padrão o sistema aponta para a **mainnet** da
> KuCoin. Com chaves de API configuradas, clicar em *Comprar agora* (ou
> ativar a compra automática) **compra de verdade, com dinheiro real**.
> A compra automática mensal vem **desligada** e sem ativos selecionados.
> Sem chaves, o dashboard abre normalmente, mas a compra fica bloqueada.
> **Não é recomendação de investimento.** Criptomoedas são voláteis e você
> pode perder o valor aplicado.

## O que ele faz

- **Ativos**: top 20 por valor de mercado (CoinGecko), sem stablecoins e sem
  ativos lastreados em ouro, filtrados pelos pares `-USDT` disponíveis na
  KuCoin Spot, com o valor mínimo de compra de cada um.
- **Compra manual**: selecione os ativos, informe o valor em USDT por ativo
  e clique em *Comprar agora*. Cada ativo recebe uma ordem a mercado,
  respeitando o mínimo da corretora (quantidade e valor mínimo).
- **Compra automática**: ative no painel, escolha o dia do mês (1–28), o
  valor por ativo e os ativos; o sistema compra uma vez por mês, enquanto o
  dashboard estiver rodando. Vem desligada por padrão.
- **Carteira**: patrimônio, USDT disponível e posições do lado spot.
- **Histórico**: últimas compras manuais/automáticas, com ordens e falhas,
  salvo localmente em `data/spot_history.jsonl`.

Não é um motor de trading: sem alavancagem, short, deals ou venda
automática. Ele só compra a cesta que você configurar.

## Como rodar

Requer Python 3.11+.

```bash
git clone https://github.com/rafaelmaturino/kucoin-compra-em-lote.git
cd kucoin-compra-em-lote
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edite o .env e preencha suas chaves da KuCoin (veja abaixo)
python -m kucoin_spot_bot.run
```

Abra <http://127.0.0.1:8103> no navegador.

Sem preencher as chaves, o painel sobe mesmo assim para você conhecer a
interface e ver os ativos/preços públicos — só a compra e o saldo ficam
indisponíveis.

## Configuração (`.env`)

| Variável | Descrição |
| --- | --- |
| `KUCOIN_API_KEY` | chave de API da KuCoin (somente permissão **Spot/Trade**) |
| `KUCOIN_API_SECRET` | segredo da chave |
| `KUCOIN_API_PASSPHRASE` | passphrase definida ao criar a chave |
| `KUCOIN_SPOT_PORT` | porta do painel (padrão `8103`) |
| `KUCOIN_SPOT_HOST` | endereço de escuta (padrão `127.0.0.1`) |
| `KUCOIN_SPOT_NETWORK` | `mainnet` (padrão) ou `sandbox` |
| `KUCOIN_SPOT_QUOTE` | moeda de cotação (padrão `USDT`) |

Segurança das chaves:

- crie a chave **somente com permissão Spot/Trade, sem permissão de saque**;
- ative o **IP whitelist** com o IP da sua casa, se possível;
- as chaves ficam só no seu `.env` local — nunca cole em chat, issue,
  commit ou formulário web. O `.env` já está no `.gitignore`;
- o painel escuta só em `127.0.0.1` por padrão. Não exponha na internet
  sem uma camada de autenticação/HTTPS na frente: quem acessa o painel pode
  mandar comprar.

## API

- `GET /api/health` · `GET /api/markets` · `GET /api/balances`
- `POST /api/buy` `{symbols: [...], amount_usd: 10}`
- `GET/PUT /api/auto` `{enabled, day, amount_usd, symbols}`
- `GET /api/history`

## Arquitetura

```text
Navegador (localhost:8103)
        │
        ▼
FastAPI (kucoin_spot_bot/api.py)
        ├── public.py   REST público da KuCoin Spot (preços, mínimos)
        ├── broker.py   conta e ordens a mercado (assinatura HMAC)
        ├── sizing.py   quantidade válida respeitando os mínimos
        └── backend/    suporte mínimo: settings, tipos de exchange,
                        ranking CoinGecko (top 20 por market cap)
```

Stack: Python, FastAPI, httpx, pydantic-settings e JavaScript puro na
interface (sem build). Estado local em arquivos JSON dentro de `data/`
(fora do Git): `spot_auto.json` (regra mensal) e `spot_history.jsonl`
(histórico).

## Testes

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

Os testes usam HTTP falso (sem rede e sem chaves): conversão de símbolos,
mínimos de compra, assinatura das requisições, saldo insuficiente e o
comportamento da compra em lote.

## Licença

MIT — veja [LICENSE](LICENSE).
