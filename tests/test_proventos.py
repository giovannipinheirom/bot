"""Dividendos dos papéis que saíram da bolsa, estimados pelo fluxo de caixa da CVM."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import b3, cvm  # noqa: E402

CNPJ = "11111111000111"


def _linha(ref, doc, ytd, acoes=100.0, ini=None):
    ini = ini or f"{ref[:4]}-01-01"
    return {"cnpj": CNPJ, "dt_refer": ref, "doc": doc, "disponivel": ref, "ini_exerc": ini,
            "dividendos_ytd": ytd, "acoes": acoes, "lucro": 1.0, "pl": 10.0, "receita": 5.0,
            "ebit": 1.0, "ativo": 20.0, "divida": 0.0, "dividendos": ytd}


def _df():
    return pd.DataFrame([
        _linha("2010-12-31", "DFP", 400.0),               # só anual: 100 por trimestre
        _linha("2011-03-31", "ITR", 50.0),                # 1º tri: 50
        _linha("2011-06-30", "ITR", 50.0),                # 2º tri: nada
        _linha("2011-09-30", "ITR", 120.0),               # 3º tri: 70
        _linha("2011-12-31", "DFP", 200.0, acoes=200.0),  # 4º tri: 80 (sobre 200 ações)
    ])


def test_proventos_trimestrais():
    p = cvm.proventos_trimestrais(_df()).set_index("data")["por_acao"]
    esperado = {"2010-03-31": 1.0, "2010-06-30": 1.0, "2010-09-30": 1.0, "2010-12-31": 1.0,
                "2011-03-31": 0.5, "2011-09-30": 0.7, "2011-12-31": 0.4}
    assert {str(d.date()): v for d, v in p.items()} == pytest.approx(esperado)


def test_fundamentos_expoe_proventos_por_ticker():
    f = cvm.Fundamentos(_df(), {"MORT3": CNPJ})
    assert f.proventos("MORT3.SA").sum() == pytest.approx(5.6)
    assert f.proventos("XXXX3.SA").empty


def test_com_proventos_reinveste_e_respeita_vida_do_papel():
    idx = pd.bdate_range("2011-01-03", "2011-10-31")  # sai da bolsa em outubro: não recebe o 4º tri
    aj = pd.DataFrame({"MORT3.SA": 10.0}, index=idx)
    cru = aj * 2  # houve desdobramento depois: o yield usa o preço CRU da época (20)
    f = cvm.Fundamentos(_df(), {"MORT3": CNPJ})
    tr, dy, medias = b3.com_proventos(aj, cru, f)
    assert dy.loc["2011-03-31", "MORT3.SA"] == pytest.approx(0.5 / 20)
    assert dy.loc["2011-09-30", "MORT3.SA"] == pytest.approx(0.7 / 20)
    assert dy["MORT3.SA"].sum() == pytest.approx(1.2 / 20)                 # 4º tri e 2010 ficam de fora
    assert tr["MORT3.SA"].iloc[-1] == pytest.approx(10 * 1.025 * 1.035)    # reinvestido
    assert tr.loc["2011-03-30", "MORT3.SA"] == pytest.approx(10.0)         # nada antes do crédito


def test_yield_absurdo_e_ignorado(capsys):
    idx = pd.bdate_range("2011-01-03", "2011-04-29")
    aj = pd.DataFrame({"MORT3.SA": 1.0}, index=idx)   # R$ 0,50 por ação sobre R$ 1 = 50%: erro de unidade
    tr, dy, _ = b3.com_proventos(aj, aj, cvm.Fundamentos(_df(), {"MORT3": CNPJ}))
    assert dy.values.sum() == 0 and "ignorados" in capsys.readouterr().out


def test_carregar_ibov_ponta_a_ponta(monkeypatch, tmp_path):
    """Fluxo completo do universo ibov com as fontes de rede simuladas."""
    import main
    from bot import precos
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(b3, "PASTA", tmp_path / "dados" / "b3")
    b3.PASTA.mkdir(parents=True)
    dias = pd.bdate_range("2009-01-01", "2012-06-29")
    linhas = []
    for d in dias:
        linhas.append((d, "VIVA3", 20.0, 3000, 1000, 3e7))                 # ainda negociada
        if d < pd.Timestamp("2011-11-01"):
            linhas.append((d, "MORT3", 10.0 if d < pd.Timestamp("2010-06-01") else 5.0, 3000, 1000, 3e7))
    hist = pd.DataFrame(linhas, columns=["data", "ticker", "fech", "negocios", "quantidade", "volume"])
    monkeypatch.setattr(b3, "historico", lambda *a, **k: hist)
    monkeypatch.setattr(b3, "carteira_atual_b3", lambda: (_ for _ in ()).throw(ConnectionError()))
    yahoo = pd.DataFrame({"VIVA3.SA": 20.0}, index=dias)
    monkeypatch.setattr(precos, "carregar", lambda tickers, inicio: yahoo[[t for t in tickers if t in yahoo]])
    monkeypatch.setattr(cvm.Fundamentos, "carregar", classmethod(lambda cls, *a, **k: cls(_df(), {"MORT3": CNPJ})))
    cfg = {"cvm": {"cnpj_manual": {}, "ano_inicio": 2010, "trimestral": True}}

    px, bruto, comp, dy = main.carregar_ibov(cfg, "2010-01-01")
    assert comp.em("2011-02-01") == {"VIVA3.SA", "MORT3.SA"}
    assert "MORT3.SA" in px and "VIVA3.SA" in px
    assert px["MORT3.SA"].last_valid_index() <= pd.Timestamp("2011-10-31")  # não congela após sair
    assert dy["MORT3.SA"].sum() > 0                                            # recebeu proventos
    assert px.loc["2011-10-31", "MORT3.SA"] > 5.0                              # retorno total > preço
    assert bruto.loc["2011-03-31", "MORT3.SA"] == pytest.approx(5.0)
