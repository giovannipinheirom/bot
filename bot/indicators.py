"""Cálculos técnicos."""
import numpy as np
import pandas as pd


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    ganho = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    perda = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + ganho / perda.replace(0, np.nan))


def calcular(df: pd.DataFrame) -> dict:
    c = df["Close"]
    ret = c.pct_change()
    macd = c.ewm(span=12).mean() - c.ewm(span=26).mean()
    sinal = macd.ewm(span=9).mean()
    topo = c.cummax()
    def var(n):
        return float(c.iloc[-1] / c.iloc[-n - 1] - 1) if len(c) > n else 0.0
    return {
        "preco": float(c.iloc[-1]),
        "sma50": float(c.rolling(50).mean().iloc[-1]),
        "sma200": float(c.rolling(200).mean().iloc[-1]) if len(c) >= 200 else float(c.mean()),
        "rsi": float(rsi(c).iloc[-1]),
        "macd_hist": float((macd - sinal).iloc[-1]),
        "vol_anual": float(ret.tail(60).std() * np.sqrt(252)),
        "drawdown": float(c.iloc[-1] / topo.iloc[-1] - 1),
        "ret_1m": var(21), "ret_3m": var(63), "ret_6m": var(126), "ret_12m": var(252),
        "maxima_52s": float(c.tail(252).max()),
        "volume_rel": float(df["Volume"].tail(5).mean() / max(df["Volume"].tail(60).mean(), 1)),
    }
