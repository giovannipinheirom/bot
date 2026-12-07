"""Cenários de IR calculados à mão. Custos e CDI zerados para a conta ficar exata."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bot.backtest import latente_comprar_e_segurar, simular  # noqa: E402
from bot.impostos import Fisco, Regras, _progressivo, categoria  # noqa: E402


def _cenario(ticker, precos: dict, ordens: dict, ini="2020-01-01", fim="2020-04-30", dy=None):
    """precos: {data: preço a partir dali}; ordens: {data do sinal: peso} (executa no dia seguinte)."""
    idx = pd.bdate_range(ini, fim)
    p = pd.Series(np.nan, index=idx)
    for d, v in precos.items():
        p[p.index >= pd.Timestamp(d)] = v
    px = p.ffill().to_frame(ticker)
    alvo = pd.Series(np.nan, index=idx)
    for d, v in ordens.items():
        alvo[alvo.index >= pd.Timestamp(d)] = v
    alvo = alvo.fillna(0.0)

    def estrategia(h, ctx=None, **_):
        return pd.Series({ticker: alvo[h.index[-1]]})

    cdi = pd.Series(0.0, index=idx)
    return px, cdi, estrategia, set(idx)


def _rodar(ticker, precos, ordens, capital, regras=None, **kw):
    px, cdi, fn, rebal = _cenario(ticker, precos, ordens, **{k: v for k, v in kw.items() if k in ("ini", "fim")})
    dy = kw.get("dy")
    ir = {"regras": regras or Regras(), "capital": capital, "dy": dy}
    if dy is not None:
        ir["dy"] = dy.reindex(px.index).fillna(0).to_numpy()[:, None]
    eq, _, _, info = simular(px, cdi, fn, {}, np.zeros(1), rebal, ir=ir)
    return eq, info


def test_acoes_isencao_20_mil():
    # R$ 10 mil: compra a 100, vende a 120 em janeiro -> vendas de R$ 12 mil no mês: isento
    eq, info = _rodar("AAAA3.SA", {"2020-01-01": 100, "2020-01-10": 120},
                      {"2020-01-01": 1.0, "2020-01-20": 0.0}, capital=10_000)
    assert eq.iloc[-1] == pytest.approx(1.20) and info["ir_pago"] == 0


def test_acoes_15_por_cento_acima_de_20_mil():
    # R$ 100 mil: vende R$ 120 mil -> 15% de R$ 20 mil = R$ 3 mil, pago em fevereiro
    eq, info = _rodar("AAAA3.SA", {"2020-01-01": 100, "2020-01-10": 120},
                      {"2020-01-01": 1.0, "2020-01-20": 0.0}, capital=100_000)
    assert info["ir_pago"] == pytest.approx(3_000)
    assert eq["2020-01-31"] == pytest.approx(1.20)       # ainda não pagou
    assert eq.iloc[-1] == pytest.approx(1.17)


def test_acoes_prejuizo_compensa_lucro_futuro():
    # jan: perde R$ 20 mil; fev: recompra com R$ 80 mil e sobe 50% (+R$ 40 mil); mar: vende.
    # Base = 40 - 20 = R$ 20 mil -> IR R$ 3 mil
    eq, info = _rodar("AAAA3.SA", {"2020-01-01": 100, "2020-01-10": 80, "2020-02-15": 120},
                      {"2020-01-01": 1.0, "2020-01-20": 0.0, "2020-02-03": 1.0, "2020-03-02": 0.0},
                      capital=100_000)
    assert info["ir_pago"] == pytest.approx(3_000)
    assert eq.iloc[-1] == pytest.approx(1.17)


def test_cripto_sem_compensacao():
    # mesmo caminho em cripto: o prejuízo de janeiro não abate -> 15% de R$ 40 mil = R$ 6 mil
    eq, info = _rodar("BTC-USD", {"2020-01-01": 100, "2020-01-10": 80, "2020-02-15": 120},
                      {"2020-01-01": 1.0, "2020-01-20": 0.0, "2020-02-03": 1.0, "2020-03-02": 0.0},
                      capital=100_000)
    assert info["ir_pago"] == pytest.approx(6_000)
    assert eq.iloc[-1] == pytest.approx(1.14)


def test_cripto_isencao_35_mil():
    eq, info = _rodar("BTC-USD", {"2020-01-01": 100, "2020-01-10": 300},
                      {"2020-01-01": 1.0, "2020-01-20": 0.0}, capital=10_000)  # vende R$ 30 mil
    assert info["ir_pago"] == 0 and eq.iloc[-1] == pytest.approx(3.0)


def test_imposto_latente_no_resgate():
    # compra e segura: nada pago no caminho; no resgate, 15% de R$ 50 mil sobre R$ 150 mil = 5%
    eq, info = _rodar("AAAA3.SA", {"2020-01-01": 100, "2020-02-10": 150}, {"2020-01-01": 1.0}, capital=100_000)
    assert info["ir_pago"] == 0 and eq.iloc[-1] == pytest.approx(1.5)
    assert info["ir_latente"] == pytest.approx(0.05)


def test_exterior_anual_e_dividendos_30():
    # dividendo de 2% em nov/2020 (30% retido = 0,6% do patrimônio); vende com +10% em dez;
    # IR de 15% sobre o lucro do ano só em jan/2021
    dy = pd.Series({pd.Timestamp("2020-11-02"): 0.02})
    eq, info = _rodar("AAPL", {"2020-10-01": 100, "2020-11-16": 110},
                      {"2020-10-01": 1.0, "2020-12-01": 0.0}, capital=100_000,
                      ini="2020-10-01", fim="2021-02-26", dy=dy)
    valor = 100_000 * 0.994 * 1.10          # 109.340
    custo = 100_000 * 0.994                 # venda forçada para pagar o IR reduz o custo na proporção
    ir = 0.15 * (valor - custo)
    assert eq["2020-12-31"] == pytest.approx(valor / 100_000)  # IR anual ainda não pago
    assert eq.iloc[-1] == pytest.approx((valor - ir) / 100_000)


def test_sem_ir_identico_ao_motor_antigo():
    px, cdi, fn, rebal = _cenario("AAAA3.SA", {"2020-01-01": 100, "2020-02-10": 150, "2020-03-10": 90},
                                  {"2020-01-01": 1.0, "2020-02-20": 0.3, "2020-03-20": 0.8})
    cdi[:] = 0.0004
    a, *_ = simular(px, cdi, fn, {}, np.array([0.002]), rebal)
    zero = Regras(acoes_br=0, etf=0, exterior=0, renda_fixa=0, cripto_faixas=[[float("inf"), 0]])
    b, *_ = simular(px, cdi, fn, {}, np.array([0.002]), rebal, ir={"regras": zero, "capital": 1e9})
    assert np.allclose(a, b)


def test_faixas_e_categorias():
    assert _progressivo(6e6, Regras().cripto_faixas) == pytest.approx(5e6 * 0.15 + 1e6 * 0.175)
    assert categoria("TAEE11.SA") == "br" and categoria("BOVA11.SA") == "etf"
    assert categoria("BTC-USD") == "cripto" and categoria("AAPL") == "exterior"
    curva = pd.Series([1.0, 2.0])
    assert latente_comprar_e_segurar(curva, "etf", Regras(), 10_000) == pytest.approx(1_500 / 20_000)
    assert latente_comprar_e_segurar(curva, "cripto", Regras(), 10_000) == 0  # R$ 20 mil < 35 mil
    f = Fisco(Regras(cripto_regime="exterior"))
    f.venda("cripto", 1e6, 1e5)
    assert f.fechar_mes() == 0 and f.fechar_ano() == pytest.approx(15_000)
