"""
Aprendizado contínuo: o bot confere as próprias previsões e ajusta o peso de cada mestre (e do LLM).

1. DIÁRIO   todo dia o ciclo grava o voto de cada mestre/LLM em cada ativo analisado e o preço (R$).
2. CORREÇÃO depois de `horizonte_dias`, compara voto x retorno. Medida principal: IC (correlação de
            postos entre voto e retorno futuro entre os ativos do mesmo mercado no mesmo dia). IC > 0 =
            os ativos que o mestre preferia foram melhor que os outros. Também a taxa de acerto do sinal
            contra a média do mercado.
3. HISTÓRICO `python main.py calibrar` refaz os votos dos mestres em cada fim de mês dos últimos anos
            (só com dados disponíveis na data, universo dos índices da época) e mede o IC: é o ponto de
            partida, para não começar no chute. O LLM não tem histórico honesto (o modelo já "leu" o
            futuro): ele só é medido ao vivo.
4. PESOS    peso = peso_base x clip(1 + IC_confiável / IC_referência, 0, peso_max_x), onde IC_confiável
            junta histórico e vivo e é encolhido para zero enquanto há pouca evidência. Quem erra de forma
            consistente vai a zero; quem acerta ganha até peso_max_x. Muda no máx. `passo_max` por dia.
5. ORDENS   cada compra/venda é conferida depois do horizonte (a venda evitou perda? o stop vendeu no
            fundo?) e vira diagnóstico. Regras de risco NÃO mudam sozinhas: o painel sugere.

Contagem de evidência em "períodos independentes": janelas que não se sobrepõem (votos diários com
horizonte de 21 dias têm só ~1 observação nova a cada 21 dias, não 21).
"""
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from . import universo

ARQ_PRIOR = Path("dados/aprendizado/prior.json")
PADRAO = {"ativo": True, "horizonte_dias": 21, "ic_referencia": 0.05, "confianca_n0": 12, "confianca_n0_eventos": 30,
          "peso_hist_max": 36, "passo_max": 0.10, "peso_max_x": 3.0}


def params(cfg: dict) -> dict:
    return {**PADRAO, **(cfg.get("aprendizado") or {})}


def mercado(ticker: str) -> str:
    return universo.indice_de(ticker)


def mestres_do(mercado_: str) -> set:
    """Quem vota em cada mercado (+ o LLM e o LLM por tipo de notícia)."""
    from . import strategies
    from .noticias import TIPOS
    return set(strategies.CRIPTO if mercado_ == "cripto" else strategies.ACOES) | {"noticias_llm"} \
        | {f"llm:{t}" for t in TIPOS}


# ============================================================================ banco
def criar_tabelas(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS obs_votos(data TEXT, ticker TEXT, mestre TEXT, voto REAL,
                                         PRIMARY KEY(data, ticker, mestre));
    CREATE TABLE IF NOT EXISTS obs_precos(data TEXT, ticker TEXT, preco REAL, PRIMARY KEY(data, ticker));
    CREATE TABLE IF NOT EXISTS pesos_aprendidos(data TEXT, mercado TEXT, mestre TEXT, peso REAL, peso_base REAL,
                                                ic_hist REAL, n_hist REAL, ic_vivo REAL, n_vivo REAL,
                                                acerto_vivo REAL, PRIMARY KEY(data, mercado, mestre));
    CREATE TABLE IF NOT EXISTS avaliacao_ordens(ts TEXT, ticker TEXT, lado TEXT, tipo TEXT, preco REAL,
                                                preco_depois REAL, ret_depois REAL, ret_mercado REAL,
                                                bom INTEGER, PRIMARY KEY(ts, ticker, lado));
    """)
    db.commit()


def registrar(db, dia: str, votos: dict, precos: dict):
    """Diário: 1 foto por dia (a 1ª do dia vale; votos do LLM que chegarem mais tarde no dia entram)."""
    db.executemany("INSERT OR IGNORE INTO obs_votos VALUES(?,?,?,?)",
                   [(dia, t, m, float(v)) for t, vs in votos.items() for m, v in vs.items() if v is not None])
    db.executemany("INSERT OR IGNORE INTO obs_precos VALUES(?,?,?)",
                   [(dia, t, float(p)) for t, p in precos.items() if p and np.isfinite(p)])
    db.commit()


# ============================================================================ correção
def retornos_futuros(precos: pd.DataFrame, horizonte: int, tolerancia: int = 7) -> pd.DataFrame:
    """precos: colunas data, ticker, preco -> data, ticker, ret (do dia até o 1º preço após `horizonte` dias)."""
    if precos.empty:
        return pd.DataFrame(columns=["data", "ticker", "ret"])
    p = precos.assign(data=pd.to_datetime(precos["data"])).pivot_table(
        index="data", columns="ticker", values="preco", aggfunc="first").sort_index()
    datas = p.index.values
    alvo = np.searchsorted(datas, (p.index + pd.Timedelta(days=horizonte)).values)
    ok = alvo < len(datas)
    ok[ok] &= datas[alvo[ok]] <= (p.index[ok] + pd.Timedelta(days=horizonte + tolerancia)).values
    v = p.to_numpy()
    fut = np.full_like(v, np.nan)
    fut[ok] = v[alvo[ok]]
    r = pd.DataFrame(fut / v - 1, index=p.index, columns=p.columns)
    return r.stack().rename("ret").reset_index().dropna(subset=["ret"]).reset_index(drop=True)


def _spearman(a: np.ndarray, b: np.ndarray) -> float:
    ra, rb = pd.Series(a).rank().to_numpy(), pd.Series(b).rank().to_numpy()
    if ra.std() == 0 or rb.std() == 0:
        return np.nan
    return float(np.corrcoef(ra, rb)[0, 1])


def ic_por_data(votos: pd.DataFrame, rets: pd.DataFrame, min_ativos: int = 5) -> pd.DataFrame:
    """Por (data, mercado, mestre): IC de postos, nº de ativos e taxa de acerto (voto != 0 contra a
    média do mercado no dia). votos: data, ticker, mestre, voto; rets: data, ticker, ret."""
    if votos.empty or rets.empty:
        return pd.DataFrame(columns=["data", "mercado", "mestre", "ic", "n", "acertos", "chutes"])
    v = votos.assign(data=pd.to_datetime(votos["data"]))
    r = rets.assign(data=pd.to_datetime(rets["data"])).dropna(subset=["ret"])
    r["mercado"] = r["ticker"].map(mercado)
    r["exc"] = r["ret"] - r.groupby(["data", "mercado"])["ret"].transform("mean")
    x = v.merge(r, on=["data", "ticker"]).dropna(subset=["voto"])
    out = []
    for (d, mk, m), g in x.groupby(["data", "mercado", "mestre"]):
        if len(g) < min_ativos:
            continue
        nz = g[g["voto"] != 0]
        out.append({"data": d, "mercado": mk, "mestre": m, "ic": _spearman(g["voto"].to_numpy(), g["ret"].to_numpy()),
                    "n": len(g), "acertos": int((np.sign(nz["voto"]) == np.sign(nz["exc"])).sum()),
                    "chutes": len(nz)})
    return pd.DataFrame(out)


def resumo(ic: pd.DataFrame, horizonte: int) -> dict:
    """{mercado: {mestre: {ic, n (períodos independentes), t, acerto, datas}}}."""
    out = {}
    if ic.empty:
        return out
    for (mk, m), g in ic.dropna(subset=["ic"]).groupby(["mercado", "mestre"]):
        g = g.sort_values("data")
        # janelas independentes: uma data a cada `horizonte` dias
        indep, ultimo = [], None
        for d, val in zip(g["data"], g["ic"]):
            if ultimo is None or (d - ultimo).days >= horizonte:
                indep.append(val)
                ultimo = d
        n = len(indep)
        ic_m = float(g["ic"].mean())
        dp = float(np.std(indep, ddof=1)) if n > 1 else np.nan
        chutes = g["chutes"].sum()
        out.setdefault(mk, {})[m] = {
            "ic": ic_m, "n": n, "t": ic_m / (dp / np.sqrt(n)) if n > 1 and dp > 0 else None,
            "acerto": float(g["acertos"].sum() / chutes) if chutes else None, "datas": len(g)}
    return out


def acerto_noticias(noticias: pd.DataFrame, precos: pd.DataFrame, horizonte: int, min_n: int = 8) -> dict:
    """Acerto do LLM por TIPO de notícia: cada notícia é um evento (voto = sentimento x confiança), conferido
    contra o retorno do ativo menos o do mercado nos `horizonte` dias seguintes à publicação.
    {mercado: {"llm:<tipo>": {ic, n, acerto, datas}}}."""
    if noticias is None or noticias.empty or precos.empty:
        return {}
    p = precos.assign(data=pd.to_datetime(precos["data"])).pivot_table(
        index="data", columns="ticker", values="preco", aggfunc="first").sort_index()
    idx = p.index
    linhas = []
    for r in noticias.dropna(subset=["voto"]).itertuples():
        if r.ticker not in p:
            continue
        d0 = pd.Timestamp(r.data).normalize()
        i0, i1 = idx.searchsorted(d0), idx.searchsorted(d0 + pd.Timedelta(days=horizonte))
        if i1 >= len(idx) or i0 >= len(idx) or idx[i1] > d0 + pd.Timedelta(days=horizonte + 7):
            continue
        a, b = p[r.ticker].iloc[i0], p[r.ticker].iloc[i1]
        if pd.isna(a) or pd.isna(b):
            continue
        mk = mercado(r.ticker)
        cols = [c for c in p.columns if mercado(c) == mk]
        rm = (p[cols].iloc[i1] / p[cols].iloc[i0] - 1).mean()
        linhas.append((mk, f"llm:{r.tipo or 'outro'}", float(r.voto), b / a - 1 - (rm if pd.notna(rm) else 0)))
    out = {}
    for (mk, m), g in pd.DataFrame(linhas, columns=["mk", "m", "voto", "exc"]).groupby(["mk", "m"]):
        nz = g[g["voto"] != 0]
        ic = _spearman(g["voto"].to_numpy(), g["exc"].to_numpy()) if len(g) >= min_n else np.nan
        out.setdefault(mk, {})[m] = {
            "ic": None if np.isnan(ic) else ic, "n": len(g), "datas": len(g),
            "acerto": float((np.sign(nz["voto"]) == np.sign(nz["exc"])).mean()) if len(nz) else None}
    return out


# ============================================================================ pesos
def calcular_pesos(base: dict, prior: dict, vivo: dict, anterior: dict, p: dict) -> dict:
    """{(mercado, mestre): dict(peso, ...)}. base: pesos do config; prior/vivo: saída de resumo();
    anterior: {(mercado, mestre): peso} do último dia (para limitar o passo)."""
    chaves = {(mk, m) for fonte in (prior, vivo) for mk, ms in fonte.items() for m in ms if not m.startswith("_")}
    chaves |= {(mk, m) for mk in universo.INDICES for m in base}
    chaves = {(mk, m) for mk, m in chaves if m in mestres_do(mk)}
    out = {}
    for mk, m in sorted(chaves):
        b = float(base.get(m, 1.0))
        h, v = (prior.get(mk) or {}).get(m) or {}, (vivo.get(mk) or {}).get(m) or {}
        nh = min(float(h.get("n") or 0), p["peso_hist_max"]) if h.get("ic") is not None else 0.0
        nv = float(v.get("n") or 0) if v.get("ic") is not None else 0.0
        if nh + nv > 0:
            ic = (nh * h.get("ic", 0) + nv * v.get("ic", 0)) / (nh + nv)
            n0 = p["confianca_n0_eventos"] if m.startswith("llm:") else p["confianca_n0"]
            confianca = (nh + nv) / (nh + nv + n0)
            alvo = b * float(np.clip(1 + ic * confianca / p["ic_referencia"], 0, p["peso_max_x"]))
        else:
            alvo = b
        ant = anterior.get((mk, m))
        if ant is not None:
            passo = max(p["passo_max"] * ant, 0.05)
            alvo = float(np.clip(alvo, ant - passo, ant + passo))
        out[(mk, m)] = {"peso": round(alvo, 4), "peso_base": b, "ic_hist": h.get("ic"), "n_hist": h.get("n"),
                        "ic_vivo": v.get("ic"), "n_vivo": v.get("n"), "acerto_vivo": v.get("acerto")}
    return out


def ler_prior() -> dict:
    try:
        return json.loads(ARQ_PRIOR.read_text(encoding="utf-8"))
    except Exception:
        return {}


def salvar_prior(novo: dict, fonte: str):
    ARQ_PRIOR.parent.mkdir(parents=True, exist_ok=True)
    atual = ler_prior()
    for mk, ms in novo.items():
        atual[mk] = {m: {**v, "fonte": fonte} for m, v in ms.items()}
    ARQ_PRIOR.write_text(json.dumps(atual, ensure_ascii=False, indent=1, default=float), encoding="utf-8")


# ============================================================================ ordens
def tipo_ordem(lado: str, motivo: str) -> str:
    mo = (motivo or "").upper()
    if lado == "COMPRA":
        return "COMPRA"
    if "STOP" in mo:
        return "VENDA: STOP"
    if "TAKE PROFIT" in mo:
        return "VENDA: TAKE PROFIT"
    if "ÍNDICE" in mo or "INDICE" in mo:
        return "VENDA: SAIU DO ÍNDICE"
    return "VENDA: SCORE"


def avaliar_ordens(db, horizonte: int) -> pd.DataFrame:
    """Confere cada ordem com o preço `horizonte` dias depois. Compra boa: subiu mais que o mercado.
    Venda boa: o papel foi pior que o mercado depois (a venda evitou perda relativa)."""
    ops = pd.read_sql_query("SELECT ts, ticker, lado, preco, motivo FROM operacoes", db)
    pr = pd.read_sql_query("SELECT data, ticker, preco FROM obs_precos", db)
    if ops.empty or pr.empty:
        return pd.DataFrame()
    pr["data"] = pd.to_datetime(pr["data"])
    pr["mercado"] = pr["ticker"].map(mercado)
    tab = pr.pivot_table(index="data", columns="ticker", values="preco", aggfunc="first").sort_index()
    linhas = []
    for o in ops.itertuples():
        d0 = pd.Timestamp(o.ts).normalize()
        alvo = d0 + pd.Timedelta(days=horizonte)
        i1 = tab.index.searchsorted(alvo)
        if i1 >= len(tab) or tab.index[i1] > alvo + pd.Timedelta(days=7) or o.ticker not in tab:
            continue
        i0 = min(tab.index.searchsorted(d0), len(tab) - 1)
        p1 = tab[o.ticker].iloc[i1]
        if pd.isna(p1):
            continue
        mk = mercado(o.ticker)
        cols = [c for c in tab.columns if mercado(c) == mk]
        rm = (tab[cols].iloc[i1] / tab[cols].iloc[i0] - 1).mean()
        ret = p1 / o.preco - 1
        rel = ret - (rm if pd.notna(rm) else 0.0)
        tipo = tipo_ordem(o.lado, o.motivo)
        linhas.append((o.ts, o.ticker, o.lado, tipo, o.preco, float(p1), float(ret),
                       float(rm) if pd.notna(rm) else None, int(rel > 0 if o.lado == "COMPRA" else rel < 0)))
    if linhas:
        db.executemany("INSERT OR REPLACE INTO avaliacao_ordens VALUES(?,?,?,?,?,?,?,?,?)", linhas)
        db.commit()
    return pd.read_sql_query("SELECT * FROM avaliacao_ordens", db)


def diagnostico(av: pd.DataFrame, min_casos: int = 8) -> list[str]:
    """Sugestões (não automáticas) a partir do que deu errado."""
    if av is None or av.empty:
        return []
    out = []
    for tipo, g in av.groupby("tipo"):
        n, taxa = len(g), g["bom"].mean()
        if n < min_casos:
            continue
        if tipo == "VENDA: STOP" and taxa < 0.4:
            out.append(f"STOP: em {1 - taxa:.0%} de {n} casos o papel se recuperou depois da venda. "
                       "O stop pode estar apertado demais (risco.stop_loss).")
        elif tipo == "VENDA: TAKE PROFIT" and taxa < 0.4:
            out.append(f"TAKE PROFIT: em {1 - taxa:.0%} de {n} casos o papel continuou subindo mais que o mercado. "
                       "Pode estar realizando lucro cedo demais (risco.take_profit).")
        elif tipo == "COMPRA" and taxa < 0.45:
            out.append(f"COMPRAS: só {taxa:.0%} de {n} compras bateram o mercado em seguida. "
                       "Considere subir risco.limiar_compra.")
        elif tipo == "VENDA: SCORE" and taxa < 0.4:
            out.append(f"VENDAS POR SCORE: em {1 - taxa:.0%} de {n} casos o papel foi melhor que o mercado "
                       "depois. Considere baixar risco.limiar_venda.")
    return out


# ============================================================================ orquestração
class Aprendizado:
    def __init__(self, db, cfg: dict):
        self.db, self.cfg, self.p = db, cfg, params(cfg)
        criar_tabelas(db)

    @property
    def ativo(self) -> bool:
        return bool(self.p["ativo"])

    def registrar_dia(self, dia: str, votos: dict, precos: dict):
        registrar(self.db, dia, votos, precos)

    def pesos_atuais(self) -> dict:
        """{mercado: {mestre: peso}} do último dia calculado (vazio se nunca calculou)."""
        r = self.db.execute("SELECT mercado, mestre, peso FROM pesos_aprendidos WHERE peso IS NOT NULL "
                            "AND data = (SELECT MAX(data) FROM pesos_aprendidos)").fetchall()
        out = {}
        for mk, m, w in r:
            out.setdefault(mk, {})[m] = w
        return out

    def atualizar(self, hoje: date | None = None, forcar: bool = False, log=print) -> dict:
        """1x por dia: corrige as previsões vencidas, recalcula pesos, avalia ordens."""
        hoje = str(hoje or date.today())
        ja = self.db.execute("SELECT 1 FROM pesos_aprendidos WHERE data=? LIMIT 1", (hoje,)).fetchone()
        if ja and not forcar:
            return self.pesos_atuais()
        h = int(self.p["horizonte_dias"])
        votos = pd.read_sql_query("SELECT data, ticker, mestre, voto FROM obs_votos", self.db)
        precos = pd.read_sql_query("SELECT data, ticker, preco FROM obs_precos", self.db)
        vivo = resumo(ic_por_data(votos, retornos_futuros(precos, h)), h)
        try:  # acerto do LLM por tipo de notícia
            from .noticias import criar_tabelas as _ct
            _ct(self.db)
            nt = pd.read_sql_query("SELECT ticker, tipo, publicado, visto_em, sentimento * confianca AS voto "
                                   "FROM noticias WHERE relevante=1 AND analisado_em IS NOT NULL", self.db)
            if not nt.empty:
                nt["data"] = pd.to_datetime(nt["publicado"], errors="coerce").fillna(pd.to_datetime(nt["visto_em"]))
                for mk, ms in acerto_noticias(nt, precos, h).items():
                    vivo.setdefault(mk, {}).update(ms)
        except Exception as e:
            if log:
                log(f"[aprendizado] acerto por tipo de notícia indisponível ({e.__class__.__name__})")
        ant_d = self.db.execute("SELECT MAX(data) FROM pesos_aprendidos WHERE data < ?", (hoje,)).fetchone()[0]
        anterior = {(mk, m): w for mk, m, w in self.db.execute(
            "SELECT mercado, mestre, peso FROM pesos_aprendidos WHERE data=?", (ant_d,))} if ant_d else {}
        novos = calcular_pesos(self.cfg.get("pesos") or {}, ler_prior(), vivo, anterior, self.p)
        self.db.execute("DELETE FROM pesos_aprendidos WHERE data=?", (hoje,))
        self.db.executemany("INSERT INTO pesos_aprendidos VALUES(?,?,?,?,?,?,?,?,?,?)",
                            [(hoje, mk, m, d["peso"], d["peso_base"], d["ic_hist"], d["n_hist"], d["ic_vivo"],
                              d["n_vivo"], d["acerto_vivo"]) for (mk, m), d in novos.items()])
        # acerto do sistema todo (score final), só para acompanhar: não é peso
        self.db.executemany("INSERT INTO pesos_aprendidos VALUES(?,?,?,?,?,?,?,?,?,?)",
                            [(hoje, mk, "_score", None, None, None, None, r.get("ic"), r.get("n"), r.get("acerto"))
                             for mk, ms in vivo.items() for m, r in ms.items() if m == "_score"])
        self.db.commit()
        av = avaliar_ordens(self.db, h)
        if log:
            n_corr = sum(v["datas"] for ms in vivo.values() for v in ms.values())
            log(f"[aprendizado] {n_corr} previsões corrigidas; pesos de {len(novos)} mestres/mercados atualizados"
                + (f"; {len(av)} ordens conferidas" if not av.empty else ""))
            for s in diagnostico(av):
                log(f"[aprendizado] sugestão: {s}")
        return self.pesos_atuais()


# ============================================================================ histórico (prior)
def votos_historicos(px: pd.DataFrame, comp=None, fundamentos=None, horizonte: int = 21, inicio=None,
                     min_hist: int = 260, log=print) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Refaz os votos dos mestres em cada fim de mês, só com o passado de cada data.
    px: preços (R$) diários; comp: .em(data) -> membros do índice na data (sem viés de sobrevivência);
    fundamentos(ticker, data) -> dict no formato do Yahoo/CVM (ou None: só técnicos).
    Retorna (votos: data, ticker, mestre, voto; rets: data, ticker, ret)."""
    from . import indicators, strategies
    px = px.sort_index()
    idx = px.index
    fins = pd.Series(idx, index=idx).groupby(idx.to_period("M")).max().to_numpy()
    if inicio is not None:
        fins = fins[fins >= np.datetime64(pd.Timestamp(inicio))]
    vals = px.to_numpy()
    votos, rets = [], []
    for k, d in enumerate(fins):
        d = pd.Timestamp(d)
        i = idx.searchsorted(d, side="right")
        j = idx.searchsorted(d + pd.Timedelta(days=horizonte))
        if j >= len(idx) or i < min_hist:
            continue
        membros = comp.em(d) if comp is not None else set(px.columns)
        for c, t in enumerate(px.columns):
            if t not in membros:
                continue
            s = vals[max(0, i - 300):i, c]
            s = s[~np.isnan(s)]
            if len(s) < min_hist or np.isnan(vals[i - 1, c]) or np.isnan(vals[j, c]):
                continue
            df = pd.DataFrame({"Close": s, "Volume": 1.0})
            try:
                tec = indicators.calcular(df)
                f = (fundamentos(t, d) if fundamentos else None) or {}
                sinais = strategies.avaliar(t, tec, f)
            except Exception:
                continue
            for m, (v, _) in sinais.items():
                votos.append((d, t, m, v))
            rets.append((d, t, vals[j, c] / vals[i - 1, c] - 1))
        if log and (k % 12 == 0 or k == len(fins) - 1):
            log(f"[calibrar] {d:%m/%Y}: {len(rets)} observações até aqui")
    return (pd.DataFrame(votos, columns=["data", "ticker", "mestre", "voto"]),
            pd.DataFrame(rets, columns=["data", "ticker", "ret"]))
