"""Notícias: nomes, gatilhos, fatos relevantes da CVM, memória (LLM lê 1x), texto, voto e acerto por tipo."""
import io
import sqlite3
import sys
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import aprendizado as ap  # noqa: E402
from bot import noticias as nt  # noqa: E402


class LLMFalso:
    ativo = True

    def __init__(self, resposta=None):
        self.chamadas = []
        self.resposta = resposta or {"relevante": True, "tipo": "resultado", "sentimento": 0.8,
                                     "confianca": 0.5, "resumo": "lucro acima do esperado"}

    def avaliar_noticia(self, ticker, nome, titulo, texto, fonte, publicado, tecnico):
        self.chamadas.append((ticker, titulo, texto))
        return dict(self.resposta)


def _db(tmp_path):
    return sqlite3.connect(tmp_path / "s.db")


def test_limpar_nome():
    assert nt.limpar_nome("PETROBRAS   PN  N2") == "Petrobras"
    assert nt.limpar_nome("Apple Inc.") == "Apple"
    assert nt.limpar_nome("Bitcoin USD") == "Bitcoin"
    assert nt.limpar_nome("Microsoft Corporation") == "Microsoft"
    assert nt.limpar_nome("WEG ON NM") == "Weg"


def test_citados_por_nome_e_codigo_sem_ambiguos():
    nomes = {"PETR4.SA": "Petrobras", "VALE3.SA": "Vale", "AAPL": "Apple", "META": "Meta", "BTC-USD": "Bitcoin"}
    itens = [{"titulo": "Petrobras anuncia novo plano"}, {"titulo": "O dólar vale mais hoje"},
             {"titulo": "VALE3 dispara após balanço"}, {"titulo": "A meta de inflação"},
             {"titulo": "Apple lança iPhone"}, {"titulo": "Bitcoin passa de US$ 100 mil"}]
    achados = {(t, it["titulo"]) for t, it in nt.citados(itens, nomes)}
    assert ("PETR4.SA", "Petrobras anuncia novo plano") in achados
    assert ("VALE3.SA", "VALE3 dispara após balanço") in achados
    assert not any(t == "VALE3.SA" and "dólar" in ti for t, ti in achados)   # "vale" verbo não conta
    assert not any(t == "META" for t, _ in achados)                          # "meta de inflação" não conta
    assert ("AAPL", "Apple lança iPhone") in achados and ("BTC-USD", "Bitcoin passa de US$ 100 mil") in achados


def test_fatos_relevantes_da_cvm(tmp_path, monkeypatch):
    from bot import cvm
    hoje = pd.Timestamp("2026-12-07")
    csv = ("CNPJ_Companhia;Nome_Companhia;Codigo_CVM;Data_Referencia;Categoria;Tipo;Especie;Assunto;"
           "Data_Entrega;Tipo_Apresentacao;Protocolo_Entrega;Versao;Link_Download\n"
           "33.000.167/0001-01;PETROBRAS;9512;2026-12-06;Fato Relevante;;;Aquisição de ativos;2026-12-06;AP;111;1;"
           "https://rad.cvm.gov.br/doc111\n"
           "33.000.167/0001-01;PETROBRAS;9512;2026-11-01;Fato Relevante;;;Antigo;2026-11-01;AP;110;1;x\n"
           "33.000.167/0001-01;PETROBRAS;9512;2026-12-06;Calendário de Eventos Corporativos;;;Agenda;"
           "2026-12-06;AP;112;1;x\n"
           "99.999.999/0001-99;OUTRA;1;2026-12-06;Fato Relevante;;;Algo;2026-12-06;AP;113;1;x\n")
    arq = tmp_path / "ipe.zip"
    with zipfile.ZipFile(arq, "w") as z:
        z.writestr("ipe_cia_aberta_2026.csv", csv.encode("latin-1"))
    monkeypatch.setattr(cvm, "_baixar", lambda tipo, ano, max_idade_s=0: arq if tipo == "IPE" else None)
    out = nt.fatos_relevantes({"33000167000101": ["PETR4.SA", "PETR3.SA"]}, dias=3, hoje=hoje)
    assert {t for t, _ in out} == {"PETR4.SA", "PETR3.SA"}
    assert all("Aquisição" in it["titulo"] and it["fonte"] == "CVM" and it["id"] == "cvm-111" for _, it in out)


def test_memoria_llm_le_cada_noticia_uma_vez(tmp_path, monkeypatch):
    db = _db(tmp_path)
    llm = LLMFalso()
    n = nt.Noticias(db, {}, llm)
    monkeypatch.setattr(nt, "nomes", lambda tks, manual=None, workers=8: {t: "Petrobras" for t in tks})
    lidos = []
    monkeypatch.setattr(nt, "ler_texto", lambda link, mx=4000, s=None: lidos.append(link) or "texto completo")
    agora = datetime.now().isoformat(timespec="seconds")
    item = {"titulo": "Petrobras lucra mais - InfoMoney", "link": "http://a", "publicado": agora, "fonte": "InfoMoney"}
    assert nt.guardar(db, "PETR4.SA", [item]) == 1
    assert nt.guardar(db, "PETR4.SA", [{**item, "titulo": "Petrobras lucra mais - Valor"}]) == 0  # mesma notícia
    n.analisar(["PETR4.SA"], {})
    n.analisar(["PETR4.SA"], {})
    assert len(llm.chamadas) == 1 and llm.chamadas[0][2] == "texto completo" and lidos == ["http://a"]
    v, motivo = n.voto("PETR4.SA")
    assert v == pytest.approx(0.8 * 0.5 / 1.5, rel=0.05) and "resultado" in motivo
    # LLM fora do ar: notícia fica na fila para o próximo ciclo
    nt.guardar(db, "PETR4.SA", [{**item, "titulo": "Outra notícia", "link": "http://b"}])
    llm_off = LLMFalso()
    llm_off.avaliar_noticia = lambda *a: None
    nt.Noticias(db, {}, llm_off).analisar(["PETR4.SA"], {})
    assert "PETR4.SA" in n.pendentes()


def test_voto_pesa_idade_tipo_e_ignora_irrelevante(tmp_path):
    db = _db(tmp_path)
    n = nt.Noticias(db, {}, LLMFalso())
    agora = pd.Timestamp("2026-12-07 12:00")
    linhas = [("a", "X", "resultado", 0.9, 1.0, 1, agora - pd.Timedelta(hours=1)),
              ("b", "X", "processo", -0.9, 1.0, 1, agora - pd.Timedelta(hours=60)),
              ("c", "X", "outro", -1.0, 1.0, 0, agora)]                      # irrelevante
    for i, t, tipo, s_, c, rel, pub in linhas:
        db.execute("INSERT INTO noticias(id, ticker, fonte, titulo, publicado, visto_em, analisado_em, relevante, "
                   "tipo, sentimento, confianca, resumo) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                   (i, t, "f", i, pub.isoformat(), pub.isoformat(), pub.isoformat(), rel, tipo, s_, c, i))
    db.commit()
    v, _ = n.voto("X", agora=agora)
    assert v > 0                                   # a boa é recente; a ruim tem 60h (pesa ~1/3)
    v2, _ = n.voto("X", {"llm:resultado": 0.0}, agora=agora)
    assert v2 < 0                                  # tipo "resultado" desligado pelo aprendizado
    v3, _ = n.voto("X", {"llm:processo": 0.0}, agora=agora)
    assert v3 > v


def test_texto_da_pagina(monkeypatch):
    html = ("<html><script>var x=1;</script><nav>menu menu menu menu menu menu menu menu</nav>"
            "<p>Curto.</p><p>A empresa reportou lucro líquido de R$ 10 bilhões no trimestre, alta de 20%.</p>"
            "<p>O conselho aprovou dividendos extraordinários de R$ 2 por ação, pagos em janeiro.</p></html>")

    class R:
        status_code, url, headers, content, text = 200, "https://site/noticia", {"Content-Type": "text/html"}, \
            html.encode(), html
    monkeypatch.setattr(nt.requests, "get", lambda *a, **k: R())
    t = nt.ler_texto("https://site/noticia")
    assert "lucro líquido" in t and "dividendos" in t and "var x" not in t and "Curto" not in t

    class G(R):
        url = "https://news.google.com/rss/articles/abc"
    monkeypatch.setattr(nt.requests, "get", lambda *a, **k: G())
    assert nt.ler_texto("https://news.google.com/rss/articles/abc") == ""      # não redirecionou: só título


def test_acerto_por_tipo_de_noticia_muda_os_pesos():
    rng = np.random.default_rng(0)
    datas = pd.bdate_range("2026-01-01", periods=120)
    tickers = [f"T{k:02d}3.SA" for k in range(15)]
    px = np.cumprod(1 + rng.normal(0, 0.02, (120, 15)), axis=0) * 20
    precos = pd.DataFrame([(str(d.date()), t, px[i, k]) for i, d in enumerate(datas) for k, t in enumerate(tickers)],
                          columns=["data", "ticker", "preco"])
    nts = []
    for i in range(0, 90, 3):
        j = datas.searchsorted(datas[i] + pd.Timedelta(days=21))
        fut = px[j] / px[i] - 1
        k = int(rng.integers(15))
        exc = fut[k] - fut.mean()
        nts.append((datas[i], tickers[k], "resultado", float(np.sign(exc)) * 0.6))    # acerta
        k2 = int(rng.integers(15))
        exc2 = fut[k2] - fut.mean()
        nts.append((datas[i], tickers[k2], "processo", float(-np.sign(exc2)) * 0.6))  # erra
    df = pd.DataFrame(nts, columns=["data", "ticker", "tipo", "voto"])
    res = ap.acerto_noticias(df, precos, 21)["ibov"]
    assert res["llm:resultado"]["acerto"] > 0.9 and res["llm:processo"]["acerto"] < 0.1
    w = ap.calcular_pesos({}, {}, {"ibov": res}, {}, ap.PADRAO)
    assert w[("ibov", "llm:resultado")]["peso"] > 1.5 and w[("ibov", "llm:processo")]["peso"] == 0.0


def test_gatilho_coloca_ativo_fora_do_top_na_fila_do_llm(tmp_path, monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_ao_vivo as tv
    from bot import data, engine, universo
    precos = {"AAPL": 200.0, "PETR4.SA": 40.0, "VALE3.SA": 60.0}
    monkeypatch.setattr(data, "historicos", lambda tks, log=None: {t: tv._ohlcv(precos[t], seed=i)
                                                                   for i, t in enumerate(tks) if t in precos})
    monkeypatch.setattr(data, "dolar_hoje", lambda: 5.0)
    monkeypatch.setattr(data, "preparar_fundamentos", lambda tks: None)
    monkeypatch.setattr(data, "fundamentos", lambda tk, p=None: {})
    monkeypatch.setattr(engine.strategies, "avaliar", lambda tk, t, f: {"m": (-0.5 if tk == "VALE3.SA" else 0.5, "")})
    monkeypatch.setattr(universo, "atual", lambda cfg, ind, log=print: {"ibov": {"PETR4.SA", "VALE3.SA"},
                                                                       "sp500": {"AAPL"}})
    m = engine.Motor(tv._cfg(tmp_path, modo="indices", max_llm=1))
    monkeypatch.setattr(m.noticias, "gatilhos", lambda u, log=print: {"VALE3.SA"})   # fato relevante novo
    monkeypatch.setattr(m.noticias, "coletar", lambda tks, log=print: 0)
    monkeypatch.setattr(m.noticias, "analisar", lambda pr, tec, log=print: 0)
    pedidos = []
    monkeypatch.setattr(m.noticias, "voto", lambda tk, pesos=None: (pedidos.append(tk) or (0.9, "fato relevante")))
    m.ciclo(verbose=False)
    assert "VALE3.SA" in pedidos and len(pedidos) == 2     # 1 do top (max_llm=1) + o do gatilho
