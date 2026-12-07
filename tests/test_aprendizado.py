"""Aprendizado: corrige previsões sem olhar o futuro, premia quem acerta, pune quem erra, avalia ordens."""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import aprendizado as ap  # noqa: E402

P = {**ap.PADRAO}


def test_retornos_futuros_usa_o_primeiro_preco_depois_do_horizonte():
    pr = pd.DataFrame({"data": ["2026-01-01", "2026-01-10", "2026-01-23", "2026-01-25"],
                       "ticker": "A", "preco": [100.0, 110.0, 121.0, 999.0]})
    r = ap.retornos_futuros(pr, 21).set_index("data")["ret"]
    assert r[pd.Timestamp("2026-01-01")] == pytest.approx(0.21)   # 01/01 + 21 = 22/01 -> 1º preço: 23/01
    assert pd.Timestamp("2026-01-10") not in r.index      # 10/01 + 21 = 31/01: não há preço depois disso


def _diario(n_dias=150, n_ativos=20, seed=0):
    """Mestre 'bom' vota no que vai subir nos próximos 21 dias, 'ruim' no contrário, 'ruido' aleatório."""
    rng = np.random.default_rng(seed)
    datas = pd.bdate_range("2026-01-01", periods=n_dias)
    tickers = [f"A{k:02d}3.SA" for k in range(n_ativos)]
    precos = np.cumprod(1 + rng.normal(0, 0.02, (n_dias, n_ativos)), axis=0) * 50
    votos, prs = [], []
    for i, d in enumerate(datas):
        j = datas.searchsorted(d + pd.Timedelta(days=21))
        fut = precos[min(j, n_dias - 1)] / precos[i] - 1
        for k, t in enumerate(tickers):
            v = float(np.sign(fut[k] - np.median(fut)))
            votos += [(str(d.date()), t, "oneil", v), (str(d.date()), t, "buffett", -v),
                      (str(d.date()), t, "dalio", float(rng.normal()))]
            prs.append((str(d.date()), t, float(precos[i, k])))
    return pd.DataFrame(votos, columns=["data", "ticker", "mestre", "voto"]), \
        pd.DataFrame(prs, columns=["data", "ticker", "preco"])


def test_ic_premia_quem_acerta_e_pune_quem_erra():
    votos, precos = _diario()
    res = ap.resumo(ap.ic_por_data(votos, ap.retornos_futuros(precos, 21)), 21)["ibov"]
    assert res["oneil"]["ic"] > 0.6 and res["oneil"]["acerto"] > 0.9
    assert res["buffett"]["ic"] < -0.6
    assert abs(res["dalio"]["ic"]) < 0.15
    # ~150 dias úteis com janelas de 21 dias corridos: ~9-10 períodos independentes, não 150
    assert 5 <= res["oneil"]["n"] <= 12


def test_pesos_sobem_descem_e_respeitam_evidencia():
    base = {"oneil": 1.0, "buffett": 1.0, "dalio": 0.6, "noticias_llm": 1.0}
    vivo = {"ibov": {"oneil": {"ic": 0.10, "n": 24}, "buffett": {"ic": -0.10, "n": 24},
                     "dalio": {"ic": 0.10, "n": 1}}}
    w = ap.calcular_pesos(base, {}, vivo, {}, P)
    assert w[("ibov", "oneil")]["peso"] > 2.0                  # acerta muito com bastante evidência
    assert w[("ibov", "buffett")]["peso"] == 0.0               # erra de forma consistente: desligado
    assert 0.6 < w[("ibov", "dalio")]["peso"] < 0.8            # 1 período só: quase não mexe
    assert w[("ibov", "noticias_llm")]["peso"] == 1.0           # sem evidência: peso base
    assert ("ibov", "saylor") not in w and ("cripto", "graham") not in w
    # passo máximo: de 1.0 não pula direto para > 2
    w2 = ap.calcular_pesos(base, {}, vivo, {("ibov", "oneil"): 1.0}, P)
    assert w2[("ibov", "oneil")]["peso"] == pytest.approx(1.10)
    # histórico conta, mas o ao vivo vai mandando: histórico bom + vivo muito ruim
    prior = {"ibov": {"oneil": {"ic": 0.08, "n": 130}}}
    w3 = ap.calcular_pesos(base, prior, {"ibov": {"oneil": {"ic": -0.08, "n": 60}}}, {}, P)
    assert w3[("ibov", "oneil")]["peso"] < 1.0


def test_ciclo_de_aprendizado_completo(tmp_path, monkeypatch):
    monkeypatch.setattr(ap, "ARQ_PRIOR", tmp_path / "prior.json")
    db = sqlite3.connect(tmp_path / "s.db")
    db.executescript("CREATE TABLE operacoes(ts TEXT, ticker TEXT, lado TEXT, qtd REAL, preco REAL, "
                     "score REAL, motivo TEXT);")
    a = ap.Aprendizado(db, {"pesos": {"oneil": 1.0, "buffett": 1.0, "dalio": 0.6}})
    votos, precos = _diario()
    for d, g in votos.groupby("data"):
        vs = {}
        for r in g.itertuples():
            vs.setdefault(r.ticker, {})[r.mestre] = r.voto
        pr = precos[precos["data"] == d].set_index("ticker")["preco"].to_dict()
        a.registrar_dia(d, vs, pr)
    # stops que venderam no fundo: o papel subiu muito depois
    p = precos.pivot(index="data", columns="ticker", values="preco")
    ops = []
    for i in range(10):
        d = p.index[i * 5]
        fut = p.iloc[min(i * 5 + 22, len(p) - 1)] / p.iloc[i * 5] - 1
        t = fut.idxmax()
        ops.append((d + "T10:00:00", t, "VENDA", 1.0, float(p.loc[d, t]), -0.1, "STOP LOSS -8.0%"))
    db.executemany("INSERT INTO operacoes VALUES(?,?,?,?,?,?,?)", ops)
    pesos = a.atualizar(hoje="2026-09-01", log=None)
    assert pesos["ibov"]["oneil"] > 1.0 > pesos["ibov"]["buffett"]
    av = pd.read_sql_query("SELECT * FROM avaliacao_ordens", db)
    assert len(av) == 10 and av["bom"].sum() == 0               # todas as vendas foram ruins
    assert any("STOP" in s for s in ap.diagnostico(av))
    # mesmo dia: não recalcula; dia seguinte: passo limitado
    assert a.atualizar(hoje="2026-09-01", log=None) == pesos
    p2 = a.atualizar(hoje="2026-09-02", log=None)
    assert p2["ibov"]["oneil"] >= pesos["ibov"]["oneil"] * 0.9 - 1e-9


def test_votos_historicos_nao_olham_o_futuro():
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2018-01-01", "2021-12-31")
    px = pd.DataFrame(np.cumprod(1 + rng.normal(0.0003, 0.015, (len(idx), 8)), axis=0) * 30, index=idx,
                      columns=[f"X{k}3.SA" for k in range(8)])
    v1, r1 = ap.votos_historicos(px, None, None, 21, log=None)
    corte = pd.Timestamp("2020-06-30")
    px2 = px.copy()
    px2.loc[px2.index > corte + pd.Timedelta(days=40)] *= 3.0        # muda o futuro distante
    v2, _ = ap.votos_historicos(px2, None, None, 21, log=None)
    a = v1[v1["data"] <= corte].reset_index(drop=True)
    b = v2[v2["data"] <= corte].reset_index(drop=True)
    pd.testing.assert_frame_equal(a, b)                             # votos até o corte não mudam
    assert not r1.empty
