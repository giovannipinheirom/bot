"""
Dados históricos para o backtest, todos convertidos para REAIS (BRL).
- Preços: Yahoo Finance, com cache em dados/<ticker>.csv
- Dólar (PTAX) e CDI diário: API pública do Banco Central (SGS), com fallback.
"""
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

CACHE = Path("dados")
SGS = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{n}/dados?formato=json&dataInicial={i}&dataFinal={f}"


def em_reais(ticker: str) -> bool:
    return ticker.endswith(".SA") or ticker in ("^BVSP",)


def _cache(nome: str, baixar) -> pd.Series:
    CACHE.mkdir(exist_ok=True)
    arq = CACHE / f"{nome.replace('^', '_').replace('=', '_')}.csv"
    if arq.exists() and datetime.now().timestamp() - arq.stat().st_mtime < 20 * 3600:
        return pd.read_csv(arq, index_col=0, parse_dates=True).iloc[:, 0]
    s = baixar()
    if s is not None and len(s):
        s.rename(nome).to_csv(arq)
    elif arq.exists():  # sem internet: usa cache antigo
        return pd.read_csv(arq, index_col=0, parse_dates=True).iloc[:, 0]
    return s


def _yahoo(ticker: str, inicio: str) -> pd.Series:
    import yfinance as yf
    df = yf.download(ticker, start=inicio, interval="1d", progress=False, auto_adjust=True)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    c = df["Close"]
    if isinstance(c, pd.DataFrame):
        c = c.iloc[:, 0]
    c.index = pd.to_datetime(c.index).tz_localize(None)
    return c.dropna()


def _sgs(serie: int, inicio: str) -> pd.Series:
    """Baixa série do Banco Central em janelas de 5 anos (limite da API é 10)."""
    partes, ini = [], pd.Timestamp(inicio)
    hoje = pd.Timestamp(date.today())
    while ini <= hoje:
        fim = min(ini + pd.DateOffset(years=5) - timedelta(days=1), hoje)
        r = requests.get(SGS.format(n=serie, i=ini.strftime("%d/%m/%Y"), f=fim.strftime("%d/%m/%Y")), timeout=30)
        r.raise_for_status()
        partes += r.json()
        ini = fim + timedelta(days=1)
    s = pd.Series({pd.to_datetime(p["data"], dayfirst=True): float(p["valor"]) for p in partes})
    return s.sort_index()


def dolar(inicio: str) -> pd.Series:
    def baixar():
        try:
            return _sgs(1, inicio)  # PTAX venda
        except Exception:
            return _yahoo("BRL=X", inicio)
    return _cache("USDBRL", baixar)


def cdi_diario(inicio: str, fallback_anual: float) -> pd.Series:
    """Taxa CDI por dia útil (fração, ex.: 0.0004). Fallback: taxa anual fixa."""
    def baixar():
        try:
            return _sgs(12, inicio) / 100
        except Exception:
            return None
    s = _cache("CDI", baixar)
    if s is None or not len(s):
        print(f"[aviso] CDI indisponível — usando {fallback_anual:.0%} a.a. fixo")
        dias = pd.bdate_range(inicio, date.today())
        s = pd.Series((1 + fallback_anual) ** (1 / 252) - 1, index=dias)
    return s


def carregar(tickers: list[str], inicio: str) -> pd.DataFrame:
    """DataFrame de fechamentos em BRL, colunas = tickers. NaN antes do ativo existir."""
    usd = dolar(inicio)
    cols = {}
    for t in tickers:
        s = _cache(t, lambda t=t: _yahoo(t, inicio))
        if s is None or not len(s):
            print(f"[aviso] sem dados para {t}, ignorado")
            continue
        if not em_reais(t):
            s = s * usd.reindex(s.index.union(usd.index)).ffill().reindex(s.index)
        cols[t] = s
    px = pd.DataFrame(cols).sort_index()
    px = px[px.index >= pd.Timestamp(inicio)]
    return ffill_vivos(px).dropna(how="all")


def ffill_vivos(px: pd.DataFrame, tolerancia_dias: int = 10) -> pd.DataFrame:
    """Repete o último preço em feriados/fins de semana, mas NÃO depois que o papel parou de ser
    negociado (senão uma empresa que saiu da bolsa ficaria com preço congelado para sempre)."""
    out = px.ffill()
    fim_geral = px.index[-1] if len(px) else None
    for c in px.columns:
        ult = px[c].last_valid_index()
        if ult is not None and (fim_geral - ult).days > tolerancia_dias:
            out.loc[out.index > ult, c] = np.nan
    return out


# ---------------------------------------------------------------- modo sintético
def sintetico(tickers: list[str], inicio: str, seed: int = 7):
    """Preços falsos com regimes de alta/baixa — só para testar o código sem internet."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range(inicio, date.today(), freq="D")
    cols = {}
    for k, t in enumerate(tickers):
        cripto = t.endswith("-USD")
        vol = 0.045 if cripto else 0.018
        regime = np.repeat(rng.normal(0.0006, 0.004 if cripto else 0.0015, len(idx) // 90 + 1), 90)[: len(idx)]
        r = regime + rng.normal(0, vol, len(idx))
        s = pd.Series(100 * np.exp(np.cumsum(r)), index=idx)
        s.iloc[: int(len(idx) * 0.1 * (k % 4))] = np.nan  # ativos que "nascem" depois
        if not cripto:
            s = s[s.index.dayofweek < 5]
        cols[t] = s
    px = pd.DataFrame(cols).ffill()
    cdi = pd.Series(1.10 ** (1 / 252) - 1, index=pd.bdate_range(inicio, date.today()))
    return px, cdi


# ---------------------------------------------------------------- preço "cru" (para múltiplos)
def _bruto_yahoo(ticker: str, inicio: str) -> pd.Series:
    """Fechamento como era negociado na época: desfaz o ajuste de desdobramentos/bonificações."""
    import yfinance as yf
    df = yf.download(ticker, start=inicio, interval="1d", progress=False, auto_adjust=False, actions=True)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.index = pd.to_datetime(df.index).tz_localize(None)
    split = df.get("Stock Splits", pd.Series(0, index=df.index)).replace(0, 1).fillna(1)
    # fator = produto dos desdobramentos que ainda vão acontecer depois de cada data
    fator = split[::-1].cumprod()[::-1].shift(-1).fillna(1)
    return (df["Close"] * fator).dropna()


def brutos(tickers: list[str], inicio: str) -> pd.DataFrame:
    cols = {}
    for t in tickers:
        s = _cache(f"{t}_bruto", lambda t=t: _bruto_yahoo(t, inicio))
        if s is not None and len(s):
            cols[t] = s
    return ffill_vivos(pd.DataFrame(cols).sort_index())


# ---------------------------------------------------------------- dividendos (para o IR)
def _dy_yahoo(ticker: str, inicio: str) -> pd.Series:
    """Dividend yield de cada data-com: dividendo ÷ fechamento anterior (mesma base de ajuste)."""
    import yfinance as yf
    df = yf.download(ticker, start=inicio, interval="1d", progress=False, auto_adjust=False, actions=True)
    if df is None or df.empty:
        return pd.Series(dtype=float)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.index = pd.to_datetime(df.index).tz_localize(None)
    if "Dividends" not in df:
        return pd.Series(0.0, index=df.index)
    return (df["Dividends"] / df["Close"].shift()).fillna(0.0)


def dividend_yield(tickers: list[str], inicio: str) -> pd.DataFrame:
    cols = {}
    for t in tickers:
        s = _cache(f"{t}_dy", lambda t=t: _dy_yahoo(t, inicio))
        if s is not None and len(s):
            cols[t] = s
    return pd.DataFrame(cols).fillna(0.0)
