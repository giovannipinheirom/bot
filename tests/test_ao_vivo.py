"""Modo ao vivo pelos índices: universo atual, cache, saída de quem deixa o índice, câmbio e LLM limitado."""
import sqlite3
import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import data, engine, universo  # noqa: E402
from bot.portfolio import Carteira  # noqa: E402


def _ohlcv(preco_final, n=300, tendencia=0.001, seed=0):
    rng = np.random.default_rng(seed)
    c = np.cumprod(1 + tendencia + rng.normal(0, 0.01, n))
    c = c / c[-1] * preco_final
    idx = pd.bdate_range(end="2026-12-04", periods=n)
    return pd.DataFrame({"Close": c, "Volume": 1e6}, index=idx)


def _cfg(tmp_path, **universo_cfg):
    return {
        "banco": str(tmp_path / "sim.db"), "capital_inicial": 10000.0,
        "ativos": {"acoes": ["PETR4.SA"], "cripto": []},
        "llm": {"url": "http://x", "modelo": "m", "ativo": True},
        "risco": {"max_por_posicao": 0.15, "stop_loss": 0.08, "take_profit": 0.25, "taxa_corretagem": 0.0,
                  "limiar_compra": 0.35, "limiar_venda": -0.30},
        "pesos": {}, "universo": universo_cfg,
    }


# ============================================================================ universo.atual
def test_cache_diario_e_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(universo, "ARQ", tmp_path / "u.json")
    chamadas = []

    def sp(ren, log):
        chamadas.append(1)
        return {"AAPL", "MSFT"}, "teste"
    monkeypatch.setattr(universo, "sp500_atual", sp)
    d1 = date(2026, 12, 7)
    assert universo.atual({}, ["sp500"], log=lambda *a: None, hoje=d1) == {"sp500": {"AAPL", "MSFT"}}
    universo.atual({}, ["sp500"], log=lambda *a: None, hoje=d1)
    assert len(chamadas) == 1                                   # mesmo dia: usa o arquivo

    def falha(ren, log):
        raise RuntimeError("sem internet")
    monkeypatch.setattr(universo, "sp500_atual", falha)
    out = universo.atual({}, ["sp500"], log=lambda *a: None, hoje=date(2026, 12, 20))
    assert out == {"sp500": {"AAPL", "MSFT"}}                   # fonte falhou: lista de 13 dias atrás
    out = universo.atual({}, ["sp500"], log=lambda *a: None, hoje=date(2027, 3, 1))
    assert out == {}                                            # velha demais: índice fica de fora


def test_cripto_atualiza_por_mes(tmp_path, monkeypatch):
    monkeypatch.setattr(universo, "ARQ", tmp_path / "u.json")
    n = []
    monkeypatch.setattr(universo, "cripto_atual", lambda *a, **k: (n.append(1) or {"BTC-USD"}, "t"))
    for d in (date(2026, 12, 2), date(2026, 12, 28)):
        universo.atual({}, ["cripto"], log=lambda *a: None, hoje=d)
    assert len(n) == 1
    universo.atual({}, ["cripto"], log=lambda *a: None, hoje=date(2027, 1, 1))
    assert len(n) == 2


def test_cripto_atual_top_por_volume_sem_stable(monkeypatch):
    from bot import cripto
    monkeypatch.setattr(cripto, "negociados_hoje", lambda s=None: {"BTCUSDT", "ETHUSDT", "USDCUSDT", "XYZUSDT",
                                                                    "BTCBRL"})
    vol = {"BTCUSDT": 9e9, "ETHUSDT": 5e9, "USDCUSDT": 8e9, "XYZUSDT": 1e6}
    preco = {"BTCUSDT": 90000.0, "ETHUSDT": 3000.0, "USDCUSDT": 1.0, "XYZUSDT": 0.5}

    def klines(sim, ini, sessao=None):
        datas = pd.date_range(ini, "2026-12-06")
        return pd.DataFrame({"data": datas, "fech": preco[sim], "volume": vol[sim]})
    monkeypatch.setattr(cripto, "klines_api", klines)
    membros, _ = universo.cripto_atual(date(2026, 12, 7), top=2, janela=90, workers=2, log=lambda *a: None)
    assert membros == {"BTC-USD", "ETH-USD"}


def test_ibov_usa_carteira_guardada_se_api_falha(tmp_path, monkeypatch):
    from bot import b3
    monkeypatch.setattr(b3, "PASTA", tmp_path)
    monkeypatch.setattr(b3, "carteira_atual_b3", lambda: (_ for _ in ()).throw(RuntimeError("bloqueado")))
    pd.DataFrame({"inicio": ["2026-09-01"] * 2, "fim": ["2026-12-31"] * 2, "ticker": ["PETR4", "VALE3"],
                  "peso": [0.5, 0.5], "fonte": "oficial"}).to_csv(tmp_path / "ibov_oficial.csv", index=False)
    membros, fonte = universo.ibov_atual(date(2026, 12, 7), log=lambda *a: None)
    assert membros == {"PETR4.SA", "VALE3.SA"} and "guardada" in fonte


# ============================================================================ motor
@pytest.fixture
def motor_falso(tmp_path, monkeypatch):
    precos = {"AAPL": 200.0, "MSFT": 400.0, "NVDA": 100.0, "PETR4.SA": 40.0, "VALE3.SA": 60.0}
    monkeypatch.setattr(data, "historicos", lambda tks, log=None: {t: _ohlcv(precos[t], seed=i)
                                                                   for i, t in enumerate(tks) if t in precos})
    monkeypatch.setattr(data, "dolar_hoje", lambda: 5.0)
    monkeypatch.setattr(data, "preparar_fundamentos", lambda tks: None)
    monkeypatch.setattr(data, "fundamentos", lambda tk, p=None: {})
    monkeypatch.setattr(engine.news, "manchetes", lambda tk: ["x"])
    from bot import noticias as nt
    monkeypatch.setattr(nt.Noticias, "gatilhos", lambda self, u, log=print: set())
    monkeypatch.setattr(nt.Noticias, "coletar", lambda self, tks, log=print: 0)
    monkeypatch.setattr(nt.Noticias, "analisar", lambda self, pr, tec, log=print: 0)
    # todos com score alto (compra), exceto NVDA (venda)
    monkeypatch.setattr(engine.strategies, "avaliar",
                        lambda tk, t, f: {"m": (-0.9 if tk == "NVDA" else 0.8, "teste")})
    return precos


def test_sai_do_indice_vende_e_converte_cambio(tmp_path, monkeypatch, motor_falso):
    cfg = _cfg(tmp_path, modo="indices", indices=["sp500", "ibov"], max_llm=1)
    # S&P carregado; Ibovespa falhou (fica de fora do mapa)
    monkeypatch.setattr(universo, "atual", lambda cfg, ind, log=print: {"sp500": {"AAPL", "MSFT"}})
    m = engine.Motor(cfg)
    llm = []
    monkeypatch.setattr(m.noticias, "voto", lambda tk, pesos=None: (llm.append(tk) or (0.0, "")))
    m.cart.db.execute("INSERT INTO posicoes VALUES('NVDA', 10, 400.0)")      # saiu do S&P (no teste)
    m.cart.db.execute("INSERT INTO posicoes VALUES('PETR4.SA', 10, 40.0)")   # Ibovespa não carregou
    m.cart.db.commit()
    m.ciclo(verbose=False)

    ops = m.cart.db.execute("SELECT ticker, lado, preco, motivo FROM operacoes").fetchall()
    venda_nvda = [o for o in ops if o[0] == "NVDA"]
    assert venda_nvda and venda_nvda[0][1] == "VENDA" and "saiu do índice sp500" in venda_nvda[0][3]
    assert venda_nvda[0][2] == pytest.approx(100.0 * 5.0)       # preço em R$ (US$ 100 x 5,00)
    pos = m.cart.posicoes()
    assert "PETR4.SA" in pos                                     # sem índice carregado: não vende por isso
    assert "AAPL" in pos and pos["AAPL"][1] == pytest.approx(200.0 * 5.0)
    assert "VALE3.SA" not in pos                                 # fora do universo: não compra
    # LLM: as 2 posições abertas com preço (NVDA e PETR4) + 1 candidato
    assert sorted(llm) == sorted(["NVDA", "PETR4.SA", llm[-1]]) and len(llm) == 3


def test_modo_fixo_usa_lista(tmp_path, monkeypatch, motor_falso):
    m = engine.Motor(_cfg(tmp_path, modo="fixo"))
    monkeypatch.setattr(universo, "atual", lambda *a, **k: pytest.fail("não deveria consultar índices"))
    monkeypatch.setattr(m.noticias, "voto", lambda tk, pesos=None: (0.0, ""))
    m.ciclo(verbose=False)
    assert set(m.cart.posicoes()) == {"PETR4.SA"}


def test_banco_antigo_com_moedas_misturadas(tmp_path):
    caminho = tmp_path / "velho.db"
    db = sqlite3.connect(caminho)
    db.executescript("""CREATE TABLE estado(chave TEXT PRIMARY KEY, valor REAL);
        CREATE TABLE operacoes(ts TEXT, ticker TEXT, lado TEXT, qtd REAL, preco REAL, score REAL, motivo TEXT);
        INSERT INTO estado VALUES('caixa', 5000); INSERT INTO estado VALUES('capital_inicial', 10000);
        INSERT INTO operacoes VALUES('2026-01-01', 'AAPL', 'COMPRA', 1, 200, 0.5, '');""")
    db.commit()
    db.close()
    assert Carteira(str(caminho), 10000, 0.001).misturou_moedas()
    with pytest.raises(SystemExit):
        engine.Motor(_cfg(tmp_path, modo="fixo") | {"banco": str(caminho)})
    novo = Carteira(str(tmp_path / "novo.db"), 10000, 0.001)
    novo.comprar("AAPL", 1000, 1000.0, 0.5, "")
    assert not Carteira(str(tmp_path / "novo.db"), 10000, 0.001).misturou_moedas()


def test_valor_total_usa_ultimo_preco_conhecido(tmp_path):
    c = Carteira(str(tmp_path / "c.db"), 10000, 0.0)
    c.comprar("AAPL", 1000, 100.0, 0.5, "")                  # 10 ações a R$ 100
    c.registrar_precos({"AAPL": 120.0})
    assert c.valor_total({}) == pytest.approx(9000 + 1200)    # sem preço agora: usa o último (120), não o médio
    assert c.valor_total({"AAPL": 90.0}) == pytest.approx(9000 + 900)


def test_trava_impede_ciclo_simultaneo(tmp_path):
    import os
    import time
    from bot.trava import Ocupado, ocupada, trava
    arq = tmp_path / "c.lock"
    with trava(arq):
        assert ocupada(arq)
        with pytest.raises(Ocupado):
            with trava(arq):
                pass
    assert not arq.exists()
    arq.write_text("123")                                     # processo morreu sem limpar
    velho = time.time() - 3 * 3600
    os.utime(arq, (velho, velho))
    with trava(arq):                                          # trava velha é descartada
        pass


def test_ciclo_grava_diario_e_usa_pesos_aprendidos(tmp_path, monkeypatch, motor_falso):
    m = engine.Motor(_cfg(tmp_path, modo="fixo") | {"ativos": {"acoes": ["AAPL", "PETR4.SA"], "cripto": []}})
    monkeypatch.setattr(m.noticias, "voto", lambda tk, pesos=None: (0.5, ""))
    m.ciclo(verbose=False)
    votos = m.cart.db.execute("SELECT ticker, mestre FROM obs_votos").fetchall()
    assert ("AAPL", "m") in votos and ("AAPL", "_score") in votos and ("AAPL", "noticias_llm") in votos
    assert m.cart.db.execute("SELECT COUNT(*) FROM obs_precos").fetchone()[0] == 2
    # peso aprendido zera o mestre "m" na bolsa americana: só o LLM decide lá
    m.pesos_mkt = {"sp500": {"m": 0.0, "noticias_llm": 1.0}}
    sinais = {"m": (0.8, ""), "noticias_llm": (-0.2, "")}
    assert m.score(sinais, "AAPL") == pytest.approx(-0.2)
    assert m.score(sinais, "PETR4.SA") == pytest.approx((0.8 - 0.2) / 2)   # Ibovespa sem peso aprendido


def test_caixa_rende_cdi_e_sombra_cdi(tmp_path):
    from datetime import date
    import pandas as pd
    from bot.portfolio import Carteira
    c = Carteira(str(tmp_path / "c.db"), 10_000, 0.0)
    taxas = pd.Series(0.001, index=pd.bdate_range("2026-12-01", "2026-12-31"))
    assert c.render_cdi(taxas, date(2026, 12, 7)) == (0.0, 0)     # 1ª vez: começa a contar, sem retroativo
    c.registrar_patrimonio(10_000)
    c.comprar("PETR4.SA", 5_000, 40.0, 0.5, "teste")               # metade investida, metade em caixa
    ganho, n = c.render_cdi(taxas, date(2026, 12, 10))             # 07, 08 e 09/12 (10/12 ainda não fechou)
    assert n == 3 and ganho == pytest.approx(5_000 * (1.001 ** 3 - 1))
    assert c.render_cdi(taxas, date(2026, 12, 10)) == (0.0, 0)    # não credita duas vezes
    assert c.ref_cdi() == pytest.approx(10_000 * 1.001 ** 3)       # sombra: tudo no CDI
    sem = pd.Series(0.001, index=pd.bdate_range("2026-12-01", "2026-12-08"))   # BC ainda não publicou o dia 9
    c2 = Carteira(str(tmp_path / "d.db"), 1_000, 0.0)
    c2.render_cdi(sem, date(2026, 12, 7))
    assert c2.render_cdi(sem, date(2026, 12, 10))[1] == 2          # 07 e 08
    assert c2.render_cdi(taxas, date(2026, 12, 10))[1] == 1        # o 09 entra quando sair
