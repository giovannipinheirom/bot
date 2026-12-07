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

## Limitações conhecidas
- Ativos em BRL e USD somam na mesma carteira sem conversão de câmbio (próximo passo).
- Fundamentos vêm do Yahoo e às vezes faltam; o mestre então fica neutro.
- 3 meses de simulação é pouco para provar estratégia — compare sempre com o benchmark (Ibovespa / BTC parado).
