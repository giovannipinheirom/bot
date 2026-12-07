"""Ações dos EUA: dividendos na data ex real (Yahoo) entram no retorno e pagam 30% retidos no mesmo dia."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import precos  # noqa: E402
from bot.backtest import simular  # noqa: E402
from bot.impostos import Regras  # noqa: E402

IDX = pd.bdate_range("2021-01-04", "2021-03-31")
EX = pd.Timestamp("2021-02-05")          # data ex; data-com = 04/02
DIV = 2.0                                # US$ 2 por ação sobre US$ 100 = 2%


def _yahoo(ticker, start=None, auto_adjust=True, actions=False, **_):
    """Imita o yfinance: o preço cai o valor do dividendo na data ex; com auto_adjust, os preços
    anteriores à data ex são multiplicados por (1 - dividendo/fechamento da data-com)."""
    close = pd.Series(100.0, index=IDX)
    close[IDX >= EX] = 100.0 - DIV
    df = pd.DataFrame({"Close": close})
    if auto_adjust:
        df.loc[df.index < EX, "Close"] *= 1 - DIV / 100.0
    if actions:
        df["Dividends"] = 0.0
        df.loc[EX, "Dividends"] = DIV
        df["Stock Splits"] = 0.0
    return df


def test_dividendo_eua_na_data_ex_com_30_retidos(monkeypatch, tmp_path):
    import yfinance as yf
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(yf, "download", _yahoo)
    monkeypatch.setattr(precos, "dolar", lambda inicio: pd.Series(5.0, index=IDX))  # câmbio fixo

    px = precos.carregar(["KO"], "2021-01-01")
    dy = precos.dividend_yield(["KO"], "2021-01-01")
    assert dy.loc[EX, "KO"] == pytest.approx(0.02)                 # 2 ÷ fechamento da data-com (100)
    assert dy["KO"].drop(EX).abs().sum() == 0

    def segura(h, ctx=None, **_):
        return pd.Series({"KO": 1.0})

    cdi = pd.Series(0.0, index=px.index)
    rebal = {px.index[0]}
    ir = {"regras": Regras(), "capital": 100_000.0, "dy": dy.reindex(px.index).fillna(0).to_numpy()}
    eq, *_ = simular(px, cdi, segura, {}, np.zeros(1), rebal, ir=ir)
    sem, *_ = simular(px, cdi, segura, {}, np.zeros(1), rebal)

    vespera = px.index[px.index.get_loc(EX) - 1]
    assert sem[EX] / sem[vespera] == pytest.approx(1.0)                   # preço cai 2%, dividendo repõe 2%
    assert eq[EX] / eq[vespera] == pytest.approx(1 - 0.30 * 0.02, rel=1e-9)  # fica 70% do dividendo
    assert eq[vespera] == pytest.approx(sem[vespera])                     # nada antes da data ex
