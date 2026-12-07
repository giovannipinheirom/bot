"""
Estratégias para backtest. Cada uma recebe o histórico de preços ATÉ a data da decisão
(nunca o futuro) e devolve os pesos-alvo por ativo. O que sobra de 1.0 fica em caixa (rende CDI).

Usam só preço, porque fundamentos "da época" (point-in-time) não estão disponíveis grátis
no Yahoo — testar Buffett/Graham com o P/L de hoje seria trapacear.
"""
import numpy as np
import pandas as pd


def _janela(h: pd.DataFrame, dias: int) -> pd.DataFrame:
    return h[h.index > h.index[-1] - pd.Timedelta(days=dias)]


def _vivos(h: pd.DataFrame, dias: int) -> list[str]:
    """Ativos com histórico completo na janela (evita usar ativo recém-listado sem dados)."""
    inicio = h.index[-1] - pd.Timedelta(days=dias)
    if h.index[0] > inicio:
        return []
    ref = h[h.index <= inicio].iloc[-1]
    return [c for c in h.columns if pd.notna(ref[c]) and pd.notna(h[c].iloc[-1])]


def _retorno(h, dias, ativos):
    ref = h[h.index <= h.index[-1] - pd.Timedelta(days=dias)].iloc[-1]
    return h[ativos].iloc[-1] / ref[ativos] - 1


def _vol(h, dias, ativos):
    r = _janela(h[ativos], dias).pct_change().dropna(how="all")
    r = r[(r != 0).any(axis=1)]  # ignora dias de feriado/fim de semana (preço repetido)
    return r.std() * np.sqrt(252), r


def _igual(ativos):
    return pd.Series(1 / len(ativos), index=ativos) if ativos else pd.Series(dtype=float)


# --------------------------------------------------------------------------- estratégias
def igual(h, **_):
    """Referência: divide igualmente entre todos os ativos disponíveis (comprado sempre)."""
    return _igual(_vivos(h, 30))


def tendencia(h, ma=200, **_):
    """Paul Tudor Jones: só fica no ativo acima da média móvel; senão, caixa."""
    ativos = _vivos(h, ma)
    if not ativos:
        return pd.Series(dtype=float)
    media = _janela(h[ativos], ma).mean()
    acima = [a for a in ativos if h[a].iloc[-1] > media[a]]
    return pd.Series(1 / len(ativos), index=acima)  # fatia dos que caíram vai para caixa


def momentum(h, lookback=180, top=3, **_):
    """Compra os `top` que mais subiram na janela, se o retorno for positivo."""
    ativos = _vivos(h, lookback)
    if not ativos:
        return pd.Series(dtype=float)
    r = _retorno(h, lookback, ativos).sort_values(ascending=False)
    escolhidos = list(r[r > 0].index[:top])
    return pd.Series(1 / top, index=escolhidos)


def risco_paridade(h, vol_dias=60, vol_alvo=0.15, **_):
    """Inspirado em Dalio: peso inverso à volatilidade, ajustado para uma volatilidade-alvo."""
    ativos = _vivos(h, vol_dias)
    if not ativos:
        return pd.Series(dtype=float)
    vol, r = _vol(h, vol_dias, ativos)
    vol = vol.replace(0, np.nan).dropna()
    w = (1 / vol) / (1 / vol).sum()
    return _escalar(w, r, vol_alvo)


def combinado(h, lookback=180, top=5, ma=200, vol_alvo=0.20, max_ativo=0.35, **_):
    """Momentum + filtro de tendência + tamanho pela volatilidade + alvo de risco."""
    ativos = _vivos(h, max(lookback, ma))
    if not ativos:
        return pd.Series(dtype=float)
    media = _janela(h[ativos], ma).mean()
    r = _retorno(h, lookback, ativos)
    ok = r[(r > 0) & (h[ativos].iloc[-1] > media)].sort_values(ascending=False).index[:top]
    if not len(ok):
        return pd.Series(dtype=float)
    vol, ret_d = _vol(h, 60, list(ok))
    vol = vol.replace(0, np.nan).dropna()
    w = (1 / vol) / (1 / vol).sum()
    w = _escalar(w, ret_d, vol_alvo)
    return w.clip(upper=max_ativo)


def _escalar(w, r, vol_alvo):
    """Escala os pesos para a carteira ter ~vol_alvo anual (máx. 100% investido)."""
    cov = r[w.index].cov() * 252
    vol_cart = float(np.sqrt(w @ cov @ w)) if len(w) else 0
    if not vol_cart or np.isnan(vol_cart):
        return w
    return w * min(1.0, vol_alvo / vol_cart)


ESTRATEGIAS = {
    "igual": (igual, [{}]),
    "tendencia": (tendencia, [{"ma": m} for m in (100, 150, 200, 250)]),
    "momentum": (momentum, [{"lookback": l, "top": t} for l in (90, 180, 365) for t in (2, 3, 5)]),
    "risco_paridade": (risco_paridade, [{"vol_dias": v, "vol_alvo": a} for v in (30, 60, 90) for a in (0.10, 0.15, 0.25)]),
    "combinado": (combinado, [{"lookback": l, "top": t, "vol_alvo": a}
                              for l in (90, 180, 365) for t in (3, 5) for a in (0.15, 0.30)]),
}


# =========================================================================== FUNDAMENTOS (CVM)
# Recebem ctx = {"fund": cvm.Fundamentos, "bruto": preços sem ajuste de desdobramento}.
# Só olham ações da B3 (.SA) e só balanços já entregues à CVM na data da decisão.
from .cvm import indicadores as _ind


def _painel(h, ctx) -> pd.DataFrame:
    if not ctx or "fund" not in ctx:
        return pd.DataFrame()
    d = h.index[-1]
    memo = ctx.setdefault("_memo", {})
    if d in memo:
        return memo[d]
    linhas = {}
    bruto = ctx["bruto"]
    for t in _vivos(h, 30):
        if not t.endswith(".SA") or t not in bruto.columns:
            continue
        pb = bruto[t].asof(d)
        f = ctx["fund"].em(t, d)
        if f is None or pd.isna(pb) or (d - f["disponivel"]).days > 550:  # balanço velho demais
            continue
        ind = _ind(f, pb)
        if ind:
            linhas[t] = ind
    memo[d] = pd.DataFrame(linhas).T.astype(float) if linhas else pd.DataFrame()
    return memo[d]


def _final(h, escolhidos, top, tendencia):
    escolhidos = list(escolhidos)[:top]
    if tendencia:  # filtro opcional: só compra quem está acima da média de 200 dias
        media = _janela(h[escolhidos], 200).mean() if escolhidos else None
        escolhidos = [t for t in escolhidos if h[t].iloc[-1] > media[t]]
    return pd.Series(1 / top, index=escolhidos)  # vaga não preenchida fica em caixa (CDI)


def graham(h, ctx=None, top=5, tendencia=False, **_):
    """Margem de segurança: menor P/L x P/VP, exigindo lucro e P/L x P/VP < 22,5."""
    p = _painel(h, ctx)
    if p.empty:
        return pd.Series(dtype=float)
    p = p.dropna(subset=["trailingPE", "priceToBook"])
    g = (p["trailingPE"] * p["priceToBook"])
    return _final(h, g[g < 22.5].sort_values().index, top, tendencia)


def buffett(h, ctx=None, top=5, tendencia=False, roe_min=0.15, pl_max=20, **_):
    """Qualidade a preço justo: ROE alto, dívida controlada, P/L razoável; ordena por ROE."""
    p = _painel(h, ctx)
    if p.empty:
        return pd.Series(dtype=float)
    ok = (p["returnOnEquity"] > roe_min) & (p["trailingPE"] > 0) & (p["trailingPE"] < pl_max) \
        & ~(p["debtToEquity"] > 150) & (p["profitMargins"] > 0.05)
    return _final(h, p[ok].sort_values("returnOnEquity", ascending=False).index, top, tendencia)


def barsi(h, ctx=None, top=5, tendencia=False, dy_min=0.06, **_):
    """Dividendos: maior dividend yield (pagos nos últimos 12m do balanço), com lucro positivo."""
    p = _painel(h, ctx)
    if p.empty:
        return pd.Series(dtype=float)
    ok = (p["dividendYield"] > dy_min) & (p["trailingPE"] > 0)
    return _final(h, p[ok].sort_values("dividendYield", ascending=False).index, top, tendencia)


def lynch(h, ctx=None, top=5, tendencia=False, **_):
    """Crescimento barato: menor PEG (P/L ÷ crescimento do lucro), PEG < 1."""
    p = _painel(h, ctx)
    if p.empty or "pegRatio" not in p:
        return pd.Series(dtype=float)
    peg = p["pegRatio"].dropna()
    return _final(h, peg[(peg > 0) & (peg < 1)].sort_values().index, top, tendencia)


def greenblatt(h, ctx=None, top=5, tendencia=False, **_):
    """Fórmula Mágica: soma dos rankings de EBIT/EV (barata) e ROE (boa)."""
    p = _painel(h, ctx)
    if p.empty:
        return pd.Series(dtype=float)
    p = p.dropna(subset=["ebit_ev", "returnOnEquity"])
    p = p[(p["ebit_ev"] > 0) & (p["returnOnEquity"] > 0)]
    nota = p["ebit_ev"].rank(ascending=False) + p["returnOnEquity"].rank(ascending=False)
    return _final(h, nota.sort_values().index, top, tendencia)


_GRADE_F = [{"top": t, "tendencia": tf} for t in (3, 5, 8) for tf in (False, True)]
ESTRATEGIAS_FUND = {
    "graham": (graham, _GRADE_F),
    "buffett": (buffett, _GRADE_F),
    "barsi": (barsi, _GRADE_F),
    "lynch": (lynch, _GRADE_F),
    "greenblatt": (greenblatt, _GRADE_F),
}
