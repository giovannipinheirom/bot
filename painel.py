"""
Painel do bot no navegador.   Windows: dois cliques em iniciar_painel.bat
                              ou:  py -m streamlit run painel.py
Mostra carteira simulada, operações, sinais dos mestres, universo dos índices e backtests,
com botões para rodar um ciclo, ligar/desligar o loop e rodar backtests.
"""
import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml

BASE = Path(__file__).resolve().parent
PID = BASE / "dados" / "loop.pid"
WINDOWS = os.name == "nt"

st.set_page_config(page_title="Bot de investimentos", page_icon="📈", layout="wide")


# ============================================================================ dados
@st.cache_data(ttl=5)
def config() -> dict:
    return yaml.safe_load(open(BASE / "config.yaml", encoding="utf-8"))


def consulta(sql: str, params=()) -> pd.DataFrame:
    arq = BASE / config()["banco"]
    if not arq.exists():
        return pd.DataFrame()
    try:
        with sqlite3.connect(f"file:{arq}?mode=ro", uri=True) as db:
            return pd.read_sql_query(sql, db, params=params)
    except Exception:
        return pd.DataFrame()  # tabela ainda não existe (banco antigo ou sem ciclos)


def mercado(t: str) -> str:
    return "B3" if t.endswith(".SA") else "Cripto" if t.endswith("-USD") else "EUA"


def brl(v) -> str:
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# ============================================================================ processos
def rodar(args: list[str], titulo: str):
    """Roda `python main.py ...` mostrando a saída ao vivo."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    with st.status(titulo, expanded=True) as caixa:
        tela, linhas = st.empty(), []
        proc = subprocess.Popen([sys.executable, "main.py", *args], cwd=BASE, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        for linha in proc.stdout:
            linhas.append(linha.rstrip())
            tela.code("\n".join(linhas[-40:]) or "...", language=None)
        proc.wait()
        ok = proc.returncode == 0
        caixa.update(label=f"{titulo}: {'concluído' if ok else 'terminou com erro'}",
                     state="complete" if ok else "error", expanded=not ok)
    with st.expander("Saída completa"):
        st.code("\n".join(linhas), language=None)
    st.cache_data.clear()


def pid_loop() -> int | None:
    try:
        pid = int(PID.read_text())
    except Exception:
        return None
    if WINDOWS:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        vivo = str(pid) in r.stdout
    else:
        try:
            os.kill(pid, 0)
            vivo = True
        except OSError:
            vivo = False
    if not vivo:
        PID.unlink(missing_ok=True)
    return pid if vivo else None


def ligar_loop():
    PID.parent.mkdir(parents=True, exist_ok=True)
    if WINDOWS:  # abre uma janela própria: dá para ver o que o bot está fazendo
        p = subprocess.Popen([sys.executable, "main.py", "loop"], cwd=BASE,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        log = open(BASE / "dados" / "loop.log", "a")
        p = subprocess.Popen([sys.executable, "main.py", "loop"], cwd=BASE, stdout=log, stderr=log,
                             start_new_session=True)
    PID.write_text(str(p.pid))


def desligar_loop(pid: int):
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.kill(pid, signal.SIGTERM)
    PID.unlink(missing_ok=True)


# ============================================================================ barra lateral
cfg = config()
acao = None
with st.sidebar:
    st.header("Controles")
    if st.button("▶ Rodar 1 ciclo agora", width="stretch", type="primary"):
        acao = (["ciclo"], "Ciclo")
    st.caption("Analisa o universo, consulta o LLM e compra/vende na carteira simulada.")

    st.subheader("Simulação contínua")
    pid = pid_loop()
    if pid:
        st.success(f"Loop ligado: 1 ciclo a cada {cfg['intervalo_minutos']} min")
        if st.button("⏹ Desligar loop", width="stretch"):
            desligar_loop(pid)
            st.rerun()
    else:
        st.info("Loop desligado")
        if st.button("⏵ Ligar loop", width="stretch"):
            ligar_loop()
            st.rerun()
    st.caption("O loop roda numa janela à parte. Deixe o computador ligado (e o Ollama aberto).")

    st.subheader("Backtest")
    uni = st.selectbox("Universo", ["ibov", "sp500", "cripto_hist", "tudo"],
                       format_func={"ibov": "Ibovespa histórico", "sp500": "S&P 500 histórico",
                                    "cripto_hist": "Cripto histórico (top 20)",
                                    "tudo": "Lista fixa do config"}.get)
    sem_ir = st.checkbox("Sem imposto de renda")
    if st.button("Rodar backtest", width="stretch"):
        acao = (["backtest", uni] + (["--sem-ir"] if sem_ir else []), f"Backtest {uni}")
    st.caption("Na 1ª vez baixa anos de dados: pode levar de vários minutos a mais de uma hora.")

    st.divider()
    if st.button("↻ Atualizar painel", width="stretch"):
        st.cache_data.clear()
        st.rerun()

st.title("📈 Bot de investimentos — simulação")
if acao:
    rodar(*acao)

aba = st.tabs(["Carteira", "Operações", "Sinais", "Universo", "Backtest"])

# ============================================================================ carteira
with aba[0]:
    ini = float(cfg["capital_inicial"])
    pat = consulta("SELECT ts, valor FROM patrimonio ORDER BY ts")
    if pat.empty:
        st.info("Ainda não há ciclos. Clique em **▶ Rodar 1 ciclo agora** na barra da esquerda.")
    else:
        pat["ts"] = pd.to_datetime(pat["ts"])
        v = pat["valor"].iloc[-1]
        queda = (pat["valor"] / pat["valor"].cummax().clip(lower=ini) - 1).min()
        caixa = consulta("SELECT valor FROM estado WHERE chave='caixa'")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Patrimônio", brl(v), f"{v / ini - 1:+.2%} desde o início".replace(".", ","))
        c2.metric("Caixa", brl(caixa["valor"].iloc[0]) if not caixa.empty else "-")
        c3.metric("Queda máxima", f"{min(queda, 0):.2%}".replace(".", ","))
        dias = (pat["ts"].iloc[-1] - pat["ts"].iloc[0]).days
        c4.metric("Ciclos", f"{len(pat)}", f"{dias} dias de simulação", delta_color="off")
        st.caption(f"Último ciclo: {pat['ts'].iloc[-1]:%d/%m/%Y %H:%M}. "
                   "Simulação com dinheiro fictício: 3 meses é pouco para concluir algo — compare com o backtest.")
        import altair as alt
        st.altair_chart(alt.Chart(pat).mark_line().encode(
            x=alt.X("ts:T", title=""), y=alt.Y("valor:Q", title="Patrimônio (R$)", scale=alt.Scale(zero=False)),
            tooltip=[alt.Tooltip("ts:T", title="quando", format="%d/%m %H:%M"),
                     alt.Tooltip("valor:Q", title="R$", format=",.2f")]).properties(height=300), width="stretch")

    pos = consulta("""SELECT p.ticker, p.qtd, p.preco_medio, u.preco AS ultimo, u.score, u.ts
                      FROM posicoes p LEFT JOIN ultimos_precos u USING(ticker) WHERE p.qtd > 0""")
    if pos.empty:
        pos = consulta("SELECT ticker, qtd, preco_medio FROM posicoes WHERE qtd > 0")
    st.subheader("Posições abertas")
    if pos.empty:
        st.write("Nenhuma posição: tudo em caixa.")
    else:
        if "ultimo" not in pos:
            pos["ultimo"], pos["score"] = pos["preco_medio"], None
        pos["ultimo"] = pos["ultimo"].fillna(pos["preco_medio"])
        pos["mercado"] = pos["ticker"].map(mercado)
        pos["valor"] = pos["qtd"] * pos["ultimo"]
        pos["resultado"] = (pos["ultimo"] / pos["preco_medio"] - 1) * 100
        pos["peso"] = pos["valor"] / pos["valor"].sum() * 100
        st.dataframe(pos.sort_values("valor", ascending=False)[
            ["ticker", "mercado", "qtd", "preco_medio", "ultimo", "valor", "resultado", "peso", "score"]],
            hide_index=True, width="stretch", column_config={
                "qtd": st.column_config.NumberColumn("Quantidade", format="%.4f"),
                "preco_medio": st.column_config.NumberColumn("Preço médio", format="R$ %.2f"),
                "ultimo": st.column_config.NumberColumn("Último preço", format="R$ %.2f"),
                "valor": st.column_config.NumberColumn("Valor", format="R$ %.2f"),
                "resultado": st.column_config.NumberColumn("Resultado", format="%+.1f%%"),
                "peso": st.column_config.ProgressColumn("Peso", format="%.0f%%", min_value=0, max_value=100),
                "score": st.column_config.NumberColumn("Score", format="%+.2f")})
        por = pos.groupby("mercado")["valor"].sum()
        st.caption("Por mercado: " + " | ".join(f"{m} {brl(x)} ({x / por.sum():.0%})" for m, x in por.items()))

# ============================================================================ operações
with aba[1]:
    ops = consulta("SELECT ts, ticker, lado, qtd, preco, score, motivo FROM operacoes ORDER BY ts DESC")
    if ops.empty:
        st.info("Nenhuma operação ainda.")
    else:
        filtro = st.text_input("Filtrar por ticker", placeholder="ex.: PETR4")
        if filtro:
            ops = ops[ops["ticker"].str.contains(filtro.strip().upper(), regex=False)]
        ops["valor"] = ops["qtd"] * ops["preco"]
        compras, vendas = (ops["lado"] == "COMPRA").sum(), (ops["lado"] == "VENDA").sum()
        st.caption(f"{len(ops)} operações: {compras} compras, {vendas} vendas")
        st.dataframe(ops[["ts", "ticker", "lado", "qtd", "preco", "valor", "score", "motivo"]], hide_index=True,
                     width="stretch", column_config={
                         "ts": "Quando", "ticker": "Ativo", "lado": "Lado",
                         "qtd": st.column_config.NumberColumn("Quantidade", format="%.4f"),
                         "preco": st.column_config.NumberColumn("Preço", format="R$ %.2f"),
                         "valor": st.column_config.NumberColumn("Valor", format="R$ %.2f"),
                         "score": st.column_config.NumberColumn("Score", format="%+.2f"),
                         "motivo": st.column_config.TextColumn("Motivo", width="large")})

# ============================================================================ sinais
with aba[2]:
    sin = consulta("""SELECT s.ticker, s.mestre, s.score, s.motivo, s.ts FROM sinais s
                      JOIN (SELECT ticker, MAX(ts) AS ts FROM sinais GROUP BY ticker) u USING(ticker, ts)""")
    if sin.empty:
        st.info("Sem sinais ainda: rode um ciclo.")
    else:
        st.caption("Voto de cada mestre na última análise de cada ativo (de -1 = vender a +1 = comprar). "
                   "Só os ativos que passaram pelo LLM (posições abertas e melhores candidatos) ficam gravados.")
        tab = sin.pivot_table(index="ticker", columns="mestre", values="score", aggfunc="last")
        f = consulta("SELECT ticker, score FROM ultimos_precos")
        finais = f.set_index("ticker")["score"] if not f.empty else pd.Series(dtype=float)
        tab.insert(0, "SCORE FINAL", finais.reindex(tab.index))
        tab = tab.sort_values("SCORE FINAL", ascending=False, na_position="last")
        st.dataframe(tab.style.format("{:+.2f}", na_rep="").background_gradient(cmap="RdYlGn", vmin=-1, vmax=1),
                     width="stretch")
        llm = sin[sin["mestre"] == "noticias_llm"].set_index("ticker")["motivo"]
        if not llm.empty:
            st.subheader("O que o LLM leu nas notícias")
            escolha = st.selectbox("Ativo", list(tab.index))
            st.write(llm.get(escolha, "—"))
            with st.expander("Motivo de cada mestre"):
                st.dataframe(sin[sin["ticker"] == escolha][["mestre", "score", "motivo"]], hide_index=True,
                             width="stretch")
    media = consulta("SELECT mestre, COUNT(*) AS sinais, AVG(score) AS media FROM sinais WHERE score != 0 "
                     "GROUP BY mestre ORDER BY media DESC")
    if not media.empty:
        st.subheader("Média por mestre (para recalibrar os pesos no config.yaml)")
        st.dataframe(media, hide_index=True, column_config={
            "media": st.column_config.NumberColumn("Média", format="%+.2f")})

# ============================================================================ universo
with aba[3]:
    u = cfg.get("universo") or {}
    if u.get("modo", "fixo") != "indices":
        st.info("Modo **fixo**: o ciclo usa só a lista `ativos` do config.yaml.")
        st.write(", ".join(cfg["ativos"]["acoes"] + cfg["ativos"]["cripto"]))
    arq = BASE / "dados" / "universo_atual.json"
    if arq.exists():
        dados = json.loads(arq.read_text(encoding="utf-8"))
        nomes = {"ibov": "Ibovespa", "sp500": "S&P 500", "cripto": "Cripto"}
        cols = st.columns(max(len(dados), 1))
        for c, (ind, d) in zip(cols, dados.items()):
            c.metric(nomes.get(ind, ind), f"{len(d['membros'])} ativos")
            c.caption(f"{d.get('fonte', '')} — atualizado em {d.get('atualizado', '?')}")
            with c.expander("Ver lista"):
                st.write(" ".join(t.replace(".SA", "").replace("-USD", "") for t in d["membros"]))
    elif u.get("modo") == "indices":
        st.info("A lista dos índices é montada no primeiro ciclo.")

# ============================================================================ backtest
with aba[4]:
    res = BASE / "resultados"
    feitos = sorted(p.name[len("backtest_"):-len("_metricas.csv")] for p in res.glob("backtest_*_metricas.csv")) \
        if res.exists() else []
    if not feitos:
        st.info("Nenhum backtest ainda. Escolha o universo na barra da esquerda e clique em **Rodar backtest**.")
    else:
        qual = st.radio("Resultado", feitos, horizontal=True)
        m = pd.read_csv(res / f"backtest_{qual}_metricas.csv", index_col=0)
        st.caption("Fora da amostra (walk-forward), em R$, depois de custos e imposto. "
                   "'(retrospecto)' escolheu o parâmetro olhando o futuro: se for bem melhor que o walk-forward, "
                   "é sinal de overfitting. Linhas [ref] são as referências.")
        pct = [c for c in ["retorno_anual", "cdi_anual", "volatilidade", "queda_max", "retorno_total",
                           "ir_no_resgate"] if c in m]
        st.dataframe(m.style.format({**{c: "{:+.1%}" for c in pct}, "sharpe": "{:.2f}"}, na_rep=""),
                     width="stretch")
        arq_c = res / f"backtest_{qual}.csv"
        if arq_c.exists():
            import altair as alt
            cur = pd.read_csv(arq_c, index_col=0, parse_dates=True)
            cur = cur[[c for c in cur.columns if "retrospecto" not in c]]
            sel = st.multiselect("Curvas", list(cur.columns), default=list(cur.columns))
            longo = cur[sel].reset_index(names="data").melt("data", var_name="estratégia", value_name="R$ 1 vira")
            st.altair_chart(alt.Chart(longo.dropna()).mark_line().encode(
                x=alt.X("data:T", title=""), y=alt.Y("R$ 1 vira:Q", scale=alt.Scale(type="log")),
                color=alt.Color("estratégia:N", scale=alt.Scale(scheme="category10")), tooltip=["estratégia", "data:T", alt.Tooltip("R$ 1 vira:Q", format=".2f")]
            ).properties(height=420).interactive(), width="stretch")
