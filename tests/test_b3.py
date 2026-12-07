"""Testa COTAHIST (largura fixa), reconstrução do Ibovespa, desdobramentos, composição e saída de papéis."""
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import b3  # noqa: E402
from bot.backtest import simular  # noqa: E402
from bot.impostos import Regras  # noqa: E402


def _linha(data="20200102", ticker="PETR4", fech=30.15, negocios=1000, qtd=50000, volume=1_500_000.0,
           tipreg="01", codbdi="02", tpmerc="010", especi="PN      N2", fatcot=1):
    """Linha de 245 caracteres no layout oficial do COTAHIST."""
    campos = {"tipreg": tipreg, "data": data, "codbdi": codbdi, "ticker": ticker.ljust(12), "tpmerc": tpmerc,
              "especi": especi.ljust(10), "fech": f"{round(fech * 100 * fatcot):013d}", "negocios": f"{negocios:05d}",
              "quantidade": f"{qtd:018d}", "volume": f"{round(volume * 100):018d}", "fatcot": f"{fatcot:07d}"}
    l = [" "] * 245
    for k, (a, b) in b3.LAYOUT.items():
        assert len(campos[k]) == b - a + 1, k
        l[a - 1:b] = campos[k]
    return "".join(l)


def test_parse_cotahist(tmp_path):
    linhas = ["00COTAHIST.2020BOVESPA 20200102" + " " * 214,                 # cabeçalho
              _linha(),                                                     # PETR4 entra
              _linha(ticker="VALE3", especi="ON      NM", fech=55.0),       # entra
              _linha(ticker="BOVA11", especi="CI", fech=110.0),             # ETF: fora
              _linha(ticker="PETR4F", codbdi="96"),                         # fracionário: fora
              _linha(ticker="PETRA30", tpmerc="070"),                       # opção: fora
              _linha(ticker="TAEE11", especi="UNT     N2", fech=36.0),      # unit: entra
              _linha(ticker="ANTG3", fech=0.40, fatcot=1000),               # cotado por lote de mil
              "99COTAHIST.2020BOVESPA 20200102" + " " * 214]
    arq = tmp_path / "COTAHIST_A2020.ZIP"
    with zipfile.ZipFile(arq, "w") as z:
        z.writestr("COTAHIST_A2020.TXT", ("\r\n".join(linhas) + "\r\n").encode("latin-1"))
    df = b3.ler_cotahist(arq)
    assert list(df["ticker"]) == ["PETR4", "VALE3", "TAEE11", "ANTG3"]
    p = df.set_index("ticker")
    assert p.loc["PETR4", "fech"] == pytest.approx(30.15)
    assert p.loc["PETR4", "volume"] == pytest.approx(1_500_000.0)
    assert p.loc["ANTG3", "fech"] == pytest.approx(0.40)
    assert df["data"].iloc[0] == pd.Timestamp("2020-01-02")


def _pregoes(inicio="2019-01-01", fim="2020-12-31"):
    return pd.bdate_range(inicio, fim)


def test_reconstrucao_criterios():
    dias = _pregoes()
    linhas = []
    for i, d in enumerate(dias):
        linhas += [
            (d, "GRAN3", 50.0, 5000, 100, 50e6),           # grande e líquida: entra
            (d, "MEDI3", 20.0, 2000, 100, 15e6),           # média: entra
            (d, "PENY3", 0.50, 3000, 100, 12e6),           # líquida mas penny stock: fora
            (d, "TINY3", 10.0, 5, 100, 1e4),               # IN minúsculo: fora (fora dos 85%)
        ]
        if i % 3 == 0:
            linhas.append((d, "RARA3", 30.0, 9000, 100, 60e6))  # líquida mas negocia 1/3 dos dias: fora
    df = pd.DataFrame(linhas, columns=["data", "ticker", "fech", "negocios", "quantidade", "volume"])
    rec = b3.reconstruir(df, "2020-01-01", "2020-12-31")
    assert set(rec["inicio"].astype(str)) == {"2020-01-01", "2020-05-01", "2020-09-01"}
    jan = set(rec.loc[rec["inicio"].astype(str) == "2020-01-01", "ticker"])
    assert jan == {"GRAN3", "MEDI3"}
    assert rec.groupby("inicio")["peso"].sum().round(6).eq(1).all()


def test_reconstrucao_nao_olha_o_futuro():
    dias = _pregoes()
    linhas = [(d, "VELH3", 10.0, 1000, 100, 1e7) for d in dias]
    linhas += [(d, "NOVA3", 10.0, 50000, 100, 1e9) for d in dias if d >= pd.Timestamp("2020-02-01")]
    df = pd.DataFrame(linhas, columns=["data", "ticker", "fech", "negocios", "quantidade", "volume"])
    rec = b3.reconstruir(df, "2020-01-01", "2020-12-31")
    jan = set(rec.loc[rec["inicio"].astype(str) == "2020-01-01", "ticker"])
    assert "NOVA3" not in jan  # ainda não existia nos 12 meses anteriores a janeiro


def test_desdobramento_detectado_e_queda_real_nao():
    idx = _pregoes("2020-01-01", "2020-06-30")
    preco = pd.Series(40.0, index=idx)
    qtd = pd.Series(1000.0, index=idx)
    d_split = idx[60]
    preco[idx >= d_split] = 20.0          # desdobramento 1:2 ...
    qtd[idx >= d_split] = 2000.0          # ... e o número de ações negociadas dobra
    d_crash = idx[100]
    preco[idx >= d_crash] = 10.0          # queda real de 50%, volume em ações igual
    aj, ev = b3.ajustar_desdobramentos(preco, qtd)
    assert ev == [(d_split, 0.5)]
    assert aj.iloc[0] == pytest.approx(20.0) and aj.iloc[-1] == pytest.approx(10.0)


def test_importar_csv_oficial_e_combinar(tmp_path):
    arq = tmp_path / "IBOVDia.csv"
    arq.write_bytes(("IBOV - Carteira do Dia 15/06/20\n"
                     "Código;Ação;Tipo;Qtde. Teórica;Part. (%);\n"
                     "PETR4;PETROBRAS;PN N2;4.566.457.715;8,123;\n"
                     "VALE3;VALE;ON NM;3.155.700.000;11,500;\n"
                     "Quantidade Teórica Total;;;99.999;100,000;\n"
                     "Redutor;;;15.000.000;;\n").encode("latin-1"))
    of = b3.importar_csv_b3(arq)
    assert set(of["ticker"]) == {"PETR4", "VALE3"}
    assert str(of["inicio"].iloc[0]) == "2020-05-01" and str(of["fim"].iloc[0]) == "2020-08-31"
    assert of.set_index("ticker").loc["PETR4", "peso"] == pytest.approx(0.08123)

    rec = pd.DataFrame([{"inicio": "2020-05-01", "fim": "2020-08-31", "ticker": "OIBR3", "peso": 1, "fonte": "reconstruida"},
                        {"inicio": "2020-09-01", "fim": "2020-12-31", "ticker": "OIBR3", "peso": 1, "fonte": "reconstruida"}])
    comp = b3.Composicao(b3.Composicao.combinar(rec, of))
    assert comp.em("2020-06-10") == {"PETR4.SA", "VALE3.SA"}   # oficial manda
    assert comp.em("2020-10-10") == {"OIBR3.SA"}               # reconstruída preenche
    assert comp.em("2019-10-10") == set()
    cmp = b3.comparar(rec, of)
    assert cmp.iloc[0]["acerto"] == 0

    simples = tmp_path / "hist.csv"
    simples.write_text("data,ticker\n2019-02-01,ITUB4\n2019-02-01,BBDC4.SA\n")
    s = b3.importar_csv_b3(simples)
    assert set(s["ticker"]) == {"ITUB4", "BBDC4"} and str(s["inicio"].iloc[0]) == "2019-01-01"


def test_universo_e_saida_da_bolsa():
    """Só compra quem está no índice; papel que deixa de ser negociado vira caixa pelo último preço."""
    idx = pd.bdate_range("2020-01-01", "2020-06-30")
    px = pd.DataFrame({"VIVA3.SA": 100.0, "MORT3.SA": 100.0}, index=idx)
    px.loc[idx >= "2020-02-10", "MORT3.SA"] = 50.0        # cai 50%...
    px.loc[idx >= "2020-03-02", "MORT3.SA"] = np.nan      # ...e sai da bolsa
    px.loc[idx >= "2020-05-15", "VIVA3.SA"] = 110.0   # sobe depois da compra (executada em 04/05)
    comp = b3.Composicao(pd.DataFrame([
        {"inicio": "2020-01-01", "fim": "2020-04-30", "ticker": "MORT3", "fonte": "x"},
        {"inicio": "2020-05-01", "fim": "2020-08-31", "ticker": "VIVA3", "fonte": "x"}]))

    def igual(h, ctx=None, **_):
        vivos = [c for c in h.columns if pd.notna(h[c].iloc[-1])]
        return pd.Series(1 / len(vivos), index=vivos) if vivos else pd.Series(dtype=float)

    cdi = pd.Series(0.0, index=idx)
    eq, _, _, _ = simular(px, cdi, igual, {}, np.zeros(2), set(idx), ctx={"universo": comp},
                          ir={"regras": Regras(ativo=False), "capital": 1e4})
    assert eq["2020-02-28"] == pytest.approx(0.5)   # comprou só MORT3 (VIVA3 fora do índice) e caiu 50%
    assert eq["2020-04-30"] == pytest.approx(0.5)   # saiu da bolsa: virou caixa, não congelou
    assert eq.iloc[-1] == pytest.approx(0.55)       # maio: VIVA3 entra no índice e sobe 10%
