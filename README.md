# Bot de análise — Bolsa + Cripto (IA local, paper trading)

Simula operações (sem dinheiro real) combinando:
- **10 "mestres"** — regras inspiradas nos princípios públicos de Buffett, Graham, Lynch, Barsi, O'Neil, Dalio, Paul Tudor Jones, Saylor, Cathie Wood e Raoul Pal (`bot/strategies.py`)
- **Indicadores** — médias 50/200, RSI, MACD, volatilidade, drawdown (`bot/indicators.py`)
- **Notícias** — Google News RSS, analisadas pelo **Llama local via Ollama** (`bot/news.py`, `bot/llm.py`)
- **Gestão de risco** — limite por posição, stop loss, take profit, taxas (`config.yaml`)
- Tudo registrado em SQLite (`simulacao.db`): operações, patrimônio e o sinal de cada mestre

## Instalação
```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
ollama pull llama3.1:8b
```

## Uso
```bash
python main.py ciclo       # uma rodada
python main.py loop        # contínuo (intervalo em config.yaml)
python main.py relatorio   # desempenho e ranking dos mestres
```

## Backtest (rode isto primeiro)
```bash
python main.py backtest cripto      # ou: acoes | tudo
python main.py backtest tudo --sintetico   # preços falsos, só para testar o código
```
- Tudo em **R$**: ativos em dólar convertidos pela PTAX; caixa rende **CDI** (dados do Banco Central).
- **Sem olhar o futuro:** decisão no fechamento de D, execução no fechamento de D+1; custos cobrados em cada troca.
- **Walk-forward:** a cada ano, escolhe os parâmetros com melhor Sharpe nos 3 anos anteriores e aplica no ano seguinte. Só esse resultado vale.
- As linhas `(retrospecto)` mostram o melhor parâmetro escolhido olhando o período todo. Se ficarem muito acima do walk-forward, a estratégia está decorando o passado.
- Estratégias (`bot/estrategias_bt.py`): `igual` (referência), `tendencia`, `momentum`, `risco_paridade`, `combinado`.
- Saída: tabela no terminal, `resultados/backtest_<universo>.png` e `.csv`.

**Como ler:** uma estratégia só presta se tiver Sharpe e queda máxima melhores que `igual` e que as referências (Ibovespa, S&P, BTC parado), e se o retorno ficar bem acima do CDI.

## Fundamentos da CVM (point-in-time)
```bash
python main.py cvm                  # baixa e processa balanços anuais (DFP) e trimestrais (ITR) desde 2010 — demora na 1ª vez
python main.py fundamentos PETR4.SA # mostra P/L, P/VP, ROE e DY históricos: confira com Status Invest/Fundamentus
python main.py backtest b3          # backtest com ~36 ações da B3, incluindo as estratégias de fundamentos
```
- Fonte: dados abertos da CVM (`bot/cvm.py`). Cada balanço só vale a partir da **data em que foi entregue** à CVM.
- Lucro, receita, EBIT e dividendos sempre nos **últimos 12 meses**, atualizados a cada ITR: acumulado do ano + ano anterior completo − mesmo período do ano anterior.
- Múltiplos calculados com o preço **sem ajuste de desdobramento/bonificação**, compatível com o nº de ações da época.
- Estratégias novas: `graham`, `buffett`, `barsi`, `lynch`, `greenblatt` (fórmula mágica), cada uma com e sem filtro de tendência.
- Ticker → CNPJ automático via Formulário Cadastral; se faltar algum, adicione em `cvm.cnpj_manual` no `config.yaml`.
- No modo ao vivo, as ações da B3 também passam a usar os balanços da CVM.
- Testes: `python -m pytest tests`

## Limitações conhecidas
- No modo ao vivo (`ciclo`/`loop`), ativos em BRL e USD ainda somam sem conversão de câmbio (o backtest já converte).
- O backtest ainda não desconta imposto de renda.
- Units (ex.: TAEE11, KLBN11) ficam de fora: o nº de ações da CVM não bate com a cotação da unit.
- A lista atual de ativos tem viés de sobrevivência: são empresas que deram certo até hoje.
- Fundamentos vêm do Yahoo e às vezes faltam; o mestre então fica neutro.
- 3 meses de simulação é pouco para provar estratégia — compare sempre com o benchmark (Ibovespa / BTC parado).
