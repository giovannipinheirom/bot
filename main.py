"""
Uso:
  python main.py ciclo       # roda uma análise + decisões simuladas
  python main.py loop        # roda continuamente (deixe 3 meses)
  python main.py relatorio   # desempenho, operações e ranking dos mestres
  python main.py backtest [acoes|cripto|tudo|b3] [--sintetico] [--sem-ir] [--capital 100000]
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
    print(f"Patrimônio: {v:,.2f}  ({v / ini - 1:+.2%})  |  Drawdown máx: {dd:.2%}\n")
    print("Últimas operações:")
    for r in db.execute("SELECT ts,ticker,lado,round(qtd,4),round(preco,2),round(score,2) FROM operacoes ORDER BY ts DESC LIMIT 15"):
        print("  ", *r)
    print("\nScore médio por mestre (use para recalibrar os pesos no config.yaml):")
    for m, n, avg in db.execute("SELECT mestre, COUNT(*), AVG(score) FROM sinais WHERE score != 0 GROUP BY mestre ORDER BY 3 DESC"):
        print(f"   {m:14s} sinais={n:5d}  média={avg:+.2f}")


def backtest(cfg, args):
    from pathlib import Path
    import pandas as pd
    from bot import precos
    from bot.backtest import rodar

    bt = cfg["backtest"]
    universo = next((a for a in args if a in ("acoes", "cripto", "tudo", "b3")), "tudo")
    tickers = {"acoes": cfg["ativos"]["acoes"], "cripto": cfg["ativos"]["cripto"],
               "tudo": cfg["ativos"]["acoes"] + cfg["ativos"]["cripto"],
               "b3": bt.get("universo_b3", [])}[universo]
    print(f"Backtest '{universo}' desde {bt['inicio']} — baixando dados...")
    if "--sintetico" in args:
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
                ctx = {"fund": fund, "bruto": precos.brutos([t for t in px.columns if t.endswith(".SA")], bt["inicio"])}
            print("Fundamentos CVM carregados: estratégias graham, buffett, barsi, lynch, greenblatt incluídas.")
        except Exception as e:
            print(f"[cvm] fundamentos indisponíveis ({e}); rodando só estratégias de preço.")
    from bot.impostos import Regras, categoria
    regras = Regras.de_config(cfg.get("impostos"), ativo="--sem-ir" not in args)
    capital = float(args[args.index("--capital") + 1]) if "--capital" in args else float(bt.get("capital", 10_000))
    dy = None
    com_ir_div = [t for t in px.columns if regras.aliq_dividendos(categoria(t)) > 0]
    if com_ir_div and "--sintetico" not in args:
        dy = precos.dividend_yield(com_ir_div, bt["inicio"])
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


def main():
    cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
    cmd = sys.argv[1] if len(sys.argv) > 1 else "ciclo"
    if cmd == "relatorio":
        return relatorio(cfg)
    if cmd == "cvm":
        return cvm_cmd(cfg, sys.argv[2:])
    if cmd == "fundamentos":
        return fundamentos_cmd(cfg, sys.argv[2:])
    if cmd == "backtest":
        return backtest(cfg, sys.argv[2:])
    motor = Motor(cfg)
    if cmd == "loop":
        while True:
            try:
                motor.ciclo()
            except Exception as e:
                print("erro no ciclo:", e)
            time.sleep(cfg["intervalo_minutos"] * 60)
    else:
        motor.ciclo()


if __name__ == "__main__":
    main()
