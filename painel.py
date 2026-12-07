"""
Terminal de operação do bot (navegador local).
    Windows: dois cliques em iniciar_painel.bat      Outros: python -m streamlit run painel.py
Só lê o banco (modo somente leitura). Ciclos e backtests rodam como processos separados
(`main.py`), com trava de arquivo para nunca haver dois ciclos na mesma carteira.
"""
import html
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st
import yaml

BASE = Path(__file__).resolve().parent
DADOS = BASE / "dados"
PID = DADOS / "loop.pid"
LOG = DADOS / "loop.log"
TRAVA = DADOS / "ciclo.lock"
WINDOWS = os.name == "nt"
VERDE, VERMELHO, AMBAR, CINZA = "#2ecc71", "#ff4d4d", "#f5a623", "#7d8590"

st.set_page_config(page_title="BOT // TERMINAL", layout="wide", initial_sidebar_state="expanded")

st.markdown(f"""<style>
code, pre, .barra, .kpis, .nota, .erro {{ font-family: 'JetBrains Mono','Cascadia Mono',Consolas,'DejaVu Sans Mono',monospace !important; }}
#MainMenu, footer, [data-testid="stToolbar"], [data-testid="stDecoration"] {{ display: none; }}
header[data-testid="stHeader"] {{ background: transparent; height: 2.2rem; }}
.block-container {{ padding-top: 2.4rem; padding-bottom: 1rem; max-width: 100%; }}
h1, h2, h3, h4 {{ font-weight: 600 !important; letter-spacing: .04em; text-transform: uppercase; }}
h3 {{ font-size: .85rem !important; color: {AMBAR}; border-bottom: 1px solid #262b33; padding-bottom: .25rem; }}
.stTabs [data-baseweb="tab"] {{ text-transform: uppercase; font-size: .78rem; letter-spacing: .06em; }}
.stButton button {{ text-transform: uppercase; letter-spacing: .06em; font-size: .75rem; }}
[data-testid="stSidebar"] {{ min-width: 290px; max-width: 290px; }}
.barra {{ display:flex; gap:1.6rem; flex-wrap:wrap; border:1px solid #262b33; background:#0f1317;
  padding:.35rem .7rem; font-size:.75rem; color:{CINZA}; text-transform:uppercase; letter-spacing:.05em; }}
.barra b {{ color:#e6e6e6; font-weight:600; }}
.kpis {{ display:grid; grid-template-columns:repeat(8,1fr); border:1px solid #262b33; border-top:none; }}
.kpis div {{ padding:.45rem .7rem; border-right:1px solid #262b33; }}
.kpis div:last-child {{ border-right:none; }}
.kpis small {{ display:block; color:{CINZA}; font-size:.66rem; letter-spacing:.07em; text-transform:uppercase; }}
.kpis span {{ font-size:1.05rem; font-weight:600; color:#e6e6e6; }}
.nota {{ color:{CINZA}; font-size:.72rem; }}
.erro {{ color:{VERMELHO}; font-size:.8rem; border-left:2px solid {VERMELHO}; padding-left:.5rem; }}
@media (max-width: 1100px) {{ .kpis {{ grid-template-columns:repeat(4,1fr); }} }}
</style>""", unsafe_allow_html=True)


# ============================================================================ formatação
def brl(v, sinal=False) -> str:
    if v is None or pd.isna(v):
        return "—"
    s = f"{v:+,.2f}" if sinal else f"{v:,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


def pct(v, casas=2, sinal=True) -> str:
    if v is None or pd.isna(v):
        return "—"
    return (f"{v * 100:+.{casas}f}%" if sinal else f"{v * 100:.{casas}f}%").replace(".", ",")


def num(v, casas=2, sinal=False) -> str:
    if v is None or pd.isna(v):
        return "—"
    return (f"{v:+,.{casas}f}" if sinal else f"{v:,.{casas}f}").replace(",", "X").replace(".", ",").replace("X", ".")


def cor(v) -> str:
    try:
        return f"color: {VERDE}" if v > 0 else f"color: {VERMELHO}" if v < 0 else ""
    except TypeError:
        return ""


def _map(styler, fn, subset):
    return (getattr(styler, "map", None) or styler.applymap)(fn, subset=subset)


def estilo(df: pd.DataFrame, formatos: dict, colorir=()):
    s = df.style.format(formatos, na_rep="—")
    cols = [c for c in colorir if c in df]
    return _map(s, cor, cols) if cols else s


def nota(txt: str):
    st.markdown(f'<span class="nota">{txt}</span>', unsafe_allow_html=True)


def secao(titulo: str):
    st.markdown(f"### {titulo}")


def erro(msg: str):
    st.markdown(f'<div class="erro">ERRO: {html.escape(str(msg))}</div>', unsafe_allow_html=True)


# ============================================================================ dados
def config() -> dict:
    return yaml.safe_load(open(BASE / "config.yaml", encoding="utf-8"))


def consulta(sql: str, params=()) -> pd.DataFrame:
    """Somente leitura; tabela ausente (banco novo/antigo) vira tabela vazia."""
    arq = BASE / CFG["banco"]
    if not arq.exists():
        return pd.DataFrame()
    try:
        with sqlite3.connect(f"file:{arq}?mode=ro", uri=True, timeout=5) as db:
            return pd.read_sql_query(sql, db, params=params)
    except Exception as e:
        if "no such table" in str(e):
            return pd.DataFrame()
        raise


def mercado(t: str) -> str:
    return "B3" if t.endswith(".SA") else "CRIPTO" if t.endswith("-USD") else "EUA"


# ============================================================================ processos
def _env():
    return {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}


def pid_loop() -> int | None:
    try:
        pid = int(PID.read_text().strip())
    except Exception:
        return None
    try:
        if WINDOWS:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                               text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
            vivo = f'"{pid}"' in r.stdout
        else:
            os.kill(pid, 0)
            vivo = True
    except Exception:
        vivo = False
    if not vivo:
        PID.unlink(missing_ok=True)
    return pid if vivo else None


def ligar_loop():
    DADOS.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > 5_000_000:      # gira o log
        LOG.replace(LOG.with_suffix(".log.1"))
    log = open(LOG, "a", encoding="utf-8")
    log.write(f"\n##### loop iniciado pelo painel em {datetime.now():%d/%m/%Y %H:%M:%S} #####\n")
    log.flush()
    extra = ({"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if WINDOWS
             else {"start_new_session": True})
    p = subprocess.Popen([sys.executable, "main.py", "loop"], cwd=BASE, env=_env(), stdout=log,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **extra)
    PID.write_text(str(p.pid))


def desligar_loop(pid: int):
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(pid, signal.SIGTERM)
    except Exception:
        pass
    PID.unlink(missing_ok=True)
    TRAVA.unlink(missing_ok=True)   # se morreu no meio de um ciclo, a trava fica órfã
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"##### loop parado pelo painel em {datetime.now():%d/%m/%Y %H:%M:%S} #####\n")


def executar(args: list[str]):
    """Roda `python main.py ...` mostrando a saída ao vivo, como num terminal."""
    tela, linhas, t0 = st.empty(), ["$ python main.py " + " ".join(args)], time.time()
    proc = subprocess.Popen([sys.executable, "main.py", *args], cwd=BASE, env=_env(), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                            errors="replace", **({"creationflags": subprocess.CREATE_NO_WINDOW} if WINDOWS else {}))
    for linha in proc.stdout:
        linhas.append(linha.rstrip())
        tela.code("\n".join(linhas[-60:]), language=None)
    proc.wait()
    fim = {0: "[OK]", 2: "[PULADO: outro ciclo em andamento]"}.get(proc.returncode, "[ERRO]")
    linhas.append(f"{fim} código {proc.returncode} em {time.time() - t0:.0f}s")
    tela.code("\n".join(linhas[-60:]), language=None)
    if len(linhas) > 60:
        with st.expander(f"saída completa ({len(linhas)} linhas)"):
            st.code("\n".join(linhas), language=None)


# ============================================================================ controle (barra lateral)
try:
    CFG = config()
except Exception as e:
    erro(f"config.yaml ilegível: {e}")
    st.stop()

pid = pid_loop()
ciclo_rodando = TRAVA.exists() and time.time() - TRAVA.stat().st_mtime < 2 * 3600
acao = None

with st.sidebar:
    secao("CONTROLE")
    if st.button("EXECUTAR CICLO", width="stretch", type="primary", disabled=bool(pid) or ciclo_rodando,
                 help="Analisa o universo, consulta o LLM e opera a carteira simulada uma vez."):
        acao = ["ciclo"]
    if pid:
        nota("ciclo manual bloqueado: o loop está operando a carteira")
    elif ciclo_rodando:
        nota("há um ciclo em andamento")

    secao("LOOP")
    if pid:
        st.markdown(f'<span style="color:{VERDE}">● ATIVO</span> <span class="nota">pid {pid} · '
                    f'{CFG["intervalo_minutos"]} min</span>', unsafe_allow_html=True)
        if st.button("PARAR LOOP", width="stretch"):
            desligar_loop(pid)
            st.rerun()
    else:
        st.markdown(f'<span style="color:{CINZA}">○ PARADO</span>', unsafe_allow_html=True)
        if st.button("INICIAR LOOP", width="stretch", disabled=ciclo_rodando):
            ligar_loop()
            time.sleep(1)
            st.rerun()
    nota("roda em segundo plano e continua mesmo fechando o navegador; a saída fica na aba LOG")

    secao("BACKTEST")
    uni = st.selectbox("universo", ["ibov", "sp500", "cripto_hist", "tudo"], label_visibility="collapsed",
                       format_func={"ibov": "IBOVESPA HISTÓRICO", "sp500": "S&P 500 HISTÓRICO",
                                    "cripto_hist": "CRIPTO TOP 20 HISTÓRICO", "tudo": "LISTA FIXA (config)"}.get)
    sem_ir = st.checkbox("sem imposto de renda")
    if st.button("EXECUTAR BACKTEST", width="stretch"):
        acao = ["backtest", uni] + (["--sem-ir"] if sem_ir else [])
    nota("1ª execução baixa anos de dados: minutos a mais de uma hora")


# ============================================================================ barra de status
@st.fragment(run_every=15)
def status():
    ini = float(CFG["capital_inicial"])
    try:
        pat = consulta("SELECT ts, valor FROM patrimonio ORDER BY ts")
        caixa = consulta("SELECT valor FROM estado WHERE chave='caixa'")
        npos = consulta("SELECT COUNT(*) n FROM posicoes WHERE qtd > 0")
    except Exception as e:
        erro(f"banco {CFG['banco']}: {e}")
        return
    v = pat["valor"].iloc[-1] if not pat.empty else ini
    cx = caixa["valor"].iloc[0] if not caixa.empty else ini
    dd = (pat["valor"] / pat["valor"].cummax().clip(lower=ini) - 1).min() if not pat.empty else 0.0
    ult = pd.to_datetime(pat["ts"].iloc[-1]) if not pat.empty else None
    dias = (ult - pd.to_datetime(pat["ts"].iloc[0])).days if ult is not None else 0
    lp = pid_loop()
    loop = f'<b style="color:{VERDE}">● ATIVO</b>' if lp else f'<b style="color:{CINZA}">○ PARADO</b>'
    if lp and ult is not None and (datetime.now() - ult).total_seconds() > 2.5 * 60 * CFG["intervalo_minutos"]:
        loop += f' <b style="color:{VERMELHO}">ATRASADO</b>'
    modo = (CFG.get("universo") or {}).get("modo", "fixo").upper()
    partes = ["<span><b>BOT</b> // SIMULAÇÃO (PAPEL)</span>", f"<span>{datetime.now():%d/%m/%Y %H:%M:%S}</span>",
              f"<span>LOOP {loop}</span>",
              f"<span>ÚLT. CICLO <b>{ult:%d/%m %H:%M}</b></span>" if ult is not None else "<span>ÚLT. CICLO <b>—</b></span>",
              f"<span>UNIVERSO <b>{modo}</b></span>", f"<span>LLM <b>{html.escape(str(CFG['llm']['modelo']))}</b></span>",
              f"<span>BANCO <b>{html.escape(str(CFG['banco']))}</b></span>"]
    st.markdown(f'<div class="barra">{"".join(partes)}</div>', unsafe_allow_html=True)
    res = v / ini - 1
    k = [("PATRIMÔNIO", brl(v), None), ("RESULTADO", pct(res), res), ("RESULTADO R$", brl(v - ini, True), v - ini),
         ("CAIXA", brl(cx), None), ("INVESTIDO", pct((v - cx) / v if v else 0, 1, False), None),
         ("QUEDA MÁX", pct(min(dd, 0)), min(dd, 0)),
         ("POSIÇÕES", str(int(npos["n"].iloc[0])) if not npos.empty else "0", None),
         ("CICLOS / DIAS", f"{len(pat)} / {dias}", None)]
    cel = "".join(f'<div><small>{r}</small><span style="{cor(c) if c is not None else ""}">{x}</span></div>'
                  for r, x, c in k)
    st.markdown(f'<div class="kpis">{cel}</div>', unsafe_allow_html=True)


status()
if acao:
    secao("SAÍDA DO COMANDO")
    executar(acao)

abas = st.tabs(["[1] CARTEIRA", "[2] ORDENS", "[3] SINAIS", "[4] UNIVERSO", "[5] BACKTEST", "[6] LOG"])


def protegido(fn):
    """Erro numa aba não derruba o terminal inteiro."""
    try:
        fn()
    except Exception as e:
        erro(f"{e.__class__.__name__}: {e}")


# ============================================================================ [1] carteira
def aba_carteira():
    import altair as alt
    ini = float(CFG["capital_inicial"])
    pat = consulta("SELECT ts, valor FROM patrimonio ORDER BY ts")
    pos = consulta("""SELECT p.ticker, p.qtd, p.preco_medio, u.preco AS ultimo, u.score
                      FROM posicoes p LEFT JOIN ultimos_precos u USING(ticker) WHERE p.qtd > 0""")
    if pos.empty:
        pos = consulta("SELECT ticker, qtd, preco_medio, NULL AS ultimo, NULL AS score FROM posicoes WHERE qtd > 0")
    secao("POSIÇÕES ABERTAS")
    if pos.empty:
        nota("sem posições: 100% em caixa")
    else:
        pos["ultimo"] = pos["ultimo"].astype(float).fillna(pos["preco_medio"])
        pos["mkt"] = pos["ticker"].map(mercado)
        pos["valor"] = pos["qtd"] * pos["ultimo"]
        pos["res_rs"] = pos["valor"] - pos["qtd"] * pos["preco_medio"]
        pos["res"] = pos["ultimo"] / pos["preco_medio"] - 1
        pos["peso"] = pos["valor"] / (pat["valor"].iloc[-1] if not pat.empty else ini)
        pos["stop"] = pos["preco_medio"] * (1 - CFG["risco"]["stop_loss"])
        pos["dist_stop"] = pos["ultimo"] / pos["stop"] - 1
        t = pos.sort_values("valor", ascending=False)[
            ["ticker", "mkt", "qtd", "preco_medio", "ultimo", "valor", "res_rs", "res", "peso", "stop",
             "dist_stop", "score"]].rename(columns={
                "ticker": "ATIVO", "mkt": "MERCADO", "qtd": "QTD", "preco_medio": "PM", "ultimo": "ÚLTIMO",
                "valor": "VALOR", "res_rs": "P/L R$", "res": "P/L %", "peso": "% PL", "stop": "STOP",
                "dist_stop": "ATÉ STOP", "score": "SCORE"})
        st.dataframe(estilo(t, {"QTD": lambda x: num(x, 4), "PM": brl, "ÚLTIMO": brl, "VALOR": brl,
                                "P/L R$": lambda x: brl(x, True), "P/L %": pct, "% PL": lambda x: pct(x, 1, False),
                                "STOP": brl, "ATÉ STOP": lambda x: pct(x, 1), "SCORE": lambda x: num(x, 2, True)},
                            ["P/L R$", "P/L %", "SCORE"]), hide_index=True, width="stretch")
        por = pos.groupby("mkt")["valor"].sum()
        nota("EXPOSIÇÃO: " + " · ".join(f"{m} {brl(x)} ({x / por.sum():.0%})" for m, x in por.items()))

    secao("PATRIMÔNIO")
    if pat.empty:
        nota("sem ciclos ainda: use EXECUTAR CICLO")
        return
    pat["ts"] = pd.to_datetime(pat["ts"])
    pat["dd"] = pat["valor"] / pat["valor"].cummax().clip(lower=ini) - 1
    base = alt.Chart(pat).encode(x=alt.X("ts:T", title=None, axis=alt.Axis(format="%d/%m", labelAngle=0)))
    linha = base.mark_line(strokeWidth=1.4, color=AMBAR).encode(
        y=alt.Y("valor:Q", title="R$", scale=alt.Scale(zero=False)),
        tooltip=[alt.Tooltip("ts:T", title="quando", format="%d/%m/%Y %H:%M"),
                 alt.Tooltip("valor:Q", title="R$", format=",.2f")])
    capital = alt.Chart(pd.DataFrame({"y": [ini]})).mark_rule(strokeDash=[4, 4], color=CINZA).encode(y="y:Q")
    dd = base.mark_area(color=VERMELHO, opacity=.45, line={"color": VERMELHO, "strokeWidth": 1}).encode(
        y=alt.Y("dd:Q", title="queda", axis=alt.Axis(format="%")))
    st.altair_chart((linha + capital).properties(height=250), width="stretch")
    st.altair_chart(dd.properties(height=90), width="stretch")


# ============================================================================ [2] ordens
def aba_ordens():
    ops = consulta("SELECT ts, ticker, lado, qtd, preco, score, motivo FROM operacoes ORDER BY ts DESC")
    if ops.empty:
        nota("nenhuma ordem executada")
        return
    c1, c2, c3 = st.columns([2, 1, 1])
    filtro = c1.text_input("filtro", placeholder="ATIVO (ex.: PETR4)", label_visibility="collapsed")
    lado = c2.selectbox("lado", ["TODAS", "COMPRA", "VENDA"], label_visibility="collapsed")
    mkt = c3.selectbox("mercado", ["TODOS", "B3", "EUA", "CRIPTO"], label_visibility="collapsed")
    if filtro:
        ops = ops[ops["ticker"].str.contains(filtro.strip().upper(), regex=False)]
    if lado != "TODAS":
        ops = ops[ops["lado"] == lado]
    if mkt != "TODOS":
        ops = ops[ops["ticker"].map(mercado) == mkt]
    ops["valor"] = ops["qtd"] * ops["preco"]
    ops["ts"] = pd.to_datetime(ops["ts"]).dt.strftime("%d/%m/%y %H:%M")
    nota(f"{len(ops)} ordens · compras {brl(ops.loc[ops.lado == 'COMPRA', 'valor'].sum())}"
         f" · vendas {brl(ops.loc[ops.lado == 'VENDA', 'valor'].sum())}")
    t = ops[["ts", "ticker", "lado", "qtd", "preco", "valor", "score", "motivo"]].rename(columns={
        "ts": "DATA", "ticker": "ATIVO", "lado": "LADO", "qtd": "QTD", "preco": "PREÇO", "valor": "VALOR",
        "score": "SCORE", "motivo": "MOTIVO"})
    s = estilo(t, {"QTD": lambda x: num(x, 4), "PREÇO": brl, "VALOR": brl, "SCORE": lambda x: num(x, 2, True)},
               ["SCORE"])
    s = _map(s, lambda x: f"color: {VERDE}" if x == "COMPRA" else f"color: {VERMELHO}", ["LADO"])
    st.dataframe(s, hide_index=True, width="stretch", height=640 if len(t) > 17 else "auto")


# ============================================================================ [3] sinais
def aba_sinais():
    sin = consulta("""SELECT s.ticker, s.mestre, s.score, s.motivo, s.ts FROM sinais s
                      JOIN (SELECT ticker, MAX(ts) AS ts FROM sinais GROUP BY ticker) u USING(ticker, ts)""")
    if sin.empty:
        nota("sem sinais: execute um ciclo")
        return
    nota("voto de cada mestre na última análise (-1 vender · +1 comprar). gravados: posições abertas e "
         "candidatos que passaram pelo LLM.")
    tab = sin.pivot_table(index="ticker", columns="mestre", values="score", aggfunc="last")
    f = consulta("SELECT ticker, score FROM ultimos_precos")
    finais = f.set_index("ticker")["score"] if not f.empty else pd.Series(dtype=float)
    tab.insert(0, "SCORE", finais.reindex(tab.index))
    lim_c, lim_v = CFG["risco"]["limiar_compra"], CFG["risco"]["limiar_venda"]
    tab.insert(1, "SINAL", ["COMPRA" if s >= lim_c else "VENDA" if s <= lim_v else "NEUTRO" if pd.notna(s) else "—"
                            for s in tab["SCORE"]])
    tab = tab.sort_values("SCORE", ascending=False, na_position="last")
    tab.columns = [c.upper() for c in tab.columns]
    tab.index.name = "ATIVO"
    numericas = [c for c in tab.columns if c != "SINAL"]
    s = estilo(tab, {c: (lambda x: num(x, 2, True)) for c in numericas}, numericas)
    s = _map(s, lambda x: {"COMPRA": f"color: {VERDE}", "VENDA": f"color: {VERMELHO}"}.get(x, f"color: {CINZA}"),
             ["SINAL"])
    st.dataframe(s, width="stretch")
    secao("DETALHE")
    escolha = st.selectbox("ativo", list(tab.index), label_visibility="collapsed")
    d = sin[sin["ticker"] == escolha][["mestre", "score", "motivo"]].sort_values("score", ascending=False)
    d.columns = ["MESTRE", "VOTO", "MOTIVO"]
    st.dataframe(estilo(d, {"VOTO": lambda x: num(x, 2, True)}, ["VOTO"]), hide_index=True, width="stretch")
    media = consulta("SELECT mestre, COUNT(*) AS n, AVG(score) AS media FROM sinais WHERE score != 0 "
                     "GROUP BY mestre ORDER BY media DESC")
    if not media.empty:
        secao("MÉDIA POR MESTRE (calibração dos pesos)")
        media["peso"] = media["mestre"].map(lambda m: (CFG.get("pesos") or {}).get(m, 1.0))
        media.columns = ["MESTRE", "SINAIS", "MÉDIA", "PESO ATUAL"]
        st.dataframe(estilo(media, {"MÉDIA": lambda x: num(x, 2, True), "PESO ATUAL": lambda x: num(x, 2)},
                            ["MÉDIA"]), hide_index=True, width="stretch")


# ============================================================================ [4] universo
def aba_universo():
    u = CFG.get("universo") or {}
    if u.get("modo", "fixo") != "indices":
        nota("MODO FIXO: lista `ativos` do config.yaml")
        st.code(" ".join(CFG["ativos"]["acoes"] + CFG["ativos"]["cripto"]), language=None)
        return
    arq = DADOS / "universo_atual.json"
    if not arq.exists():
        nota("a lista dos índices é montada no primeiro ciclo")
        return
    dados = json.loads(arq.read_text(encoding="utf-8"))
    nomes = {"ibov": "IBOVESPA", "sp500": "S&P 500", "cripto": "CRIPTO"}
    linhas = [{"ÍNDICE": nomes.get(k, k.upper()), "ATIVOS": len(d.get("membros", [])), "FONTE": d.get("fonte", ""),
               "ATUALIZADO": d.get("atualizado", "")} for k, d in dados.items()]
    st.dataframe(pd.DataFrame(linhas), hide_index=True, width="stretch")
    for k, d in dados.items():
        secao(f"{nomes.get(k, k)} — {len(d.get('membros', []))}")
        st.code(" ".join(t.replace(".SA", "").replace("-USD", "") for t in d.get("membros", [])), language=None)


# ============================================================================ [5] backtest
def aba_backtest():
    import altair as alt
    res = BASE / "resultados"
    feitos = sorted(p.name[len("backtest_"):-len("_metricas.csv")] for p in res.glob("backtest_*_metricas.csv")) \
        if res.exists() else []
    if not feitos:
        nota("nenhum backtest: escolha o universo em BACKTEST e execute")
        return
    qual = st.radio("resultado", feitos, horizontal=True, label_visibility="collapsed",
                    format_func=lambda x: x.upper())
    arq_m = res / f"backtest_{qual}_metricas.csv"
    m = pd.read_csv(arq_m, index_col=0)
    nota(f"gerado em {datetime.fromtimestamp(arq_m.stat().st_mtime):%d/%m/%Y %H:%M} · fora da amostra "
         "(walk-forward), em R$, após custos e IR. \"(retrospecto)\" escolheu o parâmetro olhando o futuro: "
         "distância grande do walk-forward = overfitting.")
    pcts = {"retorno_anual", "cdi_anual", "volatilidade", "queda_max", "retorno_total", "ir_no_resgate"}
    m.index.name = "ESTRATÉGIA"
    fm = {c.upper(): (lambda x: pct(x, 1)) if c in pcts else (lambda x: num(x, 2, True)) for c in m.columns}
    m.columns = [c.upper() for c in m.columns]
    st.dataframe(estilo(m, fm, ["RETORNO_ANUAL", "SHARPE", "RETORNO_TOTAL"]), width="stretch")
    arq_c = res / f"backtest_{qual}.csv"
    if arq_c.exists():
        cur = pd.read_csv(arq_c, index_col=0, parse_dates=True)
        cur = cur[[c for c in cur.columns if "retrospecto" not in c]]
        sel = st.multiselect("curvas", list(cur.columns), default=list(cur.columns), label_visibility="collapsed")
        if sel:
            longo = cur[sel].reset_index(names="data").melt("data", var_name="série", value_name="R$ 1")
            refs = [c for c in sel if c.startswith("[ref]")]
            st.altair_chart(alt.Chart(longo.dropna()).mark_line(strokeWidth=1.3).encode(
                x=alt.X("data:T", title=None, axis=alt.Axis(format="%m/%Y", labelAngle=0)), y=alt.Y("R$ 1:Q", scale=alt.Scale(type="log"), title="R$ 1 (log)"),
                color=alt.Color("série:N", legend=alt.Legend(orient="bottom", columns=3, title=None)),
                strokeDash=alt.condition(alt.FieldOneOfPredicate("série", refs or ["-"]),
                                         alt.value([4, 3]), alt.value([1, 0])),
                tooltip=["série", alt.Tooltip("data:T", format="%d/%m/%Y"), alt.Tooltip("R$ 1:Q", format=".3f")]
            ).properties(height=420).interactive(), width="stretch")


# ============================================================================ [6] log
@st.fragment(run_every=10)
def aba_log():
    if not LOG.exists():
        nota("sem log: inicie o loop")
        return
    with open(LOG, encoding="utf-8", errors="replace") as f:
        linhas = f.readlines()[-300:]
    nota(f"{html.escape(str(LOG))} · últimas {len(linhas)} linhas · atualiza a cada 10s")
    st.code("".join(linhas) or "(vazio)", language=None, height=560)


for aba, fn in zip(abas, [aba_carteira, aba_ordens, aba_sinais, aba_universo, aba_backtest, aba_log]):
    with aba:
        protegido(fn)
