"""
Motor de backtest com walk-forward.

Regras para não se enganar:
- Decisão no fechamento do dia D usa só dados até D; a ordem executa no fechamento de D+1.
- Custos (corretagem + slippage) cobrados sobre o giro de cada rebalanceamento.
- Caixa rende CDI (no Brasil, ganhar do CDI é o mínimo).
- Parâmetros escolhidos numa janela de treino e aplicados na janela seguinte, que a
  escolha nunca viu (walk-forward). Só esse resultado "fora da amostra" vale.
"""
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from .estrategias_bt import ESTRATEGIAS, ESTRATEGIAS_FUND

TODAS = {**ESTRATEGIAS, **ESTRATEGIAS_FUND}


def datas_rebalanceamento(idx: pd.DatetimeIndex, freq: str) -> set:
    regra = {"diario": "D", "semanal": "W-FRI", "mensal": "ME"}[freq]
    s = pd.Series(idx, index=idx)
    return set(s.groupby(pd.Grouper(freq=regra)).last().dropna())


def simular(px: pd.DataFrame, cdi: pd.Series, fn, params: dict, custos: np.ndarray, rebal: set, ctx=None):
    """Retorna (série de patrimônio começando em 1.0, nº de operações, giro anual médio)."""
    idx = px.index
    rets = px.pct_change().fillna(0).to_numpy()
    taxa_caixa = cdi.reindex(idx).fillna(0).to_numpy()
    n = px.shape[1]
    janela = int(420 * len(idx) / max((idx[-1] - idx[0]).days, 1)) + 5  # ~420 dias corridos em linhas
    w, caixa, eq = np.zeros(n), 1.0, 1.0
    curva, pendente, ops, giro = np.empty(len(idx)), None, 0, 0.0
    for i, d in enumerate(idx):
        if i:
            bruto = 1 + w @ rets[i] + caixa * taxa_caixa[i]
            eq *= bruto
            w = w * (1 + rets[i]) / bruto
            caixa = caixa * (1 + taxa_caixa[i]) / bruto
        if pendente is not None:
            delta = pendente - w
            mov = np.abs(delta) > 1e-3
            eq *= 1 - (np.abs(delta) * custos).sum()
            ops += int(mov.sum())
            giro += np.abs(delta).sum()
            w, caixa, pendente = pendente, 1 - pendente.sum(), None
        if d in rebal:
            hist = px.iloc[max(0, i - janela): i + 1]  # só o necessário (> maior janela das estratégias)
            alvo = fn(hist, ctx=ctx, **params).reindex(px.columns).fillna(0).to_numpy()
            if alvo.sum() > 1:
                alvo = alvo / alvo.sum()
            if np.abs(alvo - w).sum() > 0.02:  # ignora ajustes minúsculos (economiza custo)
                pendente = alvo
        curva[i] = eq
    anos = max((idx[-1] - idx[0]).days / 365.25, 1e-9)
    return pd.Series(curva, index=idx), ops, giro / anos


def _job(args):
    px, cdi, nome, p, custos, rebal, ctx = args
    return simular(px, cdi, TODAS[nome][0], p, custos, rebal, ctx)


def metricas(eq: pd.Series, cdi: pd.Series) -> dict:
    eq = eq / eq.iloc[0]
    r = eq.pct_change().dropna()
    r = r[r.index.dayofweek < 5] if (r[r.index.dayofweek >= 5] == 0).all() else r
    anos = (eq.index[-1] - eq.index[0]).days / 365.25
    por_ano = len(r) / anos
    exc = r - cdi.reindex(r.index).fillna(0)
    cdi_acum = (1 + cdi[(cdi.index > eq.index[0]) & (cdi.index <= eq.index[-1])]).prod()
    return {
        "retorno_anual": eq.iloc[-1] ** (1 / anos) - 1,
        "cdi_anual": cdi_acum ** (1 / anos) - 1,
        "volatilidade": r.std() * np.sqrt(por_ano),
        "sharpe": exc.mean() / r.std() * np.sqrt(por_ano) if r.std() else 0.0,
        "queda_max": (eq / eq.cummax() - 1).min(),
        "retorno_total": eq.iloc[-1] - 1,
    }


def walk_forward(curvas: dict, cdi: pd.Series, inicio_valido: pd.Timestamp, treino_anos: int):
    """
    curvas: {params_str: série de patrimônio} de uma mesma estratégia.
    A cada ano escolhe os parâmetros com melhor Sharpe nos `treino_anos` anteriores e usa no ano seguinte.
    Devolve a curva costurada (só períodos fora da amostra) e o histórico de escolhas.
    """
    rets = {k: v.pct_change().fillna(0) for k, v in curvas.items()}
    idx = next(iter(curvas.values())).index
    t0 = inicio_valido + pd.DateOffset(years=treino_anos)
    partes, escolhas = [], []
    while t0 < idx[-1]:
        t1 = t0 + pd.DateOffset(years=1)
        treino = (idx > t0 - pd.DateOffset(years=treino_anos)) & (idx <= t0)
        teste = (idx > t0) & (idx <= t1)
        if teste.sum() < 5:
            break
        notas = {k: metricas((1 + r[treino]).cumprod(), cdi)["sharpe"] for k, r in rets.items()}
        melhor = max(notas, key=notas.get)
        escolhas.append((t0.date(), t1.date() if t1 < idx[-1] else idx[-1].date(), melhor, notas[melhor]))
        partes.append(rets[melhor][teste])
        t0 = t1
    if not partes:
        return None, escolhas
    r = pd.concat(partes)
    return (1 + r).cumprod(), escolhas


def rodar(px: pd.DataFrame, cdi: pd.Series, cfg_bt: dict, benchmarks: dict, log=print, ctx=None):
    custos = np.array([cfg_bt["custos"]["cripto" if c.endswith("-USD") else "acoes"] for c in px.columns])
    rebal = datas_rebalanceamento(px.index, cfg_bt["rebalanceamento"])
    # primeira data em que há ao menos 1 ano de histórico (para as janelas das estratégias)
    inicio_valido = px.index[0] + pd.DateOffset(years=1)
    resultados, wf = {}, {}

    usar = {**ESTRATEGIAS, **(ESTRATEGIAS_FUND if ctx else {})}
    tarefas = [(nome, p) for nome, (_, grade) in usar.items() for p in grade]
    with ProcessPoolExecutor(max_workers=os.cpu_count()) as ex:
        saidas = list(ex.map(_job, [(px, cdi, n, p, custos, rebal, ctx) for n, p in tarefas]))
    por_estrategia = {}
    for (nome, p), saida in zip(tarefas, saidas):
        por_estrategia.setdefault(nome, []).append((p, saida))

    for nome, itens in por_estrategia.items():
        curvas, extras = {}, {}
        for p, (eq, ops, giro) in itens:
            chave = ",".join(f"{k}={v}" for k, v in p.items()) or "-"
            curvas[chave], extras[chave] = eq[eq.index >= inicio_valido], (ops, giro)
        # "melhor em retrospecto" = escolhido olhando o período todo (viciado, só para comparação)
        retro = max(curvas, key=lambda k: metricas(curvas[k], cdi)["sharpe"])
        curva_wf, escolhas = walk_forward(curvas, cdi, inicio_valido, cfg_bt["treino_anos"])
        if curva_wf is None:
            log(f"[{nome}] histórico curto demais para walk-forward")
            continue
        ini = curva_wf.index[0]
        resultados[nome] = curva_wf
        if len(curvas) > 1:
            resultados[f"{nome} (retrospecto: {retro})"] = curvas[retro][curvas[retro].index >= ini]
        wf[nome] = {"escolhas": escolhas, "ops_ano": extras[retro][0] / max((px.index[-1] - inicio_valido).days / 365.25, 1),
                    "giro_ano": extras[retro][1]}
        log(f"  {nome}: {len(curvas)} variações testadas")

    ini = min(c.index[0] for c in resultados.values())
    for nome, s in benchmarks.items():
        s = s[s.index >= ini].dropna()
        if len(s) > 5:
            resultados[f"[ref] {nome}"] = s / s.iloc[0]
    cdi_curva = (1 + cdi[cdi.index >= ini]).cumprod()
    resultados["[ref] CDI"] = cdi_curva

    tabela = pd.DataFrame({k: metricas(v, cdi) for k, v in resultados.items()}).T
    return tabela, resultados, wf
