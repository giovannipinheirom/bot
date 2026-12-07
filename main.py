"""
Uso:
  python main.py ciclo       # roda uma análise + decisões simuladas
  python main.py loop        # roda continuamente (deixe 3 meses)
  python main.py relatorio   # desempenho, operações e ranking dos mestres
  python main.py backtest [acoes|cripto|tudo|b3|ibov|sp500|cripto_hist] [--sintetico] [--sem-ir] [--capital 100000]
  python main.py ibov [--importar arq1.csv ...]  # composição histórica do Ibovespa (sem sobreviventes)
  python main.py sp500 [--importar fotos.csv]    # composição histórica do S&P 500 e cobertura de preços
  python main.py cripto                         # top N criptos por liquidez em cada mês (inclui as que morreram)
  python main.py cvm [--atualizar]          # baixa/processa balanços da CVM
  python main.py fundamentos PETR4.SA       # confere os múltiplos históricos de um ticker
"""
import sys
import time
import sqlite3
import yaml

from bot.engine import Motor


def relatorio(cfg):
    db = sqlite3.connect(cfg["banco"])
    ini = cfg["capital_inicial"]
    pat = db.execute("SELECT ts, valor FROM patrimonio ORDER BY ts").fetchall()
    if not pat:
        print("Sem dados ainda. Rode: python main.py ciclo")
        return
    v = pat[-1][1]
    pico, dd = ini, 0.0
    for _, x in pat:
        pico = max(pico, x)
        dd = min(dd, x / pico - 1)
    print(f"Início: {pat[0][0]}  |  Última: {pat[-1][0]}  |  Ciclos: {len(pat)}")
    print(f"Patrimônio: R$ {v:,.2f}  ({v / ini - 1:+.2%})  |  Drawdown máx: {dd:.2%}\n")
    print("Últimas operações:")
    for r in db.execute("SELECT ts,ticker,lado,round(qtd,4),round(preco,2),round(score,2) FROM operacoes ORDER BY ts DESC LIMIT 15"):
        print("  ", *r)
    print("\nScore médio por mestre (use para recalibrar os pesos no config.yaml):")
    for m, n, avg in db.execute("SELECT mestre, COUNT(*), AVG(score) FROM sinais WHERE score != 0 GROUP BY mestre ORDER BY 3 DESC"):
        print(f"   {m:14s} sinais={n:5d}  média={avg:+.2f}")


def backtest(cfg, args, ibov=False):
    from pathlib import Path
    import pandas as pd
    from bot import precos
    from bot.backtest import rodar

    bt = cfg["backtest"]
    universo = next((a for a in args if a in ("acoes", "cripto", "tudo", "b3", "ibov", "sp500", "cripto_hist")), "tudo")
    if universo == "ibov":
        return backtest_ibov(cfg, args)
    sp = universo == "sp500"
    ch = universo == "cripto_hist"
    tickers = {"acoes": cfg["ativos"]["acoes"], "cripto": cfg["ativos"]["cripto"],
               "tudo": cfg["ativos"]["acoes"] + cfg["ativos"]["cripto"],
               "b3": bt.get("universo_b3", []), "sp500": [], "cripto_hist": []}[universo]
    universo = "ibov" if ibov else universo
    print(f"Backtest '{universo}' desde {bt['inicio']} — baixando dados...")
    comp, bruto_b3, dy_b3, dy_sp = None, None, None, None
    if ch and "--sintetico" in args:
        print("*** MODO SINTÉTICO: preços inventados, só para testar o código ***")
        px, cdi = precos.sintetico([f"C{k:03d}-USD" for k in range(40)], bt["inicio"])
        px, comp = sp500_sintetico(px)
        refs = {}
    elif ch:
        px, comp = carregar_cripto(cfg, bt["inicio"])
        cdi = precos.cdi_diario(bt["inicio"], bt["cdi_fallback_anual"])
        refs = {n: precos.carregar([t], bt["inicio"]).iloc[:, 0] for n, t in bt["referencias"].items()
                if t.endswith("-USD")}
    elif sp and "--sintetico" in args:
        print("*** MODO SINTÉTICO: preços inventados, só para testar o código ***")
        px, cdi = precos.sintetico([f"US{k:03d}" for k in range(60)], bt["inicio"])
        px, comp = sp500_sintetico(px)
        refs = {}
    elif sp:
        px, dy_sp, comp = carregar_sp500(cfg, bt["inicio"])
        cdi = precos.cdi_diario(bt["inicio"], bt["cdi_fallback_anual"])
        refs = {n: precos.carregar([t], bt["inicio"]).iloc[:, 0] for n, t in bt["referencias"].items()
                if t == "^GSPC"}
    elif ibov and "--sintetico" in args:
        print("*** MODO SINTÉTICO: preços inventados, só para testar o código ***")
        px, cdi = precos.sintetico(tickers + ["MORT3.SA", "FALI3.SA", "OPAX3.SA"], bt["inicio"])
        px, comp = ibov_sintetico(px)
        refs = {}
    elif ibov:
        px, bruto_b3, comp, dy_b3 = carregar_ibov(cfg, bt["inicio"])
        cdi = precos.cdi_diario(bt["inicio"], bt["cdi_fallback_anual"])
        refs = {n: precos.carregar([t], bt["inicio"]).iloc[:, 0] for n, t in bt["referencias"].items()
                if not t.endswith("-USD")}
    elif "--sintetico" in args:
        print("*** MODO SINTÉTICO: preços inventados, só para testar o código ***")
        px, cdi = precos.sintetico(tickers, bt["inicio"])
        refs = {"BTC parado (sint.)": px[[c for c in px if c.startswith("BTC")][0]]} if any(c.startswith("BTC") for c in px) else {}
    else:
        px = precos.carregar(tickers, bt["inicio"])
        cdi = precos.cdi_diario(bt["inicio"], bt["cdi_fallback_anual"])
        refs = {n: precos.carregar([t], bt["inicio"]).iloc[:, 0] for n, t in bt["referencias"].items()
                if not (universo == "acoes" and t.endswith("-USD"))}
    if px.empty:
        print("Sem dados. Verifique a internet ou rode com --sintetico.")
        return
    ctx = None
    if any(t.endswith(".SA") for t in px.columns):
        try:
            from bot import cvm
            if "--sintetico" in args:
                ctx = {"fund": cvm_sintetico(px), "bruto": px}
            else:
                fund = cvm.Fundamentos.carregar(cfg["cvm"].get("cnpj_manual"), "--atualizar" in args,
                                                cfg["cvm"].get("ano_inicio", 2010), cfg["cvm"].get("trimestral", True))
                sem = [t for t in px.columns if t.endswith(".SA") and not fund.cnpj(t)]
                if sem:
                    print(f"[cvm] sem CNPJ para {sem} — adicione em cvm.cnpj_manual no config.yaml")
                bruto = bruto_b3 if bruto_b3 is not None else \
                    precos.brutos([t for t in px.columns if t.endswith(".SA")], bt["inicio"])
                ctx = {"fund": fund, "bruto": bruto}
            print("Fundamentos CVM carregados: estratégias graham, buffett, barsi, lynch, greenblatt incluídas.")
        except Exception as e:
            print(f"[cvm] fundamentos indisponíveis ({e}); rodando só estratégias de preço.")
    if comp is not None:
        ctx = {**(ctx or {}), "universo": comp}
        nome_u = "das criptos (top por liquidez, mês a mês)" if ch else \
            "do S&P 500 em cada data" if sp else "do Ibovespa em cada quadrimestre"
        print(f"Universo: composição histórica {nome_u} (sem viés de sobrevivência).")
    from bot.impostos import Regras, categoria
    regras = Regras.de_config(cfg.get("impostos"), ativo="--sem-ir" not in args)
    capital = float(args[args.index("--capital") + 1]) if "--capital" in args else float(bt.get("capital", 10_000))
    dy = None
    com_ir_div = [t for t in px.columns if regras.aliq_dividendos(categoria(t)) > 0]
    if dy_sp is not None:  # S&P 500: dividendos já vieram no download em lote (data ex do Yahoo)
        dy = dy_sp
    elif com_ir_div and "--sintetico" not in args:
        dy = precos.dividend_yield(com_ir_div, bt["inicio"])
        if dy_b3 is not None:  # papéis que saíram da bolsa: yield estimado pela CVM
            extra = dy_b3[[c for c in dy_b3.columns if c in com_ir_div and c not in dy.columns]]
            dy = pd.concat([dy, extra], axis=1).fillna(0.0)
    ir = {"regras": regras, "capital": capital, "dy": dy}
    print(f"IR: {'LIGADO' if regras.ativo else 'desligado'}  |  capital inicial R$ {capital:,.0f}")
    print(f"{px.shape[1]} ativos, {px.index[0].date()} a {px.index[-1].date()}. Simulando...")
    tabela, curvas, wf = rodar(px, cdi, bt, refs, ctx=ctx, ir=ir)

    fmt = tabela.copy()
    for c in ["retorno_anual", "cdi_anual", "volatilidade", "queda_max", "retorno_total", "ir_no_resgate"]:
        fmt[c] = fmt[c].map(lambda x: f"{x:+.1%}")
    fmt["sharpe"] = fmt["sharpe"].map(lambda x: f"{x:.2f}")
    fmt = fmt.loc[tabela.sort_values("sharpe", ascending=False).index]
    with pd.option_context("display.width", 200, "display.max_colwidth", 60):
        liq = "custos e IR (resgatando tudo no último dia)" if regras.ativo else "custos (SEM imposto de renda)"
        print(f"\nResultados FORA DA AMOSTRA (walk-forward), em R$, líquidos de {liq}:\n")
        cols = ["retorno_anual", "volatilidade", "sharpe", "queda_max", "retorno_total"]
        print(fmt[cols + (["ir_no_resgate"] if regras.ativo else [])].to_string())
    cdi_txt = f"CDI bruto no período: {tabela['cdi_anual'].iloc[0]:+.1%} a.a."
    if regras.ativo:
        cdi_txt += f" (líquido: {tabela.loc['[ref] CDI', 'retorno_anual']:+.1%})"
    print(f"\n{cdi_txt}  |  Sharpe = retorno acima do CDI líquido por unidade de risco")
    if regras.ativo:
        print("'ir_no_resgate' = parte do patrimônio final que iria para o IR ao vender tudo (já descontada do retorno).")
    print("'(retrospecto)' = parâmetro escolhido olhando o futuro. Diferença grande para o walk-forward = sinal de overfitting.\n")
    for nome, info in wf.items():
        ir_txt = f", IR pago ~{info['ir_ano']:.2%} do patrimônio/ano" if regras.ativo else ""
        print(f"{nome}: ~{info['ops_ano']:.0f} operações/ano, giro {info['giro_ano']:.1f}x/ano{ir_txt}")
        for ini, fim, p, s in info["escolhas"]:
            print(f"    {ini} → {fim}: {p}  (Sharpe no treino {s:.2f})")

    out = Path("resultados"); out.mkdir(exist_ok=True)
    pd.DataFrame(curvas).to_csv(out / f"backtest_{universo}.csv")
    tabela.to_csv(out / f"backtest_{universo}_metricas.csv")
    try:
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(12, 6))
        for k, v in curvas.items():
            if "retrospecto" in k:
                continue
            ax.plot(v.index, v.values, label=k, lw=2.2 if k.startswith("[ref]") else 1.4,
                    ls="--" if k.startswith("[ref]") else "-")
        ax.set_yscale("log"); ax.grid(alpha=.3); ax.legend(fontsize=8)
        ax.set_title(f"Backtest walk-forward — {universo} (R$ 1 inicial, escala log)")
        fig.tight_layout(); fig.savefig(out / f"backtest_{universo}.png", dpi=120)
        print(f"\nGráfico: {out / f'backtest_{universo}.png'}")
    except ImportError:
        pass
    print(f"Curvas: {out / f'backtest_{universo}.csv'}")


def carregar_ibov(cfg, inicio: str, verbose=True):
    """Composição histórica + preços de TODOS que passaram pelo índice (inclusive os que sumiram)."""
    import numpy as np
    import pandas as pd
    from bot import b3, precos
    ano0 = pd.Timestamp(inicio).year - 1  # 12 meses antes do 1º quadrimestre
    hist = b3.historico(ano0)
    if hist.empty:
        raise RuntimeError("sem a série histórica da B3 (COTAHIST) — verifique a internet")
    rec = b3.reconstruir(hist, inicio)
    rec.to_csv(b3.PASTA / "ibov_reconstruida.csv", index=False)
    try:
        b3.salvar_oficiais(b3.carteira_atual_b3())
    except Exception as e:
        print(f"[b3] carteira oficial atual indisponível ({e.__class__.__name__})")
    arq_of = b3.PASTA / "ibov_oficial.csv"
    oficial = pd.read_csv(arq_of) if arq_of.exists() else pd.DataFrame()
    comp = b3.Composicao(b3.Composicao.combinar(rec, oficial))
    if verbose and not oficial.empty:
        cmp = b3.comparar(rec, oficial)
        if not cmp.empty:
            print("\nReconstrução x carteira OFICIAL (onde a oficial existe):")
            print(cmp.to_string(index=False, formatters={"acerto": "{:.0%}".format}))

    tickers = [t.replace(".SA", "") for t in comp.tickers()]
    ultimo_pregao = hist["data"].max()
    ultimos = hist[hist["ticker"].isin(tickers)].groupby("ticker")["data"].max()
    ativos = [t for t in tickers if t in ultimos and (ultimo_pregao - ultimos[t]).days <= 10]
    # ainda negociados: Yahoo (ajustado por dividendos e desdobramentos)
    px_y = precos.carregar([f"{t}.SA" for t in ativos], inicio) if ativos else pd.DataFrame()
    # saíram da bolsa ou o Yahoo não tem: COTAHIST (desdobramentos detectados; SEM dividendos)
    falta = [t for t in tickers if f"{t}.SA" not in px_y.columns]
    aj, cru, eventos = b3.precos(hist, tickers)
    px_c = aj[[t for t in falta if t in aj.columns]].rename(columns=lambda t: f"{t}.SA")
    cru_sa = cru.rename(columns=lambda t: f"{t}.SA")
    # a série da B3 vem sem proventos: soma dividendos/JCP estimados pelo fluxo de caixa da CVM
    dy_b3, info_prov = None, ""
    try:
        from bot import cvm
        fund = cvm.Fundamentos.carregar(cfg["cvm"].get("cnpj_manual"), False, cfg["cvm"].get("ano_inicio", 2010),
                                        cfg["cvm"].get("trimestral", True))
        px_c, dy_b3, res = b3.com_proventos(px_c, cru_sa, fund, b3.datas_ex(hist))
        com = [t for t, r in res.items() if r["yield_anual"] > 0]
        pag = sum(r["pagamentos"] for r in res.values())
        casados = sum(r["com_data_ex"] for r in res.values())
        if res:
            info_prov = (f"; proventos da CVM em {len(com)} de {len(res)} "
                         f"(yield médio {np.mean([res[t]['yield_anual'] for t in com]) if com else 0:.1%} a.a.; "
                         f"{casados / pag if pag else 0:.0%} dos pagamentos na data-com real)")
    except Exception as e:
        print(f"[cvm] sem proventos para os papéis que saíram da bolsa ({e.__class__.__name__}: {e}) "
              "— retorno deles fica sem dividendos")
    px = pd.concat([px_y, px_c], axis=1, sort=True)
    px = precos.ffill_vivos(px[px.index >= pd.Timestamp(inicio)].sort_index()).dropna(how="all")
    bruto = precos.ffill_vivos(cru_sa)
    sem = [t for t in tickers if f"{t}.SA" not in px.columns]
    if verbose:
        print(f"\nIbovespa desde {inicio}: {len(tickers)} papéis passaram pelo índice -> "
              f"{px_y.shape[1]} com preço do Yahoo, {px_c.shape[1]} só da B3 (saíram da bolsa){info_prov}, "
              f"{len(sem)} sem preço" + (f": {' '.join(sem[:15])}" if sem else ""))
        ev = {t: e for t, e in eventos.items() if t in falta}
        if ev:
            print("Desdobramentos/grupamentos detectados nos preços da B3 (confira):")
            for t, e in list(ev.items())[:20]:
                print("   ", t, ", ".join(f"{d.date()} x{f:g}" for d, f in e))
    return px, bruto, comp, dy_b3


def ibov_sintetico(px, seed=11):
    """Composição e 'mortes' inventadas para testar o fluxo sem internet."""
    import numpy as np, pandas as pd
    from bot import b3
    rng = np.random.default_rng(seed)
    px = px.copy()
    for c in px.columns[::5]:  # 1 em cada 5 papéis "sai da bolsa" no meio do período
        morte = px.index[int(len(px) * rng.uniform(0.3, 0.9))]
        px.loc[px.index > morte, c] = np.nan
    linhas = []
    for q in b3.quadrimestres(px.index[0], px.index[-1]):
        vivos = [c for c in px.columns if pd.notna(px[c].asof(q))]
        for t in rng.choice(vivos, size=max(1, int(len(vivos) * 0.7)), replace=False):
            linhas.append({"inicio": q.date(), "fim": (q + pd.DateOffset(months=4) - pd.Timedelta(days=1)).date(),
                           "ticker": t, "peso": np.nan, "fonte": "sintetica"})
    return px, b3.Composicao(pd.DataFrame(linhas))


def carregar_sp500(cfg, inicio: str, verbose=True):
    """Composição histórica do S&P 500 + preços em lote (Yahoo e dados/precos_extras/)."""
    import pandas as pd
    from bot import precos, sp500
    comp = sp500.carregar((cfg.get("sp500") or {}).get("renomeados")).desde(inicio)
    px, dy = precos.lote_yahoo(comp.tickers(), inicio)
    if verbose:
        anos = pd.date_range(inicio, pd.Timestamp.now(), freq="YS")
        cob = sp500.cobertura(comp, px, [px.index[px.index.searchsorted(a)] for a in anos if a <= px.index[-1]])
        print(f"\nS&P 500 desde {inicio}: {len(comp.todos)} papéis passaram pelo índice; "
              f"{px.shape[1]} com preço ({comp.fonte}).")
        if not cob.empty:
            print("Cobertura de preços (fração do índice com preço em cada data):")
            print(cob[["data", "membros", "com_preco", "cobertura"]].to_string(
                index=False, formatters={"cobertura": "{:.0%}".format}))
            faltam = sorted(comp.todos - set(px.columns))
            if faltam:
                print(f"Sem preço ({len(faltam)}; saíram da bolsa e o Yahoo apagou): {' '.join(faltam[:25])}"
                      + (" ..." if len(faltam) > 25 else ""))
                print("-> o que falta é viés de sobrevivência que sobrou. Dá para preencher com arquivos em "
                      "dados/precos_extras/<TICKER>.csv (Date, Close ajustado em US$, Dividends opcional).")
    return px, dy, comp


def carregar_cripto(cfg, inicio: str, verbose=True):
    """Top N criptos por liquidez em cada mês + preços de todas que passaram por ele (inclusive mortas)."""
    import pandas as pd
    from bot import cripto, precos
    cc = cfg.get("cripto_hist") or {}
    ini = max(pd.Timestamp(inicio), pd.Timestamp(cc.get("inicio", "2018-01-01")))
    hist = cripto.historico("2017-08-01", log=print if verbose else None)
    if hist.empty:
        raise RuntimeError("sem dados da Binance — verifique a internet")
    comp = cripto.reconstruir(hist, str(ini.date()), top=cc.get("top", 20), janela=cc.get("janela_dias", 90),
                              log=print if verbose else None)
    usd_px = cripto.precos(hist, comp.tickers())
    usd = precos.dolar("2017-01-01")
    px = usd_px.mul(usd.reindex(usd_px.index.union(usd.index)).ffill().reindex(usd_px.index), axis=0)
    px = precos.ffill_vivos(px).dropna(how="all")
    if verbose:
        fim = hist["data"].max()
        ultimos = hist.groupby("ticker")["data"].max()
        mortas = sorted(t for t in comp.todos if (fim - ultimos.get(t, fim)).days > 30)
        print(f"Moedas que passaram pelo top {cc.get('top', 20)} e não são mais negociadas na Binance "
              f"({len(mortas)}): {' '.join(t.replace('-USD', '') for t in mortas[:30])}")
    return px, comp


def cripto_cmd(cfg, args):
    import pandas as pd
    px, comp = carregar_cripto(cfg, cfg["backtest"]["inicio"])
    atual = sorted(t.replace("-USD", "") for t in comp.em(pd.Timestamp.now()))
    print(f"\nTop vigente ({len(atual)}): {' '.join(atual)}")
    r = comp.resumo().set_index("inicio")["membros"]
    print(f"{len(r)} meses desde {r.index[0].date()}.")


def sp500_sintetico(px, seed=5):
    """Composição e 'mortes' inventadas para testar o fluxo sem internet."""
    from bot.sp500 import ComposicaoSP
    px, comp_b3 = ibov_sintetico(px, seed)
    tira = lambda s: {t[:-3] if t.endswith(".SA") else t for t in s}
    inicios = list(comp_b3._inicios)
    return px, ComposicaoSP(inicios, [tira(comp_b3._por_inicio[i]) for i in comp_b3._inicios], "sintetica")


def sp500_cmd(cfg, args):
    import shutil
    from bot import sp500
    if "--importar" in args:
        arq = args[args.index("--importar") + 1]
        comp = sp500.importar_fotografias(arq)  # valida antes de copiar
        sp500.PASTA.mkdir(parents=True, exist_ok=True)
        shutil.copy(arq, sp500.PASTA / "importada.csv")
        print(f"Importado: {len(comp.resumo())} composições diferentes. Passa a ter prioridade sobre a Wikipédia "
              f"(apague {sp500.PASTA / 'importada.csv'} para voltar).")
    px, _, comp = carregar_sp500(cfg, cfg["backtest"]["inicio"])
    r = comp.resumo()
    print(f"\n{len(r)} composições desde {cfg['backtest']['inicio']}; membros por data: "
          f"mín {r['membros'].min()}, máx {r['membros'].max()} (o normal é ~500-505).")


def backtest_todos(cfg, args):
    """Ibovespa, S&P 500 e cripto, um depois do outro (se um falhar, segue), e o resumo comparando os três."""
    import traceback
    import pandas as pd
    from bot.backtest import MERCADOS_BT, resumo_mercados
    resto = [a for a in args if a != "todos"]
    for u, (nome, _) in MERCADOS_BT.items():
        print(f"\n{'=' * 78}\n  BACKTEST {nome}\n{'=' * 78}")
        try:
            backtest(cfg, [u] + resto)
        except Exception:
            traceback.print_exc()
            print(f"[{nome}] falhou: seguindo para o próximo mercado")
    r = resumo_mercados("resultados")
    if r.empty:
        return
    print(f"\n{'=' * 78}\n  RESUMO — melhor estratégia honesta de cada mercado (ganho por ano)\n{'=' * 78}")
    f = lambda v: "   —  " if pd.isna(v) else f"{v:+6.1%}"  # noqa: E731
    for _, x in r.iterrows():
        print(f"{x['mercado']:9s} {x['melhor_estrategia'][:28]:28s} {f(x['retorno_anual'])}  | índice parado "
              f"{f(x['indice_parado'])} | CDI {f(x['cdi_liquido'])} | queda máx {f(x['queda_max'])}")


def backtest_ibov(cfg, args):
    args = [a for a in args if a != "ibov"] + ["b3"]
    return backtest(cfg, args, ibov=True)


def ibov_cmd(cfg, args):
    import pandas as pd
    from bot import b3
    if "--importar" in args:
        arqs = args[args.index("--importar") + 1:]
        novas = pd.concat([b3.importar_csv_b3(a) for a in arqs], ignore_index=True)
        b3.salvar_oficiais(novas)
        print(f"{len(arqs)} arquivo(s), {novas['inicio'].nunique()} quadrimestre(s) oficiais importados.")
    px, _, comp, _ = carregar_ibov(cfg, cfg["backtest"]["inicio"])
    r = comp.resumo()
    print("\nPapéis por quadrimestre (fonte):")
    print(r.tail(12).to_string())
    atual = sorted(t.replace(".SA", "") for t in comp.em(pd.Timestamp.now()))
    print(f"\nCarteira vigente ({len(atual)}): {' '.join(atual)}")


def cvm_sintetico(px):
    """Balanços inventados (só para testar o código sem internet)."""
    import numpy as np, pandas as pd
    from bot.cvm import Fundamentos
    rng = np.random.default_rng(3)
    linhas, mapa = [], {}
    for k, t in enumerate(c for c in px.columns if c.endswith(".SA")):
        cnpj = f"{k:014d}"; mapa[t.replace(".SA", "")] = cnpj
        acoes, lucro = 1e9, rng.uniform(1e9, 8e9)
        for ano in range(px.index[0].year - 1, px.index[-1].year):
            lucro *= 1 + rng.normal(0.05, 0.25)
            pl = abs(lucro) * rng.uniform(4, 12)
            linhas.append({"cnpj": cnpj, "dt_refer": f"{ano}-12-31", "disponivel": f"{ano + 1}-03-25",
                           "receita": abs(lucro) * 8, "ebit": lucro * 1.4, "lucro": lucro, "pl": pl,
                           "ativo": pl * 3, "divida": pl * rng.uniform(0, 1.5),
                           "dividendos": max(lucro, 0) * rng.uniform(0, 0.8), "acoes": acoes})
    return Fundamentos(pd.DataFrame(linhas), mapa)


def cvm_cmd(cfg, args):
    from bot import cvm
    df = cvm.atualizar(cfg["cvm"].get("ano_inicio", 2010), cfg["cvm"].get("trimestral", True)) if "--atualizar" in args or not cvm.SAIDA.exists() \
        else __import__("pandas").read_csv(cvm.SAIDA)
    n_itr = int((df["doc"] == "ITR").sum()) if len(df) and "doc" in df else 0
    print(f"{len(df) - n_itr} anuais (DFP) + {n_itr} trimestrais (ITR) de {df['cnpj'].nunique() if len(df) else 0} empresas em {cvm.SAIDA}")


def fundamentos_cmd(cfg, args):
    import pandas as pd
    from bot import cvm, precos
    fund = cvm.Fundamentos.carregar(cfg["cvm"].get("cnpj_manual"))
    for t in args or cfg["ativos"]["acoes"]:
        if not t.endswith(".SA"):
            continue
        h = fund.historico(t)
        if h.empty:
            print(f"{t}: sem dados (CNPJ {fund.cnpj(t)})"); continue
        bruto = precos.brutos([t], "2009-01-01")
        print(f"\n{t} — CNPJ {fund.cnpj(t)}  (compare com Status Invest / Fundamentus)")
        for _, f in h.iterrows():
            pb = bruto[t].asof(f["disponivel"]) if t in bruto else None
            i = cvm.indicadores(f, pb)
            fm = lambda k, p=False: ("—" if i.get(k) is None else (f"{i[k]:.1%}" if p else f"{i[k]:.1f}"))
            print(f"  {f.get('doc', ''):3s} ref {f['dt_refer']}  público em {f['disponivel'].date()}  preço {pb or 0:8.2f}  "
                  f"P/L {fm('trailingPE'):>6}  P/VP {fm('priceToBook'):>5}  ROE {fm('returnOnEquity', 1):>6}  "
                  f"DY {fm('dividendYield', 1):>6}  lucro 12m {f['lucro'] / 1e9:7.2f} bi")


def calibrar_cmd(cfg, args):
    """Mede quanto cada mestre acertou no passado (IC) e guarda como ponto de partida do aprendizado."""
    import numpy as np
    import pandas as pd
    from bot import aprendizado, cvm, precos
    from bot.portfolio import Carteira
    alvos = [a for a in args if a in ("ibov", "sp500", "cripto")] or ["ibov", "sp500", "cripto"]
    sint = "--sintetico" in args
    h = int(aprendizado.params(cfg)["horizonte_dias"])
    inicio = cfg["backtest"]["inicio"]
    for alvo in alvos:
        print(f"\n=== calibrando {alvo.upper()} (votos refeitos em cada fim de mês, retorno em {h} dias) ===")
        fund_fn = None
        try:
            if alvo == "ibov":
                if sint:
                    px, _ = precos.sintetico([f"B{k:02d}3.SA" for k in range(30)], inicio)
                    px, comp = ibov_sintetico(px)
                    fund, bruto = cvm_sintetico(px), px
                else:
                    px, bruto, comp, _ = carregar_ibov(cfg, inicio, verbose=False)
                    fund = cvm.Fundamentos.carregar(cfg["cvm"].get("cnpj_manual"), False,
                                                    cfg["cvm"].get("ano_inicio", 2010), cfg["cvm"].get("trimestral", True))

                def fund_fn(t, d, fund=fund, bruto=bruto):
                    pb = bruto[t].asof(d) if t in bruto.columns else np.nan
                    f = fund.em(t, d)
                    if f is None or pd.isna(pb) or (d - f["disponivel"]).days > 550:
                        return {}
                    return cvm.indicadores(f, pb)
            elif alvo == "sp500":
                if sint:
                    px, _ = precos.sintetico([f"US{k:03d}" for k in range(40)], inicio)
                    px, comp = sp500_sintetico(px)
                else:  # sem balanços históricos dos EUA: só os mestres de preço são medidos
                    px, _, comp = carregar_sp500(cfg, inicio, verbose=False)
            else:
                if sint:
                    px, _ = precos.sintetico([f"C{k:03d}-USD" for k in range(25)], inicio)
                    px, comp = sp500_sintetico(px)
                else:
                    px, comp = carregar_cripto(cfg, inicio, verbose=False)
        except Exception as e:
            print(f"[calibrar] {alvo}: dados indisponíveis ({e.__class__.__name__}: {e})")
            continue
        votos, rets = aprendizado.votos_historicos(px, comp, fund_fn, h)
        res = aprendizado.resumo(aprendizado.ic_por_data(votos, rets), h).get(alvo, {})
        if not res:
            print("[calibrar] nenhuma observação suficiente")
            continue
        print(f"\n{'MESTRE':14s} {'IC':>7s} {'t':>6s} {'ACERTO':>7s} {'PERÍODOS':>9s}")
        for m, r in sorted(res.items(), key=lambda x: -x[1]["ic"]):
            t = f"{r['t']:+.1f}" if r.get("t") is not None else "—"
            ac = f"{r['acerto']:.0%}" if r.get("acerto") is not None else "—"
            print(f"{m:14s} {r['ic']:+7.3f} {t:>6s} {ac:>7s} {r['n']:>9d}")
        print("IC > 0: os papéis que o mestre preferia renderam mais que os outros. |t| > 2: dificilmente é sorte.")
        aprendizado.salvar_prior({alvo: res}, "sintético" if sint else f"histórico desde {inicio}")
    try:  # recalcula os pesos já com o histórico novo
        cart = Carteira(cfg["banco"], cfg["capital_inicial"], cfg["risco"]["taxa_corretagem"])
        pesos = aprendizado.Aprendizado(cart.db, cfg).atualizar(forcar=True)
        print("\nPesos em uso a partir de agora (base do config -> aprendido):")
        base = cfg.get("pesos") or {}
        for mk, ms in pesos.items():
            print(f"  {mk:7s} " + "  ".join(f"{m}={base.get(m, 1.0):.1f}->{w:.2f}" for m, w in sorted(ms.items())))
    except Exception as e:
        print(f"[calibrar] pesos não recalculados ({e})")


def universo_cmd(cfg, args):
    """Mostra os membros atuais de cada índice usados no modo ao vivo."""
    from bot import universo
    u = cfg.get("universo") or {}
    mapa = universo.atual(cfg, u.get("indices", universo.INDICES))
    for ind, membros in mapa.items():
        nomes = sorted(t.replace(".SA", "").replace("-USD", "") for t in membros)
        print(f"\n{ind} ({len(nomes)}): {' '.join(nomes)}")
    if u.get("modo", "fixo") != "indices":
        print("\nObs.: o config.yaml está em universo.modo: fixo — o ciclo usa só a lista de `ativos`.")


def capturar_carteira_oficial():
    """Guarda a carteira oficial do Ibovespa 1x por dia: o histórico oficial cresce sozinho."""
    from datetime import date
    from bot import b3
    marca = b3.PASTA / ".ultima_captura"
    if marca.exists() and marca.read_text() == str(date.today()):
        return
    try:
        b3.salvar_oficiais(b3.carteira_atual_b3())
        marca.write_text(str(date.today()))
    except Exception:
        pass


def main():
    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "ciclo"
    if cmd == "relatorio":
        return relatorio(cfg)
    if cmd == "ibov":
        return ibov_cmd(cfg, sys.argv[2:])
    if cmd == "sp500":
        return sp500_cmd(cfg, sys.argv[2:])
    if cmd == "cripto":
        return cripto_cmd(cfg, sys.argv[2:])
    if cmd == "universo":
        return universo_cmd(cfg, sys.argv[2:])
    if cmd == "calibrar":
        return calibrar_cmd(cfg, sys.argv[2:])
    if cmd == "cvm":
        return cvm_cmd(cfg, sys.argv[2:])
    if cmd == "fundamentos":
        return fundamentos_cmd(cfg, sys.argv[2:])
    if cmd == "backtest":
        if "todos" in sys.argv[2:]:
            return backtest_todos(cfg, sys.argv[2:])
        return backtest(cfg, sys.argv[2:])
    from datetime import datetime
    from bot.trava import Ocupado, trava
    motor = Motor(cfg)

    def um_ciclo():
        print(f"\n=== ciclo {datetime.now():%d/%m/%Y %H:%M:%S} ===", flush=True)
        try:
            with trava():
                capturar_carteira_oficial()
                motor.ciclo()
        except Ocupado as e:
            print(f"[trava] {e}; ciclo pulado")
            return False
        return True

    if cmd == "loop":
        print(f"loop iniciado: 1 ciclo a cada {cfg['intervalo_minutos']} min (Ctrl+C para parar)", flush=True)
        while True:
            try:
                um_ciclo()
            except Exception as e:
                import traceback
                print("erro no ciclo:", e)
                traceback.print_exc()
            time.sleep(cfg["intervalo_minutos"] * 60)
    elif not um_ciclo():
        sys.exit(2)


if __name__ == "__main__":
    main()
