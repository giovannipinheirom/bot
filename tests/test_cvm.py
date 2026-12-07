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
COLS = "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;GRUPO_DFP;MOEDA;ESCALA_MOEDA;ORDEM_EXERC;DT_INI_EXERC;DT_FIM_EXERC;CD_CONTA;DS_CONTA;VL_CONTA;ST_CONTA_FIXA"


def _linhas(contas, ordem="ÚLTIMO", ref="2020-12-31", escala="MIL"):
    return [f"{CNPJ};{ref};2;EMPRESA TESTE S.A.;9512;DF Consolidado;REAL;{escala};{ordem};2020-01-01;{ref};{c};{d};{v};S"
            for c, d, v in contas]


def _zip(destino: Path, ano=2020):
    arqs = {
        f"dfp_cia_aberta_{ano}.csv": "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;CD_CVM;CATEG_DOC;ID_DOC;DT_RECEB;LINK_DOC\n"
        f"{CNPJ};2020-12-31;1;EMPRESA;9512;DFP;1;2021-02-24;x\n{CNPJ};2020-12-31;2;EMPRESA;9512;DFP;2;2021-04-10;x\n",
        f"dfp_cia_aberta_composicao_capital_{ano}.csv":
        "CNPJ_CIA;DT_REFER;VERSAO;DENOM_CIA;QT_ACAO_ORDIN_CAP_INTEGR;QT_ACAO_PREF_CAP_INTEGR;QT_ACAO_TOTAL_CAP_INTEGR;"
        "QT_ACAO_ORDIN_TESOURO;QT_ACAO_PREF_TESOURO;QT_ACAO_TOTAL_TESOURO\n"
        f"{CNPJ};2020-12-31;2;EMPRESA;7000;3100;10100;0;100;100\n",
        f"dfp_cia_aberta_BPA_con_{ano}.csv": "\n".join([COLS] + _linhas([("1", "Ativo Total", "5000.0")])
                                                       + _linhas([("1", "Ativo Total", "9999.0")], "PENÚLTIMO")),
        f"dfp_cia_aberta_BPP_con_{ano}.csv": "\n".join([COLS] + _linhas([
            ("2", "Passivo Total", "5000.0"),
            ("2.01.04", "Empréstimos e Financiamentos", "300.0"),
            ("2.02.01", "Empréstimos e Financiamentos", "700.0"),
            ("2.03", "Patrimônio Líquido Consolidado", "2000.0"),
            ("2.03.09", "Participação dos Acionistas Não Controladores", "200.0"),
        ])),
        f"dfp_cia_aberta_DRE_con_{ano}.csv": "\n".join([COLS] + _linhas([
            ("3.01", "Receita de Venda de Bens e/ou Serviços", "4000.0"),
            ("3.05", "Resultado Antes do Resultado Financeiro e dos Tributos", "600.0"),
            ("3.11", "Lucro/Prejuízo Consolidado do Período", "400.0"),
            ("3.11.01", "Atribuído a Sócios da Empresa Controladora", "360.0"),
            ("3.11.02", "Atribuído a Sócios Não Controladores", "40.0"),
        ])),
        f"dfp_cia_aberta_DFC_MI_con_{ano}.csv": "\n".join([COLS] + _linhas([
            ("6.03", "Caixa Líquido Atividades de Financiamento", "-500.0"),
            ("6.03.05", "Dividendos e Juros sobre o Capital Próprio Pagos", "-150.0"),
            ("6.03.05.01", "Dividendos pagos", "-100.0"),
            ("6.03.05.02", "Juros sobre o capital próprio pagos", "-50.0"),
        ])),
    }
    with zipfile.ZipFile(destino, "w") as z:
        for nome, txt in arqs.items():
            z.writestr(nome, txt.encode("latin-1"))


def _zip_fca(destino: Path, ano):
    txt = ("CNPJ_Companhia;Data_Referencia;Versao;ID_Documento;Nome_Empresarial;Valor_Mobiliario;Codigo_Negociacao;Mercado\n"
           f"{CNPJ};{ano}-01-01;1;1;EMPRESA;Ações Ordinárias;PETR3;Bolsa\n"
           f"{CNPJ};{ano}-01-01;1;1;EMPRESA;Ações Preferenciais;PETR4;Bolsa\n")
    with zipfile.ZipFile(destino, "w") as z:
        z.writestr(f"fca_cia_aberta_valor_mobiliario_{ano}.csv", txt.encode("latin-1"))


def test_extracao(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cvm, "PASTA", Path("dados/cvm"))
    cvm.PASTA.mkdir(parents=True)
    _zip(cvm.PASTA / "dfp_cia_aberta_2020.zip")
    df = cvm._processar_ano(cvm.PASTA / "dfp_cia_aberta_2020.zip")
    assert len(df) == 1
    r = df.iloc[0]
    assert r["ativo"] == 5_000_000            # escala MIL e ignora PENÚLTIMO
    assert r["receita"] == 4_000_000
    assert r["ebit"] == 600_000
    assert r["lucro"] == 360_000              # parte da controladora
    assert r["pl"] == 1_800_000               # PL sem minoritários
    assert r["divida"] == 1_000_000
    assert r["dividendos"] == 150_000         # sem contar pai + filhos em dobro
    assert r["acoes"] == 10_000               # total - tesouraria
    assert str(r["disponivel"]) == "2021-04-10"  # data da última entrega (conservador)


def test_point_in_time_e_mapa(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cvm, "PASTA", Path("dados/cvm"))
    cvm.PASTA.mkdir(parents=True)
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


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
