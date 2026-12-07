"""Coleta de preços e fundamentos (Yahoo Finance: B3 com sufixo .SA, EUA e cripto -USD)."""
import pandas as pd
import yfinance as yf


def historico(ticker: str, periodo: str = "2y") -> pd.DataFrame:
    df = yf.download(ticker, period=periodo, interval="1d", progress=False, auto_adjust=True)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna()


def fundamentos(ticker: str) -> dict:
    if ticker.endswith("-USD"):
        return {}
    try:
        info = yf.Ticker(ticker).info
    except Exception:
        return {}
    chaves = ["trailingPE", "forwardPE", "priceToBook", "returnOnEquity", "debtToEquity",
              "dividendYield", "earningsGrowth", "revenueGrowth", "pegRatio", "profitMargins",
              "currentRatio", "marketCap"]
    return {k: info.get(k) for k in chaves}
