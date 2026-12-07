"""Universo cripto histórico: Binance (arquivo público + API) e top N por liquidez sem olhar o futuro."""
import io
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import cripto  # noqa: E402


class Resp:
    def __init__(self, status=200, content=b"", json=None):
        self.status_code, self.content, self._json = status, content, json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def json(self):
        return self._json


def _ms(d):
    return int(pd.Timestamp(d).timestamp() * 1000)


def test_exclusoes():
    bases = {"BTC", "ETH", "JUP", "BTCUP", "ETHBEAR", "USDC", "WBTC", "EUR", "SOL"}
    assert cripto.excluido("BTCUP", bases) and cripto.excluido("ETHBEAR", bases)
    assert not cripto.excluido("JUP", bases)                 # termina em UP, mas "J" não é moeda
    assert cripto.excluido("USDC", bases) and cripto.excluido("WBTC", bases) and cripto.excluido("EUR", bases)
    assert not cripto.excluido("SOL", bases)
    assert cripto.ticker("LUNAUSDT") == "LUNA-USD"


def test_tabela_ms_microssegundos_e_cabecalho():
    linhas = [["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume"],
              [_ms("2024-12-31"), 1, 1, 1, 93000.5, 10, 0, 9.3e5],
              [_ms("2025-01-01") * 1000, 1, 1, 1, 94000.0, 10, 0, 9.4e5]]  # 2025+: microssegundos
    df = cripto._tabela(linhas)
    assert list(df["data"]) == [pd.Timestamp("2024-12-31"), pd.Timestamp("2025-01-01")]
    assert list(df["fech"]) == [93000.5, 94000.0] and df["volume"].iloc[1] == 9.4e5


def test_listagem_s3_paginada(monkeypatch, tmp_path):
    monkeypatch.setattr(cripto, "PASTA", tmp_path)
    ns = 'xmlns="http://s3.amazonaws.com/doc/2006-03-01/"'
    p1 = (f'<ListBucketResult {ns}><IsTruncated>true</IsTruncated><NextMarker>data/spot/monthly/klines/ETHBTC/'
          '</NextMarker><CommonPrefixes><Prefix>data/spot/monthly/klines/BTCUSDT/</Prefix></CommonPrefixes>'
          '<CommonPrefixes><Prefix>data/spot/monthly/klines/ETHBTC/</Prefix></CommonPrefixes></ListBucketResult>')
    p2 = (f'<ListBucketResult {ns}><IsTruncated>false</IsTruncated><CommonPrefixes><Prefix>'
          'data/spot/monthly/klines/LUNAUSDT/</Prefix></CommonPrefixes></ListBucketResult>')
    marcadores = []

    class S:
        def get(self, url, params=None, timeout=None):
            marcadores.append(params["marker"])
            return Resp(content=(p1 if not params["marker"] else p2).encode())

    assert cripto.simbolos_usdt(S()) == ["BTCUSDT", "LUNAUSDT"]   # só pares em USDT, das 2 páginas
    assert marcadores == ["", "data/spot/monthly/klines/ETHBTC/"]
    assert cripto.simbolos_usdt(S()) == ["BTCUSDT", "LUNAUSDT"] and len(marcadores) == 2  # cache


def _zip_mes(ano, mes, preco):
    dias = pd.date_range(f"{ano}-{mes:02d}-01", periods=3)
    csv = "\n".join(f"{_ms(d)},1,1,1,{preco},1,0,{preco * 100}" for d in dias)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(f"X-1d-{ano}-{mes:02d}.csv", csv)
    return b.getvalue()


def test_arquivo_para_depois_que_o_par_e_retirado():
    pedidos = []

    class S:
        def get(self, url, timeout=None):
            pedidos.append(url)
            ano, mes = int(url[-11:-7]), int(url[-6:-4])
            if (ano, mes) in [(2020, 3), (2020, 4), (2020, 5)]:   # existiu de mar a mai/2020
                return Resp(content=_zip_mes(ano, mes, 10.0 * mes))
            return Resp(status=404)

    df = cripto.klines_arquivo("LUNAUSDT", "2020-01-01", S())
    assert len(df) == 9 and df["fech"].iloc[-1] == 50.0
    assert len(pedidos) == 2 + 3 + 3                              # 2 antes, 3 com dados, 3 vazios e para


def test_api_paginada():
    pedidos = []

    class S:
        def get(self, url, params=None, timeout=None):
            pedidos.append(params["startTime"])
            n = 1000 if len(pedidos) == 1 else 5
            t0 = params["startTime"]
            return Resp(json=[[t0 + k * 86_400_000, 1, 1, 1, 2.0, 1, 0, 200.0] for k in range(n)])

    df = cripto.klines_api("BTCUSDT", "2018-01-01", S())
    assert len(df) == 1005 and len(pedidos) == 2
    assert pedidos[1] == _ms("2018-01-01") + 1000 * 86_400_000


def _hist():
    dias = pd.date_range("2019-01-01", "2020-12-31")
    linhas = []
    for d in dias:
        linhas += [(d, "BTC-USD", 9000.0, 1e9), (d, "ETH-USD", 200.0, 5e8), (d, "DOGE-USD", 0.01, 1e6),
                   (d, "USDC-USD", 1.0, 2e9),                                     # stable pelo nome
                   (d, "NOVA-USD", 1.0 + 0.001 * (d.day % 3), 3e9),              # stable pelo preço
                   (d, "BTCUP-USD", 50.0, 9e9)]                                   # alavancado
        if d < pd.Timestamp("2020-05-15"):
            linhas.append((d, "LUNA-USD", 80.0, 8e8))                             # morre em mai/2020
        if d >= pd.Timestamp("2020-06-01"):
            linhas.append((d, "SOL-USD", 2.0, 2e9))                               # nasce em jun/2020
    return pd.DataFrame(linhas, columns=["data", "ticker", "fech", "volume"])


def test_reconstrucao_top_n():
    comp = cripto.reconstruir(_hist(), "2019-06-01", top=3, log=None)
    assert comp.em("2020-03-10") == {"BTC-USD", "LUNA-USD", "ETH-USD"}           # sem stables/alavancados
    assert comp.em("2020-07-15") == {"BTC-USD", "ETH-USD", "DOGE-USD"}           # LUNA morreu; SOL nova demais
    assert comp.em("2020-09-15") == {"SOL-USD", "BTC-USD", "ETH-USD"}            # SOL já tem 60+ dias
    assert "LUNA-USD" in comp.todos


def test_carregar_cripto_ponta_a_ponta(monkeypatch, capsys):
    import main
    from bot import precos
    monkeypatch.setattr(cripto, "historico", lambda *a, **k: _hist())
    monkeypatch.setattr(precos, "dolar", lambda inicio: pd.Series(5.0, index=pd.date_range("2017-01-01", "2021-01-31")))
    px, comp = main.carregar_cripto({"cripto_hist": {"inicio": "2019-06-01", "top": 3}}, "2015-01-01")
    out = capsys.readouterr().out
    assert set(px.columns) == comp.todos
    assert px.loc["2020-01-10", "BTC-USD"] == pytest.approx(45000.0)             # em reais
    assert px["LUNA-USD"].last_valid_index() == pd.Timestamp("2020-05-14")       # não congela após morrer
    assert "LUNA" in out.split("não são mais negociadas")[1]


def test_cache_moeda_morta_nao_baixa_de_novo(monkeypatch, tmp_path):
    monkeypatch.setattr(cripto, "PASTA", tmp_path)
    chamadas = []
    velho = pd.DataFrame({"data": pd.date_range("2020-01-01", periods=5), "fech": 1.0, "volume": 1.0})

    def arquivo(s, inicio, sessao=None):
        chamadas.append(("arq", s))
        return velho

    def api(s, inicio, sessao=None):
        chamadas.append(("api", s))
        raise RuntimeError("API bloqueada")

    monkeypatch.setattr(cripto, "klines_arquivo", arquivo)
    monkeypatch.setattr(cripto, "klines_api", api)
    cripto._um("LUNAUSDT", "2017-08-01", ativo=False)
    assert (tmp_path / "LUNAUSDT.csv.morto").exists()
    cripto._um("LUNAUSDT", "2017-08-01", ativo=False)
    assert chamadas == [("arq", "LUNAUSDT")]                     # retirada: nunca mais baixa
    df = cripto._um("BTCUSDT", "2017-08-01", ativo=True)          # ativa, API falhou: usa o arquivo
    assert chamadas[-2:] == [("api", "BTCUSDT"), ("arq", "BTCUSDT")] and len(df) == 5
    assert not (tmp_path / "BTCUSDT.csv.morto").exists()
