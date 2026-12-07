"""Coleta de preços e fundamentos (Yahoo Finance: B3 com sufixo .SA, EUA e cripto -USD)."""
import pandas as pd
import yfinance as yf


def historico(ticker: str, periodo: str = "2y") -> pd.DataFrame:
    df = yf.download(ticker, period=periodo, interval="1d", progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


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
    try:
        info = yf.Ticker(ticker).info
    except Exception:
        return {}
    chaves = ["trailingPE", "forwardPE", "priceToBook", "returnOnEquity", "debtToEquity",
              "dividendYield", "earningsGrowth", "revenueGrowth", "pegRatio", "profitMargins",
              "currentRatio", "marketCap"]
    return {k: info.get(k) for k in chaves}
