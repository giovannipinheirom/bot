"""S&P 500: leitura da Wikipédia, reconstrução para trás, importação, lote do Yahoo e universo."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import precos, sp500  # noqa: E402
from bot.backtest import simular  # noqa: E402

HTML = """<html><body>
<table class="wikitable" id="constituents">
<tr><th>Symbol</th><th>Security</th><th>GICS Sector</th><th>Date added</th></tr>
<tr><td>AAPL</td><td>Apple Inc.</td><td>IT</td><td>1982-11-30</td></tr>
<tr><td>META</td><td>Meta Platforms</td><td>Comm</td><td>2013-12-23</td></tr>
<tr><td>BRK.B</td><td>Berkshire Hathaway</td><td>Fin</td><td>2010-02-16</td></tr>
<tr><td>NEWC</td><td>New Co</td><td>IT</td><td>2021-06-01</td></tr>
</table>
<table class="wikitable" id="changes">
<tr><th rowspan="2">Effective Date</th><th colspan="2">Added</th><th colspan="2">Removed</th><th rowspan="2">Reason</th></tr>
<tr><th>Ticker</th><th>Security</th><th>Ticker</th><th>Security</th></tr>
<tr><td>June 1, 2021</td><td>NEWC</td><td>New Co</td><td>OLDC</td><td>Old Co</td><td>Market cap change<sup>[3]</sup></td></tr>
<tr><td>June 1, 2021</td><td></td><td></td><td>GONE</td><td>Gone Inc</td><td>Acquired</td></tr>
<tr><td>December 23, 2013</td><td>FB</td><td>Facebook</td><td>DEAD</td><td>Dead Corp</td><td>Bankruptcy</td></tr>
</table></body></html>"""


def test_ler_wikipedia():
    atuais, mud = sp500.ler_wikipedia(HTML)
    assert atuais == ["AAPL", "BRK-B", "META", "NEWC"]              # BRK.B -> BRK-B (padrão Yahoo)
    assert len(mud) == 3
    assert set(mud["entrou"].dropna()) == {"NEWC", "META"}          # FB normalizado para META
    assert mud["data"].min() == pd.Timestamp("2013-12-23")


def test_reconstrucao_para_tras():
    comp = sp500.reconstruir(*sp500.ler_wikipedia(HTML), log=None)
    assert comp.em("2022-01-01") == {"AAPL", "BRK-B", "META", "NEWC"}
    assert comp.em("2021-05-31") == {"AAPL", "BRK-B", "META", "OLDC", "GONE"}   # 2 saídas no mesmo dia
    assert comp.em("2013-12-20") == {"AAPL", "BRK-B", "OLDC", "GONE", "DEAD"}   # antes da entrada do FB
    assert comp.todos == {"AAPL", "BRK-B", "META", "NEWC", "OLDC", "GONE", "DEAD"}
    assert comp.desde("2021-01-01").em("2021-03-01") == comp.em("2021-03-01")


def test_ticker_trocado_sem_correspondencia_e_avisado():
    atuais, mud = sp500.ler_wikipedia(HTML.replace("<td>META</td>", "<td>ZZZZ</td>"))
    avisos = []
    sp500.reconstruir(atuais, mud, log=avisos.append)
    assert avisos and "META" in avisos[0]


def test_normalizar_cadeia_e_config():
    assert sp500.normalizar("CBS") == "PARA"                      # CBS -> VIAC -> PARA
    assert sp500.normalizar("brk.b") == "BRK-B"
    assert sp500.normalizar("XYZ", {"XYZ": "QQQZ"}) == "QQQZ"
    assert sp500.normalizar("XYZ", {"XYZ": "ABC"}) == "COR"       # segue a cadeia: ABC -> COR


def test_importar_fotografias(tmp_path):
    arq = tmp_path / "sp.csv"
    arq.write_text('date,tickers\n2020-01-02,"AAPL,MSFT,FB"\n2020-01-03,"AAPL,MSFT,FB"\n'
                   '2020-03-01,"AAPL,MSFT,META,XOM"\n')
    comp = sp500.importar_fotografias(arq)
    assert len(comp.resumo()) == 2                                 # 03/01 igual a 02/01: não duplica
    assert comp.em("2020-02-01") == {"AAPL", "MSFT", "META"}
    assert comp.em("2020-03-02") == {"AAPL", "MSFT", "META", "XOM"}


def test_lote_yahoo(monkeypatch, tmp_path):
    import yfinance as yf
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(precos, "LOTE", tmp_path / "lote")
    monkeypatch.setattr(precos, "EXTRAS", tmp_path / "extras")
    idx = pd.bdate_range("2020-01-01", "2020-03-31")
    chamadas = []

    def download(tickers, **kw):
        chamadas.append(list(tickers))
        cols = {}
        for t in tickers:
            if t == "DEAD":
                continue  # Yahoo apagou
            close = pd.Series(100.0, index=idx)
            div = pd.Series(0.0, index=idx)
            div[idx[10]] = 1.0
            for campo, v in {"Close": close, "Adj Close": close * 0.99, "Dividends": div,
                             "Stock Splits": div * 0}.items():
                cols[(t, campo)] = v
        return pd.DataFrame(cols)

    monkeypatch.setattr(yf, "download", download)
    monkeypatch.setattr(precos, "dolar", lambda inicio: pd.Series(5.0, index=idx))
    (tmp_path / "extras").mkdir()
    pd.DataFrame({"Close": 50.0, "Dividends": 0.0}, index=idx.rename("Date")).to_csv(tmp_path / "extras" / "OLDC.csv")

    px, dy = precos.lote_yahoo(["AAPL", "DEAD", "OLDC"], "2020-01-01")
    assert chamadas == [["AAPL", "DEAD"]]                          # OLDC veio do arquivo extra
    assert set(px.columns) == {"AAPL", "OLDC"}
    assert px["AAPL"].iloc[0] == pytest.approx(99.0 * 5)           # ajustado, em reais
    assert px["OLDC"].iloc[0] == pytest.approx(250.0)
    assert dy.loc[idx[10], "AAPL"] == pytest.approx(0.01)
    precos.lote_yahoo(["AAPL", "DEAD"], "2020-01-01")
    assert len(chamadas) == 1                                      # cache + "vazio": não baixa de novo


def test_cobertura_e_universo_misto():
    idx = pd.bdate_range("2020-01-01", "2020-04-30")
    px = pd.DataFrame({"AAA": 10.0, "BBB": 10.0, "BTC-USD": 100.0}, index=idx)
    px.loc[idx >= "2020-03-02", "BTC-USD"] = 110.0
    comp = sp500.ComposicaoSP([pd.Timestamp("2020-01-01"), pd.Timestamp("2020-03-01")],
                              [{"AAA", "GONE"}, {"BBB"}])
    cob = sp500.cobertura(comp, px, [idx[0]])
    assert cob.iloc[0]["cobertura"] == 0.5 and cob.iloc[0]["sem_preco"] == "GONE"

    vistos = []

    def igual(h, ctx=None, **_):
        vistos.append(set(h.columns))
        return pd.Series(1 / h.shape[1], index=h.columns)

    simular(px, pd.Series(0.0, index=idx), igual, {}, np.zeros(3), {idx[5], idx[60]}, ctx={"universo": comp})
    assert vistos[0] == {"AAA", "BTC-USD"}       # BBB fora do índice; cripto não é filtrada
    assert vistos[1] == {"BBB", "BTC-USD"}


def test_carregar_sp500_ponta_a_ponta(monkeypatch, capsys):
    import main
    comp = sp500.reconstruir(*sp500.ler_wikipedia(HTML), log=None)
    monkeypatch.setattr(sp500, "carregar", lambda renomeados=None, log=print: comp)
    idx = pd.bdate_range("2013-01-01", "2022-12-30")
    pedidos = []

    def lote(tickers, inicio):
        pedidos.extend(tickers)
        tem = [t for t in tickers if t not in ("GONE", "DEAD")]   # Yahoo apagou essas
        return pd.DataFrame(10.0, index=idx, columns=tem), pd.DataFrame(0.0, index=idx, columns=tem)

    monkeypatch.setattr(precos, "lote_yahoo", lote)
    px, dy, c = main.carregar_sp500({"sp500": {"renomeados": {}}}, "2015-01-01")
    out = capsys.readouterr().out
    assert set(pedidos) == {"AAPL", "BRK-B", "META", "NEWC", "OLDC", "GONE"}  # DEAD saiu antes de 2015
    assert c.em("2015-06-01") == {"AAPL", "BRK-B", "META", "OLDC", "GONE"}
    assert "Sem preço (1" in out and "GONE" in out and "80%" in out          # 4 de 5 com preço em 2015
