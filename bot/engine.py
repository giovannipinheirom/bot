"""Orquestra: dados -> indicadores -> mestres + LLM -> decisão com gestão de risco."""
from . import data, indicators, news, strategies
from .llm import LLM
from .portfolio import Carteira


class Motor:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.r = cfg["risco"]
        self.pesos = cfg["pesos"]
        self.llm = LLM(**{k: cfg["llm"][k] for k in ("url", "modelo", "ativo")})
        self.cart = Carteira(cfg["banco"], cfg["capital_inicial"], self.r["taxa_corretagem"])

    def score(self, sinais: dict) -> float:
        num = sum(self.pesos.get(m, 1.0) * s for m, (s, _) in sinais.items() if s != 0)
        den = sum(self.pesos.get(m, 1.0) for m, (s, _) in sinais.items() if s != 0)
        return num / den if den else 0.0

    def analisar(self, ticker: str):
        df = data.historico(ticker)
        if len(df) < 60:
            return None
        t = indicators.calcular(df)
        f = data.fundamentos(ticker, t["preco"])
        sinais = strategies.avaliar(ticker, t, f)
        sinais["noticias_llm"] = self.llm.sentimento(ticker, news.manchetes(ticker), t)
        return t, sinais, self.score(sinais)

    def ciclo(self, verbose=True):
        tickers = self.cfg["ativos"]["acoes"] + self.cfg["ativos"]["cripto"]
        precos, analises = {}, {}
        for tk in tickers:
            try:
                res = self.analisar(tk)
            except Exception as e:
                print(f"[{tk}] erro: {e}")
                continue
            if res:
                analises[tk] = res
                precos[tk] = res[0]["preco"]
                self.cart.registrar_sinais(tk, res[1])

        total = self.cart.valor_total(precos)
        pos = self.cart.posicoes()
        for tk, (t, sinais, sc) in sorted(analises.items(), key=lambda x: -x[1][2]):
            p = t["preco"]
            motivo = "; ".join(f"{m}:{s:+.2f}" for m, (s, _) in sinais.items() if s)
            if tk in pos:
                q, pm = pos[tk]
                var = p / pm - 1
                if var <= -self.r["stop_loss"]:
                    self.cart.vender(tk, p, sc, f"STOP LOSS {var:.1%}")
                elif var >= self.r["take_profit"]:
                    self.cart.vender(tk, p, sc, f"TAKE PROFIT {var:.1%} (metade)", fracao=0.5)
                elif sc <= self.r["limiar_venda"]:
                    self.cart.vender(tk, p, sc, motivo)
                    continue
            if sc >= self.r["limiar_compra"]:
                atual = pos.get(tk, (0, 0))[0] * p
                alvo = total * self.r["max_por_posicao"] * min(1.0, sc)
                if alvo - atual > total * 0.01:
                    self.cart.comprar(tk, alvo - atual, p, sc, motivo)
            if verbose:
                print(f"{tk:10s} preço={p:>10.2f} score={sc:+.2f}  {motivo[:90]}")

        total = self.cart.valor_total(precos)
        self.cart.registrar_patrimonio(total)
        if verbose:
            print(f"\nCaixa: {self.cart.caixa:,.2f} | Patrimônio: {total:,.2f}")
        return total
