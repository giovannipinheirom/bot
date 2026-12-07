"""Coleta de preços e fundamentos (Yahoo Finance: B3 com sufixo .SA, EUA; cripto -USD pela Binance)."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import pandas as pd
import yfinance as yf


def historico(ticker: str, periodo: str = "2y") -> pd.DataFrame:
    df = yf.download(ticker, period=periodo, interval="1d", progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


def _binance(ticker: str, dias: int = 730) -> pd.DataFrame | None:
    """Candles diários da Binance (par em USDT) com colunas Close e Volume (US$)."""
    from . import cripto
    try:
        k = cripto.klines_api(ticker[:-4] + "USDT", str((pd.Timestamp.now() - pd.Timedelta(days=dias)).date()))
    except Exception:
        return None
    if k.empty:
        return None
    return pd.DataFrame({"Close": k["fech"].to_numpy(), "Volume": k["volume"].to_numpy()},
                        index=pd.DatetimeIndex(k["data"])).sort_index()


def _yahoo_lote(tickers: list[str], periodo: str) -> dict:
    df = yf.download(tickers, period=periodo, interval="1d", progress=False, auto_adjust=True,
                     group_by="ticker", threads=True)
    out = {}
    if df is None or df.empty:
        return out
    for t in tickers:
        try:
            d = df[t] if isinstance(df.columns, pd.MultiIndex) else df
        except KeyError:
            continue
        d = d.dropna(subset=["Close"])
        if not d.empty:
            d.index = pd.to_datetime(d.index).tz_localize(None)
            out[t] = d
    return out


def historicos(tickers: list[str], periodo: str = "2y", tamanho: int = 100, log=print) -> dict:
    """{ticker: OHLCV diário}. Ações em lotes no Yahoo; cripto na Binance (Yahoo se não achar)."""
    out, yahoo = {}, []
    for t in tickers:
        d = _binance(t) if t.endswith("-USD") else None
        if d is not None and len(d):
            out[t] = d
        else:
            yahoo.append(t)
    for k in range(0, len(yahoo), tamanho):
        parte = yahoo[k:k + tamanho]
        if len(yahoo) > tamanho:
            log(f"[yahoo] preços {k + len(parte)}/{len(yahoo)}...")
        try:
            out.update(_yahoo_lote(parte, periodo))
        except Exception as e:
            log(f"[yahoo] falha no lote ({e.__class__.__name__})")
    return out


def dolar_hoje() -> float | None:
    """R$ por US$ agora (Yahoo); se falhar, a última PTAX do Banco Central."""
    try:
        d = yf.download("BRL=X", period="5d", interval="1d", progress=False, auto_adjust=True)
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        v = float(d["Close"].dropna().iloc[-1])
        if 1 < v < 20:
            return v
    except Exception:
        pass
    try:
        from . import precos
        return float(precos.dolar(str((pd.Timestamp.now() - pd.Timedelta(days=30)).date())).dropna().iloc[-1])
    except Exception:
        return None


_CVM = None


def _cvm():
    global _CVM
    if _CVM is None:
        try:
            import yaml
            from .cvm import Fundamentos
            manual = (yaml.safe_load(open("config.yaml", encoding="utf-8")).get("cvm") or {}).get("cnpj_manual")
            _CVM = Fundamentos.carregar(manual)
        except Exception as e:
            print(f"[cvm] indisponível ({e}); usando Yahoo para fundamentos")
            _CVM = False
    return _CVM


def fundamentos(ticker: str, preco: float | None = None) -> dict:
    """Ações B3: último balanço entregue à CVM + preço atual. Demais: Yahoo."""
    if ticker.endswith("-USD"):
        return {}
    if ticker.endswith(".SA") and preco and _cvm():
        from .cvm import indicadores
        d = indicadores(_cvm().em(ticker, pd.Timestamp.now()), preco)
        if d:
            return d
    return _yahoo_info(ticker)


# ---------------------------------------------------------------------------- Yahoo, 1x por dia
CHAVES = ["trailingPE", "forwardPE", "priceToBook", "returnOnEquity", "debtToEquity",
          "dividendYield", "earningsGrowth", "revenueGrowth", "pegRatio", "profitMargins",
          "currentRatio", "marketCap"]
ARQ_FY = Path("dados/fundamentos_yahoo.json")
_FY = None


def _cache_fy() -> dict:
    global _FY
    if _FY is None:
        try:
            _FY = json.loads(ARQ_FY.read_text(encoding="utf-8"))
        except Exception:
            _FY = {}
    return _FY


def _yahoo_info(ticker: str) -> dict:
    """Balanço muda por trimestre: consultar 1x por dia basta (com 500 papéis, consultar a cada ciclo trava)."""
    c, hoje = _cache_fy(), str(date.today())
    if ticker in c and c[ticker][0] == hoje:
        return c[ticker][1]
    try:
        info = yf.Ticker(ticker).info
    except Exception:
        return c[ticker][1] if ticker in c else {}
    d = {k: info.get(k) for k in CHAVES}
    c[ticker] = [hoje, d]
    return d


def preparar_fundamentos(tickers: list[str], workers: int = 8):
    """Busca em paralelo os fundamentos do Yahoo que ainda não foram consultados hoje e guarda."""
    c, hoje = _cache_fy(), str(date.today())
    falta = [t for t in tickers if not t.endswith((".SA", "-USD")) and c.get(t, [None])[0] != hoje]
    if falta:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(_yahoo_info, falta))
        ARQ_FY.parent.mkdir(parents=True, exist_ok=True)
        ARQ_FY.write_text(json.dumps(c), encoding="utf-8")
