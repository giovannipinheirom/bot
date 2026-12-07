"""Testa o leitor da CVM com arquivos falsos no mesmo formato dos dados abertos (latin-1, ';')."""
import io
import os
import sys
import zipfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot import cvm  # noqa: E402

CNPJ = "33.000.167/0001-01"
CAB = "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;GRUPO_DFP;MOEDA;ESCALA_MOEDA;ORDEM_EXERC;{ini}DT_FIM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ST_CONTA_FIXA"


def _csv(contas, ref, ordem="ÚLTIMO", ini=None, fim=None, cab=True):
    """Linhas no formato da CVM. Balanço (BPA/BPP) não tem DT_INI_EXERC; DRE/DFC têm."""
    tem_ini = ini is not None
    linhas = [CAB.format(ini="DT_INI_EXERC;" if tem_ini else "")] if cab else []
    for c, d, v in contas:
        linhas.append(f"{CNPJ};{ref};2;EMPRESA TESTE S.A.;9512;DF Consolidado;REAL;MIL;{ordem};"
                      + (f"{ini};" if tem_ini else "") + f"{fim or ref};{c};{d};{v};S")
    return "\n".join(linhas)


def _juntar(*partes):
    return "\n".join(p for p in partes if p)


def _dre(ref, ini, lucro_ctrl, receita, ordem="ÚLTIMO", cab=True, fim=None):
    return _csv([("3.01", "Receita de Venda de Bens e/ou Serviços", receita),
                 ("3.05", "Resultado Antes do Resultado Financeiro e dos Tributos", lucro_ctrl * 1.5),
                 ("3.11", "Lucro/Prejuízo Consolidado do Período", lucro_ctrl + 40),
                 ("3.11.01", "Atribuído a Sócios da Empresa Controladora", lucro_ctrl),
                 ("3.11.02", "Atribuído a Sócios Não Controladores", 40.0)], ref, ordem, ini, fim, cab)


def _dfc(ref, ini, pago, ordem="ÚLTIMO", cab=True, fim=None):
    return _csv([("6.03", "Caixa Líquido Atividades de Financiamento", -500.0),
                 ("6.03.05", "Dividendos e Juros sobre o Capital Próprio Pagos", -pago),
                 ("6.03.05.01", "Dividendos pagos", -pago * 2 / 3),
                 ("6.03.05.02", "Juros sobre o capital próprio pagos", -pago / 3)], ref, ordem, ini, fim, cab)


def _zip(destino: Path, doc: str, ano: int, ref: str, receb: str, dre: str, dfc: str, ativo=5000.0):
    p = f"{doc.lower()}_cia_aberta"
    arqs = {
        f"{p}_{ano}.csv": "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;CATEG_DOC;ID_DOC;DT_RECEB;LINK_DOC\n"
        f"{CNPJ};{ref};1;EMPRESA;9512;{doc};1;2000-01-01;x\n{CNPJ};{ref};2;EMPRESA;9512;{doc};2;{receb};x\n",
        f"{p}_composicao_capital_{ano}.csv":
        "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;QT_ACAO_ORDIN_CAP_INTEGR;QT_ACAO_PREF_CAP_INTEGR;QT_ACAO_TOTAL_CAP_INTEGR;"
        "QT_ACAO_ORDIN_TESOURO;QT_ACAO_PREF_TESOURO;QT_ACAO_TOTAL_TESOURO\n"
        f"{CNPJ};{ref};2;EMPRESA;7000;3100;10100;0;100;100\n",
        f"{p}_BPA_con_{ano}.csv": _juntar(_csv([("1", "Ativo Total", ativo)], ref),
                                          _csv([("1", "Ativo Total", 9999.0)], ref, "PENÚLTIMO", cab=False)),
        f"{p}_BPP_con_{ano}.csv": _csv([
            ("2", "Passivo Total", ativo),
            ("2.01.04", "Empréstimos e Financiamentos", 300.0),
            ("2.02.01", "Empréstimos e Financiamentos", 700.0),
            ("2.03", "Patrimônio Líquido Consolidado", 2000.0),
            ("2.03.09", "Participação dos Acionistas Não Controladores", 200.0)], ref),
        f"{p}_DRE_con_{ano}.csv": dre,
        f"{p}_DFC_MI_con_{ano}.csv": dfc,
    }
    with zipfile.ZipFile(destino, "w") as z:
        for nome, txt in arqs.items():
            z.writestr(nome, txt.encode("latin-1"))


def _dfp_2020(pasta):
    arq = pasta / "dfp_cia_aberta_2020.zip"
    _zip(arq, "DFP", 2020, "2020-12-31", "2021-03-10",
         _juntar(_dre("2020-12-31", "2020-01-01", 360.0, 4000.0),
                 _dre("2020-12-31", "2019-01-01", 999.0, 9999.0, "PENÚLTIMO", cab=False, fim="2019-12-31")),
         _dfc("2020-12-31", "2020-01-01", 150.0))
    return arq


def _itr_2021t2(pasta):
    """2º trimestre: DRE com trimestre isolado + acumulado, atual + comparativo do ano anterior."""
    arq = pasta / "itr_cia_aberta_2021.zip"
    r = "2021-06-30"
    dre = _juntar(_dre(r, "2021-04-01", 100.0, 1050.0),                                   # trimestre isolado
                  _dre(r, "2021-01-01", 220.0, 2100.0, cab=False),                        # acumulado 2021
                  _dre(r, "2020-04-01", 80.0, 950.0, "PENÚLTIMO", cab=False, fim="2020-06-30"),
                  _dre(r, "2020-01-01", 170.0, 1900.0, "PENÚLTIMO", cab=False, fim="2020-06-30"))
    dfc = _juntar(_dfc(r, "2021-01-01", 70.0),
                  _dfc(r, "2020-01-01", 60.0, "PENÚLTIMO", cab=False, fim="2020-06-30"))
    _zip(arq, "ITR", 2021, r, "2021-08-05", dre, dfc, ativo=6000.0)
    return arq


def _zip_fca(destino: Path, ano):
    txt = ("CNPJ_Companhia;Data_Referencia;Versao;ID_Documento;Nome_Empresarial;Valor_Mobiliario;Codigo_Negociacao;Mercado\n"
           f"{CNPJ};{ano}-01-01;1;1;EMPRESA;Ações Ordinárias;PETR3;Bolsa\n"
           f"{CNPJ};{ano}-01-01;1;1;EMPRESA;Ações Preferenciais;PETR4;Bolsa\n")
    with zipfile.ZipFile(destino, "w") as z:
        z.writestr(f"fca_cia_aberta_valor_mobiliario_{ano}.csv", txt.encode("latin-1"))


def _pasta(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cvm, "PASTA", Path("dados/cvm"))
    cvm.PASTA.mkdir(parents=True)
    return cvm.PASTA


def test_extracao_dfp(tmp_path, monkeypatch):
    df = cvm._processar_ano(_dfp_2020(_pasta(tmp_path, monkeypatch)))
    assert len(df) == 1
    r = df.iloc[0]
    assert r["ativo"] == 5_000_000            # escala MIL e ignora PENÚLTIMO
    assert r["receita_ytd"] == 4_000_000
    assert r["ebit_ytd"] == 540_000
    assert r["lucro_ytd"] == 360_000          # parte da controladora
    assert r["pl"] == 1_800_000               # PL sem minoritários
    assert r["divida"] == 1_000_000
    assert r["dividendos_ytd"] == 150_000     # sem contar pai + filhos em dobro
    assert r["acoes"] == 10_000               # total - tesouraria
    assert str(r["disponivel"]) == "2021-03-10"  # data da última entrega (conservador)


def test_itr_ultimos_12_meses(tmp_path, monkeypatch):
    pasta = _pasta(tmp_path, monkeypatch)
    itr = cvm._processar_ano(_itr_2021t2(pasta)).iloc[0]
    assert itr["doc"] == "ITR" and itr["ini_exerc"] == "2021-01-01"
    assert itr["lucro_ytd"] == 220_000 and itr["lucro_ant"] == 170_000  # acumulado, não o trimestre
    assert itr["ativo"] == 6_000_000

    df = cvm.montar_ttm(pd.concat([cvm._processar_ano(_dfp_2020(pasta)), cvm._processar_ano(_itr_2021t2(pasta))]))
    t = df[df["dt_refer"] == "2021-06-30"].iloc[0]
    assert t["lucro"] == 410_000        # 220 + 360 - 170
    assert t["receita"] == 4_200_000    # 2100 + 4000 - 1900
    assert t["dividendos"] == 160_000   # 70 + 150 - 60
    assert df[df["dt_refer"] == "2020-12-31"].iloc[0]["lucro"] == 360_000

    f = cvm.Fundamentos(df, {"PETR4": "33000167000101"})
    assert f.em("PETR4.SA", "2021-08-04")["dt_refer"] == "2020-12-31"  # ITR ainda não entregue
    assert f.em("PETR4.SA", "2021-08-05")["dt_refer"] == "2021-06-30"


def test_itr_sem_dfp_anterior_reaproveita_ttm(tmp_path, monkeypatch):
    pasta = _pasta(tmp_path, monkeypatch)
    df = cvm.montar_ttm(cvm._processar_ano(_itr_2021t2(pasta)))
    assert pd.isna(df.iloc[0]["lucro"])  # sem DFP 2020 não dá para montar 12 meses (e não inventa)


def test_point_in_time_e_mapa(tmp_path, monkeypatch):
    _pasta(tmp_path, monkeypatch)
    for ano in range(2018, pd.Timestamp.now().year + 1):
        _zip_fca(cvm.PASTA / f"fca_cia_aberta_{ano}.zip", ano)
    mapa = cvm.mapa_tickers()
    assert mapa["PETR4"] == "33000167000101" and mapa["PETR3"] == "33000167000101"

    df = pd.DataFrame([
        {"cnpj": CNPJ, "dt_refer": "2019-12-31", "disponivel": "2020-03-01", "lucro": 100.0, "pl": 1000.0,
         "receita": 500.0, "ebit": 150.0, "ativo": 3000.0, "divida": 200.0, "dividendos": 50.0, "acoes": 10.0},
        {"cnpj": CNPJ, "dt_refer": "2020-12-31", "disponivel": "2021-03-01", "lucro": 150.0, "pl": 1100.0,
         "receita": 600.0, "ebit": 200.0, "ativo": 3200.0, "divida": 200.0, "dividendos": 60.0, "acoes": 10.0},
    ])
    f = cvm.Fundamentos(df, mapa)
    assert f.em("PETR4.SA", "2020-02-28") is None                    # antes de qualquer entrega
    assert f.em("PETR4.SA", "2021-02-28")["dt_refer"] == "2019-12-31"  # balanço 2020 ainda não público
    g = f.em("PETR4.SA", "2021-03-01")
    assert g["dt_refer"] == "2020-12-31" and abs(g["cresc_lucro"] - 0.5) < 1e-9
    i = cvm.indicadores(g, preco_bruto=150.0)                         # valor de mercado = 1500
    assert abs(i["trailingPE"] - 10) < 1e-9 and abs(i["priceToBook"] - 1500 / 1100) < 1e-9
    assert abs(i["dividendYield"] - 0.04) < 1e-9 and abs(i["pegRatio"] - 0.2) < 1e-9


def test_ponta_a_ponta(tmp_path, monkeypatch):
    pasta = _pasta(tmp_path, monkeypatch)
    arqs = {("DFP", 2020): _dfp_2020(pasta), ("ITR", 2021): _itr_2021t2(pasta)}
    monkeypatch.setattr(cvm, "SAIDA", pasta / "fundamentos.csv")
    monkeypatch.setattr(cvm, "_baixar", lambda doc, ano: arqs.get((doc, ano)))
    f = cvm.Fundamentos.carregar({"PETR4": CNPJ}, ano_inicio=2020)
    assert cvm.SAIDA.exists()
    g = f.em("PETR4.SA", "2022-01-01")
    assert g["doc"] == "ITR" and g["lucro"] == 410_000
    i = cvm.indicadores(g, preco_bruto=41.0)          # valor de mercado = 41 x 10.000 = 410.000
    assert abs(i["trailingPE"] - 1.0) < 1e-9
    # 2ª carga usa o arquivo salvo (sem reprocessar)
    def nao_baixa(doc, ano):
        assert doc == "FCA", f"reprocessou {doc} {ano}"
    monkeypatch.setattr(cvm, "_baixar", nao_baixa)
    assert cvm.Fundamentos.carregar({"PETR4": CNPJ}).em("PETR4.SA", "2022-01-01")["lucro"] == 410_000


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))


def test_arquivo_invalido_nao_vira_cache_e_ano_ruim_e_pulado(tmp_path, monkeypatch):
    pasta = _pasta(tmp_path, monkeypatch)
    bom = _dfp_2020(pasta)                                     # zip válido de 2020

    class R:
        def __init__(self, status, content):
            self.status_code, self.content = status, content

        def raise_for_status(self):
            pass
    pagina = R(200, b"<html>Acesso bloqueado pelo proxy</html>")
    monkeypatch.setattr(cvm.requests, "get", lambda *a, **k: pagina)
    assert cvm._baixar("DFP", 2015) is None                    # página de erro: não salva nada
    assert not list(pasta.glob("dfp_cia_aberta_2015*"))

    (pasta / "dfp_cia_aberta_2016.zip").write_bytes(b"lixo")   # cache corrompido
    zip_bom = bom.read_bytes()
    monkeypatch.setattr(cvm.requests, "get", lambda *a, **k: R(200, zip_bom))
    arq = cvm._baixar("DFP", 2016)                             # apaga e baixa de novo
    assert arq is not None and cvm._zip_ok(arq)

    ruim = pasta / "dfp_cia_aberta_2019.zip"
    import zipfile
    with zipfile.ZipFile(ruim, "w") as z:                      # zip válido, mas sem as planilhas
        z.writestr("leiame.txt", "x")
    monkeypatch.setattr(cvm, "SAIDA", pasta / "fundamentos.csv")
    monkeypatch.setattr(cvm, "_baixar", lambda doc, ano: {2019: ruim, 2020: bom}.get(ano) if doc == "DFP" else None)
    df = cvm.atualizar(2019, trimestral=False)                 # 2019 ruim não derruba 2020
    assert not df.empty
