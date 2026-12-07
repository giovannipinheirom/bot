# Bot de análise — Bolsa + Cripto (IA local, paper trading)

Simula operações (sem dinheiro real) combinando:
- **10 "mestres"** — regras inspiradas nos princípios públicos de Buffett, Graham, Lynch, Barsi, O'Neil, Dalio, Paul Tudor Jones, Saylor, Cathie Wood e Raoul Pal (`bot/strategies.py`)
- **Indicadores** — médias 50/200, RSI, MACD, volatilidade, drawdown (`bot/indicators.py`)
- **Notícias** — fatos relevantes da CVM, Google News (por nome da empresa), Yahoo e feeds de mercado, lidas pelo **Llama local via Ollama** (`bot/noticias.py`, `bot/llm.py`)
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
python main.py universo    # membros atuais de cada índice usados no ao vivo
python main.py calibrar    # mede o acerto histórico de cada mestre (ponto de partida do aprendizado)
```

## Terminal de operação (painel local)
Windows: **dois cliques em `iniciar_painel.bat`** (confere as dependências e abre http://localhost:8501).
Outros sistemas: `python -m streamlit run painel.py`.
- Barra de status (loop, último ciclo, universo, LLM, banco) e indicadores: patrimônio, resultado, caixa,
  exposição, queda máxima. Atualiza sozinha a cada 15 s.
- `[1] CARTEIRA` posições com P/L, peso, stop e distância até o stop; patrimônio e curva de queda.
  `[2] ORDENS` com filtros. `[3] SINAIS` voto de cada mestre, sinal e calibração dos pesos.
  `[4] UNIVERSO`. `[5] BACKTEST` métricas e curvas (log). `[6] LOG` saída do loop, ao vivo.
  `[7] APRENDIZADO` acerto e pesos. `[8] NOTÍCIAS` o que o LLM leu, com tipo, sentimento e resumo.
- O painel só **lê** o banco. Ciclo, loop e backtest rodam como processos `main.py` separados; o loop
  roda em segundo plano (continua com o navegador fechado) e grava em `dados/loop.log`.
- **Caixa rende CDI** (taxa diária do Banco Central, creditada a cada ciclo pelos dias úteis já fechados) e o
  painel compara o bot com o mesmo dinheiro 100% no CDI: indicador `VS CDI` e linha azul no gráfico de
  patrimônio. Se o bot fica abaixo dela, está correndo risco à toa. Valores brutos, sem imposto. Bancos antigos
  passam a medir a partir do 1º ciclo com esta versão (sem retroativo).
- Trava `dados/ciclo.lock`: nunca há dois ciclos ao mesmo tempo na mesma carteira (o botão de ciclo
  fica bloqueado com o loop ligado; trava de processo que morreu expira em 2 h).

## Aprendizado contínuo (o bot confere as próprias previsões)
1. **Diário:** todo dia o ciclo grava o voto de cada mestre, do LLM e o score final em cada ativo, com o preço.
2. **Correção:** depois de `aprendizado.horizonte_dias` (21), mede o **IC** de cada um: a correlação entre o voto e o
   retorno seguinte, comparando os ativos do mesmo mercado no mesmo dia (IC > 0 = o preferido rendeu mais).
3. **Histórico:** `python main.py calibrar [ibov|sp500|cripto]` (ou o botão no painel) refaz os votos dos mestres
   em cada fim de mês desde `backtest.inicio`, só com dados da época e o universo do índice da época, e mede o IC.
   Vira o ponto de partida dos pesos. O LLM não tem histórico honesto (o modelo já "leu" o futuro): só ao vivo.
   Nos EUA não há balanços históricos gratuitos: lá só os mestres de preço são medidos no histórico.
4. **Pesos por mercado:** `peso = base × clip(1 + IC confiável / 0,05, 0, 3)`. Pouca evidência quase não mexe;
   quem erra de forma consistente vai a zero; o histórico conta no máx. como 36 períodos, então com o tempo o
   desempenho ao vivo manda. Muda no máx. 10% por dia. Evidência contada em períodos independentes.
5. **Ordens:** cada compra/venda é conferida 21 dias depois (a compra bateu o mercado? a venda evitou perda?).
   Stops, take profit e limiares **não** mudam sozinhos: o painel mostra sugestões.
Painel: aba `[7] APRENDIZADO`. Desligar: `aprendizado.ativo: false`.

## Notícias (como o LLM lê)
- **Fontes:** documentos oficiais da CVM (fato relevante, comunicado ao mercado, resultados, proventos...) dos
  ativos da B3, pelo arquivo IPE do portal de dados abertos; Google News buscando pelo **nome** da empresa
  (não só pelo código); Yahoo para ações dos EUA; e feeds gerais (`noticias.feeds_gerais`) que citem um ativo
  pelo nome ou código. A CVM informa o **dia** da entrega, não a hora.
- **Memória:** cada notícia fica guardada (tabela `noticias`); o LLM lê cada uma **uma vez só** e reage só ao
  que é novo. O voto do ativo junta as notícias dos últimos `dias`, perdendo metade da força a cada
  `meia_vida_horas`. Se o Ollama cair, as notícias ficam na fila para o próximo ciclo.
- **Texto completo:** abre o link e lê o texto (até `max_caracteres`); PDFs da CVM via `pypdf`. Quando o link
  não abre (ex.: Google News sem redirecionamento), usa título e resumo.
- **Gatilho:** notícia nova da CVM ou de feed geral sobre um ativo do índice o coloca na análise do LLM no
  mesmo ciclo, mesmo com nota baixa dos mestres (até `max_gatilhos` por ciclo).
- **Tipo de evento:** o LLM classifica (resultado, dividendos, dívida, aquisição, processo, gestão, operacional,
  setor/macro, outro). O aprendizado mede, por mercado, se o ativo bateu o mercado depois de cada tipo e ajusta
  o peso do tipo (`llm:<tipo>`): tipo em que o LLM erra perde peso, até zero.
- Orçamento: até `max_por_ciclo` notícias novas lidas por ciclo. Configuração em `noticias:` no `config.yaml`.

## Modo ao vivo pelos índices
Com `universo.modo: indices` no `config.yaml`, o `ciclo`/`loop` não usa mais a lista escolhida a dedo:
analisa os membros **atuais** dos índices, pela mesma regra do backtest:
- `ibov`: carteira oficial do dia (API da B3); se falhar, a última carteira guardada em `dados/b3/` que
  ainda vale; se não houver, reconstrói o quadrimestre vigente pelo COTAHIST.
- `sp500`: lista atual da Wikipédia.
- `cripto`: top N por mediana de volume nos 90 dias antes do mês (`cripto_hist.top`), só pares vivos da Binance.

Lista guardada em `dados/universo_atual.json` (ações 1x por dia, cripto 1x por mês); se a fonte cair,
usa a última com até 40 dias. Posição em papel que **saiu do índice é vendida** no ciclo seguinte (só se a
lista daquele índice carregou: com a fonte fora do ar, a posição fica e segue stop/take/limiares).
Para caber em um ciclo: preços em lote (Yahoo; cripto pela Binance), fundamentos do Yahoo 1x por dia
(`dados/fundamentos_yahoo.json`) e o LLM só lê notícias das posições abertas + os `max_llm` melhores
candidatos pelos mestres. `modo: fixo` volta à lista de `ativos`.

**Tudo em R$:** preço de ação dos EUA e de cripto é convertido pelo dólar do momento. Um `simulacao.db`
de versão antiga (que somava US$ com R$) é recusado com aviso: troque `banco:` no config para recomeçar.

## Backtest (rode isto primeiro)
`python main.py backtest todos` (ou TODOS no painel) testa Ibovespa, S&P 500 e cripto, um depois do outro,
e mostra um resumo: a melhor estratégia honesta de cada mercado contra comprar o índice e parar e contra o CDI.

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

## Ibovespa histórico (sem viés de sobrevivência)
```bash
python main.py ibov                         # baixa a série da B3, reconstrói as carteiras e mostra a vigente
python main.py ibov --importar IBOVDia.csv  # importa carteira oficial baixada do site da B3 (opcional)
python main.py backtest ibov                # backtest só com quem estava no índice em cada quadrimestre
```
- **Composição:** reconstruída para cada quadrimestre (jan/mai/set) pela metodologia do Ibovespa, usando só os 12 meses anteriores: Índice de Negociabilidade no top 85%, presença ≥ 95% dos pregões, volume ≥ 0,1%, preço ≥ R$ 1 (`bot/b3.py`).
- **Carteiras oficiais:** importadas ou capturadas automaticamente da B3 (o modo ao vivo guarda a carteira do dia 1x por dia). Substituem a reconstruída no mesmo quadrimestre, e o comando `ibov` mostra o acerto da reconstrução.
- **Preços de quem saiu da bolsa:** vêm da série histórica oficial da B3 (COTAHIST). Desdobramentos são detectados automaticamente e listados para conferência.
- **Dividendos de quem saiu da bolsa:** o valor vem do fluxo de caixa da CVM (dividendos + JCP pagos em cada trimestre ÷ ações da época). A **data-com** vem das marcas ex da B3 no COTAHIST (`ED`, `EJ`, `EDJ` no primeiro pregão ex): o provento é creditado no dia ex, sobre o fechamento da data-com, e conta mesmo se o pagamento saiu depois de o papel deixar a bolsa. Cada pagamento trimestral é dividido entre as datas ex ainda não pagas até o fim daquele trimestre. Sem marca ex nova, o crédito vai no último pregão do trimestre do pagamento (atrasa, nunca adianta dinheiro). O comando `ibov` mostra a fração de pagamentos que caiu na data-com real. Antes de 2011, sem ITR, o total anual é dividido pelos 4 trimestres. Yields acima de 25% num trimestre são descartados e listados, porque costumam ser erro no número de ações.
- **Saída da bolsa:** quando um papel para de ser negociado (OPA, falência, incorporação), a posição vira caixa pelo último preço, com IR sobre o resultado. O preço não fica congelado.
- **Renomeações** (ex.: BVMF3 → B3SA3) aparecem como saída de um papel e entrada de outro, gerando uma troca a mais.

## S&P 500 histórico
```bash
python main.py sp500                          # reconstrói a composição e mostra a cobertura de preços
python main.py sp500 --importar fotos.csv     # opcional: composição diária pronta (colunas date,tickers)
python main.py backtest sp500                 # backtest só com quem estava no índice em cada data
```
- **Composição:** a lista atual e a tabela de mudanças da Wikipédia, desfeitas de trás para frente (`bot/sp500.py`). É mais confiável a partir dos anos 2000. Um arquivo importado (por exemplo, do repositório público fja05680/sp500) tem prioridade.
- **Tickers trocados** (FB → META) são normalizados para o símbolo atual. Há uma lista embutida, e o comando avisa quando uma entrada não bate; complete em `config.yaml -> sp500.renomeados`.
- **Preços:** Yahoo em lote (centenas de papéis numa chamada, já com os dividendos na data ex, para o retorno e para os 30% retidos).
- **Limitação importante:** o Yahoo apaga empresas compradas ou falidas, e não há equivalente gratuito ao COTAHIST da B3. O comando mostra a **cobertura** (fração do índice com preço em cada ano) e a lista do que falta. Esse é o viés de sobrevivência que sobra. Para preencher, coloque arquivos em `dados/precos_extras/<TICKER>.csv` (colunas Date, Close ajustado em US$, Dividends opcional).

## Cripto histórico (sem viés de sobrevivência)
```bash
python main.py cripto                  # composição mês a mês e moedas mortas que passaram pelo top
python main.py backtest cripto_hist    # backtest só com as moedas que estavam no top em cada mês
```
- **Preços:** Binance, pares em USDT (tratados como US$, convertidos para R$). O arquivo público `data.binance.vision` guarda o histórico diário de **todos** os pares que já existiram, inclusive os retirados (LUNA, FTT...). Os pares ainda negociados vêm da API pública (`bot/cripto.py`).
- **Composição:** não há valor de mercado histórico gratuito, então o critério é liquidez. No 1º dia de cada mês, entram as N mais negociadas pela mediana do volume diário nos 90 dias **anteriores**, com pelo menos 60 dias de negociação. Configure em `config.yaml -> cripto_hist`.
- **Fora do universo:** stablecoins (pela lista e por preço grudado em US$ 1), tokens alavancados (BTCUP, ETHBEAR), tokens embrulhados (WBTC) e moedas fiduciárias.
- **Moeda que deixa de ser negociada:** vira caixa pelo último preço. Se ela desabou antes (como a LUNA), a perda entra no resultado.
- **Limitações:** começa em 2018 (os pares em USDT da Binance são de ago/2017). Volume da Binance não é valor de mercado: moedas muito negociadas e pequenas podem entrar no top. Moedas que nunca foram listadas na Binance ficam de fora.

## Imposto de renda no backtest
Ligado por padrão (`bot/impostos.py`, regras em `config.yaml -> impostos`), como pessoa física:
- **Ações B3:** 15% do lucro líquido do mês; isento se vender até R$ 20 mil no mês; prejuízo compensa lucros futuros.
- **Cripto (exchange brasileira):** isento até R$ 35 mil de vendas no mês; acima, 15% a 22,5% por faixa; prejuízo não compensa.
- **Exterior (Lei 14.754):** 15% sobre o lucro do ano; dividendos americanos com 30% retido.
- **Caixa (CDI):** 15% sobre o rendimento. O CDI de referência também é mostrado líquido.
- **Resgate final:** o IR que ainda falta pagar é descontado como se tudo fosse vendido no último dia (coluna `ir_no_resgate`). Assim comprar e segurar (que adia o imposto) e girar a carteira (que paga no caminho) ficam comparáveis.
- **O capital importa:** `--capital 1000000` muda o resultado, porque as isenções deixam de valer.

```bash
python main.py backtest cripto --sem-ir             # compara sem imposto
python main.py backtest b3 --capital 100000
```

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
- O ao vivo usa os mestres do `strategies.py` (não as estratégias do backtest): o backtest valida a família de estratégias, não exatamente as regras do ciclo.
- No ao vivo com ~600 ativos, a 1ª rodada do dia demora (fundamentos do Yahoo de ~500 papéis); as seguintes usam o cache.
- IR simplificado: imposto do mês pago no 1º dia do mês seguinte; JCP tratado como dividendo isento (na prática tem 15% retido na fonte); trocas de parâmetro no walk-forward não geram imposto; o S&P de referência é só preço (sem dividendos).
- Units (ex.: TAEE11, KLBN11) ficam de fora: o nº de ações da CVM não bate com a cotação da unit.
- Os universos `acoes`, `b3` e `tudo` têm viés de sobrevivência (empresas que existem hoje). Para ações brasileiras use `ibov`; para americanas, `sp500` (que ainda perde as empresas que o Yahoo apagou: veja a cobertura); para cripto, `cripto_hist`.
- Fundamentos vêm do Yahoo e às vezes faltam; o mestre então fica neutro.
- Notícias: o peso por tipo só se move com dezenas de notícias conferidas (21 dias depois); feeds de sites mudam de endereço sem aviso; a 1ª rodada lê muitas notícias e é lenta.
- 3 meses de simulação é pouco para provar estratégia — compare sempre com o benchmark (Ibovespa / BTC parado).
