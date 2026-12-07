"""
Motor de backtest com walk-forward.

Regras para não se enganar:
- Decisão no fechamento do dia D usa só dados até D; a ordem executa no fechamento de D+1.
- Custos (corretagem + slippage) cobrados sobre o giro de cada rebalanceamento.
- Caixa rende CDI (no Brasil, ganhar do CDI é o mínimo).
- Imposto de renda de pessoa física (bot/impostos.py): pago mês a mês sobre as vendas com lucro,
  e o que estiver pendente é descontado como se tudo fosse resgatado no último dia.
- Parâmetros escolhidos numa janela de treino e aplicados na janela seguinte, que a
  escolha nunca viu (walk-forward). Só esse resultado "fora da amostra" vale.
"""
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

from .estrategias_bt import ESTRATEGIAS, ESTRATEGIAS_FUND
from .impostos import Fisco, Regras, categoria

TODAS = {**ESTRATEGIAS, **ESTRATEGIAS_FUND}


def datas_rebalanceamento(idx: pd.DatetimeIndex, freq: str) -> set:
    regra = {"diario": "D", "semanal": "W-FRI", "mensal": "ME"}[freq]
    s = pd.Series(idx, index=idx)
    return set(s.groupby(pd.Grouper(freq=regra)).last().dropna())


def simular(px: pd.DataFrame, cdi: pd.Series, fn, params: dict, custos: np.ndarray, rebal: set, ctx=None,
            ir: dict | None = None):
    """
    Retorna (patrimônio começando em 1.0, nº de operações, giro anual, info).
    ir = {"regras": Regras, "capital": R$ inicial, "dy": matriz de dividend yield diário (ou None)}.
    info = {"ir_pago": R$ pagos no caminho, "ir_latente": fração do patrimônio final devida no resgate}.
    """
    idx = px.index
    vals = px.to_numpy()
    rets = px.pct_change(fill_method=None).fillna(0).to_numpy()
    univ = ctx.get("universo") if ctx else None  # composição histórica do índice (sem sobreviventes)
    taxa_caixa = cdi.reindex(idx).fillna(0).to_numpy()
    n = px.shape[1]
    janela = int(420 * len(idx) / max((idx[-1] - idx[0]).days, 1)) + 5  # ~420 dias corridos em linhas

    regras = ir["regras"] if ir else Regras(ativo=False)
    capital = ir.get("capital", 10_000.0) if ir else 10_000.0
    dy = ir.get("dy") if ir else None
    cats = [categoria(c) for c in px.columns]
    aliq_div = np.array([regras.aliq_dividendos(c) for c in cats])
    rf = regras.aliq_renda_fixa()
    fisco = Fisco(regras)
    custo_base = np.zeros(n)  # custo de aquisição de cada posição, em R$

    w, caixa, eq = np.zeros(n), 1.0, 1.0
    curva, pendente, ops, giro = np.empty(len(idx)), None, 0, 0.0

    def pagar(valor_rs):
        """Paga imposto: primeiro do caixa; se faltar, vende proporcionalmente as posições."""
        nonlocal w, caixa, eq, custo_base
        t = min(valor_rs / (eq * capital), 0.999)
        if t <= 0:
            return
        if caixa >= t:
            caixa = (caixa - t) / (1 - t)
            w = w / (1 - t)
        else:
            falta, inv = t - caixa, w.sum()
            escala = (inv - falta) / inv
            w, custo_base, caixa = w * escala / (1 - t), custo_base * escala, 0.0
        eq *= 1 - t

    for i, d in enumerate(idx):
        if i:
            if regras.ativo and d.month != idx[i - 1].month:
                devido = fisco.fechar_mes() + (fisco.fechar_ano() if d.year != idx[i - 1].year else 0.0)
                pagar(devido)
            bruto = 1 + w @ rets[i] + caixa * taxa_caixa[i] * (1 - rf)
            eq *= bruto
            w = w * (1 + rets[i]) / bruto
            caixa = caixa * (1 + taxa_caixa[i] * (1 - rf)) / bruto
            # papel deixou de ser negociado (OPA, falência, incorporação): sai pelo último preço
            mortos = np.nonzero((w > 0) & np.isnan(vals[i]))[0]
            for j in mortos:
                if regras.ativo:
                    valor = w[j] * eq * capital
                    fisco.venda(cats[j], valor, valor - custo_base[j])
                caixa, w[j], custo_base[j] = caixa + w[j], 0.0, 0.0
            if dy is not None and aliq_div.any():
                imp_div = float((w * dy[i] * aliq_div).sum())  # preço ajustado já inclui o dividendo bruto
                if imp_div > 0:
                    pagar(imp_div * eq * capital)
        if pendente is not None:
            pendente = np.where(np.isnan(vals[i]), 0.0, pendente)  # não compra papel sem cotação
            delta = pendente - w
            mov = np.abs(delta) > 1e-3
            if regras.ativo:
                pat = eq * capital
                for j in np.nonzero(mov)[0]:
                    valor = abs(delta[j]) * pat
                    if delta[j] < 0 and w[j] > 0:  # venda
                        frac = min(1.0, -delta[j] / w[j])
                        ganho = valor * (1 - custos[j]) - custo_base[j] * frac
                        fisco.venda(cats[j], valor, ganho)
                        custo_base[j] *= 1 - frac
                    elif delta[j] > 0:              # compra (custo de corretagem entra no custo)
                        custo_base[j] += valor * (1 + custos[j])
            eq *= 1 - (np.abs(delta) * custos).sum()
            ops += int(mov.sum())
            giro += np.abs(delta).sum()
            w, caixa, pendente = pendente, 1 - pendente.sum(), None
        if d in rebal:
            hist = px.iloc[max(0, i - janela): i + 1]  # só o necessário (> maior janela das estratégias)
            if univ is not None:  # só quem estava no índice NAQUELA data
                membros = univ.em(d)
                # filtra só papéis do índice; o resto (ex.: cripto numa carteira mista) passa direto
                hist = hist[[c for c in hist.columns if c in membros or c not in univ.todos]]
            alvo = fn(hist, ctx=ctx, **params).reindex(px.columns).fillna(0).to_numpy()
            if alvo.sum() > 1:
                alvo = alvo / alvo.sum()
            if np.abs(alvo - w).sum() > 0.02:  # ignora ajustes minúsculos (economiza custo)
                pendente = alvo
        curva[i] = eq

    latente = 0.0
    if regras.ativo:
        pat = eq * capital
        vendas = [(cats[j], w[j] * pat, w[j] * pat * (1 - custos[j]) - custo_base[j]) for j in range(n) if w[j] > 1e-9]
        latente = fisco.resgate_total(vendas) / pat
    anos = max((idx[-1] - idx[0]).days / 365.25, 1e-9)
    info = {"ir_pago": fisco.pago, "ir_latente": latente, "capital": capital}
    return pd.Series(curva, index=idx), ops, giro / anos, info


def _job(args):
    px, cdi, nome, p, custos, rebal, ctx, ir = args
    return simular(px, cdi, TODAS[nome][0], p, custos, rebal, ctx, ir)


def metricas(eq: pd.Series, cdi: pd.Series, latente: float = 0.0) -> dict:
    """latente = fração do patrimônio final que vai para o IR se tudo for resgatado no fim."""
    eq = eq / eq.iloc[0]
    r = eq.pct_change().dropna()
    r = r[r.index.dayofweek < 5] if (r[r.index.dayofweek >= 5] == 0).all() else r
    anos = (eq.index[-1] - eq.index[0]).days / 365.25
    por_ano = len(r) / anos
    exc = r - cdi.reindex(r.index).fillna(0)
    cdi_acum = (1 + cdi[(cdi.index > eq.index[0]) & (cdi.index <= eq.index[-1])]).prod()
    final = eq.iloc[-1] * (1 - latente)
    return {
        "retorno_anual": final ** (1 / anos) - 1,
        "cdi_anual": cdi_acum ** (1 / anos) - 1,
        "volatilidade": r.std() * np.sqrt(por_ano),
        "sharpe": exc.mean() / r.std() * np.sqrt(por_ano) if r.std() else 0.0,
        "queda_max": (eq / eq.cummax() - 1).min(),
        "retorno_total": final - 1,
        "ir_no_resgate": latente,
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


def rodar(px: pd.DataFrame, cdi: pd.Series, cfg_bt: dict, benchmarks: dict, log=print, ctx=None, ir=None):
    """ir = {"regras": Regras, "capital": float, "dy": DataFrame de dividend yield diário (opcional)}"""
    custos = np.array([cfg_bt["custos"]["cripto" if c.endswith("-USD") else "acoes"] for c in px.columns])
    rebal = datas_rebalanceamento(px.index, cfg_bt["rebalanceamento"])
    # primeira data em que há ao menos 1 ano de histórico (para as janelas das estratégias)
    inicio_valido = px.index[0] + pd.DateOffset(years=1)
    resultados, wf, latentes = {}, {}, {}
    regras = ir["regras"] if ir else Regras(ativo=False)
    capital = ir.get("capital", 10_000.0) if ir else 10_000.0
    if ir and ir.get("dy") is not None:
        ir = {**ir, "dy": ir["dy"].reindex(index=px.index, columns=px.columns).fillna(0).to_numpy()}
    # Sharpe e escolha de parâmetros contra o CDI líquido de IR (o que o investidor realmente teria)
    cdi_liq = cdi * (1 - regras.aliq_renda_fixa())

    usar = {**ESTRATEGIAS, **(ESTRATEGIAS_FUND if ctx and "fund" in ctx else {})}
    tarefas = [(nome, p) for nome, (_, grade) in usar.items() for p in grade]
    with ProcessPoolExecutor(max_workers=os.cpu_count()) as ex:
        saidas = list(ex.map(_job, [(px, cdi, n, p, custos, rebal, ctx, ir) for n, p in tarefas]))
    por_estrategia = {}
    for (nome, p), saida in zip(tarefas, saidas):
        por_estrategia.setdefault(nome, []).append((p, saida))

    for nome, itens in por_estrategia.items():
        curvas, extras = {}, {}
        for p, (eq, ops, giro, info) in itens:
            chave = ",".join(f"{k}={v}" for k, v in p.items()) or "-"
            curvas[chave], extras[chave] = eq[eq.index >= inicio_valido], (ops, giro, info, eq)
        # "melhor em retrospecto" = escolhido olhando o período todo (viciado, só para comparação)
        retro = max(curvas, key=lambda k: metricas(curvas[k], cdi_liq)["sharpe"])
        curva_wf, escolhas = walk_forward(curvas, cdi_liq, inicio_valido, cfg_bt["treino_anos"])
        if curva_wf is None:
            log(f"[{nome}] histórico curto demais para walk-forward")
            continue
        ini = curva_wf.index[0]
        resultados[nome] = curva_wf
        latentes[nome] = extras[escolhas[-1][2]][2]["ir_latente"]  # resgate na última configuração usada
        if len(curvas) > 1:
            k = f"{nome} (retrospecto: {retro})"
            resultados[k] = curvas[retro][curvas[retro].index >= ini]
            latentes[k] = extras[retro][2]["ir_latente"]
        anos = max((px.index[-1] - px.index[0]).days / 365.25, 1)
        ops, giro, info, eq_total = extras[retro]
        wf[nome] = {"escolhas": escolhas, "ops_ano": ops / max((px.index[-1] - inicio_valido).days / 365.25, 1),
                    "giro_ano": giro,
                    "ir_ano": info["ir_pago"] / (capital * float(eq_total.mean())) / anos}
        log(f"  {nome}: {len(curvas)} variações testadas")

    ini = min(c.index[0] for c in resultados.values())
    for nome, s in benchmarks.items():
        s = s[s.index >= ini].dropna()
        if len(s) > 5:
            k = f"[ref] {nome}"
            resultados[k] = s / s.iloc[0]
            latentes[k] = latente_comprar_e_segurar(resultados[k], ir_categoria_ref(nome, s.name), regras, capital)
    resultados["[ref] CDI"] = (1 + cdi_liq[cdi_liq.index >= ini]).cumprod()

    tabela = pd.DataFrame({k: metricas(v, cdi_liq, latentes.get(k, 0.0)) for k, v in resultados.items()}).T
    tabela["cdi_anual"] = metricas(resultados["[ref] CDI"], cdi)["cdi_anual"]  # CDI BRUTO, para referência
    return tabela, resultados, wf


def ir_categoria_ref(nome: str, ticker) -> str:
    """Referências compradas como o investidor compraria: Ibovespa/S&P via ETF na B3; BTC direto."""
    t = str(ticker or "")
    return "cripto" if t.endswith("-USD") or "btc" in nome.lower() else "etf"


def latente_comprar_e_segurar(curva: pd.Series, cat: str, regras: Regras, capital: float) -> float:
    """Comprar no início e vender tudo no fim: imposto só no resgate (benefício de adiar o IR)."""
    if not regras.ativo:
        return 0.0
    final = capital * float(curva.iloc[-1] / curva.iloc[0])
    f = Fisco(regras)
    return f.resgate_total([(cat, final, final - capital)]) / final


MERCADOS_BT = {"ibov": ("IBOVESPA", "Ibovespa"), "sp500": ("S&P 500", "S&P 500"), "cripto_hist": ("CRIPTO", "BTC")}


def resumo_mercados(pasta) -> pd.DataFrame:
    """Uma linha por mercado já testado: a melhor estratégia honesta (walk-forward, sem retrospecto) contra
    comprar o índice e parar e contra o CDI líquido. Lê resultados/backtest_<mercado>_metricas.csv."""
    from pathlib import Path
    linhas = []
    for u, (nome, ref) in MERCADOS_BT.items():
        arq = Path(pasta) / f"backtest_{u}_metricas.csv"
        if not arq.exists():
            continue
        m = pd.read_csv(arq, index_col=0)
        est = m[~m.index.str.startswith("[ref]") & ~m.index.str.contains("retrospecto")]
        if est.empty:
            continue
        melhor = est["retorno_anual"].idxmax()
        r_ref = next((m.loc[i, "retorno_anual"] for i in m.index if i.startswith("[ref]") and ref in i), np.nan)
        r_cdi = m.loc["[ref] CDI", "retorno_anual"] if "[ref] CDI" in m.index else np.nan
        b = m.loc[melhor]
        linhas.append({"mercado": nome, "melhor_estrategia": melhor, "retorno_anual": b["retorno_anual"],
                       "queda_max": b["queda_max"], "indice_parado": r_ref, "cdi_liquido": r_cdi,
                       "vs_indice": b["retorno_anual"] - r_ref, "vs_cdi": b["retorno_anual"] - r_cdi,
                       "gerado_em": pd.Timestamp(arq.stat().st_mtime, unit="s").strftime("%d/%m/%Y")})
    return pd.DataFrame(linhas)
